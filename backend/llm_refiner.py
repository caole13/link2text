"""LLM 语音识别错别字校对、专名热词术语表与一键智能摘要层。

核心原则：
1. 纠错只修正同音/音近错别字与口误，1:1 保留时间戳和切片结构，不重写、不扩写。
2. 专名热词同时支持普通专名（注入 ASR 提示词与 LLM 专名词典）和精确映射对（错词->正词 / 错词=正词，离线也能生效）。
3. 配置未启用或缺少 Key 时，纠错安全直通、摘要提供透明的离线结构化导览兜底，不阻断主流程。
"""
import re
from typing import Any, Callable, Dict, List, Tuple

import requests

import config


SYSTEM_PROMPT = """你是一个高精度的语音识别（ASR）错别字校对助手。
你的唯一任务是根据上下文语境，修正语音识别产生的【同音错别字】、【音近字】和【语病口误】。

【核心铁律】：
1. 1:1 结构对齐：输入多少行，必须输出多少行，行号必须严格对应，绝对禁止合并、拆分或删除任何片段！
2. 零扩写零重写：绝对禁止文学润色、扩写、续写或重构句子，未出错的文字必须原样保留！
3. 输出格式：每行严格采用 `[序号] 修正后文本` 的格式，严禁输出任何解释、前后缀或 Markdown 标记。

示例：
输入：
[0] 扣下班机
[1] 目标一机避命
输出：
[0] 扣下扳机
[1] 目标一击毙命
"""

SUMMARY_SYSTEM_PROMPT = """你是一个专业的内容提炼与会议纪要助手。
请根据用户提供的音视频转录全文，输出一份清晰、凝练、忠实原文的中文 Markdown 结构化摘要。

输出必须严格包含以下三个二级标题（不要编造原文未提及的事实）：
## 核心摘要
（150~250 字，高度概括核心主旨与结论）

## 关键论点与要点
- 要点 1
- 要点 2
- 要点 3（按实际内容列出 3~6 条）

## 金句摘录
> 摘录原文中最具代表性的 2~4 句原话
"""

_HOTWORD_SPLIT_RE = re.compile(r"[,，;；\r\n]+")
_MAP_SPLIT_RE = re.compile(r"\s*(?:->|=>|→|=)\s*")


def parse_hotwords(raw: str = "") -> Tuple[List[str], List[Tuple[str, str]]]:
    """解析专名热词配置，返回 (普通热词列表, [(错词, 正词), ...])。

    示例输入：
        "纪伯伦, 尼采; 希伯伦->纪伯伦, 真共=真正"
    返回：
        terms = ["纪伯伦", "尼采"]
        replacements = [("希伯伦", "纪伯伦"), ("真共", "真正")]
    """
    terms: List[str] = []
    replacements: List[Tuple[str, str]] = []
    seen_terms = set()
    seen_pairs = set()

    for item in _HOTWORD_SPLIT_RE.split(raw or ""):
        token = item.strip()
        if not token:
            continue
        if _MAP_SPLIT_RE.search(token):
            parts = _MAP_SPLIT_RE.split(token, maxsplit=1)
            wrong, right = parts[0].strip(), parts[1].strip()
            if wrong and right and wrong != right and (wrong, right) not in seen_pairs:
                seen_pairs.add((wrong, right))
                replacements.append((wrong, right))
                if right not in seen_terms:
                    seen_terms.add(right)
                    terms.append(right)
        else:
            if token not in seen_terms:
                seen_terms.add(token)
                terms.append(token)
    return terms, replacements


def merge_hotwords(*raw_sources: str) -> Tuple[List[str], List[Tuple[str, str]]]:
    """合并全局默认热词与单次任务热词，去重保序。"""
    combined = "\n".join(s for s in raw_sources if s and s.strip())
    return parse_hotwords(combined)


def apply_glossary_replacements(
    segments: List[Dict[str, Any]],
    replacements: List[Tuple[str, str]],
) -> List[Dict[str, Any]]:
    """对分段列表执行确定性术语映射替换（1:1 保留全部时间轴与元数据）。"""
    if not segments or not replacements:
        return [dict(s) for s in segments]

    # 长错词优先，避免短子串提前误替换
    ordered = sorted(replacements, key=lambda kv: len(kv[0]), reverse=True)
    out = []
    for s in segments:
        item = dict(s)
        txt = item.get("text", "")
        for wrong, right in ordered:
            if wrong in txt:
                txt = txt.replace(wrong, right)
        item["text"] = txt
        out.append(item)
    return out


