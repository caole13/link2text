"""链接解析与抓取：判断有没有视频，有就下载，没有就提取正文。

支持：YouTube / Bilibili（yt-dlp）、抖音 / 快手 / 小红书（专用解析，失败再回退 yt-dlp）、
微信公众号文章、普通网页（含 <video> 或直链 MP4）。
"""
import html as htmllib
import http.cookiejar
import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import parse_qs, urljoin, urlparse

import requests

import config
from errors import AppError, classify_ytdlp_error, http_status_error

UA_PC = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
         "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
UA_MOBILE = ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 "
             "(KHTML, like Gecko) Version/17.5 Mobile/15E148 Safari/604.1")

MEDIA_EXT = (".mp4", ".m4v", ".mov", ".webm", ".mkv", ".flv", ".avi", ".ts",
             ".mp3", ".m4a", ".aac", ".wav", ".ogg", ".opus", ".flac")

PLATFORMS = [
    ("youtube", "YouTube", r"(^|\.)(youtube\.com|youtu\.be|youtube-nocookie\.com)$"),
    ("bilibili", "哔哩哔哩", r"(^|\.)(bilibili\.com|b23\.tv|bili2233\.cn)$"),
    ("douyin", "抖音", r"(^|\.)(douyin\.com|iesdouyin\.com)$"),
    ("kuaishou", "快手", r"(^|\.)(kuaishou\.com|chenzhongtech\.com|gifshow\.com|kuaishouapp\.com)$"),
    ("xiaohongshu", "小红书", r"(^|\.)(xiaohongshu\.com|xhslink\.com)$"),
    ("wxchannels", "微信视频号", r"^channels\.weixin\.qq\.com$"),
    ("wechat", "微信公众号", r"^mp\.weixin\.qq\.com$"),
]
DOMESTIC = {"bilibili", "douyin", "kuaishou", "xiaohongshu", "wechat"}

URL_RE = re.compile(r"https?://[^\s<>\"'，。！？；、【】（）《》“”]+", re.I)


@dataclass
class FetchResult:
    kind: str                      # "media" | "text"
    platform: str
    title: str = ""
    media_path: Path = None
    duration: float = None
    text: str = ""
    notes: list = field(default_factory=list)
    page_text: str = ""            # 视频页面同时带有的正文（如公众号文章）


def extract_url(raw: str) -> str:
    """从分享文案里抠出链接，例如：'7.92 复制打开抖音… https://v.douyin.com/xxx/ ...'"""
    raw = (raw or "").strip()
    m = URL_RE.search(raw)
    if not m:
        if re.match(r"^[\w.-]+\.[a-z]{2,}(/|$)", raw, re.I):
            return "https://" + raw.split()[0]
        raise AppError("INVALID_URL", "没有在输入内容里找到 http(s) 链接", "请粘贴完整的分享链接或分享文案。")
    return m.group(0).rstrip(".,;:!?)]}'\"")


def detect_platform(url):
    host = (urlparse(url).hostname or "").lower()
    for key, name, pat in PLATFORMS:
        if re.search(pat, host):
            return key, name
    return "web", "网页"


# --------------------------------------------------------------------------- 基础工具

class Ctx:
    """由 app.py 的 Job 实现：stage(name, progress, detail) / is_cancelled()"""


def _session(platform):
    s = requests.Session()
    s.headers.update({"User-Agent": UA_PC, "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8"})
    if config.PROXY and platform not in DOMESTIC:
        s.proxies = {"http": config.PROXY, "https": config.PROXY}
    if config.COOKIES_FILE and os.path.exists(config.COOKIES_FILE):
        try:
            jar = http.cookiejar.MozillaCookieJar(config.COOKIES_FILE)
            jar.load(ignore_discard=True, ignore_expires=True)
            s.cookies.update(jar)
        except Exception as e:  # noqa: BLE001
            print(f"[fetch] cookies.txt 读取失败：{e}", flush=True)
    return s


