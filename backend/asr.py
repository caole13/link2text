"""语音识别：优先本地 faster-whisper，可选 OpenAI Whisper API。长音频自动分段后按时间合并。"""
import glob
import os
import sys
import threading
from pathlib import Path

import requests

import config
from errors import AppError
from media import cut_audio, detect_silences, plan_chunks

_model = None
_model_desc = ""
_load_lock = threading.Lock()
_run_lock = threading.Lock()   # 同一时刻只跑一个识别任务，避免显存/CPU 爆掉

ZH_PROMPT = "以下是普通话的句子，使用简体中文，并带有标点符号。"


def _add_cuda_dll_dirs():
    """Windows 下如果通过 pip 安装了 nvidia-cublas-cu12 / nvidia-cudnn-cu12，把 DLL 目录加进搜索路径。"""
    if sys.platform != "win32":
        return
    for sp in sys.path:
        for d in glob.glob(os.path.join(sp, "nvidia", "*", "bin")):
            try:
                os.add_dll_directory(d)
                os.environ["PATH"] = d + os.pathsep + os.environ.get("PATH", "")
            except OSError:
                pass


def local_available():
    try:
        import faster_whisper  # noqa: F401
        return True
    except Exception:
        return False


def pick_backend():
    b = config.ASR_BACKEND
    if b == "openai":
        if not config.OPENAI_API_KEY:
            raise AppError("ASR_ERROR", "ASR_BACKEND=openai 但没有配置 OPENAI_API_KEY", "在 .env 中填写 OPENAI_API_KEY。")
        return "openai"
    if b == "local" or local_available():
        if not local_available():
            raise AppError("ASR_ERROR", "未安装 faster-whisper", "执行 pip install faster-whisper")
        return "local"
    if config.OPENAI_API_KEY:
        return "openai"
    raise AppError("ASR_ERROR", "没有可用的语音识别引擎：未安装 faster-whisper，也没有配置 OPENAI_API_KEY",
                   "执行 pip install faster-whisper，或在 .env 中配置 OPENAI_API_KEY。")


def _load_model(on_status):
    global _model, _model_desc
    with _load_lock:
        if _model is not None:
            return _model
        _add_cuda_dll_dirs()
        import numpy as np
        from faster_whisper import WhisperModel

        devices = []
        want = config.WHISPER_DEVICE.lower()
        if want in ("auto", "cuda"):
            try:
                import ctranslate2
                if ctranslate2.get_cuda_device_count() > 0:
                    devices.append("cuda")
            except Exception:
                pass
        if want != "cuda" or not devices:
            devices.append("cpu")

        last_err = None
        for dev in devices:
            ct = config.WHISPER_COMPUTE_TYPE or ("float16" if dev == "cuda" else "int8")
            on_status(f"正在加载识别模型 {config.WHISPER_MODEL}（{dev}）… 首次使用需要下载模型，请耐心等待")
            try:
                m = WhisperModel(config.WHISPER_MODEL, device=dev, compute_type=ct)
                # 预热：在 GPU 上真正跑一次，确认 cuBLAS/cuDNN 可用，否则回退 CPU
                segs, _ = m.transcribe(np.zeros(16000, dtype=np.float32), language="en", vad_filter=False)
                list(segs)
                _model, _model_desc = m, f"faster-whisper {config.WHISPER_MODEL} ({dev}/{ct})"
                print(f"[asr] 模型已加载：{_model_desc}", flush=True)
                return _model
            except Exception as e:  # noqa: BLE001
                last_err = e
                print(f"[asr] 在 {dev} 上加载失败：{e}", flush=True)
        msg = str(last_err)
        hint = "检查网络后重试；国内网络可在 .env 中设置 HF_ENDPOINT=https://hf-mirror.com 。"
        raise AppError("ASR_ERROR", f"识别模型加载失败：{msg[:300]}", hint)


def _transcribe_local(wav, language, chunk_dur, on_frac):
    model = _model
    lang = language
    if lang is None:
        _, info = model.transcribe(wav, language=None, vad_filter=True)
        lang = info.language
    prompt = ZH_PROMPT if lang == "zh" else None
    segments, info = model.transcribe(wav, language=lang, vad_filter=True, beam_size=5,
                                      initial_prompt=prompt, condition_on_previous_text=False)
    out = []
    for s in segments:
        out.append({"start": float(s.start), "end": float(s.end), "text": s.text.strip()})
        on_frac(min(s.end / max(chunk_dur, 0.1), 1.0))
    return out, lang