def is_llm_enabled() -> bool:
    """检查是否启用了 LLM 纠错/摘要且具备必要配置"""
    return bool(config.ENABLE_LLM_CORRECTION and config.LLM_API_KEY)


def _build_refiner_system_prompt(terms: List[str]) -> str:
    if not terms:
        return SYSTEM_PROMPT
    glossary = "、".join(terms[:80])
    return (
        SYSTEM_PROMPT
        + "\n【专有名词参考表】\n"
        + f"以下专有名词/人名/术语在本音频中高度可能出现，遇到同音或音近识别错误时请优先还原为这些准确写法：{glossary}\n"
    )


def refine_segments(
    segments: List[Dict[str, Any]],
    on_progress: Callable[[float, str], None] = lambda f, m: None,
    is_cancelled: Callable[[], bool] = lambda: False,
    hotwords: str = "",
) -> List[Dict[str, Any]]:
    """对识别结果执行 LLM 错别字校对与专名术语映射。

    即使未开启 LLM 纠错，用户提供的 "错词->正词" 精确映射对仍会自动生效。
    """
    if not segments:
        return segments

    terms, replacements = merge_hotwords(config.HOTWORDS, hotwords)
    refined_segments = [dict(s) for s in segments]

    if is_llm_enabled() and not is_cancelled():
        on_progress(0.92, "正在调用大模型进行上下文错别字校对…")
        system_prompt = _build_refiner_system_prompt(terms)

        # 按批次校对（每批 40 句，避免超长 prompt 或输出截断）
        batch_size = 40
        total = len(refined_segments)
        for batch_start in range(0, total, batch_size):
            if is_cancelled():
                break

            batch_end = min(batch_start + batch_size, total)
            chunk = refined_segments[batch_start:batch_end]

            user_prompt = "\n".join(f"[{i}] {s.get('text', '')}" for i, s in enumerate(chunk))
            try:
                corrected_map = _call_llm_api(user_prompt, system_prompt)
                for i in range(len(chunk)):
                    if i in corrected_map and corrected_map[i]:
                        chunk[i]["text"] = corrected_map[i]
            except Exception as e:
                print(f"[llm_refiner] 校对批次 ({batch_start}-{batch_end}) 失败，安全直通原文本：{e}", flush=True)

    # 确定性专名映射兜底（离线/在线皆生效，1:1 保留时间轴）
    if replacements:
        refined_segments = apply_glossary_replacements(refined_segments, replacements)

    return refined_segments


def _chat_completion(system_prompt: str, user_prompt: str, temperature: float = 0.1, timeout: int = 60) -> str:
    """调用 OpenAI 兼容 Chat Completions 接口并返回正文。"""
    headers = {
        "Authorization": f"Bearer {config.LLM_API_KEY}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": config.LLM_MODEL,
        "temperature": temperature,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
    }
    proxies = {"http": config.PROXY, "https": config.PROXY} if config.PROXY else None
    url = f"{config.LLM_BASE_URL}/chat/completions"

    resp = requests.post(url, headers=headers, json=payload, timeout=timeout, proxies=proxies)
    if resp.status_code != 200:
        raise RuntimeError(f"API HTTP {resp.status_code}: {resp.text[:200]}")

    data = resp.json()
    return data["choices"][0]["message"]["content"]


def _call_llm_api(prompt_text: str, system_prompt: str = SYSTEM_PROMPT) -> Dict[int, str]:
    """请求 OpenAI 兼容接口，解析每行 [序号] 修正文本"""
    reply = _chat_completion(system_prompt, prompt_text, temperature=0.1, timeout=60)
    result = {}
    pattern = re.compile(r"^\[(\d+)\]\s*(.*)$")
    for line in reply.strip().splitlines():
        line = line.strip()
        m = pattern.match(line)
        if m:
            idx = int(m.group(1))
            corrected = m.group(2).strip()
            result[idx] = corrected
    return result


