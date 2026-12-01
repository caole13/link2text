"""配置：优先读取环境变量，其次读取项目根目录下的 .env 文件。"""
import os
import shutil
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FRONTEND_DIR = ROOT / "frontend"


def _load_dotenv():
    env_file = ROOT / ".env"
    if not env_file.exists():
        return
    for line in env_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip().strip('"').strip("'")
        if k and k not in os.environ:
            os.environ[k] = v


_load_dotenv()


def _int(name, default):
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


def _float(name, default):
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


# ---- 服务 ----
HOST = os.environ.get("HOST", "127.0.0.1")
PORT = _int("PORT", 8000)

# ---- 限制 ----
MAX_DURATION = _int("MAX_DURATION", 3 * 3600)          # 秒，超过即报“视频太长”
MAX_FILESIZE = _int("MAX_FILESIZE_MB", 2048) * 1024 * 1024
JOB_TTL = _int("JOB_TTL", 30 * 60)                      # 结果保留秒数，到期自动删除
MAX_PARALLEL_JOBS = _int("MAX_PARALLEL_JOBS", 2)

# ---- 识别 ----
ASR_BACKEND = os.environ.get("ASR_BACKEND", "auto").lower()   # auto | local | openai
WHISPER_MODEL = os.environ.get("WHISPER_MODEL", "small")      # tiny/base/small/medium/large-v3/large-v3-turbo
WHISPER_DEVICE = os.environ.get("WHISPER_DEVICE", "auto")     # auto | cuda | cpu
WHISPER_COMPUTE_TYPE = os.environ.get("WHISPER_COMPUTE_TYPE", "")  # 留空自动
CHUNK_SECONDS = _int("CHUNK_SECONDS", 600)                    # 长音频分段长度
ZH_ENGINE = os.environ.get("ZH_ENGINE", "funasr").lower()      # funasr | whisper
SENSEVOICE_MODEL_ID = os.environ.get("SENSEVOICE_MODEL_ID", "iic/SenseVoiceSmall-onnx")
VAD_MODEL_ID = os.environ.get("VAD_MODEL_ID", "iic/speech_fsmn_vad_zh-cn-16k-common-onnx")

# ---- 标点二级切分 ----
ENABLE_PUNCT_SPLIT = os.environ.get("ENABLE_PUNCT_SPLIT", "true").lower() in ("true", "1", "yes")
SPLIT_MAX_SECONDS = _float("SPLIT_MAX_SECONDS", 8.0)
SPLIT_MAX_CHARS = _int("SPLIT_MAX_CHARS", 32)
SPLIT_MIN_CHARS = _int("SPLIT_MIN_CHARS", 6)

# ---- 专名热词 / 术语表（逗号/分号/换行分隔，支持普通词与 "错词->正词" / "错词=正词" 映射）----
HOTWORDS = os.environ.get("HOTWORDS", "")

# ---- LLM 纠错层 ----
ENABLE_LLM_CORRECTION = os.environ.get("ENABLE_LLM_CORRECTION", "false").lower() in ("true", "1", "yes")
LLM_API_KEY = os.environ.get("LLM_API_KEY", "")
LLM_BASE_URL = os.environ.get("LLM_BASE_URL", "https://api.openai.com/v1").rstrip("/")
LLM_MODEL = os.environ.get("LLM_MODEL", "gpt-4o-mini")
OPENAI_API_KEY = os.environ.get("OPENAI_API_KEY", "")
OPENAI_BASE_URL = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
OPENAI_WHISPER_MODEL = os.environ.get("OPENAI_WHISPER_MODEL", "whisper-1")

# ---- 网络 / 抓取 ----
PROXY = os.environ.get("PROXY", "")                           # 例如 http://127.0.0.1:7890
COOKIES_FILE = os.environ.get("COOKIES_FILE", str(ROOT / "cookies.txt"))
COOKIES_FROM_BROWSER = os.environ.get("COOKIES_FROM_BROWSER", "")  # chrome / edge / firefox

# ---- 临时目录（处理完会清理）----
WORK_DIR = Path(os.environ.get("WORK_DIR", Path(tempfile.gettempdir()) / "link2text_jobs"))


def find_ffmpeg():
    """优先系统 ffmpeg，其次 imageio-ffmpeg 自带的二进制。"""
    env = os.environ.get("FFMPEG_PATH")
    if env and Path(env).exists():
        return env
    p = shutil.which("ffmpeg")
    if p:
        return p
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None


FFMPEG = find_ffmpeg()