def _get(sess, url, pname, **kw):
    kw.setdefault("timeout", (10, 30))
    kw.setdefault("allow_redirects", True)
    try:
        r = sess.get(url, **kw)
    except requests.exceptions.Timeout:
        raise AppError("TIMEOUT", f"连接{pname}超时", "检查网络；境外网站需在 .env 中配置 PROXY。")
    except requests.exceptions.SSLError as e:
        raise AppError("NETWORK", f"与{pname}建立 HTTPS 连接失败：{e}", "")
    except requests.exceptions.ConnectionError as e:
        raise AppError("NETWORK", f"无法连接到{pname}：{str(e)[:200]}", "检查网络；境外网站需在 .env 中配置 PROXY。")
    if r.encoding is None or r.encoding.lower() == "iso-8859-1":
        r.encoding = r.apparent_encoding or "utf-8"
    return r


def _check(cancelled):
    if cancelled():
        raise AppError("CANCELLED", "任务已被取消")


def _js_unescape(s):
    try:
        return json.loads(f'"{s}"')
    except Exception:
        return s.replace("\\u002F", "/").replace("\\/", "/")


def _check_duration(dur):
    if dur and dur > config.MAX_DURATION:
        raise AppError("TOO_LONG", f"视频时长 {int(dur // 60)} 分钟，超过上限 {config.MAX_DURATION // 60} 分钟",
                       "可在 .env 中调大 MAX_DURATION（单位秒）。")


def download_direct(sess, url, job_dir, ctx, headers=None, pname="目标网站"):
    """流式下载直链音视频，带进度、大小限制、取消检查。"""
    ctx.stage("download", 0, "正在下载视频…")
    try:
        r = sess.get(url, stream=True, timeout=(15, 60), headers=headers or {}, allow_redirects=True)
    except requests.RequestException as e:
        raise AppError("NETWORK", f"下载视频失败：{str(e)[:200]}", "")
    with r:
        if r.status_code >= 400:
            raise http_status_error(r.status_code, pname)
        ctype = r.headers.get("Content-Type", "").lower()
        if "text/html" in ctype:
            raise AppError("ANTI_CRAWL", f"{pname}返回的是网页而不是视频文件（下载被拦截或地址已失效）", "")
        total = int(r.headers.get("Content-Length") or 0)
        if total > config.MAX_FILESIZE:
            raise AppError("TOO_LARGE", f"视频文件 {total // 1048576} MB，超过上限 {config.MAX_FILESIZE // 1048576} MB",
                           "可在 .env 中调大 MAX_FILESIZE_MB。")
        ext = Path(urlparse(r.url).path).suffix.lower()
        if ext not in MEDIA_EXT:
            ext = ".mp3" if "audio/mpeg" in ctype else ".m4a" if "audio/mp4" in ctype else ".mp4"
        dst = Path(job_dir) / f"media{ext}"
        done = 0
        with open(dst, "wb") as f:
            for chunk in r.iter_content(256 * 1024):
                _check(ctx.is_cancelled)
                f.write(chunk)
                done += len(chunk)
                if done > config.MAX_FILESIZE:
                    raise AppError("TOO_LARGE", f"视频文件超过上限 {config.MAX_FILESIZE // 1048576} MB", "")
                mb = done / 1048576
                if total:
                    ctx.stage("download", done / total, f"正在下载视频… {mb:.1f} / {total / 1048576:.1f} MB")
                else:
                    ctx.stage("download", 0, f"正在下载视频… {mb:.1f} MB")
    if done < 2048:
        raise AppError("NO_VIDEO", "下载到的视频文件为空，地址可能已失效", "")
    return dst


# --------------------------------------------------------------------------- yt-dlp