def _fmt_mmss(sec: float) -> str:
    t = max(0, int(sec))
    h, rem = divmod(t, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def _extractive_summary(title: str, segments: List[Dict[str, Any]], text: str, reason: str) -> Dict[str, Any]:
    """透明的离线抽取式结构化导览兜底（不冒充大模型，无外部依赖）。"""
    clean_text = (text or "").strip()
    total_chars = len(clean_text)
    seg_count = len(segments or [])

    if segments:
        # 均匀抽样最多 5 个关键时间锚点句
        n = len(segments)
        pick_count = min(5, n)
        indices = sorted({int(round(i * (n - 1) / max(pick_count - 1, 1))) for i in range(pick_count)})
        bullet_lines = [
            f"- `[{_fmt_mmss(segments[i].get('start', 0))}]` {segments[i].get('text', '').strip()}"
            for i in indices
            if segments[i].get("text", "").strip()
        ]
        # 挑 2~3 条完整长句作为代表句摘录
        candidates = [
            s.get("text", "").strip()
            for s in segments
            if 14 <= len(s.get("text", "").strip()) <= 60
        ]
        quotes = candidates[:3] if candidates else [s.get("text", "").strip() for s in segments[:2] if s.get("text")]
    else:
        paras = [p.strip() for p in re.split(r"\n+", clean_text) if p.strip()]
        bullet_lines = [f"- {p[:80]}{'…' if len(p) > 80 else ''}" for p in paras[:5]]
        quotes = [p[:60] for p in paras[:2]]

    head_preview = clean_text[:180] + ("…" if len(clean_text) > 180 else "")
    quote_block = "\n".join(f"> {q}" for q in quotes) if quotes else "> （暂无可摘录句子）"
    bullets_block = "\n".join(bullet_lines) if bullet_lines else "- （内容为空）"

    md = (
        f"> **离线导览模式**：{reason}\n\n"
        f"## 核心概览\n"
        f"标题：《{title or '未命名内容'}》，共 {total_chars} 字"
        + (f"（{seg_count} 段字幕）。\n\n" if seg_count else "。\n\n")
        + f"开篇内容：{head_preview}\n\n"
        f"## 时间轴要点导览\n"
        f"{bullets_block}\n\n"
        f"## 原文代表句\n"
        f"{quote_block}\n"
    )
    return {"mode": "extractive", "markdown": md}


def summarize_transcript(
    title: str,
    segments: List[Dict[str, Any]],
    text: str,
) -> Dict[str, Any]:
    """为转录文本生成结构化摘要（优先调用 LLM，未配置或接口异常时降级为离线导览）。"""
    full_text = (text or "").strip()
    if not full_text and segments:
        full_text = "\n".join(s.get("text", "").strip() for s in segments if s.get("text"))
    if not full_text:
        return {"mode": "extractive", "markdown": "当前没有可供摘要的文本内容。"}

    if not is_llm_enabled():
        return _extractive_summary(
            title,
            segments,
            full_text,
            "当前未启用 LLM API（可在 .env 中设置 ENABLE_LLM_CORRECTION=true 并填入 LLM_API_KEY 启用大模型深度摘要）。",
        )

    # 控制单次输入上限，避免超长文本触发模型上下文溢出
    snippet = full_text[:16000]
    user_prompt = f"标题：{title or '未命名'}\n\n转录全文：\n{snippet}"
    try:
        reply = _chat_completion(SUMMARY_SYSTEM_PROMPT, user_prompt, temperature=0.3, timeout=90).strip()
        # 如果返回内容与摘要结构明显无关（如本地规则 mock 只回显了 [0] 行），则诚实降级
        if not reply or ("##" not in reply and len(reply) < 40):
            return _extractive_summary(
                title,
                segments,
                full_text,
                "当前连接的 LLM 端点未返回结构化摘要，已自动切换为离线导览。",
            )
        return {"mode": "llm", "markdown": reply}
    except Exception as e:
        print(f"[llm_refiner] 摘要生成失败，降级为离线导览：{e}", flush=True)
        return _extractive_summary(title, segments, full_text, f"LLM 接口调用失败（{e}），已自动切换为离线导览。")
