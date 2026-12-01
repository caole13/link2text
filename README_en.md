# 🎧 Link2Text (Link to Text & Audio)

[English](README_en.md) | [中文](README.md)

Paste a share link → Automatically determine if there is a video:

- **With Video**: Download audio track → ffmpeg to MP3 → **Dual-Engine Smart Routing** (Alibaba FunASR SenseVoice-Small for Chinese, faster-whisper large-v3-turbo for English & multilingual) → Transcribes to timestamped text & subtitles (TXT / SRT)
- **Without Video**: Directly extracts clean web article content

The built-in web interface allows you to play/scrub/download MP3 audio, jump via timestamps, **double-click segments for inline editing**, inject **custom hotwords / glossary replacements**, generate **one-click structured summaries**, search keywords, copy transcript text, and download **TXT / SRT / VTT / MD** files.

```
link2text/
├── start.bat            Windows one-click launcher
├── start.sh             macOS / Linux one-click launcher
├── requirements.txt     Core Python dependencies
├── requirements-gpu.txt Optional: NVIDIA GPU CUDA acceleration
├── .env.example         Configuration template
├── frontend/
│   ├── index.html       App-like Single-Page Web UI + PWA Install Prompt
│   ├── manifest.json    Web App Manifest (standalone display & share_target)
│   ├── sw.js            PWA Service Worker (shell cache + /api/* network bypass)
│   └── icons/           Crisp PWA icons (192/512 PNG, Maskable PNG, SVG)
└── backend/
    ├── app.py           FastAPI entrypoint, job queue, download endpoints
    ├── extract.py       Multi-platform extractor (yt-dlp + dedicated parsers)
    ├── media.py         ffmpeg operations: MP3 conversion, silence detection, chunking
    ├── asr.py           Dual-engine ASR (FunASR SenseVoice-Small with punctuation/ITN for Chinese, faster-whisper for English)
    ├── segment_splitter.py Punctuation-based secondary sentence splitting with zero-drift timestamp interpolation
    ├── llm_refiner.py   Optional LLM homophone/slip correction layer (strict 1:1 timestamp preservation)
    ├── errors.py        Human-readable error messages
    └── config.py        Configuration management
```

---

## 1. Quick Start

### Windows

1. Install Python 3.9+ (skip if installed):
   ```powershell
   winget install Python.Python.3.11
   ```
2. Double-click **`start.bat`**.
   On the first run, it will automatically create a virtual environment, install dependencies, and launch http://127.0.0.1:8000.

### macOS / Linux

```bash
chmod +x start.sh
./start.sh
```

> The Whisper model (default `small` ~470MB, or `large-v3-turbo` for GPU) downloads automatically on the first transcription.
> In mainland China, configure `HF_ENDPOINT=https://hf-mirror.com` in `.env` if Hugging Face downloads are slow.

---

## 2. Dependencies & Acceleration

### 1. ffmpeg

**Works out-of-the-box**: The project bundles `imageio-ffmpeg`. To use system ffmpeg (recommended):
- Windows: `winget install Gyan.FFmpeg`
- macOS: `brew install ffmpeg`
- Linux: `sudo apt install -y ffmpeg`

### 2. yt-dlp & Deno

```bash
pip install -U "yt-dlp[default]"
```
For full YouTube format extraction, Deno JS runtime is recommended:
- Windows: `winget install DenoLand.Deno`
- macOS: `brew install deno`

### 3. GPU Acceleration (NVIDIA CUDA)

Achieve 5x to 20x faster transcription on NVIDIA GPUs:
```bash
pip install -r requirements-gpu.txt
```
Then configure in `.env`:
```env
WHISPER_MODEL=large-v3-turbo
WHISPER_DEVICE=cuda
```

---

## 3. Configuration (`.env`)

