"""标点二级切分（Sentence Splitting）：将 VAD 产出的超长语音段按标点智能拆分为更易读的字幕行。

核心保证：
1. 文本无损：切分前后拼接文本完全一致，不丢字、不增字。
2. 时码守恒：每条原段切出的子段严格以原 start 开始、原 end 结束，相邻子段首尾衔接无空洞、无重叠。
3. 两级标点策略：优先按强断句标点（。！？；）切分；对仍超长的句子再按弱断句标点（，、：）平衡切分。
4. 防碎片化：自动合并过短片段，避免出现 2-4 字的孤立字幕行。
"""
import re
from typing import Any, Dict, List

# 强断句标点（含中英文句末标点，避免切开小数如 3.14 或缩写）
_STRONG_RE = re.compile(r"((?:[。！？!?；;]+|(?<!\d)\.(?!\d)(?=\s|$))[”’\"'」』）)]*)")
# 弱断句标点（后可紧跟闭合引号/括号）
_WEAK_RE = re.compile(r"([，,、：:]+[”’\"'」』）)]*)")
# 用于剔除标点计算发音权重
_PUNCT_STRIP_RE = re.compile(r"[\s，,。\.！？!?；;：:、\"'“”‘’「」『』（）()\[\]【】—\-…]+")
# 匹配中文字符或连续英文/数字词元
_TOKEN_RE = re.compile(r"[\u4e00-\u9fff]|[A-Za-z0-9]+(?:'[A-Za-z]+)?")


def _effective_length(text: str) -> float:
    """估算文本的语义/阅读长度（1 个汉字 ≈ 1.0，1 个英文单词/数字 ≈ 1.5）。"""
    if not text:
        return 0.0
    total = 0.0
    for m in _TOKEN_RE.finditer(text):
        tok = m.group(0)
        if len(tok) == 1 and "\u4e00" <= tok <= "\u9fff":
            total += 1.0
        else:
            # 英文单词/数字按音节近似折算为等效汉字数
            total += max(1.0, min(len(tok) / 3.0, 3.0))
    return total


def _speech_weight(text: str) -> float:
    """估算子句的发音时间权重，用于按比例分配时间戳。"""
    stripped = _PUNCT_STRIP_RE.sub("", text or "")
    if not stripped:
        return 1.0
    w = _effective_length(stripped)
    return max(w, 1.0)


def _split_keep_delim(text: str, pattern: re.Pattern) -> List[str]:
    """按正则切分并将标点保留在各自前一句末尾。"""
    tokens = pattern.split(text)
    parts: List[str] = []
    i = 0
    while i < len(tokens):
        chunk = tokens[i]
        delim = tokens[i + 1] if i + 1 < len(tokens) else ""
        combined = (chunk + delim).strip()
        if combined:
            parts.append(combined)
        i += 2
    return parts


def _ends_with_strong(text: str) -> bool:
    return bool(_STRONG_RE.search(text[-3:])) if text else False


def _join_pieces(a: str, b: str) -> str:
    """无损拼接两个子片段，英文词边界自动补空格，中文直接拼接。"""
    if not a:
        return b
    if not b:
        return a
    if a[-1].isascii() and a[-1].isalnum() and b[0].isascii() and b[0].isalnum():
        return a + " " + b
    if a[-1] in ",.;:!?" and b[0].isascii():
        return a + " " + b
    return a + b


