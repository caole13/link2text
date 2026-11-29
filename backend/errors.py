"""统一的业务错误：每个错误都有错误码、给用户看的真实原因和建议。"""
import re


class AppError(Exception):
    TITLES = {
        "INVALID_URL": "链接无效",
        "UNSUPPORTED": "暂不支持该链接",
        "LOGIN_REQUIRED": "该平台需要登录",
        "ANTI_CRAWL": "该链接被防爬拦截",
        "NOT_FOUND": "内容不存在或已被删除",
        "PRIVATE": "内容为私密 / 仅粉丝可见",
        "GEO_BLOCKED": "地区限制",
        "NO_VIDEO": "找不到视频",
        "NO_CONTENT": "找不到可提取的正文",
        "NO_AUDIO": "视频里没有音轨",
        "TOO_LONG": "视频太长",
        "TOO_LARGE": "文件太大",
        "LIVE": "不支持直播",
        "DRM": "视频受版权保护（DRM）",
        "NETWORK": "网络错误",
        "TIMEOUT": "请求超时",
        "FFMPEG_MISSING": "未安装 ffmpeg",
        "FFMPEG_ERROR": "音频转换失败",
        "ASR_ERROR": "语音识别失败",
        "NO_SPEECH": "没有识别到语音",
        "CANCELLED": "已取消",
        "INTERNAL": "服务器内部错误",
    }

    def __init__(self, code, message, hint=""):
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint

    def to_dict(self):
        return {
            "code": self.code,
            "title": self.TITLES.get(self.code, "处理失败"),
            "message": self.message,
            "hint": self.hint,
        }


# yt-dlp 报错 -> 业务错误 的映射（按顺序匹配）
_YTDLP_RULES = [
    (r"Unsupported URL", "UNSUPPORTED", "yt-dlp 不支持解析该链接", ""),
    (r"Sign in to confirm you.?re not a bot", "ANTI_CRAWL",
     "YouTube 判定当前网络为机器人访问，要求登录验证",
     "在项目根目录放置导出的 cookies.txt，或在 .env 设置 COOKIES_FROM_BROWSER=chrome 后重试；也可以更换网络/代理。"),
    (r"Fresh cookies|cookies .*needed|--cookies", "LOGIN_REQUIRED",
     "该平台要求携带浏览器 Cookie 才能获取视频",
     "用浏览器登录该平台后导出 cookies.txt 放到项目根目录（详见 README）。"),
    (r"\blog ?in\b|sign in|registered users|需要登录|请先登录|members[- ]only|会员|premium", "LOGIN_REQUIRED",
     "该视频需要登录账号（或会员）才能观看", "导出已登录浏览器的 cookies.txt 放到项目根目录后重试。"),
    (r"Private video|is private|仅自己可见|仅粉丝", "PRIVATE", "该视频是私密视频，无权访问", ""),
    (r"may be deleted or geo.?restricted", "NOT_FOUND",
     "视频可能已被删除/下架，或在当前地区（服务器所在网络）不可观看",
     "先确认链接在浏览器里能正常播放；如果是地区限制，在 .env 中配置 PROXY 后重试。"),
    (r"not available in your country|geo.?restrict|地区", "GEO_BLOCKED",
     "该视频在当前地区不可观看", "在 .env 中配置 PROXY 代理后重试。"),
    (r"DRM", "DRM", "该视频受 DRM 版权保护，无法下载", ""),
    (r"live event|is live|live stream|直播", "LIVE", "这是直播内容，无法下载", "请等待直播结束出现回放后再试。"),
    (r"HTTP Error 412|HTTP Error 403|HTTP Error 429|captcha|verification|风控|频繁|Precondition Failed|blocked",
     "ANTI_CRAWL", "目标网站拒绝了请求（防爬/风控拦截）",
     "稍等几分钟再试，或配置 cookies.txt / 代理。"),
    (r"HTTP Error 404|Video unavailable|has been removed|does not exist|not found|已删除|不存在|deleted",
     "NOT_FOUND", "视频不存在、已删除或已下架", "请确认链接在浏览器中可以正常打开。"),
    (r"No video formats found|Requested format is not available|no formats", "NO_VIDEO",
     "页面中没有可下载的视频格式", ""),
    (r"timed out|timeout", "TIMEOUT", "连接目标网站超时", "检查网络，或在 .env 中配置 PROXY 后重试。"),
    (r"getaddrinfo|Name or service not known|Failed to resolve|Connection refused|Connection reset|"
     r"Unable to download webpage|Remote end closed|SSL|ProxyError|URLError", "NETWORK",
     "无法连接到目标网站", "检查网络；访问 YouTube 等境外网站需在 .env 中配置 PROXY。"),
    (r"File is larger than max-filesize|larger than", "TOO_LARGE", "视频文件超过大小上限", "可在 .env 中调大 MAX_FILESIZE_MB。"),
]


def classify_ytdlp_error(msg: str) -> AppError:
    clean = re.sub(r"\x1b\[[0-9;]*m", "", msg or "").replace("ERROR: ", "").strip()
    for pattern, code, text, hint in _YTDLP_RULES:
        if re.search(pattern, clean, re.I):
            return AppError(code, f"{text}。原始信息：{clean[:300]}", hint)
    return AppError("INTERNAL", f"解析视频失败：{clean[:400]}", "")


def http_status_error(status: int, platform_name: str = "目标网站") -> AppError:
    if status in (401,):
        return AppError("LOGIN_REQUIRED", f"{platform_name}返回 401，需要登录后才能访问", "")
    if status in (403, 412, 418, 429, 503):
        return AppError("ANTI_CRAWL", f"{platform_name}返回 HTTP {status}，请求被防爬/风控拦截",
                        "稍后再试，或配置 cookies.txt / 代理。")
    if status in (404, 410):
        return AppError("NOT_FOUND", f"{platform_name}返回 HTTP {status}，页面不存在或已删除", "")
    return AppError("NETWORK", f"{platform_name}返回 HTTP {status}", "")