| Key | Default | Description |
|---|---|---|
| `HOST` / `PORT` | 127.0.0.1 / 8000 | Set `HOST=0.0.0.0` for LAN access (e.g., mobile browser) |
| `ASR_BACKEND` | auto | `auto` (prefers local), `local` (offline faster-whisper), `openai` |
| `WHISPER_MODEL` | small | tiny / base / small / medium / large-v3 / large-v3-turbo |
| `WHISPER_DEVICE` | auto | auto / cuda / cpu |
| `CHUNK_SECONDS` | 600 | Chunk length (seconds) with intelligent silence boundary alignment |
| `ENABLE_PUNCT_SPLIT` | true | Enable punctuation-based secondary splitting for long segments with exact timestamp conservation |
| `SPLIT_MAX_SECONDS` / `SPLIT_MAX_CHARS` / `SPLIT_MIN_CHARS` | 8.0 / 32 / 6 | Thresholds for secondary splitting (max seconds, effective chars, minimum chars to avoid fragments) |
| `ENABLE_LLM_CORRECTION` | false | Enable optional LLM homophone correction & deep summary (requires `LLM_API_KEY` / `LLM_BASE_URL` / `LLM_MODEL`) |
| `HOTWORDS` | – | Default hotwords / glossary mappings (comma-separated; supports plain terms and `wrong->right` exact replacements) |
| `OPENAI_API_KEY` | – | Required if using OpenAI Whisper API backend |
| `MAX_DURATION` | 10800 | Maximum allowed video duration in seconds (default: 3 hours) |
| `MAX_FILESIZE_MB` | 2048 | Max download file size limit |
| `JOB_TTL` | 1800 | Retention time for output files in seconds before auto-cleanup |
| `PROXY` | – | HTTP/SOCKS proxy for overseas platforms |
| `COOKIES_FROM_BROWSER` | – | Browser profile name to read cookies from (e.g. `firefox`) |

---

## 4. Supported Platforms

| Platform | Engine | Notes |
|---|---|---|
| YouTube | yt-dlp | Direct audio extraction; proxy recommended in restricted networks |
| Bilibili | yt-dlp | Fast audio stream extraction; support for b23.tv shortlinks |
| Douyin / TikTok | Dedicated + yt-dlp fallback | Clean audio without watermark; photo/text post support |
| Kuaishou | Dedicated parser | Native video extraction |
| Xiaohongshu (RED) | Dedicated + yt-dlp fallback | Video note transcription, text note parsing |
| WeChat Official Accounts | Dedicated parser | Extracts article body and embedded videos |
| Direct Media Links | Direct download | Supports mp4, mov, webm, mkv, m3u8, mp3, m4a, wav, etc. |
| General Web Pages | Parser + `<video>` detection | Extracts video if present; otherwise extracts clean article text |

---

## 5. Privacy & Data Handling

- User links are held only in memory during download and immediately discarded; never logged or persisted.
- Temporary video files are deleted immediately once MP3 audio extraction finishes.
- Completed files are automatically deleted after `JOB_TTL` (default 30 mins), or can be removed instantly via the UI button.

---

## 6. Production Deployment (Docker) & PWA Installation

### Docker Compose
```bash
docker compose up -d --build
```
Open `http://127.0.0.1:8000` (ModelScope & Hugging Face caches are persisted in Docker volumes; uncomment the NVIDIA GPU block in `docker-compose.yml` if using `nvidia-container-toolkit`).

### Install as Standalone App (PWA)
Open `http://127.0.0.1:8000` in Chrome / Edge (or via HTTPS on mobile), then click **📲 安装 App** in the top bar or the browser install icon to install Link2Text as a standalone desktop/mobile app with system `share_target` support.

### Running Unit Tests
```bash
python -m unittest discover -s tests -v
```

---

## 7. REST API

| Method | Endpoint | Description |
|---|---|---|
| POST | `/api/jobs` | Create job: `{"url": "...", "language": "auto\|zh\|en", "hotwords": "..."}` |
| GET | `/api/jobs/{id}` | Poll job progress and status |
| GET | `/api/jobs/{id}/audio` | Stream MP3 audio (supports HTTP Range headers for scrubbing) |
| PUT | `/api/jobs/{id}/segments` | Save inline-edited subtitle segments back to the job |
| POST | `/api/jobs/{id}/summary` | Generate structured summary (LLM or transparent offline fallback) |
| GET | `/api/jobs/{id}/download/{fmt}` | Download output (`mp3`, `txt`, `srt`, `vtt`, `md`) |
| DELETE | `/api/jobs/{id}` | Cancel job and remove associated files immediately |
| GET | `/api/health` | Healthcheck, app version, and environment diagnostics |
| GET | `/manifest.json`, `/sw.js`, `/icons/{name}` | Complete PWA manifest, service worker, and adaptive icons |

---

## License

MIT License.
