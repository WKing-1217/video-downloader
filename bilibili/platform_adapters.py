"""Translate supported yt-dlp metadata into explicit video or photo selections."""
from itertools import islice
import re
from urllib.parse import parse_qs, urlparse

from yt_dlp.extractor.instagram import InstagramIE as UpstreamInstagramIE
from yt_dlp.utils import ExtractorError

from platform_links import PLATFORMS, domain_matches, youtube_video_id


PLAYLIST_LIMIT = 100


def youtube_playlist_preview(info, source):
    playlist_id = parse_qs(urlparse(source).query)["list"][0]
    if (not info or info.get("_type") != "playlist" or info.get("availability") not in (None, "public")
            or info.get("id") not in (None, playlist_id)):
        raise ValueError("未读取到指定的公开 YouTube 播放列表。")
    seen = set()
    parts = []
    for index, entry in enumerate(islice(info.get("entries") or (), PLAYLIST_LIMIT), 1):
        if (not isinstance(entry, dict) or entry.get("availability") not in (None, "public")
                or entry.get("ie_key") not in (None, "Youtube")
                or entry.get("live_status") in ("is_live", "is_upcoming", "post_live")
                or entry.get("is_live") or entry.get("is_private")):
            continue
        # Anonymous flat results commonly omit public badges. Require a real
        # channel and runtime in that case, not just a private/deleted placeholder.
        if entry.get("availability") is None and not (
                (entry.get("channel") or entry.get("uploader") or entry.get("channel_id"))
                and isinstance(entry.get("duration"), (int, float)) and entry["duration"] > 0):
            continue
        title = str(entry.get("title") or "").strip()
        video_id = entry.get("id")
        if (not title or title.strip("[]").lower() in {"private video", "deleted video", "unavailable video",
                                                       "私享视频", "已删除的视频", "不公开视频"}
                or not isinstance(video_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id)
                or video_id in seen):
            continue
        if entry.get("url"):
            try:
                parsed = urlparse(entry["url"])
            except (ValueError, TypeError, AttributeError):
                continue
            if (parsed.scheme not in ("https", "http") or parsed.netloc.lower() not in PLATFORMS["youtube"].hosts
                    or youtube_video_id(parsed) != video_id):
                continue
        seen.add(video_id)
        parts.append({"index": index, "title": title, "url": "https://www.youtube.com/watch?v=" + video_id})
    if not parts:
        raise ValueError("播放列表前 100 项没有可识别的公开视频，请确认列表公开或粘贴单条视频链接。")
    return {"platform": "youtube", "id": playlist_id, "source_url": source,
            "title": info.get("title") or "YouTube 播放列表", "author": info.get("uploader") or "",
            "parts": parts, "playlist_limit": PLAYLIST_LIMIT,
            "heights": [], "subtitles": [], "images": [], "music": False}


def _instagram_photo(item, index):
    # Only the platform's image media type is accepted. A video without
    # playable streams can have the same set of image candidates as a photo.
    if (not isinstance(item, dict) or type(item.get("media_type")) is not int or item["media_type"] != 1
            or item.get("video_versions")
            or item.get("video_dash_manifest") or item.get("is_video") or item.get("video_duration")):
        raise ExtractorError("Instagram 多图导出仅支持纯图片帖子，无法把视频封面当作原图保存。", expected=True)
    candidates = []
    versions = item.get("image_versions2")
    options = versions.get("candidates") if isinstance(versions, dict) else None
    for photo in options if isinstance(options, list) else ():
        if not isinstance(photo, dict):
            continue
        url, width, height = photo.get("url"), photo.get("width"), photo.get("height")
        if not isinstance(url, str) or type(width) is not int or type(height) is not int or min(width, height) <= 0:
            continue
        try:
            parsed = urlparse(url)
        except ValueError:
            continue
        if (parsed.scheme == "https" and parsed.hostname and parsed.netloc.lower() == parsed.hostname
                and domain_matches(parsed.hostname, ("cdninstagram.com", "fbcdn.net"))):
            candidates.append((width, height, url))
    if not candidates:
        raise ExtractorError(f"Instagram 未提供第 {index} 张图片的有效地址，无法完整保存。", expected=True)
    width, height, _ = max(candidates, key=lambda c: c[0] * c[1])
    return {"kind": "image", "index": index, "name": f"{index:03d}_图片", "platform": "instagram",
            "width": width, "height": height,
            "urls": list(dict.fromkeys(url for w, h, url in candidates if (w, h) == (width, height)))}


class InstagramIE(UpstreamInstagramIE):
    """Preserve explicit photo metadata before yt-dlp reduces it to thumbnails."""
    def _real_extract(self, url):
        info = super()._real_extract(url)
        if info.get("_gallery_assets"):
            shortcode = self._match_id(url)
            if info.get("id") and info["id"] != shortcode:
                raise ExtractorError("Instagram 返回的图片与请求的帖子不匹配，请重新复制链接。", expected=True)
            info["id"] = shortcode
        return info

    def _extract_product(self, product_info, video_id=None, get_comments=True):
        info = super()._extract_product(product_info, video_id=video_id, get_comments=get_comments)
        product = product_info[0] if isinstance(product_info, list) else product_info
        if product.get("media_type") == 8 or product.get("carousel_media") is not None:
            photos = product.get("carousel_media")
            if (not isinstance(photos, list) or not photos
                    or product.get("carousel_media_count") not in (None, len(photos))):
                raise ExtractorError("Instagram 返回的多图数量不完整，请稍后重试。", expected=True)
        elif product.get("media_type") == 1:
            photos = [product]
        else:
            return info
        assets = [_instagram_photo(item, index) for index, item in enumerate(photos, 1)]
        return {**info, "_type": "playlist", "entries": [], "_gallery_assets": assets,
                "title": info.get("description") or info.get("title") or "Instagram 图片",
                "image_count": len(assets)}
