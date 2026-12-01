"""语音识别：中文优先阿里 FunASR SenseVoice-Small，外文优先 faster-whisper，可选 OpenAI Whisper API。长音频自动分段后按时间合并。"""
import glob
import os
import re
import shutil
import sys
import threading
from pathlib import Path

import requests

import config
from errors import AppError
from media import cut_audio, detect_silences, plan_chunks
from segment_splitter import split_long_segments

_model = None
_model_desc = ""
_load_lock = threading.Lock()
_run_lock = threading.Lock()   # 同一时刻只跑一个识别任务，避免显存/CPU 爆掉

_sensevoice_model = None
_vad_model = None
_sensevoice_lock = threading.Lock()

ZH_PROMPT = "以下是普通话的句子，使用简体中文，并带有标点符号。"


def funasr_available():
    try:
        import funasr_onnx  # noqa: F401
        import modelscope   # noqa: F401
        return True
    except Exception:
        return False


def _load_sensevoice(on_status):
    global _sensevoice_model, _vad_model
    with _sensevoice_lock:
        if _sensevoice_model is not None and _vad_model is not None:
            return _sensevoice_model, _vad_model
        on_status("正在准备阿里 FunASR SenseVoice-Small 识别引擎…")
        from funasr_onnx import SenseVoiceSmall, Fsmn_vad
        from modelscope.hub.snapshot_download import snapshot_download
        from modelscope.hub.file_download import model_file_download

        on_status("正在加载语音端点检测模型 (Fsmn-VAD)…")
        vad_path = snapshot_download(config.VAD_MODEL_ID)
        vad = Fsmn_vad(vad_path, quantize=True)

        on_status("正在加载阿里 SenseVoice-Small 中文高精模型…")
        sv_path = snapshot_download(config.SENSEVOICE_MODEL_ID)
        bpe_file = Path(sv_path) / "chn_jpn_yue_eng_ko_spectok.bpe.model"
        if not bpe_file.exists():
            f = model_file_download("iic/SenseVoiceSmall", "chn_jpn_yue_eng_ko_spectok.bpe.model")
            shutil.copyfile(f, str(bpe_file))

        sv = SenseVoiceSmall(sv_path, batch_size=1, quantize=True)
        _sensevoice_model, _vad_model = sv, vad
        print("[asr] FunASR SenseVoice-Small 引擎已就绪", flush=True)
        return _sensevoice_model, _vad_model


def _transcribe_funasr(mp3_path, duration, on_progress, is_cancelled):
    sv, vad = _load_sensevoice(lambda msg: on_progress(0.0, msg))
    on_progress(0.05, "正在用 Fsmn-VAD 切分有效人声端点…")
    if is_cancelled():
        raise AppError("CANCELLED", "任务已被取消")

    vad_res = vad(str(mp3_path))
    import librosa
    from zhconv import convert

    if not vad_res or not vad_res[0]:
        on_progress(0.2, "未检测到明确端点，正在全段识别…")
        wav, _ = librosa.load(str(mp3_path), sr=16000)
        res = sv(wav, language="zh", textnorm="withitn")
        if res and res[0]:
            clean = re.sub(r"<\|.*?\|>", "", res[0]).strip()
            clean = convert(clean, "zh-cn")
            if clean:
                return [{"start": 0.0, "end": round(duration, 2), "text": clean}], "zh", "FunASR SenseVoice-Small (onnx)"
        return [], "zh", "FunASR SenseVoice-Small (onnx)"

    items = vad_res[0]
    total_items = len(items)

    on_progress(0.12, f"已切分 {total_items} 处有效语音段，正在载入音轨…")
    wav, _ = librosa.load(str(mp3_path), sr=16000)

    all_segs = []
    for idx, item in enumerate(items):
        if is_cancelled():
            raise AppError("CANCELLED", "任务已被取消")
        st_ms, en_ms = item[0], item[1]
        chunk = wav[int(st_ms * 16) : int(en_ms * 16)]
        if len(chunk) < 800:  # <50ms 杂音跳过
            continue
        frac = 0.15 + 0.85 * (idx / max(total_items, 1))
        on_progress(frac, f"正在用 FunASR 识别普通话… ({idx + 1}/{total_items})")

        res = sv(chunk, language="zh", textnorm="withitn")
        if res and res[0]:
            clean = re.sub(r"<\|.*?\|>", "", res[0]).strip()
            clean = convert(clean, "zh-cn")
            if clean:
                all_segs.append({
                    "start": round(st_ms / 1000.0, 2),
                    "end": round(en_ms / 1000.0, 2),
                    "text": clean
                })

    on_progress(1.0, "中文识别完成")
    return all_segs, "zh", "FunASR SenseVoice-Small (onnx)"