def ytdlp_fetch(url, platform, pname, job_dir, ctx):
    import yt_dlp

    errors = []

    class _Log:
        def debug(self, m): pass
        def info(self, m): pass
        def warning(self, m):
            if "max-filesize" in m or "larger than" in m:
                errors.append(m)
        def error(self, m): errors.append(m)

    def hook(d):
        _check(ctx.is_cancelled)
        if d.get("status") == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            got = d.get("downloaded_bytes") or 0
            frac = got / total if total else 0
            ctx.stage("download", frac, f"正在下载视频（仅音轨）… {got / 1048576:.1f}"
                      + (f" / {total / 1048576:.1f} MB" if total else " MB"))

    opts = {
        "quiet": True, "no_warnings": True, "noplaylist": True, "logger": _Log(),
        "format": "bestaudio/best[acodec!=none]/best",
        "outtmpl": str(Path(job_dir) / "media.%(ext)s"),
        "progress_hooks": [hook], "socket_timeout": 20, "retries": 3, "fragment_retries": 3,
        "max_filesize": config.MAX_FILESIZE, "overwrites": True, "cachedir": False,
        "restrictfilenames": True, "noprogress": True,
    }
    if config.FFMPEG:
        opts["ffmpeg_location"] = config.FFMPEG
    if platform == "bilibili":
        opts["http_chunk_size"] = 2 * 1024 * 1024  # B 站 CDN 对无上限 GET 常返回 403/567，分块 Range 可稳定下载
    if config.PROXY and platform not in DOMESTIC:
        opts["proxy"] = config.PROXY
    if config.COOKIES_FILE and os.path.exists(config.COOKIES_FILE):
        opts["cookiefile"] = config.COOKIES_FILE
    elif config.COOKIES_FROM_BROWSER:
        opts["cookiesfrombrowser"] = (config.COOKIES_FROM_BROWSER,)

    with yt_dlp.YoutubeDL(opts) as ydl:
        try:
            info = ydl.extract_info(url, download=False)
        except yt_dlp.utils.DownloadError as e:
            raise classify_ytdlp_error(str(e))
        if info is None:
            raise classify_ytdlp_error(errors[-1] if errors else "No video formats found")
        if info.get("_type") in ("playlist", "multi_video"):
            entries = [e for e in (info.get("entries") or []) if e]
            if not entries:
                raise AppError("NO_VIDEO", "该链接是一个合集/播放列表，但里面没有可下载的视频", "")
            info = entries[0]
            if info.get("_type") == "url":
                info = ydl.extract_info(info["url"], download=False)
        if info.get("is_live") or info.get("live_status") == "is_live":
            raise AppError("LIVE", "这是正在进行的直播，无法下载", "请等直播结束出现回放后再试。")
        dur = info.get("duration")
        _check_duration(dur)
        title = info.get("title") or ""
        ctx.stage("download", 0, "正在下载视频（仅音轨）…")
        try:
            # 重新走一次完整流程下载（直接复用已处理的 info 会丢失部分站点需要的请求头，如 B 站 Referer）
            info = ydl.extract_info(info.get("webpage_url") or url, download=True)
        except yt_dlp.utils.DownloadError as e:
            if "Cancelled" in str(e) or ctx.is_cancelled():
                raise AppError("CANCELLED", "任务已被取消")
            raise classify_ytdlp_error(str(e))

    path = None
    for d in (info or {}).get("requested_downloads") or []:
        if d.get("filepath") and os.path.exists(d["filepath"]):
            path = Path(d["filepath"])
    if path is None:
        cands = [p for p in Path(job_dir).glob("media.*") if p.suffix not in (".part", ".ytdl")]
        path = cands[0] if cands else None
    if path is None:
        if any("max-filesize" in e or "larger than" in e for e in errors):
            raise AppError("TOO_LARGE", f"视频文件超过上限 {config.MAX_FILESIZE // 1048576} MB", "可在 .env 中调大 MAX_FILESIZE_MB。")
        raise classify_ytdlp_error(errors[-1] if errors else "下载完成但找不到文件")
    return FetchResult("media", platform, title=title, media_path=path, duration=dur)


# --------------------------------------------------------------------------- 抖音

