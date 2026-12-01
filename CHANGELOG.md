# Changelog

All notable changes to **Link2Text** are documented in this file.

## [1.0.0] - 2026-12-01

### Added
- **Multi-platform Link Extraction**: YouTube, Bilibili, Douyin, Kuaishou, Xiaohongshu, WeChat Official Accounts, direct media links, and general web article fallback.
- **Dual-Engine Smart ASR Routing (`backend/asr.py`)**:
  - Chinese (`zh`/`yue`): Alibaba FunASR `SenseVoiceSmall-onnx` + `Fsmn-VAD` with native punctuation & ITN (`textnorm="withitn"`).
  - English & Multilingual: `faster-whisper` (`large-v3-turbo` / `small`) or optional OpenAI Whisper API.
  - Automatic language probing on the opening 10–15s snippet.
- **Punctuation-Based Secondary Segment Splitting (`backend/segment_splitter.py`)**:
  - Two-level punctuation splitting (strong sentence ends first, weak commas/colons fallback) with fragment absorption and zero-drift weighted timestamp interpolation.
- **LLM Homophone Correction, Hotwords & One-Click Summary (`backend/llm_refiner.py`)**:
  - Strict 1:1 segment & timestamp preserving homophone/slip correction via OpenAI-compatible API.
  - Custom hotwords & deterministic glossary mapping (`wrong->right` / `wrong=right`) working both online and offline.
  - One-click structured summary (`POST /api/jobs/{id}/summary`) with transparent offline extractive fallback.
- **Multi-Format Export & Inline Editing (`backend/app.py`, `frontend/index.html`)**:
  - Export MP3, TXT, SRT, WebVTT (`VTT`), and timestamped Markdown (`MD`, auto-embedding generated summaries).
  - Double-click any subtitle line in the browser to edit inline and sync back to server (`PUT /api/jobs/{id}/segments`).
- **App-Like Redesign & Complete PWA Support (`frontend/`)**:
  - Sticky frosted-glass app bar, gradient waveform logo, composer card with platform chips, floating audio player, pill toolbar, and dark mode support.
  - Complete PWA: `manifest.json`, `sw.js` (Network-First shell cache, `/api/*` bypass), anti-aliased `192/512/maskable` PNG & SVG icons, native install prompt button, and mobile `share_target`.
- **Production Packaging & Automated Tests**:
  - `Dockerfile`, `docker-compose.yml`, `.dockerignore`, and `/api/health` version reporting.
  - Automated unit test suites (`tests/test_segment_splitter.py`, `tests/test_p0_features.py`, `tests/test_pwa.py`).
