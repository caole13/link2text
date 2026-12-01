"""链接转文字+音频 —— FastAPI 后端入口。

运行：python backend/app.py   （或使用根目录的 start.bat / start.sh）
"""
import re
import shutil
import sys
import threading
import time
import traceback
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parent))

from fastapi import FastAPI, HTTPException, Request  # noqa: E402
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse  # noqa: E402
from pydantic import BaseModel  # noqa: E402

import asr  # noqa: E402
import config  # noqa: E402
import extract  # noqa: E402
import media  # noqa: E402
from errors import AppError  # noqa: E402
from llm_refiner import is_llm_enabled, merge_hotwords, refine_segments, summarize_transcript  # noqa: E402

APP_VERSION = "1.0.0"

app = FastAPI(title="链接转文字+音频", version=APP_VERSION)
executor = ThreadPoolExecutor(max_workers=config.MAX_PARALLEL_JOBS)
JOBS: dict = {}
JOBS_LOCK = threading.Lock()


class Job:
    def __init__(self, url, language, hotwords=""):
        self.id = uuid.uuid4().hex
        self.url = url
        self.language = language
        self.hotwords = (hotwords or "").strip()
        self.dir = config.WORK_DIR / self.id
        self.dir.mkdir(parents=True, exist_ok=True)
        self.status = "queued"         # queued | running | done | error | cancelled
        self.stage = "fetch"           # fetch | download | convert | transcribe | done
        self.progress = 0.0
        self.detail = "排队中…"
        self.error = None
        self.result = None
        self.mp3 = None
        self.cancelled = False
        self.created = self.updated = time.time()

    # 供 extract / asr 调用
    def stage_update(self, stage, progress=0.0, detail=""):
        self.stage, self.progress = stage, max(0.0, min(1.0, progress or 0.0))
        if detail:
            self.detail = detail
        self.updated = time.time()

    def is_cancelled(self):
        return self.cancelled

    def public(self):
        return {"id": self.id, "status": self.status, "stage": self.stage, "progress": round(self.progress, 4),
                "detail": self.detail, "error": self.error, "result": self.result}


class _Ctx:
    def __init__(self, job):
        self.job = job

    def stage(self, name, progress=0.0, detail=""):
        self.job.stage_update(name, progress, detail)

    def is_cancelled(self):
        return self.job.cancelled


def _safe_name(s, default="result"):
    s = re.sub(r'[\\/:*?"<>|\r\n\t#]+', " ", s or "").strip()
    return (s[:60].strip() or default)


def run_job(job: Job):
    ctx = _Ctx(job)
    job.status = "running"
    try:
        res = extract.fetch(job.url, job.dir, ctx)
        job.url = None  # 不再保留用户链接
        base = {"title": res.title, "platform": res.platform, "notes": res.notes, "page_text": res.page_text}

        if res.kind == "text":
            job.stage_update("done", 1, "完成")
            job.result = {**base, "type": "text", "text": res.text, "segments": [], "audio": False,
                          "file_base": _safe_name(res.title)}
        else:
            # ---- 转 MP3 ----
            job.stage_update("convert", 0, "正在用 ffmpeg 把视频转成 MP3…")
            info = media.probe(res.media_path)
            if not info["has_audio"]:
                raise AppError("NO_AUDIO", "下载到的视频里没有音频轨道（可能是静音视频）", "")
            duration = info["duration"] or res.duration
            extract._check_duration(duration)
            mp3 = job.dir / "audio.mp3"
            media.to_mp3(res.media_path, mp3, duration,
                         lambda f: job.stage_update("convert", f, f"正在转 MP3… {int(f * 100)}%"),
                         job.is_cancelled)
            Path(res.media_path).unlink(missing_ok=True)   # 原视频立即删除
            job.mp3 = mp3
            duration = media.probe(mp3)["duration"] or duration or 0

            # ---- 识别 ----
            job.stage_update("transcribe", 0, "正在准备语音识别…")
            segs, lang, engine = asr.transcribe(
                mp3, duration, job.language, job.dir,
                lambda f, d: job.stage_update("transcribe", f, d), job.is_cancelled,
                hotwords=job.hotwords)

            # ---- LLM 错别字纠错层 / 专名术语表映射 ----
            _, glossary_pairs = merge_hotwords(config.HOTWORDS, job.hotwords)
            if segs and (is_llm_enabled() or glossary_pairs):
                if is_llm_enabled():
                    job.stage_update("refine", 0.9, "正在进行大模型上下文错别字校对…")
                segs = refine_segments(
                    segs,
                    lambda f, d: job.stage_update("refine", f, d),
                    job.is_cancelled,
                    hotwords=job.hotwords,
                )

            notes = list(res.notes)
            if not segs:
                notes.append("没有识别到人声（可能是纯音乐或无语音视频），MP3 仍可播放和下载。")
            job.stage_update("done", 1, "完成")
            job.result = {**base, "notes": notes, "type": "video", "segments": segs,
                          "text": "\n".join(s["text"] for s in segs), "audio": True,
                          "duration": duration, "language": lang, "engine": engine,
                          "file_base": _safe_name(res.title)}
        job.status = "done"
    except AppError as e:
        job.status = "cancelled" if e.code == "CANCELLED" else "error"
        job.error = e.to_dict()
        job.detail = e.message
    except Exception as e:  # noqa: BLE001
        traceback.print_exc()
        job.status = "error"
        job.error = AppError("INTERNAL", f"{type(e).__name__}: {e}", "请查看后端控制台日志。").to_dict()
    finally:
        job.url = None
        job.updated = time.time()
        # 只保留 audio.mp3 供下载，其它中间文件全部删掉
        for p in job.dir.glob("*"):
            if p.name != "audio.mp3" or job.status != "done":
                try:
                    p.unlink() if p.is_file() else shutil.rmtree(p, ignore_errors=True)
                except OSError:
                    pass
        if job.cancelled:
            _remove_job(job.id)