def fetch_douyin(url, job_dir, ctx, sess):
    pname = "抖音"
    mh = {"User-Agent": UA_MOBILE, "Referer": "https://www.douyin.com/"}
    r = _get(sess, url, pname, headers=mh)
    m = re.search(r"(?:/video/|/note/|/slides/|/share/(?:video|note|slides)/|modal_id=|aweme_id=|vid=)(\d{15,21})",
                  r.url + " " + url)
    if not m:
        if "/user/" in r.url:
            raise AppError("UNSUPPORTED", "这是抖音用户主页链接，不是单个作品链接", "请在作品页点“分享 → 复制链接”。")
        raise AppError("NOT_FOUND", "无法从抖音链接中识别作品 ID，链接可能已失效", "请重新在抖音 App 中复制分享链接。")
    aweme_id = m.group(1)
    _check(ctx.is_cancelled)
    page = _get(sess, f"https://www.iesdouyin.com/share/video/{aweme_id}/", pname, headers=mh)
    if page.status_code >= 400:
        raise http_status_error(page.status_code, pname)
    jm = re.search(r"window\._ROUTER_DATA\s*=\s*(\{.*?\})\s*</script>", page.text, re.S)
    if not jm:
        raise AppError("ANTI_CRAWL", "抖音返回了验证页面 / 未包含作品数据（触发了风控）",
                       "稍后再试；或用浏览器登录抖音后导出 cookies.txt 放到项目根目录。")
    data = json.loads(jm.group(1))
    res = None
    for v in (data.get("loaderData") or {}).values():
        if isinstance(v, dict) and v.get("videoInfoRes"):
            res = v["videoInfoRes"]
            break
    items = (res or {}).get("item_list") or []
    if not items:
        reason = ""
        for f in (res or {}).get("filter_list") or []:
            reason = f.get("filter_reason") or f.get("notice") or reason
        if reason and re.search(r"private|私密|仅", reason, re.I):
            raise AppError("PRIVATE", f"该抖音作品不可见：{reason}", "")
        raise AppError("NOT_FOUND", "该抖音作品不存在、已删除或仅作者可见" + (f"（{reason}）" if reason else ""), "")
    item = items[0]
    desc = (item.get("desc") or "").strip()
    images = item.get("images") or []
    video = item.get("video") or {}
    urls = ((video.get("play_addr") or {}).get("url_list")) or []
    if images or not urls:
        if not desc:
            raise AppError("NO_VIDEO", "这是抖音图文作品，没有视频，也没有文字描述", "")
        return FetchResult("text", "douyin", title=desc[:40], text=desc,
                           notes=["这是图文作品（没有视频），已提取作品文案。"])
    play = urls[0].replace("playwm", "play")
    dur = (video.get("duration") or 0) / 1000 or None
    _check_duration(dur)
    path = download_direct(sess, play, job_dir, ctx, headers=mh, pname=pname)
    return FetchResult("media", "douyin", title=desc[:60] or f"抖音_{aweme_id}", media_path=path, duration=dur)


# --------------------------------------------------------------------------- 快手

def fetch_kuaishou(url, job_dir, ctx, sess):
    pname = "快手"
    mh = {"User-Agent": UA_MOBILE, "Referer": "https://www.kuaishou.com/"}
    r = _get(sess, url, pname, headers=mh)
    if r.status_code >= 400:
        raise http_status_error(r.status_code, pname)
    html = r.text
    if re.search(r"captcha|/verify|滑块|安全验证", r.url + html[:3000], re.I):
        raise AppError("ANTI_CRAWL", "快手要求进行滑块/安全验证（防爬拦截）",
                       "快手对未登录访问风控严格：稍后再试，或导出已登录浏览器的 cookies.txt 放到项目根目录。")

    def find_video(text):
        for pat in (r'"mainMvUrls":\s*\[\s*\{[^\]]*?"url":"(.*?)"', r'"srcNoMark":"(.*?)"',
                    r'"photoUrl":"(http.*?)"', r'"playUrl":"(http.*?)"'):
            mm = re.search(pat, text)
            if mm:
                return _js_unescape(mm.group(1))
        return None

    def find_caption(text):
        mm = re.search(r'"caption":"(.*?)"(?:,|\})', text)
        return _js_unescape(mm.group(1)).strip() if mm else ""

    video_url, caption = find_video(html), find_caption(html)
    if not video_url:
        pm = re.search(r"(?:/fw/photo/|/short-video/|photoId=)([0-9a-zA-Z_-]{8,})", r.url + " " + url)
        if pm:
            _check(ctx.is_cancelled)
            r2 = _get(sess, f"https://www.kuaishou.com/short-video/{pm.group(1)}", pname,
                      headers={"User-Agent": UA_PC, "Referer": "https://www.kuaishou.com/"})
            video_url = find_video(r2.text)
            caption = caption or find_caption(r2.text)
    if not video_url:
        if caption and re.search(r'"(atlas|imageUrls?)"', html):
            return FetchResult("text", "kuaishou", title=caption[:40], text=caption,
                               notes=["这是快手图集作品（没有视频），已提取作品文案。"])
        raise AppError("ANTI_CRAWL", "快手没有返回视频地址：作品可能已删除，或未登录访问被风控拦截",
                       "确认链接能在浏览器打开；可导出已登录浏览器的 cookies.txt 放到项目根目录后重试。")
    path = download_direct(sess, video_url, job_dir, ctx, headers=mh, pname=pname)
    return FetchResult("media", "kuaishou", title=caption[:60] or "快手视频", media_path=path)


