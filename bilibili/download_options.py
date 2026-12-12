"""Shared selection and preview semantics for both download clients."""
import json
import re
import tempfile
from pathlib import Path
from urllib.parse import urlparse

from yt_dlp.networking import Request
from yt_dlp.networking.exceptions import RequestError

from media_export import export_image
from subtitle_export import subtitle_languages

QUALITIES = (0, 720, 1080, 1440, 2160)
ASSET_KINDS = ("all", "video", "cover", "images", "live", "music")


def image_indices(value):
    if not value:
        return ()
    if isinstance(value, (list, tuple)):
        value = ",".join(map(str, value))
    if not isinstance(value, str) or len(value) > 4096 or not re.fullmatch(
            r"[1-9][0-9]{0,4}(?:,[1-9][0-9]{0,4})*", value):
        raise ValueError("图片序号从 1 开始，多张请用英文逗号隔开。")
    return tuple(sorted(set(map(int, value.split(",")))))


def selector(mode, quality, high_fps):
    if quality not in QUALITIES:
        raise ValueError("请选择自动、720p、1080p、1440p 或 2160p。")
    sort = (["fps", "res"] if high_fps else ["res", "fps"]) + [
        "hdr:12", "vcodec", "channels", "acodec", "abr", "vbr"]
    if mode == "audio":
        return "bestaudio/best", sort
    return "bestvideo+bestaudio/best", sort


def resolution(fmt):
    edges = [int(fmt[k]) for k in ("width", "height") if str(fmt.get(k, "")).isdigit() and int(fmt[k]) > 0]
    return min(edges, default=0)


def limit_resolution(ydl, quality):
    # Keep the real yt-dlp merger and sorting logic. Filter both portrait and
    # landscape clips by their short edge, leaving the audio formats untouched.
    choose = ydl.format_selector

    def limited(context):
        formats = [fmt for fmt in context["formats"]
                   if fmt.get("vcodec") == "none" or 0 < resolution(fmt) <= quality]
        return choose({**context, "formats": formats})

    ydl.format_selector = limited


def _safe_web_url(raw):
    if isinstance(raw, str):
        try:
            parsed = urlparse(raw)
            if parsed.scheme in ("http", "https") and parsed.hostname and not parsed.username and not parsed.password:
                return raw
        except ValueError:
            pass
    return ""


def preview_data(info, identity):
    assets = info.get("_gallery_assets") or info.get("_douyin_gallery") or []
    live = {a.get("index") for a in assets if a.get("kind") == "live_photo"}
    images = [{"index": asset["index"], "url": _safe_web_url(asset["urls"][0]),
               "live": asset["index"] in live} for asset in assets if asset["kind"] == "image"]
    heights = set()
    for fmt in info.get("formats") or []:
        if fmt.get("vcodec") == "none" or fmt.get("has_drm"):
            continue
        if resolution(fmt):
            heights.add(resolution(fmt))
    return {**identity, "title": info.get("title"), "duration": info.get("duration"),
            "thumbnail": images[0]["url"] if images else _safe_web_url(info.get("thumbnail")),
            "images": images, "music": any(a["kind"] == "music" for a in assets),
            "heights": sorted(heights, reverse=True), "subtitles": subtitle_languages(info),
            "parts": info.get("_parts", [])}


def bilibili_parts(ydl, source):
    match = re.fullmatch(r"/video/(BV[0-9A-Za-z]+|av[0-9]+)/?", urlparse(source).path)
    if not match:
        return []
    video_id = match[1]
    param = "bvid=" + video_id if video_id.startswith("BV") else "aid=" + video_id[2:]
    try:
        with ydl.urlopen(Request("https://api.bilibili.com/x/player/pagelist?" + param,
                                 headers={"Referer": "https://www.bilibili.com/"})) as stream:
            data = json.loads(stream.read(1024 * 1024))
        pages = data.get("data") if isinstance(data, dict) and data.get("code") == 0 else []
        if isinstance(pages, list) and len(pages) > 1:
            return [{"index": p["page"], "title": str(p.get("part") or f"P{p['page']}"),
                     "url": f"https://www.bilibili.com/video/{video_id}?p={p['page']}"}
                    for p in pages if isinstance(p, dict) and type(p.get("page")) is int and p["page"] > 0]
    except (ValueError, RequestError, OSError):
        pass  # Optional anthology metadata must not displace a playable single part.
    return []


def download_cover(info, ydl, output, image_format):
    candidates = [info.get("thumbnail"), *(t.get("url") for t in reversed(info.get("thumbnails") or []))]
    urls = list(dict.fromkeys(filter(None, map(_safe_web_url, candidates))))
    if not urls:
        raise ValueError("平台没有提供可下载的封面。")
    limit = 32 * 1024 * 1024
    with tempfile.TemporaryDirectory(dir=output, prefix=".export-cover-") as temp:
        media = Path(temp) / "cover.part"
        for url in urls[:5]:
            try:
                with ydl.urlopen(Request(url)) as stream:
                    content = stream.read(limit + 1)
                    if not content or len(content) > limit:
                        continue
                    size = stream.headers.get("Content-Length")
                    if size and not stream.headers.get("Content-Encoding") and int(size) != len(content):
                        continue
                media.write_bytes(content)
                return export_image(media, output, image_format=image_format,
                                    title=str(info.get("title") or info.get("id") or "作品") + "_封面")
            except (ValueError, RequestError):
                continue
    raise ValueError("封面获取或图片校验失败，请稍后重试。")