def _transcribe_openai(mp3, language):
    data = {"model": config.OPENAI_WHISPER_MODEL, "response_format": "verbose_json",
            "timestamp_granularities[]": "segment"}
    if language:
        data["language"] = language
        if language == "zh":
            data["prompt"] = ZH_PROMPT
    proxies = {"http": config.PROXY, "https": config.PROXY} if config.PROXY else None
    try:
        with open(mp3, "rb") as f:
            r = requests.post(f"{config.OPENAI_BASE_URL}/audio/transcriptions",
                              headers={"Authorization": f"Bearer {config.OPENAI_API_KEY}"},
                              files={"file": (Path(mp3).name, f, "audio/mpeg")},
                              data=data, timeout=600, proxies=proxies)
    except requests.RequestException as e:
        raise AppError("ASR_ERROR", f"无法连接 OpenAI Whisper API：{e}", "检查网络或配置 PROXY。")
    if r.status_code != 200:
        raise AppError("ASR_ERROR", f"OpenAI Whisper API 返回 {r.status_code}：{r.text[:300]}", "")
    j = r.json()
    segs = [{"start": float(s["start"]), "end": float(s["end"]), "text": s["text"].strip()}
            for s in j.get("segments", [])]
    lang = j.get("language") or language
    lang_map = {"chinese": "zh", "english": "en"}
    return segs, lang_map.get(str(lang).lower(), lang)


def transcribe(mp3_path, duration, language, work_dir, on_progress, is_cancelled):
    """on_progress(frac 0~1, detail)。返回 (segments, language, engine_desc)"""
    backend = pick_backend()
    language = None if language in (None, "", "auto") else language

    def check():
        if is_cancelled():
            raise AppError("CANCELLED", "任务已被取消")

    with _run_lock:
        check()
        if backend == "local":
            _load_model(lambda msg: on_progress(0.0, msg))
            engine = _model_desc
        else:
            engine = f"OpenAI {config.OPENAI_WHISPER_MODEL}"

        chunk_len = config.CHUNK_SECONDS
        if backend == "openai":
            chunk_len = min(chunk_len, 1200)   # 48kbps 下 20 分钟 ≈ 7MB，低于 API 的 25MB 上限
        silences = None
        if duration > chunk_len * 1.2:
            on_progress(0.0, "音频较长，正在分析静音位置以便自动分段…")
            silences = detect_silences(mp3_path)
        chunks = plan_chunks(duration, chunk_len, silences)
        n = len(chunks)

        all_segs, detected = [], language
        for i, (st, en) in enumerate(chunks):
            check()
            label = f"第 {i + 1}/{n} 段" if n > 1 else ""
            on_progress(st / duration, f"正在识别{label}（{_fmt(st)} - {_fmt(en)}）")
            ext = "wav" if backend == "local" else "mp3"
            part = Path(work_dir) / f"chunk_{i:03d}.{ext}"
            cut_audio(mp3_path, st, en, part, fmt=ext)
            try:
                if backend == "local":
                    def frac_cb(f, st=st, en=en):
                        check()
                        on_progress((st + f * (en - st)) / duration,
                                    f"正在识别{label}（{_fmt(st + f * (en - st))} / {_fmt(duration)}）")
                    segs, lang = _transcribe_local(str(part), detected, en - st, frac_cb)
                else:
                    segs, lang = _transcribe_openai(part, detected)
            except AppError:
                raise
            except Exception as e:  # noqa: BLE001
                raise AppError("ASR_ERROR", f"识别{label}时出错：{e}", "")
            finally:
                part.unlink(missing_ok=True)
            detected = detected or lang
            for s in segs:
                s["start"] = round(s["start"] + st, 2)
                s["end"] = round(min(s["end"] + st, en), 2)
                if s["text"]:
                    all_segs.append(s)

        all_segs.sort(key=lambda s: s["start"])
        if detected == "zh":
            try:
                from zhconv import convert
                for s in all_segs:
                    s["text"] = convert(s["text"], "zh-cn")
            except Exception:
                pass
        on_progress(1.0, "识别完成")
        return all_segs, detected, engine


def _fmt(t):
    t = int(t)
    return f"{t // 3600:02d}:{t % 3600 // 60:02d}:{t % 60:02d}" if t >= 3600 else f"{t // 60:02d}:{t % 60:02d}"