# --------------------------------------------------------------------------- 小红书

def fetch_xiaohongshu(url, job_dir, ctx, sess):
    pname = "小红书"
    h = {"User-Agent": UA_PC, "Referer": "https://www.xiaohongshu.com/"}
    r = _get(sess, url, pname, headers=h)
    final = r.url
    if re.search(r"/login|website-login", final):
        raise AppError("LOGIN_REQUIRED", "小红书要求登录后才能查看该笔记",
                       "请从 App 里“分享 → 复制链接”获取带 xsec_token 的完整链接；或导出已登录浏览器的 cookies.txt。")
    if "/404" in final or "暂时无法浏览" in r.text or r.status_code == 404:
        raise AppError("NOT_FOUND", "小红书提示“当前笔记暂时无法浏览”：笔记已删除/仅自己可见，或链接缺少 xsec_token 参数",
                       "请从 App 里重新“复制链接”，不要手动删减链接里的参数。")
    if r.status_code >= 400:
        raise http_status_error(r.status_code, pname)
    m = re.search(r"window\.__INITIAL_STATE__\s*=\s*(\{.*?\})\s*</script>", r.text, re.S)
    if not m:
        raise AppError("ANTI_CRAWL", "小红书返回的页面中没有笔记数据（可能触发了验证码/风控）",
                       "稍后再试，或导出已登录浏览器的 cookies.txt 放到项目根目录。")
    data = json.loads(re.sub(r"\bundefined\b", "null", m.group(1)))
    note = None
    for v in ((data.get("note") or {}).get("noteDetailMap") or {}).values():
        if isinstance(v, dict) and (v.get("note") or {}).get("noteId"):
            note = v["note"]
            break
    if not note:
        raise AppError("NOT_FOUND", "小红书页面里找不到笔记内容（笔记可能已删除或需要登录）", "")
    title = (note.get("title") or "").strip()
    desc = re.sub(r"#([^#\[]+)\[话题\]#", r"#\1", (note.get("desc") or "")).strip()
    text = "\n\n".join(x for x in (title, desc) if x)
    if note.get("type") != "video":
        if not text:
            raise AppError("NO_CONTENT", "这是小红书图文笔记，但没有文字内容", "")
        return FetchResult("text", "xiaohongshu", title=title or desc[:40], text=text,
                           notes=["这是图文笔记（没有视频），已提取笔记文字。"])
    stream = ((note.get("video") or {}).get("media") or {}).get("stream") or {}
    vurl = None
    for codec in ("h264", "h265", "av1", "h266"):
        for s in stream.get(codec) or []:
            vurl = s.get("masterUrl") or (s.get("backupUrls") or [None])[0]
            if vurl:
                break
        if vurl:
            break
    if not vurl:
        raise AppError("NO_VIDEO", "小红书视频笔记中没有找到可下载的视频地址", "")
    dur = ((note.get("video") or {}).get("capa") or {}).get("duration")
    _check_duration(dur)
    path = download_direct(sess, vurl, job_dir, ctx, headers=h, pname=pname)
    return FetchResult("media", "xiaohongshu", title=title or desc[:40] or "小红书视频",
                       media_path=path, duration=dur, page_text=text)