def _remove_job(job_id):
    with JOBS_LOCK:
        job = JOBS.pop(job_id, None)
    if job:
        shutil.rmtree(job.dir, ignore_errors=True)


def _janitor():
    while True:
        time.sleep(60)
        now = time.time()
        for jid, job in list(JOBS.items()):
            if job.status in ("done", "error", "cancelled") and now - job.updated > config.JOB_TTL:
                _remove_job(jid)


def _get_job(job_id) -> Job:
    job = JOBS.get(job_id)
    if not job:
        raise HTTPException(404, "任务不存在或结果已过期被清理，请重新提取")
    return job


# --------------------------------------------------------------------------- API

class JobIn(BaseModel):
    url: str
    language: str = "auto"
    hotwords: str = ""


class SegmentItem(BaseModel):
    start: float
    end: float
    text: str


class SegmentsUpdateIn(BaseModel):
    segments: list[SegmentItem]


@app.post("/api/jobs")
def create_job(body: JobIn):
    try:
        url = extract.extract_url(body.url)
    except AppError as e:
        return JSONResponse({"error": e.to_dict()}, status_code=400)
    lang = body.language if body.language in ("auto", "zh", "en") else "auto"
    job = Job(url, lang, hotwords=body.hotwords)
    with JOBS_LOCK:
        JOBS[job.id] = job
    executor.submit(run_job, job)
    return {"id": job.id, "url": url}


@app.put("/api/jobs/{job_id}/segments")
def update_job_segments(job_id: str, body: SegmentsUpdateIn):
    """支持前端在线编辑字幕后同步保存，供后续多格式导出与摘要复用。"""
    job = _get_job(job_id)
    if not job.result or job.result.get("type") != "video":
        raise HTTPException(409, "当前任务尚未完成或不包含可编辑字幕")
    cleaned = []
    for item in body.segments:
        st = round(max(0.0, float(item.start)), 2)
        en = round(max(st, float(item.end)), 2)
        cleaned.append({"start": st, "end": en, "text": item.text.strip()})
    job.result["segments"] = cleaned
    job.result["text"] = "\n".join(s["text"] for s in cleaned if s["text"])
    job.updated = time.time()
    return {"ok": True, "count": len(cleaned), "text": job.result["text"]}


@app.post("/api/jobs/{job_id}/summary")
def create_job_summary(job_id: str, force: int = 0):
    """一键生成结构化摘要（核心摘要 + 关键论点 + 金句摘录）。"""
    job = _get_job(job_id)
    r = job.result
    if not r:
        raise HTTPException(409, "任务尚未完成")
    if r.get("summary") and not force:
        return r["summary"]
    summary = summarize_transcript(r.get("title", ""), r.get("segments", []), r.get("text", ""))
    r["summary"] = summary
    job.updated = time.time()
    return summary


