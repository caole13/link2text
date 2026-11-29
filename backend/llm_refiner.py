"""LLM 语音识别错别字校对层。
只修正同音/音近错别字与口误，1:1 保留时间戳和切片结构，不重写、不扩写。
配置未启用或缺少 Key 时自动直通，不阻断主流程。
"""
import json
import re
from typing import List, Dict, Any, Callable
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


def is_llm_enabled() -> bool:
    """检查是否启用了 LLM 纠错且具备必要配置"""
    return bool(config.ENABLE_LLM_CORRECTION and config.LLM_API_KEY)


def refine_segments(
    segments: List[Dict[str, Any]],
    on_progress: Callable[[float, str], None] = lambda f, m: None,
    is_cancelled: Callable[[], bool] = lambda: False
) -> List[Dict[str, Any]]:
    """对识别结果进行错别字校对。如果未开启或异常，安全回退到原文本。"""
    if not segments:
        return segments

    if not is_llm_enabled():
        return segments

    if is_cancelled():
        return segments

    on_progress(0.92, "正在调用大模型进行上下文错别字校对…")

    # 按批次校对（每批 30-50 句，避免超长 prompt 或输出截断）
    batch_size = 40
    refined_segments = [dict(s) for s in segments]

    total = len(segments)
    for batch_start in range(0, total, batch_size):
        if is_cancelled():
            break

        batch_end = min(batch_start + batch_size, total)
        chunk = refined_segments[batch_start:batch_end]

        user_content_lines = []
        for i, s in enumerate(chunk):
            user_content_lines.append(f"[{i}] {s.get('text', '')}")
        user_prompt = "\n".join(user_content_lines)

        try:
            corrected_map = _call_llm_api(user_prompt)
            for i in range(len(chunk)):
                if i in corrected_map and corrected_map[i]:
                    chunk[i]["text"] = corrected_map[i]
        except Exception as e:
            # 纠错失败不影响主识别结果，记录告警并安全直通
            print(f"[llm_refiner] 校对批次 ({batch_start}-{batch_end}) 失败，安全直通原文本：{e}", flush=True)

    return refined_segments


def _call_llm_api(prompt_text: str) -> Dict[int, str]:
    """请求 OpenAI 兼容接口，解析每行 [序号] 修正文本"""
    headers = {
        "Authorization": f"Bearer {config.LLM_API_KEY}",
        "Content-Type": "application/json"
    }

    payload = {
        "model": config.LLM_MODEL,
        "temperature": 0.1,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": prompt_text}
        ]
    }

    proxies = {"http": config.PROXY, "https": config.PROXY} if config.PROXY else None
    url = f"{config.LLM_BASE_URL}/chat/completions"

    resp = requests.post(url, headers=headers, json=payload, timeout=60, proxies=proxies)
    if resp.status_code != 200:
        raise RuntimeError(f"API HTTP {resp.status_code}: {resp.text[:200]}")

    data = resp.json()
    reply = data["choices"][0]["message"]["content"]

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