# --------------------------------------------------------------------------- 微信公众号

def _block_text(node):
    """把 HTML 节点转成保留段落的纯文本。"""
    for br in node.find_all("br"):
        br.replace_with("\n")
    for tag in node.find_all(["p", "section", "div", "h1", "h2", "h3", "h4", "li", "blockquote"]):
        tag.insert_after("\n")
    lines = [re.sub(r"[ \t\u00a0\u3000]+", " ", ln).strip() for ln in node.get_text().splitlines()]
    out, blank = [], False
    for ln in lines:
        if ln:
            out.append(ln)
            blank = False
        elif not blank and out:
            out.append("")
            blank = True
    return "\n".join(out).strip()


def fetch_wechat(url, job_dir, ctx, sess):
    from bs4 import BeautifulSoup
    pname = "微信公众号"
    r = _get(sess, url, pname)
    html = r.text
    if re.search(r"环境异常|完成验证后即可继续访问|wappoc_appmsgcaptcha", r.url + html):
        raise AppError("ANTI_CRAWL", "微信要求进行“环境异常”验证（防爬拦截）", "稍等几分钟再试，或更换网络。")
    if re.search(r"该内容已被发布者删除|此内容因违规无法查看|该公众号已迁移|内容已被删除", html):
        raise AppError("NOT_FOUND", "该公众号文章已被删除或因违规无法查看", "")
    if re.search(r"链接已过期|参数错误", html) and "js_content" not in html:
        raise AppError("NOT_FOUND", "微信提示链接已过期或参数错误", "请在微信中打开文章，点右上角“复制链接”获取永久链接。")
    if r.status_code >= 400:
        raise http_status_error(r.status_code, pname)
    soup = BeautifulSoup(html, "html.parser")

    def meta(prop):
        t = soup.find("meta", attrs={"property": prop}) or soup.find("meta", attrs={"name": prop})
        return (t.get("content") or "").strip() if t else ""

    title_el = soup.select_one("#activity-name")
    title = (title_el.get_text(strip=True) if title_el else "") or meta("og:title") or "公众号文章"
    author_el = soup.select_one("#js_name")
    author = author_el.get_text(strip=True) if author_el else meta("author")
    content = soup.select_one("#js_content")
    text = _block_text(content) if content else ""
    if not text:
        cm = re.search(r"content_noencode\s*[:=]\s*['\"](.*?)['\"]\s*[,;]", html, re.S)
        if cm:
            text = htmllib.unescape(_js_unescape(cm.group(1))).replace("\\n", "\n").strip()
    if not text:
        text = meta("og:description") or meta("description")
    head = title + (f"\n作者：{author}" if author else "")

    # 文章里的视频：尝试通过公开播放接口获取地址
    vids = list(dict.fromkeys(re.findall(r"(wxv_\d{10,})", html)))
    notes = []
    if vids:
        try:
            q = parse_qs(urlparse(r.url).query)

            def jsvar(name):
                mm = re.search(rf"var\s+{name}\s*=\s*['\"]?([^'\";\s]*)", html) or \
                     re.search(rf"\b{name}\s*:\s*['\"]([^'\"]+)['\"]", html)
                return mm.group(1) if mm else ""
            biz = (q.get("__biz") or [jsvar("biz")])[0]
            mid = (q.get("mid") or [jsvar("mid")])[0]
            idx = (q.get("idx") or [jsvar("idx")])[0]
            api = "https://mp.weixin.qq.com/mp/videoplayer"
            params = {"action": "get_mp_video_play_url", "preview": "0", "__biz": biz, "mid": mid,
                      "idx": idx, "vid": vids[0], "uin": "", "key": "", "pass_ticket": "",
                      "wxtoken": "777", "devicetype": "", "clientversion": "", "appmsg_token": "",
                      "x5": "0", "f": "json"}
            j = sess.get(api, params=params, timeout=15, headers={"Referer": r.url}).json()
            infos = sorted(j.get("url_info") or [], key=lambda x: x.get("filesize") or 0)
            if infos:
                vurl = infos[0]["url"]
                dur = infos[0].get("duration_ms", 0) / 1000 or None
                _check_duration(dur)
                path = download_direct(sess, vurl, job_dir, ctx, headers={"Referer": "https://mp.weixin.qq.com/"},
                                       pname=pname)
                n = ["文章里包含视频，已识别第一个视频的语音；文章正文见下方“网页正文”。"]
                if len(vids) > 1:
                    n.append(f"文章共有 {len(vids)} 个视频，目前只处理第一个。")
                return FetchResult("media", "wechat", title=title, media_path=path, duration=dur,
                                   page_text=(head + "\n\n" + text).strip(), notes=n)
            notes.append("文章里有视频，但微信没有返回公开播放地址，已改为提取文章正文。")
        except AppError:
            raise
        except Exception as e:  # noqa: BLE001
            notes.append(f"文章里有视频，但获取视频地址失败（{str(e)[:80]}），已改为提取文章正文。")
    if not text:
        raise AppError("NO_CONTENT", "公众号文章里没有找到正文文字", "")
    return FetchResult("text", "wechat", title=title, text=(head + "\n\n" + text).strip(), notes=notes)


