# 🎧 链接转文字+音频 (Link2Text)

[English](README_en.md) | [中文](README.md)

粘贴一个分享链接 → 自动判断有没有视频：

- **有视频**：下载（只下音轨）→ ffmpeg 转 MP3 → **智能双引擎识别**（中文优先阿里 FunASR SenseVoice-Small，外文走 faster-whisper large-v3-turbo）→ 生成带精确毫秒时间戳的字幕与文稿
- **没视频**：直接提取网页正文

页面上可以播放 / 拖动 / 下载 MP3，点时间戳跳转，**双击文字在线编辑字幕**，填写**专名热词/术语替换**，**一键生成结构化摘要**，搜索关键词，复制文字，下载 **TXT / SRT / VTT / MD**。

```
link2text/
├── start.bat            Windows 一键启动
├── start.sh             macOS / Linux 一键启动
├── requirements.txt     Python 依赖
├── requirements-gpu.txt 可选：NVIDIA 显卡加速
├── .env.example         配置模板（首次启动自动复制为 .env）
├── frontend/
│   ├── index.html       前端（App 风格单页 Web UI + PWA 安装入口）
│   ├── manifest.json    PWA Web App 清单（支持独立窗口安装与 share_target）
│   ├── sw.js            PWA Service Worker（外壳缓存 + /api/* 严格直连）
│   └── icons/           自适应高清图标（192/512 PNG、Maskable PNG、SVG）
└── backend/
    ├── app.py           FastAPI 入口、任务队列、下载接口、自动清理
    ├── extract.py       平台识别与抓取（yt-dlp + 抖音/快手/小红书/公众号专用解析 + 网页正文）
    ├── media.py         ffmpeg：转 MP3、静音检测、切分
    ├── asr.py           双引擎路由（FunASR SenseVoice-Small 中文含标点/ITN / faster-whisper 英文与外文）
    ├── segment_splitter.py 标点二级切分（长段按标点自动拆分、时间轴按字权重无损插值）
    ├── llm_refiner.py   可选 LLM 上下文同音错别字校对层（1:1 保留时间戳）
    ├── errors.py        错误码 → 中文真实原因
    └── config.py        配置
```

---

## 一、一键启动

### Windows

1. 安装 Python 3.9+（已装可跳过）：
   ```powershell
   winget install Python.Python.3.11
   ```
2. 双击 **`start.bat`**。
   第一次会自动创建虚拟环境、安装依赖，然后打开 http://127.0.0.1:8000

### macOS / Linux

```bash
chmod +x start.sh
./start.sh
```

> 第一次识别时会自动下载 Whisper 模型（small 约 470MB），之后就不用再下了。
> 国内网络下载模型慢/失败：在 `.env` 里打开 `HF_ENDPOINT=https://hf-mirror.com`。

---

## 二、依赖安装说明

`start.bat` / `start.sh` 会自动装好下面这些，这里是手动安装的说明。

### 1. ffmpeg

**不装也能用**：项目依赖了 `imageio-ffmpeg`，会自带一个 ffmpeg。想用系统版本（推荐）：

| 系统 | 命令 |
|---|---|
| Windows | `winget install Gyan.FFmpeg`（或 `choco install ffmpeg` / `scoop install ffmpeg`） |
| macOS | `brew install ffmpeg` |
| Ubuntu/Debian | `sudo apt install -y ffmpeg` |

装完重开终端，`ffmpeg -version` 能输出版本就行。后端会优先用系统 ffmpeg，也可以在 `.env` 里用 `FFMPEG_PATH` 指定。

### 2. yt-dlp

```bash
pip install -U "yt-dlp[default]"
```

各平台经常改版，**解析失败时先更新 yt-dlp**（`start.bat` 每次启动都会自动更新）。
YouTube 现在需要一个 JS 运行时才能拿到完整格式，建议装 Deno：`winget install DenoLand.Deno`（macOS：`brew install deno`）。

### 3. faster-whisper

```bash
pip install faster-whisper
```