@app.get("/api/jobs/{job_id}")
def job_status(job_id: str):
    return _get_job(job_id).public()


@app.delete("/api/jobs/{job_id}")
def delete_job(job_id: str):
    job = JOBS.get(job_id)
    if job:
        job.cancelled = True
        if job.status in ("done", "error", "cancelled"):
            _remove_job(job_id)
    return {"ok": True}


def _mp3_or_404(job):
    if not job.mp3 or not Path(job.mp3).exists():
        raise HTTPException(404, "音频不存在或已被清理")
    return Path(job.mp3)


@app.get("/api/jobs/{job_id}/audio")
def job_audio(job_id: str, request: Request):
    """支持 HTTP Range，保证浏览器里可以拖动进度条/跳转时间戳。"""
    path = _mp3_or_404(_get_job(job_id))
    size = path.stat().st_size
    rng = request.headers.get("range")
    headers = {"Accept-Ranges": "bytes", "Cache-Control": "no-store"}
    m = re.match(r"bytes=(\d*)-(\d*)", rng or "")
    if not m or (not m.group(1) and not m.group(2)):
        return FileResponse(path, media_type="audio/mpeg", headers=headers)
    if m.group(1):
        start = int(m.group(1))
        end = int(m.group(2)) if m.group(2) else size - 1
    else:
        start, end = max(0, size - int(m.group(2))), size - 1
    end = min(end, size - 1)
    if start >= size or start > end:
        return Response(status_code=416, headers={"Content-Range": f"bytes */{size}"})
    length = end - start + 1

    def it():
        with open(path, "rb") as f:
            f.seek(start)
            left = length
            while left > 0:
                chunk = f.read(min(65536, left))
                if not chunk:
                    break
                left -= len(chunk)
                yield chunk

    headers.update({"Content-Range": f"bytes {start}-{end}/{size}", "Content-Length": str(length)})
    return StreamingResponse(it(), status_code=206, media_type="audio/mpeg", headers=headers)


def _ts(t, sep=","):
    ms = int(round(t * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d}{sep}{ms:03d}"


def _attachment(name):
    ascii_name = re.sub(r"[^A-Za-z0-9._-]+", "_", name) or "download"
    return {"Content-Disposition": f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(name)}",
            "Cache-Control": "no-store"}


@app.get("/api/jobs/{job_id}/download/{fmt}")
def job_download(job_id: str, fmt: str, timestamps: int = 1):
    job = _get_job(job_id)
    r = job.result
    if not r:
        raise HTTPException(409, "任务尚未完成")
    base = r.get("file_base") or "result"
    if fmt == "mp3":
        return FileResponse(_mp3_or_404(job), media_type="audio/mpeg", headers=_attachment(base + ".mp3"))
    if fmt == "txt":
        if r["type"] == "video" and timestamps:
            body = "\n".join(f"[{_ts(s['start'], '.')[:-4]}] {s['text']}" for s in r["segments"])
        else:
            body = r["text"]
        if r.get("page_text"):
            body += "\n\n==== 网页正文 ====\n\n" + r["page_text"]
        head = f"{r.get('title') or ''}\n\n" if r.get("title") else ""
        return Response(("\ufeff" + head + body).encode("utf-8"), media_type="text/plain; charset=utf-8",
                        headers=_attachment(base + ".txt"))
    if fmt == "srt":
        if r["type"] != "video":
            raise HTTPException(400, "纯文字结果没有时间轴，无法生成 SRT")
        lines = []
        for i, s in enumerate(r["segments"], 1):
            lines += [str(i), f"{_ts(s['start'])} --> {_ts(s['end'])}", s["text"], ""]
        return Response("\n".join(lines).encode("utf-8"), media_type="application/x-subrip; charset=utf-8",
                        headers=_attachment(base + ".srt"))
    if fmt == "vtt":
        if r["type"] != "video":
            raise HTTPException(400, "纯文字结果没有时间轴，无法生成 WebVTT")
        lines = ["WEBVTT", ""]
        for i, s in enumerate(r["segments"], 1):
            lines += [str(i), f"{_ts(s['start'], '.')} --> {_ts(s['end'], '.')}", s["text"], ""]
        return Response("\n".join(lines).encode("utf-8"), media_type="text/vtt; charset=utf-8",
                        headers=_attachment(base + ".vtt"))
    if fmt == "md":
        title = r.get("title") or base
        md_lines = [f"# {title}", ""]
        meta_parts = []
        if r.get("platform"):
            meta_parts.append(f"来源：{r['platform']}")
        if r["type"] == "video":
            meta_parts.append(f"时长：{_ts(r.get('duration') or 0, '.')[:-4]}")
            meta_parts.append(f"分段：{len(r.get('segments') or [])} 段")
            if r.get("language"):
                meta_parts.append(f"语言：{r['language']}")
            if r.get("engine"):
                meta_parts.append(f"引擎：{r['engine']}")
        if meta_parts:
            md_lines += ["> " + " · ".join(meta_parts), ""]
        if r.get("summary") and r["summary"].get("markdown"):
            md_lines += [r["summary"]["markdown"].strip(), "", "---", ""]
        md_lines += ["## 转录正文", ""]
        if r["type"] == "video":
            for s in r.get("segments") or []:
                if timestamps:
                    md_lines.append(f"- `[{_ts(s['start'], '.')[:-4]}]` {s['text']}")
                else:
                    md_lines.append(s["text"])
        else:
            md_lines.append(r.get("text") or "")
        if r.get("page_text"):
            md_lines += ["", "## 网页正文", "", r["page_text"]]
        return Response("\n".join(md_lines).encode("utf-8"), media_type="text/markdown; charset=utf-8",
                        headers=_attachment(base + ".md"))
    raise HTTPException(400, "不支持的格式")