# --------------------------------------------------------------------------- 普通网页

def _anti_crawl_page(r):
    sample = r.text[:6000]
    if re.search(r"Just a moment\.\.\.|cf-browser-verification|challenge-platform|Attention Required! \| Cloudflare",
                 sample):
        return "网站启用了 Cloudflare 人机验证"
    if r.status_code in (403, 429, 503) and re.search(r"captcha|验证码|人机验证|安全验证|访问频繁", sample, re.I):
        return "网站要求进行验证码/人机验证"
    return ""


def fetch_webpage(url, job_dir, ctx, sess):
    from bs4 import BeautifulSoup
    pname = "目标网页"
    r = _get(sess, url, pname)
    why = _anti_crawl_page(r)
    if why:
        raise AppError("ANTI_CRAWL", f"{why}，后端无法自动抓取", "请换一个可直接访问的链接。")
    if r.status_code >= 400:
        raise http_status_error(r.status_code, pname)
    ctype = r.headers.get("Content-Type", "").lower()
    if ctype.startswith(("video/", "audio/")):
        return None  # 交给直链下载
    if "html" not in ctype and "xml" not in ctype and "text" not in ctype:
        raise AppError("NO_CONTENT", f"链接返回的是 {ctype or '未知类型'} 文件，不是网页也不是音视频", "")
    if re.search(r"/(login|signin|passport)", urlparse(r.url).path, re.I) and \
            not re.search(r"/(login|signin|passport)", urlparse(url).path, re.I):
        raise AppError("LOGIN_REQUIRED", "网站把请求跳转到了登录页，需要登录才能查看", "")
    html = r.text
    soup = BeautifulSoup(html, "html.parser")

    # 1) 页面里的 <video>/<source>/og:video
    cands = []
    for t in soup.select("video[src], video source[src], audio[src], audio source[src]"):
        cands.append(t.get("src"))
    for prop in ("og:video", "og:video:url", "og:video:secure_url", "twitter:player:stream"):
        t = soup.find("meta", attrs={"property": prop}) or soup.find("meta", attrs={"name": prop})
        if t and t.get("content"):
            cands.append(t["content"])
    for c in cands:
        c = urljoin(r.url, c.strip())
        if c.startswith("http") and not c.startswith("blob:"):
            low = urlparse(c).path.lower()
            if low.endswith(".m3u8"):
                return ytdlp_fetch(c, "web", pname, job_dir, ctx)
            if low.endswith(MEDIA_EXT) or "video" in low:
                title = soup.title.get_text(strip=True) if soup.title else ""
                path = download_direct(sess, c, job_dir, ctx, headers={"Referer": r.url}, pname=pname)
                return FetchResult("media", "web", title=title or "网页视频", media_path=path)

    # 2) 提取正文
    ctx.stage("fetch", 0.8, "页面中没有视频，正在提取网页正文…")
    text, title = "", ""
    try:
        import trafilatura
        text = trafilatura.extract(html, url=r.url, include_comments=False, include_tables=True,
                                   favor_recall=True) or ""
        md = trafilatura.extract_metadata(html)
        title = (md.title if md else "") or ""
    except Exception as e:  # noqa: BLE001
        print(f"[fetch] trafilatura 失败：{e}", flush=True)
    if len(text) < 50:
        for t in soup(["script", "style", "noscript", "nav", "footer", "header", "aside", "form", "svg"]):
            t.decompose()
        body = soup.select_one("article") or soup.select_one("main") or soup.body
        alt = _block_text(body) if body else ""
        if len(alt) > len(text):
            text = alt
    title = title or (soup.title.get_text(strip=True) if soup.title else "") or urlparse(r.url).hostname
    if len(text.strip()) < 20:
        n_scripts = len(re.findall(r"<script", html, re.I))
        if n_scripts > 5:
            raise AppError("NO_CONTENT", "页面里没有视频，正文也是空的：内容由 JavaScript 动态加载，后端直接抓取拿不到",
                           "这类网站暂不支持；可尝试复制文章的“分享/打印”链接。")
        raise AppError("NO_CONTENT", "页面里没有视频，也没有找到可提取的正文文字", "")
    return FetchResult("text", "web", title=title, text=text.strip())