- **CPU**：直接能用，默认 `int8`，推荐模型 `small`。
- **NVIDIA 显卡（推荐，快 5~20 倍）**：
  ```bash
  .venv\Scripts\pip install -r requirements-gpu.txt      # Windows
  .venv/bin/pip install -r requirements-gpu.txt          # Linux
  ```
  然后在 `.env` 设置 `WHISPER_MODEL=large-v3-turbo`。程序会自动检测 GPU，GPU 不可用时自动回退 CPU。

### 4. 手动安装全部依赖

```bash
python -m venv .venv
.venv\Scripts\activate            # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt   # 国内可加 -i https://pypi.tuna.tsinghua.edu.cn/simple
python backend/app.py
```

---

## 三、配置（`.env`）

| 配置项 | 默认 | 说明 |
|---|---|---|
| `HOST` / `PORT` | 127.0.0.1 / 8000 | 手机访问电脑：改成 `HOST=0.0.0.0`，手机打开 `http://电脑IP:8000` |
| `ASR_BACKEND` | auto | `auto` 优先本地，`local` 只用本地，`openai` 用 OpenAI Whisper API |
| `WHISPER_MODEL` | small | tiny / base / small / medium / large-v3 / large-v3-turbo |
| `WHISPER_DEVICE` | auto | auto / cuda / cpu |
| `CHUNK_SECONDS` | 600 | 长音频分段长度（秒），切点会自动对齐到静音处 |
| `ENABLE_PUNCT_SPLIT` | true | 是否启用标点二级切分（把超长 VAD 段按标点拆成紧凑字幕行，严格守恒时码） |
| `SPLIT_MAX_SECONDS` / `SPLIT_MAX_CHARS` / `SPLIT_MIN_CHARS` | 8.0 / 32 / 6 | 标点二级切分阈值（单段最大秒数、等效字数、防碎片最小字数） |
| `ENABLE_LLM_CORRECTION` | false | 是否开启可选 LLM 同音错别字校对与大模型深度摘要（需配置 `LLM_API_KEY` / `LLM_BASE_URL` / `LLM_MODEL`） |
| `HOTWORDS` | – | 默认专名热词 / 术语表（逗号分隔；支持普通专名与 `错词->正词` 离线/在线精确替换） |
| `OPENAI_API_KEY` | – | 使用 OpenAI Whisper API 时填写（每段自动控制在 25MB 以下） |
| `MAX_DURATION` | 10800 | 超过这个时长（秒）提示“视频太长” |
| `MAX_FILESIZE_MB` | 2048 | 下载文件大小上限 |
| `JOB_TTL` | 1800 | 结果在服务器保留的秒数，到期自动删除 |
| `PROXY` | – | 代理，只用于 YouTube 等境外站点，国内平台不走代理 |
| `COOKIES_FROM_BROWSER` | – | 从浏览器读 Cookie（firefox 最稳定；Chrome/Edge 运行时可能读不了） |
| `HF_ENDPOINT` | – | 模型下载镜像，如 `https://hf-mirror.com` |

### 需要登录的平台怎么办（cookies.txt）

1. 浏览器装扩展 **“Get cookies.txt LOCALLY”**，登录目标平台（抖音/小红书/B站/YouTube…）
2. 在该平台页面点扩展 → Export，保存为 **`cookies.txt`** 放在项目根目录
3. 不用重启，直接重新提取就行（yt-dlp 和专用解析都会自动带上）

---

## 四、平台支持情况

| 平台 | 方式 | 说明 |
|---|---|---|
| YouTube | yt-dlp | 国内需配置 `PROXY`；提示“确认不是机器人”时需要 cookies.txt |
| 哔哩哔哩（含 b23.tv 短链） | yt-dlp | 只下音轨，速度快；大会员/付费视频需要 cookies |
| 抖音（含 v.douyin.com 分享文案） | 专用解析 → yt-dlp 兜底 | 无水印视频；图文作品自动提取文案；遇风控提示配置 cookies |
| 快手 | 专用解析 | 快手对未登录访问风控严格，失败会明确提示，可配置 cookies 再试 |
| 小红书（含 xhslink 短链） | 专用解析 → yt-dlp 兜底 | 视频笔记转文字，图文笔记提取文字；**链接必须带 xsec_token**（从 App“复制链接”） |
| 微信公众号文章 | 专用解析 | 提取正文；文章内嵌视频尝试走公开播放接口，拿不到就提取正文并说明原因 |
| 微信视频号 | ❌ 不支持 | 只能在微信内播放，没有公开网页地址，页面会提示原因 |
| 普通网页 | yt-dlp 通用解析 → `<video>` 标签 → 正文提取 | 有视频就转文字，没视频提取正文 |
| MP4/MP3 等直链 | 直接下载 | 支持 mp4/mov/webm/mkv/m3u8/mp3/m4a/wav… |

