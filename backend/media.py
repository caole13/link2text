"""ffmpeg 相关：探测时长、转 MP3、静音检测、切分音频。"""
import re
import subprocess
from pathlib import Path

from config import FFMPEG
from errors import AppError

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _need_ffmpeg():
    if not FFMPEG:
        raise AppError("FFMPEG_MISSING", "服务器上找不到 ffmpeg，无法把视频转换为 MP3",
                       "Windows: winget install Gyan.FFmpeg；macOS: brew install ffmpeg；"
                       "Ubuntu: sudo apt install ffmpeg。安装后重启服务。")
    return FFMPEG


def _hms_to_sec(h, m, s):
    return int(h) * 3600 + int(m) * 60 + float(s)


def probe(path) -> dict:
    """返回 {'duration': float|None, 'has_audio': bool, 'has_video': bool}"""
    ff = _need_ffmpeg()
    p = subprocess.run([ff, "-hide_banner", "-i", str(path)], capture_output=True,
                       text=True, encoding="utf-8", errors="ignore", creationflags=_NO_WINDOW)
    err = p.stderr
    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", err)
    return {
        "duration": _hms_to_sec(*m.groups()) if m else None,
        "has_audio": bool(re.search(r"Stream #.*Audio:", err)),
        "has_video": bool(re.search(r"Stream #.*Video:", err)),
        "raw": err[-800:],
    }


def to_mp3(src, dst, duration=None, on_progress=None, is_cancelled=None):
    """把任意音视频转为 128k CBR MP3（CBR 能保证浏览器里时间戳跳转精确）。"""
    ff = _need_ffmpeg()
    log_path = Path(dst).with_suffix(".ffmpeg.log")
    cmd = [ff, "-y", "-hide_banner", "-nostats", "-progress", "pipe:1", "-i", str(src),
           "-vn", "-map", "0:a:0", "-c:a", "libmp3lame", "-b:a", "128k", "-ar", "44100", str(dst)]
    with open(log_path, "w", encoding="utf-8", errors="ignore") as logf:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=logf, text=True,
                                encoding="utf-8", errors="ignore", creationflags=_NO_WINDOW)
        for line in proc.stdout:
            if is_cancelled and is_cancelled():
                proc.kill()
                raise AppError("CANCELLED", "任务已被取消")
            if line.startswith(("out_time_us=", "out_time_ms=")) and duration:
                try:
                    t = int(line.split("=", 1)[1]) / 1_000_000
                    if on_progress:
                        on_progress(min(t / duration, 1.0))
                except ValueError:
                    pass
        proc.wait()
    log = log_path.read_text(encoding="utf-8", errors="ignore")
    log_path.unlink(missing_ok=True)
    if proc.returncode != 0 or not Path(dst).exists() or Path(dst).stat().st_size < 1000:
        if re.search(r"matches no streams|does not contain any stream|Stream map '0:a:0'", log):
            raise AppError("NO_AUDIO", "下载到的视频里没有音频轨道，无法转换为 MP3", "")
        if "Invalid data found" in log:
            raise AppError("FFMPEG_ERROR", "下载到的文件不是有效的音视频（可能被网站替换成了错误页）", "")
        raise AppError("FFMPEG_ERROR", "ffmpeg 转换失败：" + log.strip()[-300:], "")


def detect_silences(path, noise="-35dB", min_d=0.4):
    ff = _need_ffmpeg()
    p = subprocess.run([ff, "-hide_banner", "-nostats", "-i", str(path), "-af",
                        f"silencedetect=noise={noise}:d={min_d}", "-f", "null", "-"],
                       capture_output=True, text=True, encoding="utf-8", errors="ignore",
                       creationflags=_NO_WINDOW)
    starts = [float(x) for x in re.findall(r"silence_start:\s*(-?[\d.]+)", p.stderr)]
    ends = [float(x) for x in re.findall(r"silence_end:\s*([\d.]+)", p.stderr)]
    return list(zip(starts, ends))


def plan_chunks(duration, chunk_len, silences=None, window=30.0):
    """按 chunk_len 切分；如有静音信息，切点就近落在静音中间，避免把一句话切断。"""
    if duration <= chunk_len * 1.2:
        return [(0.0, duration)]
    mids = [(s + e) / 2 for s, e in (silences or [])]
    cuts, pos = [], 0.0
    while duration - pos > chunk_len * 1.2:
        target = pos + chunk_len
        near = [m for m in mids if abs(m - target) <= window and m > pos + 5]
        cut = min(near, key=lambda m: abs(m - target)) if near else target
        cuts.append(cut)
        pos = cut
    bounds = [0.0] + cuts + [duration]
    return [(bounds[i], bounds[i + 1]) for i in range(len(bounds) - 1)]


def cut_audio(src, start, end, dst, fmt="wav"):
    ff = _need_ffmpeg()
    args = [ff, "-y", "-hide_banner", "-loglevel", "error", "-ss", f"{start:.3f}", "-i", str(src),
            "-t", f"{end - start:.3f}", "-vn", "-ac", "1", "-ar", "16000"]
    if fmt == "wav":
        args += ["-c:a", "pcm_s16le", str(dst)]
    else:
        args += ["-c:a", "libmp3lame", "-b:a", "48k", str(dst)]
    p = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="ignore",
                       creationflags=_NO_WINDOW)
    if p.returncode != 0:
        raise AppError("FFMPEG_ERROR", "切分音频失败：" + p.stderr[-300:], "")
    return dst
