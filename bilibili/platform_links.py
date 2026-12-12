"""Offline single-post validation and opt-in, bounded short link expansion."""
from dataclasses import dataclass
import os
import re
import time
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlparse, urlencode, urljoin
from urllib.request import build_opener, HTTPRedirectHandler, ProxyHandler, Request

from network_settings import windows_system_proxy


@dataclass(frozen=True)
class Platform:
    key: str
    label: str
    hosts: tuple[str, ...]
    cookie_domains: tuple[str, ...]
    login_cookies: tuple[str, ...]


PLATFORMS = {
    "bilibili": Platform("bilibili", "Bilibili", (
        "bilibili.com", "www.bilibili.com", "m.bilibili.com", "b23.tv"),
        ("bilibili.com", "b23.tv"), ("SESSDATA",)),
    "douyin": Platform("douyin", "抖音", (
        "douyin.com", "www.douyin.com", "m.douyin.com", "v.douyin.com", "iesdouyin.com", "www.iesdouyin.com"),
        ("douyin.com", "iesdouyin.com"), ("sessionid", "sessionid_ss", "sid_guard")),
    "instagram": Platform("instagram", "Instagram", (
        "instagram.com", "www.instagram.com", "m.instagram.com"),
        ("instagram.com",), ("sessionid",)),
    "youtube": Platform("youtube", "YouTube", (
        "youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com", "youtu.be"),
        ("youtube.com",), ("SAPISID", "__Secure-1PAPISID", "__Secure-3PAPISID", "LOGIN_INFO")),
    "x": Platform("x", "X / Twitter", (
        "x.com", "www.x.com", "mobile.x.com", "twitter.com", "www.twitter.com",
        "m.twitter.com", "mobile.twitter.com", "t.co"),
        ("x.com", "twitter.com", "t.co"), ("auth_token",)),
    "xiaohongshu": Platform("xiaohongshu", "小红书", (
        "www.xiaohongshu.com", "xiaohongshu.com", "xhslink.com", "www.xhslink.com"),
        ("xiaohongshu.com",), ("web_session",)),
    "tiktok": Platform("tiktok", "TikTok", (
        "www.tiktok.com", "tiktok.com", "vm.tiktok.com", "vt.tiktok.com"),
        ("tiktok.com",), ("sessionid", "sessionid_ss")),
    "weibo": Platform("weibo", "微博", (
        "weibo.com", "www.weibo.com", "m.weibo.cn", "video.weibo.com"),
        ("weibo.com", "weibo.cn"), ("SUB",)),
    "ixigua": Platform("ixigua", "西瓜视频", (
        "www.ixigua.com", "ixigua.com", "m.ixigua.com"), ("ixigua.com",), ("sessionid",)),
    "pinterest": Platform("pinterest", "Pinterest", (
        "www.pinterest.com", "pinterest.com", "pin.it"), ("pinterest.com",), ("_pinterest_sess",)),
}

SHORT_HOSTS = frozenset(("b23.tv", "v.douyin.com", "t.co", "xhslink.com", "www.xhslink.com",
                         "vm.tiktok.com", "vt.tiktok.com", "pin.it"))


def is_short_link(url: str) -> bool:
    parsed = urlparse(url)
    return (parsed.hostname in SHORT_HOSTS or
            (parsed.hostname in {"www.tiktok.com", "tiktok.com"} and parsed.path.startswith("/t/")))


def _candidate_urls(text):
    text = re.sub(r"(https?)\\(?=://)", r"\1", text, flags=re.I)
    for match in re.finditer(r'https?://(?:(?!https?://)[^\s<>"“”。，；！？、【】（）])+', text, flags=re.I):
        yield match.group().rstrip(",）)]};、。")


def _site_for(parsed):
    if (parsed.scheme not in {"http", "https"} or not parsed.hostname or
            parsed.netloc.lower() != parsed.hostname):
        return None
    return next((p for p in PLATFORMS.values() if parsed.hostname in p.hosts), None)


def youtube_video_id(parsed) -> str | None:
    """Only single-video routes are accepted, never feeds or playlists."""
    if (parsed.hostname or "").lower() == "youtu.be":
        candidate = parsed.path.strip("/") if parsed.path.count("/") <= 2 else ""
    elif parsed.path.rstrip("/") == "/watch":
        values = parse_qs(parsed.query).get("v", [])
        candidate = values[0] if len(values) == 1 else ""
    else:
        match = re.fullmatch(r"/(?:shorts|embed|live)/([A-Za-z0-9_-]+)/?", parsed.path)
        candidate = match.group(1) if match else ""
    return candidate if re.fullmatch(r"[A-Za-z0-9_-]{11}", candidate) else None


def domain_matches(domain: str, roots: tuple[str, ...]) -> bool:
    domain = domain.lstrip(".").lower()
    return any(domain == root or domain.endswith("." + root) for root in roots)


