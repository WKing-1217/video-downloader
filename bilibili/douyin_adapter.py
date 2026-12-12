"""Compatibility adapter for public Douyin videos and photo/LivePhoto posts.

The mobile feed can return several posts. Only an exact requested ID is accepted.
Endpoint reference: https://github.com/ucmao/media-parser/blob/main/docs/parsers/douyin.md
Media conversion/format handling remain provided by the installed yt-dlp.
"""
from concurrent.futures import ThreadPoolExecutor
import json
import re
import subprocess
import time

from yt_dlp.extractor.tiktok import DouyinIE as UpstreamDouyinIE
from yt_dlp.utils import ExtractorError
from yt_dlp.networking import Request
from yt_dlp.networking.exceptions import CertificateVerifyError, TransportError
from douyin_gallery import gallery_info, gallery_proxies
from runtime_paths import tool

MOBILE_USER_AGENT = (
    "Mozilla/5.0 (Linux; Android 13; Pixel 7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/145.0.0.0 Mobile Safari/537.36"
)


def find_requested_video(data, video_id):
    if not isinstance(data, dict):
        return None
    for item in data.get("aweme_list") or data.get("aweme_details") or []:
        if isinstance(item, dict) and str(item.get("aweme_id")) == str(video_id):
            return item
    return None


def share_note_detail(webpage, video_id):
    """Return the exact note, {} for a retryable page shell, or None on failure."""
    marker = re.search(r'\bwindow\._ROUTER_DATA\s*=\s*', webpage or '')
    if not marker:
        return None
    try:
        data, _ = json.JSONDecoder().raw_decode(webpage, marker.end())
        page = data['loaderData']['note_(id)/page']
    except (ValueError, TypeError, KeyError):
        return None
    if not isinstance(page, dict) or str(page.get('itemId')) != video_id or data.get('errors'):
        return None
    if 'videoInfoRes' not in page:
        return {}
    info = page['videoInfoRes']
    if (not isinstance(info, dict) or info.get('status_code') != 0
            or not isinstance(info.get('item_list'), list)):
        return None
    for item in info['item_list']:
        if isinstance(item, dict) and str(item.get('aweme_id')) == video_id:
            risk = item.get('risk_infos') or {}
            if isinstance(risk, dict) and not risk.get('reflow_unplayable'):
                return item
    return None


def share_note_gallery(item, *, asset_kind="all", indices=()):
    # The share page can omit LivePhoto clips even for a mixed album. Only
    # accept the known still-image variant here. Never infer a clip from a cover.
    images = item.get('images')
    if not isinstance(images, list) or not images:
        return None
    photos = []
    for index, image in enumerate(images, 1):
        if (asset_kind == "music" or (indices and index not in indices)
                or (asset_kind == "cover" and index != (min(indices) if indices else 1))):
            photos.append(None)  # Keep platform indices for an explicit partial export.
            continue
        if (not isinstance(image, dict) or not str(image.get('uri')).startswith('tos-cn-i-')
                or (asset_kind not in ("images", "cover")
                    and (image.get('clip_type') == 3 or image.get('video') or image.get('video_play_addr')))):
            raise ExtractorError('分享页无法确认图文是否包含完整实况，请稍后重试。', expected=True)
        urls = image.get('url_list')
        if not isinstance(urls, list):
            return None
        urls = [url for url in urls if isinstance(url, str)
                and re.match(r'https://[\w.-]+\.douyinpic\.com/', url)]
        if not urls:
            return None
        photos.append(dict(uri=image['uri'], url_list=urls, width=image.get('width'), height=image.get('height')))

    music = (item.get('music') or {}) if asset_kind in ("all", "music") else {}
    if not isinstance(music, dict):
        return None
    # Some notes use video.play_addr.uri for the MP3, while url_list points
    # at a video player. Keep the declared duration for full export validation.
    if music.get('play_url'):
        play_url = music['play_url']
        urls = play_url.get('url_list') if isinstance(play_url, dict) else [play_url]
        if not isinstance(urls, list):
            return None
        urls = [url for url in urls if isinstance(url, str)
                and re.match(r'https://[\w.-]+\.douyinstatic\.com/', url)]
        if not urls:
            return None
        music = dict(music, play_url={'url_list': urls})
    elif music.get('duration') and not music.get('offline_desc'):
        video = item.get('video')
        address = video.get('play_addr') if isinstance(video, dict) else None
        uri = address.get('uri') if isinstance(address, dict) else None
        if isinstance(uri, str) and re.fullmatch(
                r'https://[\w.-]+\.douyinstatic\.com/obj/ies-music/\d+\.mp3(?:\?[^#]*)?', uri):
            music = dict(music, play_url={'url_list': [uri]})
    return gallery_info(dict(aweme_id=item['aweme_id'], desc=item.get('desc'), images=photos, music=music,
                             author=item.get('author'), create_time=item.get('create_time')),
                        asset_kind=asset_kind, indices=indices)