# --------------------------------------------------------------------------- 入口

def fetch(url, job_dir, ctx) -> FetchResult:
    platform, pname = detect_platform(url)
    ctx.stage("fetch", 0.1, f"正在抓取链接（识别为：{pname}）…")
    sess = _session(platform)

    if platform == "wxchannels":
        raise AppError("UNSUPPORTED", "微信视频号的内容只能在微信 App 内播放，没有公开可访问的网页视频地址，暂不支持",
                       "可以在视频号里找到作者同步到抖音/B站的同一视频再试。")
    if platform == "wechat":
        return fetch_wechat(url, job_dir, ctx, sess)

    path_low = urlparse(url).path.lower()
    if path_low.endswith(MEDIA_EXT):
        ctx.stage("fetch", 0.5, "识别为音视频直链")
        p = download_direct(sess, url, job_dir, ctx, pname="目标网站")
        return FetchResult("media", "web", title=Path(path_low).stem or "视频", media_path=p)

    custom = {"douyin": fetch_douyin, "kuaishou": fetch_kuaishou, "xiaohongshu": fetch_xiaohongshu}.get(platform)
    if custom:
        try:
            return custom(url, job_dir, ctx, sess)
        except AppError as e:
            if e.code in ("CANCELLED", "TOO_LONG", "TOO_LARGE", "NOT_FOUND", "PRIVATE", "NO_CONTENT"):
                raise
            # 专用解析失败，再试一次 yt-dlp；yt-dlp 也失败则报专用解析的原因（更准确）
            print(f"[fetch] {pname} 专用解析失败（{e.code}），回退 yt-dlp", flush=True)
            ctx.stage("fetch", 0.5, f"{pname}专用解析失败，尝试通用解析器…")
            try:
                return ytdlp_fetch(url, platform, pname, job_dir, ctx)
            except AppError as e2:
                if e2.code in ("CANCELLED", "TOO_LONG", "TOO_LARGE", "LIVE"):
                    raise
                raise e

    if platform in ("youtube", "bilibili"):
        return ytdlp_fetch(url, platform, pname, job_dir, ctx)

    # 普通网页：先让 yt-dlp 判断是否有视频（支持上千个站点和嵌入播放器），不支持再按网页处理
    try:
        return ytdlp_fetch(url, platform, pname, job_dir, ctx)
    except AppError as e:
        if e.code in ("CANCELLED", "TOO_LONG", "TOO_LARGE", "LIVE", "LOGIN_REQUIRED", "PRIVATE", "DRM",
                      "GEO_BLOCKED", "NO_AUDIO"):
            raise
    ctx.stage("fetch", 0.6, "未发现可解析的视频，正在分析网页…")
    res = fetch_webpage(url, job_dir, ctx, sess)
    if res is None:  # 内容类型就是音视频
        p = download_direct(sess, url, job_dir, ctx, pname="目标网站")
        return FetchResult("media", "web", title="视频", media_path=p)
    return res