def detect_language_snippet(mp3_path):
    """提取音频前 10-15 秒进行语种预判"""
    try:
        if funasr_available():
            sv, _ = _load_sensevoice(lambda _: None)
            import librosa
            wav, _ = librosa.load(str(mp3_path), sr=16000, duration=15)
            if len(wav) >= 1600:
                res = sv(wav, language="auto")
                if res and res[0]:
                    tag = res[0]
                    if any(t in tag for t in ("<|zh|>", "<|yue|>")):
                        return "zh"
                    if "<|en|>" in tag:
                        return "en"
    except Exception:
        pass
    return None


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


def _build_whisper_prompt(lang, hotwords=""):
    terms = [t.strip() for t in re.split(r"[,，;；\r\n]+", hotwords or "") if t.strip()]
    # 若包含 "错词->正词"，只把正词喂给 Whisper 提示词
    clean_terms = []
    for t in terms:
        if any(sep in t for sep in ("->", "=>", "→", "=")):
            t = re.split(r"\s*(?:->|=>|→|=)\s*", t, maxsplit=1)[-1].strip()
        if t and t not in clean_terms:
            clean_terms.append(t)
    base = ZH_PROMPT if lang == "zh" else ""
    if clean_terms:
        joined = "、".join(clean_terms[:50]) if lang == "zh" else ", ".join(clean_terms[:50])
        suffix = f"专有名词：{joined}。" if lang == "zh" else f"Keywords: {joined}."
        return f"{base}{suffix}".strip()
    return base or None


def _transcribe_local(wav, language, chunk_dur, on_frac, hotwords=""):
    model = _model
    lang = language
    if lang is None:
        _, info = model.transcribe(wav, language=None, vad_filter=True)
        lang = info.language
    prompt = _build_whisper_prompt(lang, hotwords)
    segments, info = model.transcribe(wav, language=lang, vad_filter=True, beam_size=5,
                                      initial_prompt=prompt, condition_on_previous_text=False)
    out = []
    for s in segments:
        out.append({"start": float(s.start), "end": float(s.end), "text": s.text.strip()})
        on_frac(min(s.end / max(chunk_dur, 0.1), 1.0))
    return out, lang


def _transcribe_openai(mp3, language, hotwords=""):
    data = {"model": config.OPENAI_WHISPER_MODEL, "response_format": "verbose_json",
            "timestamp_granularities[]": "segment"}
    if language:
        data["language"] = language
    prompt = _build_whisper_prompt(language, hotwords)
    if prompt:
        data["prompt"] = prompt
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


def transcribe(mp3_path, duration, language, work_dir, on_progress, is_cancelled, hotwords=""):
    """on_progress(frac 0~1, detail)。返回 (segments, language, engine_desc)"""
    backend = pick_backend()
    norm_lang = None if language in (None, "", "auto") else str(language).lower()
    merged_hotwords = "\n".join(x for x in (config.HOTWORDS, hotwords) if x and x.strip())

    def check():
        if is_cancelled():
            raise AppError("CANCELLED", "任务已被取消")

    with _run_lock:
        check()

        # 1. 语言路由决策
        # 显式指定 zh/zh-cn/chinese，或 auto 模式下探测前 10-15s 音频
        use_funasr = False
        if config.ZH_ENGINE == "funasr" and funasr_available():
            if norm_lang in ("zh", "zh-cn", "chinese"):
                use_funasr = True
            elif norm_lang is None:
                on_progress(0.0, "正在探测音频语言…")
                detected_lang = detect_language_snippet(mp3_path)
                if detected_lang == "zh":
                    use_funasr = True
                    norm_lang = "zh"

        if use_funasr:
            segs, lang, engine = _transcribe_funasr(mp3_path, duration, on_progress, is_cancelled)
            segs = _postprocess_segments(segs)
            return segs, lang, engine

        # 2. 其它语种或 Whisper 路由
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

        all_segs, detected = [], norm_lang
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
                    segs, lang = _transcribe_local(str(part), detected, en - st, frac_cb, hotwords=merged_hotwords)
                else:
                    segs, lang = _transcribe_openai(part, detected, hotwords=merged_hotwords)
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
        all_segs = _postprocess_segments(all_segs)
        on_progress(1.0, "识别完成")
        return all_segs, detected, engine


def _postprocess_segments(segs):
    if config.ENABLE_PUNCT_SPLIT and segs:
        return split_long_segments(
            segs,
            max_seconds=config.SPLIT_MAX_SECONDS,
            max_chars=config.SPLIT_MAX_CHARS,
            min_chars=config.SPLIT_MIN_CHARS,
        )
    return segs


def _fmt(t):
    t = int(t)
    return f"{t // 3600:02d}:{t % 3600 // 60:02d}:{t % 60:02d}" if t >= 3600 else f"{t // 60:02d}:{t % 60:02d}"