def _split_text_two_level(
    text: str,
    duration: float,
    max_seconds: float,
    max_chars: float,
    min_chars: float,
) -> List[str]:
    """两级标点切分 + 平衡打包 + 碎片吸收。"""
    text = text.strip()
    if not text:
        return []

    total_len = _effective_length(text)
    if duration <= max_seconds and total_len <= max_chars:
        return [text]

    total_weight = _speech_weight(text)

    def est_dur(piece: str) -> float:
        return duration * (_speech_weight(piece) / total_weight) if total_weight > 0 else duration

    # 第 1 级：按强标点拆句
    strong_units = _split_keep_delim(text, _STRONG_RE)

    # 第 2 级：对仍超长的句子，按弱标点拆成更细的原子子句
    atomic_units: List[str] = []
    for unit in strong_units:
        if _effective_length(unit) > max_chars or est_dur(unit) > max_seconds:
            weak_parts = _split_keep_delim(unit, _WEAK_RE)
            atomic_units.extend(weak_parts if len(weak_parts) > 1 else [unit])
        else:
            atomic_units.append(unit)

    if len(atomic_units) <= 1:
        return [text]

    # 平衡打包：尽量将连续短子句合并，不超上限，优先在强标点处断行
    packed: List[str] = []
    cur = ""
    for unit in atomic_units:
        if not cur:
            cur = unit
            continue
        candidate = _join_pieces(cur, unit)
        cand_len = _effective_length(candidate)
        cand_dur = est_dur(candidate)
        cur_len = _effective_length(cur)
        unit_len = _effective_length(unit)

        # 若当前已到强断句点且长度已足够，优先在此断开，除非下一句是极短碎片且合并不超标
        if _ends_with_strong(cur) and cur_len >= min_chars:
            if unit_len < min_chars and cand_len <= max_chars * 1.15 and cand_dur <= max_seconds * 1.15:
                cur = candidate
            else:
                packed.append(cur)
                cur = unit
            continue

        if cand_len <= max_chars and cand_dur <= max_seconds:
            cur = candidate
        else:
            packed.append(cur)
            cur = unit

    if cur:
        packed.append(cur)

    # 碎片吸收：如果最后一段或中间段小于 min_chars，与相邻较短段合并（允许适度放宽 25% 容差）
    merged: List[str] = []
    for piece in packed:
        if (
            merged
            and _effective_length(piece) < min_chars
            and _effective_length(_join_pieces(merged[-1], piece)) <= max_chars * 1.25
            and est_dur(_join_pieces(merged[-1], piece)) <= max_seconds * 1.25
        ):
            merged[-1] = _join_pieces(merged[-1], piece)
        else:
            merged.append(piece)

    # 若首段本身就是极短碎片，向后合并
    if (
        len(merged) >= 2
        and _effective_length(merged[0]) < min_chars
        and _effective_length(_join_pieces(merged[0], merged[1])) <= max_chars * 1.25
        and est_dur(_join_pieces(merged[0], merged[1])) <= max_seconds * 1.25
    ):
        merged[1] = _join_pieces(merged[0], merged[1])
        merged.pop(0)

    return merged


def _allocate_timestamps(parts: List[str], start: float, end: float) -> List[Dict[str, Any]]:
    """按发音权重比例为子句分配精确时间轴，严格守恒首尾边界。"""
    n = len(parts)
    if n == 1:
        return [{"start": round(start, 2), "end": round(end, 2), "text": parts[0]}]

    start_r = round(start, 2)
    end_r = round(end, 2)
    dur = max(end_r - start_r, 0.0)

    weights = [_speech_weight(p) for p in parts]
    total_w = sum(weights) or float(n)

    out: List[Dict[str, Any]] = []
    cum_w = 0.0
    prev_t = start_r

    for idx, (part, w) in enumerate(zip(parts, weights)):
        cum_w += w
        if idx == n - 1:
            cur_end = end_r
        else:
            raw_end = round(start_r + dur * (cum_w / total_w), 2)
            # 保证单调不回退且给后续段留出至少 0.01s（若总时长允许）
            min_allowed = min(round(prev_t + 0.01, 2), end_r)
            max_allowed = max(round(end_r - 0.01 * (n - 1 - idx), 2), min_allowed)
            cur_end = max(min_allowed, min(raw_end, max_allowed))

        out.append({"start": prev_t, "end": cur_end, "text": part})
        prev_t = cur_end

    return out


def split_long_segments(
    segments: List[Dict[str, Any]],
    max_seconds: float = 8.0,
    max_chars: int = 32,
    min_chars: int = 6,
) -> List[Dict[str, Any]]:
    """对识别分段列表执行标点二级切分。

    Args:
        segments: 原始段列表，每项包含 start, end, text。
        max_seconds: 触发切分的单段时长阈值（秒）。
        max_chars: 触发切分的单段等效字数阈值。
        min_chars: 切分后子段最小等效字数，过短会自动与相邻段合并。

    Returns:
        切分后的新分段列表（不原地修改输入）。
    """
    if not segments:
        return []

    result: List[Dict[str, Any]] = []
    for seg in segments:
        text = (seg.get("text") or "").strip()
        if not text:
            continue
        start = float(seg.get("start", 0.0))
        end = float(seg.get("end", start))
        dur = max(end - start, 0.0)

        parts = _split_text_two_level(
            text=text,
            duration=dur,
            max_seconds=max_seconds,
            max_chars=float(max_chars),
            min_chars=float(min_chars),
        )
        if not parts:
            continue

        sub_segs = _allocate_timestamps(parts, start, end)
        # 保留原始段可能携带的额外元数据字段（如 speaker/confidence）
        extra_keys = {k: v for k, v in seg.items() if k not in ("start", "end", "text")}
        if extra_keys:
            for s in sub_segs:
                for k, v in extra_keys.items():
                    s[k] = v
        result.extend(sub_segs)

    return result