def resolve_link(text: str) -> tuple[str, Platform]:
    # Douyin's copied text includes a URL surrounded by Chinese punctuation.
    # Text copied from a rendered share message can escape the scheme colon.
    for link in _candidate_urls(text):
        try:
            parsed = urlparse(link)
        except ValueError:
            continue
        site = _site_for(parsed)
        if site is None:
            continue
        if site.key == "douyin" and not is_short_link(link):
            video_id = (parse_qs(parsed.query).get("modal_id") or
                        parse_qs(parsed.query).get("vid") or [""])[0]
            match = re.fullmatch(r"/(?:share/)?(video|note|slides)/(\d+)/?", parsed.path)
            content_type = "video"
            if match:
                content_type, video_id = match.groups()
            if video_id.isdigit():
                link = f"https://www.douyin.com/{content_type}/{video_id}"
        elif site.key == "x" and parsed.hostname.lower() != "t.co":
            # The extractor supports X and Twitter, including /video/2 selectors.
            link = "https://x.com" + parsed.path
        elif site.key == "instagram":
            match = re.fullmatch(r"/(reel|reels|p|tv)/([A-Za-z0-9_-]+)/?", parsed.path)
            if match:
                kind, post_id = match.groups()
                kind = "reel" if kind == "reels" else kind
                link = f"https://www.instagram.com/{kind}/{post_id}/"
        elif site.key == "youtube":
            video_id = youtube_video_id(parsed)
            if video_id:
                link = "https://www.youtube.com/watch?" + urlencode({"v": video_id})
        return link, site
    raise ValueError("请粘贴支持的平台作品链接，也可粘贴带文字的分享内容。")


def normalize_url(text: str) -> str:
    return resolve_link(text)[0]


def download_link(text: str) -> tuple[str, Platform, str]:
    """Validate a post, not just a supported domain; return a tracking-free key."""
    url, site = resolve_link(text)
    parsed = urlparse(url)
    path = parsed.path.rstrip("/")
    host = parsed.hostname.lower()
    short = is_short_link(url)
    if short:
        prefix = r"(?:/[A-Za-z])?" if site.key == "xiaohongshu" else (
            "/t" if host in ("www.tiktok.com", "tiktok.com") else "")
        if not re.fullmatch(prefix + r"/[A-Za-z0-9_-]{3,}", path):
            raise ValueError("请复制完整的作品短链接。")
        return url, site, f"https://{host}{path}"
    valid = False
    if site.key == "bilibili":
        valid = bool(re.fullmatch(r"/video/(?:BV[0-9A-Za-z]+|av\d+)", path)
                     or re.fullmatch(r"/bangumi/play/ep\d+", path))
        host = "www.bilibili.com"
    elif site.key == "douyin":
        valid = bool(re.fullmatch(r"/(?:video|note|slides)/\d+", path))
        host = "www.douyin.com"
    elif site.key == "x":
        valid = bool(re.fullmatch(r"/[^/]+/status/\d+(?:/video/\d+)?", path))
        host = "x.com"
    elif site.key == "instagram":
        match = re.fullmatch(r"/(?:reel|p|tv)/([A-Za-z0-9_-]+)", path)
        valid = bool(match)
        if match:
            # The same Instagram shortcode can be shared as /p/ or /reel/.
            path = "/p/" + match.group(1)
        host = "www.instagram.com"
    elif site.key == "youtube":
        video_id = youtube_video_id(parsed)
        if not video_id:
            raise ValueError("请复制单条 YouTube 视频或 Shorts 链接，暂不支持频道或播放列表。")
        canonical = "https://www.youtube.com/watch?" + urlencode({"v": video_id})
        return canonical, site, canonical
    elif site.key == "xiaohongshu":
        note = re.fullmatch(r"/(?:explore|discovery/item)/([a-fA-F0-9]{24})", path)
        if note:
            canonical = f"https://www.xiaohongshu.com/explore/{note[1].lower()}"
            # Only the public share token may be needed during extraction.
            # Never use signed query strings in library keys or metadata.
            query = parse_qs(parsed.query)
            args = {k: query[k][0] for k in ("xsec_token", "xsec_source") if query.get(k)}
            return canonical + ("?" + urlencode(args) if args else ""), site, canonical
    elif site.key == "tiktok":
        if re.fullmatch(r"/(?:(?:@[\w.-]+|share)/video|embed)/[0-9]+", path):
            url = f"https://www.tiktok.com{path}"
            return url, site, "https://www.tiktok.com/share/video/" + path.split("/")[-1]
    elif site.key == "weibo":
        if host == "m.weibo.cn":
            valid = bool(re.fullmatch(r"/(?:status|detail)/[a-zA-Z0-9]+", path))
            path = path.replace("/status/", "/detail/")
        elif host == "video.weibo.com":
            fid = parse_qs(parsed.query).get("fid", [""])[0]
            if path == "/show" and re.fullmatch(r"\d+:(?:[\da-f]{32}|\d{16,})", fid):
                host, path, valid = "weibo.com", f"/tv/show/{fid}", True
        else:
            host = "weibo.com"
            valid = bool(re.fullmatch(r"/(?:\d+/[a-zA-Z0-9]+|tv/show/\d+:(?:[\da-f]{32}|\d{16,}))", path))
        url = f"https://{host}{path}"
    elif site.key == "ixigua":
        match = re.fullmatch(r"/(?:video/)?([0-9]{6,})", path)
        if match:
            canonical = f"https://www.ixigua.com/{match[1]}/"
            return canonical, site, canonical
    elif site.key == "pinterest":
        match = re.fullmatch(r"/pin/(?:[\w-]+--)?([0-9]+)", path)
        if match:
            canonical = f"https://www.pinterest.com/pin/{match[1]}/"
            return canonical, site, canonical
    if not valid:
        raise ValueError("这不是具体的视频或作品链接，请复制视频的分享链接。")
    canonical = f"https://{host}{path}"
    if site.key == "bilibili":
        pages = parse_qs(parsed.query).get("p")
        if pages and path.startswith("/video/"):
            if len(pages) != 1 or not re.fullmatch(r"[1-9][0-9]{0,4}", pages[0]):
                raise ValueError("请复制带有效分 P 序号的作品链接。")
            canonical += "?p=" + pages[0]
        url = canonical
    return url, site, canonical