@app.get("/api/health")
def health():
    import yt_dlp
    try:
        backend = asr.pick_backend()
    except AppError as e:
        backend = "不可用：" + e.message
    return {"version": APP_VERSION, "ffmpeg": config.FFMPEG, "yt_dlp": yt_dlp.version.__version__,
            "asr_backend": backend, "whisper_model": config.WHISPER_MODEL, "max_duration": config.MAX_DURATION,
            "cookies": Path(config.COOKIES_FILE).exists(), "proxy": bool(config.PROXY)}


@app.get("/")
def index():
    return FileResponse(config.FRONTEND_DIR / "index.html", headers={"Cache-Control": "no-cache"})


@app.get("/manifest.json")
def pwa_manifest():
    path = config.FRONTEND_DIR / "manifest.json"
    if not path.exists():
        raise HTTPException(404, "manifest.json 不存在")
    return FileResponse(path, media_type="application/manifest+json; charset=utf-8",
                        headers={"Cache-Control": "no-cache"})


@app.get("/sw.js")
def pwa_service_worker():
    path = config.FRONTEND_DIR / "sw.js"
    if not path.exists():
        raise HTTPException(404, "sw.js 不存在")
    return FileResponse(path, media_type="application/javascript; charset=utf-8",
                        headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"})


_ICON_MIME = {
    ".png": "image/png",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
    ".webp": "image/webp",
}


@app.get("/icons/{filename:path}")
def pwa_icon(filename: str):
    if "/" in filename or "\\" in filename or ".." in filename:
        raise HTTPException(404, "无效的图标路径")
    icons_dir = (config.FRONTEND_DIR / "icons").resolve()
    target = (icons_dir / filename).resolve()
    if target.parent != icons_dir or not target.is_file():
        raise HTTPException(404, "图标不存在")
    mime = _ICON_MIME.get(target.suffix.lower())
    if not mime:
        raise HTTPException(404, "不支持的图标类型")
    return FileResponse(target, media_type=mime, headers={"Cache-Control": "public, max-age=86400"})


def _startup():
    shutil.rmtree(config.WORK_DIR, ignore_errors=True)   # 清理上次残留
    config.WORK_DIR.mkdir(parents=True, exist_ok=True)
    threading.Thread(target=_janitor, daemon=True).start()
    print("=" * 60)
    print(f"  链接转文字+音频 已启动： http://{config.HOST}:{config.PORT}")
    print(f"  ffmpeg : {config.FFMPEG or '未找到！'}")
    print(f"  识别引擎: {config.ASR_BACKEND} / 模型 {config.WHISPER_MODEL}")
    print("=" * 60, flush=True)


@asynccontextmanager
async def lifespan(_app):
    _startup()
    yield
    shutil.rmtree(config.WORK_DIR, ignore_errors=True)   # 退出时清理全部临时文件


app.router.lifespan_context = lifespan


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host=config.HOST, port=config.PORT, log_level="info")