> 国内平台的网页结构经常变化，专用解析失效时页面会显示真实原因（例如“触发风控”“需要登录”），
> 先更新 yt-dlp，再试试放 cookies.txt。

### 常见错误提示对照

| 页面提示 | 含义 / 处理 |
|---|---|
| 该平台需要登录 | 放 cookies.txt 后重试 |
| 该链接被防爬拦截 | 返回了验证码/403/412，稍后再试或配置 cookies / 换网络 |
| 内容不存在或已被删除 | 先在浏览器确认能打开 |
| 找不到视频 / 找不到正文 | 页面没有可下载的视频，正文也拿不到（如纯 JS 渲染的页面） |
| 视频太长 / 文件太大 | 调大 `MAX_DURATION` / `MAX_FILESIZE_MB` |
| 视频里没有音轨 | 静音视频，无法转 MP3 |
| 网络错误 / 请求超时 | 检查网络；境外站点配置 `PROXY` |
| 语音识别失败 | 多为模型下载失败，配置 `HF_ENDPOINT` 镜像 |

---

## 五、隐私与清理

- 用户链接只在内存里用于本次抓取，抓取完成后即丢弃，不写日志、不落盘
- 原始视频转完 MP3 立即删除；分段音频识别完立即删除
- MP3 只保留到 `JOB_TTL`（默认 30 分钟）供下载，到期自动删除；页面上可点“立即删除服务器上的文件”
- 服务启动和退出时都会清空临时目录（系统临时目录下的 `link2text_jobs`）

## 六、生产部署（Docker）与 PWA 安装

### Docker 一键部署
```bash
docker compose up -d --build
```
访问 `http://127.0.0.1:8000` 即可使用（模型缓存自动持久化在 Docker Volume 中；如需 GPU 加速，取消 `docker-compose.yml` 中的 `deploy.resources.reservations.devices` 注释）。

### 安装为独立 App（PWA）
在电脑 Chrome / Edge 打开 `http://127.0.0.1:8000`（或在 HTTPS 环境下用手机浏览器打开），点击顶栏 **📲 安装 App** 或浏览器地址栏安装图标，即可一键安装为无地址栏的独立桌面/手机 App，并支持移动端系统分享菜单直接传入链接。

### 运行单元测试
```bash
python -m unittest discover -s tests -v
```

## 七、API（给二次开发用）

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/jobs` `{"url": "...", "language": "auto|zh|en", "hotwords": "..."}` | 创建任务（支持可选专名热词/映射），返回 `id` |
| GET | `/api/jobs/{id}` | 进度：`status` / `stage`（fetch→download→convert→transcribe→refine→done）/ `progress` / `detail` / `error` / `result` |
| GET | `/api/jobs/{id}/audio` | MP3（支持 Range，可拖动） |
| PUT | `/api/jobs/{id}/segments` `{"segments": [...]}` | 保存前端编辑后的字幕文本 |
| POST | `/api/jobs/{id}/summary?force=0|1` | 生成或重跑结构化摘要（支持大模型与离线导览兜底） |
| GET | `/api/jobs/{id}/download/{mp3,txt,srt,vtt,md}` | 全格式下载（`txt`/`md` 支持 `?timestamps=0|1`） |
| DELETE | `/api/jobs/{id}` | 取消任务 / 删除文件 |
| GET | `/api/health` | 环境自检（版本 `version`、ffmpeg、yt-dlp、识别引擎） |
| GET | `/manifest.json` / `/sw.js` / `/icons/{name}` | 完整 PWA 清单、Service Worker 与自适应图标 |