def download_links(text: str) -> list[tuple[str, Platform, str]]:
    """Deduplicate a paste while keeping the first post's URL and extraction route."""
    posts = {}
    for candidate in _candidate_urls(text):
        try:
            post = download_link(candidate)
        except ValueError:
            continue
        url, site, key = post
        if site.key == "douyin" and not is_short_link(url):
            # Douyin shares one work ID across /note/, /slides/ and /video/.
            key = ("douyin", key.rsplit("/", 1)[-1])
        posts.setdefault(key, post)
    return list(posts.values())


def playlist_link(text: str) -> tuple[str, Platform, str] | None:
    """The only playlist entry point is explicit preview of one YouTube list."""
    links = iter(_candidate_urls(text))
    url = next(links, None)
    if not url or next(links, None):
        return None
    try:
        parsed = urlparse(url)
    except ValueError:
        return None
    site = _site_for(parsed)
    if (not site or site.key != "youtube" or parsed.hostname == "youtu.be" or
            parsed.path not in ("/playlist", "/playlist/") or parsed.params):
        return None
    query = parse_qs(parsed.query, keep_blank_values=True)
    lists = query.get("list", ())
    if "v" in query or len(lists) != 1 or not re.fullmatch(r"[A-Za-z0-9_-]{3,128}", lists[0]):
        return None
    canonical = "https://www.youtube.com/playlist?list=" + lists[0]
    return canonical, site, canonical


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def resolve_short_link(url: str) -> str:
    """Resolve public redirects without credentials, checking every target first."""
    url, site, _ = download_link(url)
    if not is_short_link(url):
        return url
    proxy = windows_system_proxy()
    handlers = [_NoRedirect()]
    if site.key == "douyin" and (proxy or (os.environ.get("VIDEO_DOWNLOADER_NATIVE_LIBS")
                                          and os.environ.get("VIDEO_DOWNLOADER_AUTO_PROXY") == "1")):
        handlers.append(ProxyHandler({}))
    elif proxy:
        handlers.append(ProxyHandler({"https": proxy}))
    opener = build_opener(*handlers)
    deadline = time.monotonic() + 9
    for _ in range(4):
        left = deadline - time.monotonic()
        if left <= 0:
            break
        url = urlparse(url)._replace(scheme="https", fragment="").geturl()
        req = Request(url, headers={"User-Agent": "Mozilla/5.0 (Linux; Android 13) AppleWebKit/537.36 "
                                    "(KHTML, like Gecko) Chrome/145.0.0.0 Mobile Safari/537.36"})
        try:
            with opener.open(req, timeout=min(5, left)):
                break
        except HTTPError as exc:
            with exc:
                if exc.code not in (301, 302, 303, 307, 308) or not exc.headers.get("Location"):
                    break
                target = urljoin(url, exc.headers["Location"])
        except (OSError, URLError):
            break
        if _site_for(urlparse(target)) != site:
            break
        candidate, detected, _ = download_link(target)
        if detected != site:
            break
        if not is_short_link(candidate):
            return candidate
        url = candidate
    raise ValueError(f"{site.label} 短链接未展开，请重试或粘贴完整作品网址。")