def probe_audio(fmt, duration):
    """Inspect one representative media URL per video codec, without saving it."""
    try:
        command = [tool("ffprobe"), "-v", "error", "-rw_timeout", "6000000",
                   "-user_agent", MOBILE_USER_AGENT,
                   "-show_entries", "format=duration:stream=codec_type,codec_name,bit_rate,sample_rate,channels",
                   "-of", "json", fmt["url"]]
        run = subprocess.run(command, capture_output=True, encoding="utf-8", errors="replace",
                             timeout=10, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if run.returncode:
            return None
        data = json.loads(run.stdout)
        if abs(float(data.get("format", {}).get("duration", 0)) - duration) > max(2, duration * 0.01):
            return None
        audio = next(s for s in data.get("streams", []) if s.get("codec_type") == "audio")
        if int(audio.get("bit_rate") or 0) <= 0:
            return None
        return {"format": fmt, "codec": audio.get("codec_name"),
                "bitrate": int(audio["bit_rate"]), "channels": int(audio.get("channels") or 0),
                "sample_rate": int(audio.get("sample_rate") or 0)}
    except (OSError, ValueError, KeyError, StopIteration, subprocess.TimeoutExpired):
        return None


def is_download_variant(fmt):
    identifier = fmt.get("format_id") or ""
    note = fmt.get("format_note") or ""
    return identifier == "download" or identifier.startswith("download_addr") or note.startswith("Download video")


def prefer_playback_formats(info):
    """Use the playback rendition when it carries both video and audio."""
    formats = info.get("formats") or []
    playback = [fmt for fmt in formats if fmt.get("url") and not is_download_variant(fmt)
                and fmt.get("vcodec") != "bytevc2"]
    if (any(fmt.get("vcodec") != "none" for fmt in playback)
            and any(fmt.get("acodec") != "none" for fmt in playback)):
        # A download rendition can append an outro. Its larger dimensions do
        # not make it a better match for the post's declared playback duration.
        info["formats"] = playback


def add_stream_choices(info, probes):
    """Offer explicit stream selections when HD containers have worse audio.

The source URLs are muxed files. The format notes declare stream extraction;
FFmpegMerger maps only the chosen video track and chosen audio track, with copy.
"""
    probes = [p for p in probes if p]
    if len(probes) < 2 or len({p["codec"] for p in probes}) != 1:
        return False
    best = max(probes, key=lambda p: (p["channels"], p["bitrate"], p["sample_rate"]))
    if all(p["channels"] == best["channels"] and p["bitrate"] >= best["bitrate"] * 0.9 for p in probes):
        return False
    video_views = []
    for fmt in info["formats"]:
        if is_download_variant(fmt):
            continue  # Download variants can contain an extra logo/outro segment.
        view = dict(fmt, format_id=fmt["format_id"] + "-video", acodec="none",
                    format_note="最佳画面候选，合并时仅提取视频轨")
        view.pop("abr", None)
        view.pop("audio_channels", None)
        video_views.append(view)
    if not video_views:
        return False
    audio_view = dict(best["format"], format_id=best["format"]["format_id"] + "-audio",
                      vcodec="none", acodec=best["codec"], ext="mp4",
                      abr=best["bitrate"] / 1000, tbr=best["bitrate"] / 1000,
                      audio_channels=best["channels"], asr=best["sample_rate"],
                      format_note="最佳音质候选，合并时仅提取音频轨")
    for key in ("width", "height", "fps", "vbr", "resolution"):
        audio_view.pop(key, None)
    info["formats"].extend([*video_views, audio_view])
    return True


class DouyinIE(UpstreamDouyinIE):
    # Keeping the upstream class key replaces just Douyin in YoutubeDL's registry.
    _VALID_URL = r"https?://(?:www\.)?douyin\.com/(?:video|note|slides)/(?P<id>\d+)"
    asset_kind = "all"
    gallery_indices = ()
    metadata_only = False

    def _gallery(self, video_id):
        # This is the slides endpoint used by Douyin's own mobile share page.
        # aweme_ids must be a JSON array of numbers, NOT an array of strings:
        # the latter returns no detail. Do not use the unrelated feed entries.
        proxies = gallery_proxies()
        if proxies:
            self.to_screen("图文和配乐使用本机直连访问。")
        for aid in ("6383", "1128"):
            data = self._download_json(
                Request("https://www.iesdouyin.com/web/api/v2/aweme/slidesinfo/", proxies=proxies), video_id,
                note="正在读取抖音图文与实况信息", fatal=False,
                query={"aweme_ids": f"[{video_id}]", "aid": aid, "request_source": "200"},
                headers={"User-Agent": MOBILE_USER_AGENT,
                         "Referer": f"https://www.iesdouyin.com/share/note/{video_id}/"})
            detail = find_requested_video(data, video_id)
            if detail:
                result = gallery_info(detail, asset_kind=self.asset_kind, indices=self.gallery_indices)
                if result:
                    return result
        return None

    def _share_gallery(self, video_id):
        url = f'https://www.iesdouyin.com/share/note/{video_id}/'
        proxies = gallery_proxies()
        # The mobile site sometimes returns a shell with just the item ID.
        # fatal=False masks both blocked requests and interrupted reads as False.
        # Retry one confirmed transport failure, never an access or certificate failure.
        retried_transport = False
        for attempt in range(5):
            if attempt:
                time.sleep(0.25 * attempt)
            try:
                html = self._download_webpage(
                    Request(url, proxies=proxies), video_id, fatal=True,
                    note='正在从抖音分享页读取图文与配乐', headers={'User-Agent': MOBILE_USER_AGENT})
            except (ExtractorError, TransportError) as exc:
                error = exc.cause if isinstance(exc, ExtractorError) else exc
                if (retried_transport or not isinstance(error, TransportError)
                        or isinstance(error, CertificateVerifyError)):
                    raise
                retried_transport = True
                continue
            item = share_note_detail(html, video_id)
            if item is None:
                break
            if item:
                return share_note_gallery(item, asset_kind=self.asset_kind, indices=self.gallery_indices)
        return None

    def _real_extract(self, url):
        video_id = self._match_id(url)
        if "/note/" in url or "/slides/" in url:
            gallery = self._gallery(video_id) or self._share_gallery(video_id)
            if gallery:
                return gallery
            raise ExtractorError("抖音暂未返回这条图文的完整信息，请稍后重试，或点「登录」确认作品可见。", expected=True)
        for host in ("api5-normal-c-hl.amemv.com", "aweme.snssdk.com"):
            data = self._download_json(
                f"https://{host}/aweme/v1/feed/", video_id,
                note="正在读取抖音公开视频信息", fatal=False,
                query={"aweme_id": video_id, "aid": "1128"},
                headers={"User-Agent": MOBILE_USER_AGENT})
            detail = find_requested_video(data, video_id)
            if detail:
                gallery = gallery_info(detail, asset_kind=self.asset_kind, indices=self.gallery_indices)
                if gallery:
                    return gallery
            if detail and detail.get("video"):
                info = self._parse_aweme_video_app(detail)
                if info.get("formats"):
                    if self.metadata_only:
                        return info
                    # AVC and HEVC versions of the same post can have different
                    # audio bitrates. Compare one full-length candidate per codec.
                    candidates = {}
                    for fmt in info["formats"]:
                        if is_download_variant(fmt):
                            continue
                        codec = fmt.get("vcodec")
                        rank = (min(fmt.get("width") or 0, fmt.get("height") or 0), fmt.get("tbr") or 0)
                        old = candidates.get(codec)
                        if old is None or rank > old[0]:
                            candidates[codec] = (rank, fmt)
                    if len(candidates) > 1:
                        self.to_screen("正在比较高清版本中的音质…")
                        with ThreadPoolExecutor(max_workers=3) as pool:
                            probes = list(pool.map(lambda fmt: probe_audio(fmt, info["duration"]),
                                                   [entry[1] for entry in candidates.values()]))
                        if add_stream_choices(info, probes):
                            self.to_screen("已分别选择最佳画面和最佳音频，将无损合并。")
                    return info
        gallery = self._gallery(video_id)
        if gallery:
            return gallery
        # Fall back to the normal authenticated extractor when public data is absent.
        return super()._real_extract(url)
