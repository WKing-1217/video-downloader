"""Download supported single videos and export verified media; emit JSON lines."""
from __future__ import annotations

import argparse
from datetime import datetime
import json
import hashlib
import math
from pathlib import Path
import re
import sys

import yt_dlp
from browser_accounts import cookie_summary, scan_accounts, select_account, session_cookie_jar
from platform_links import PLATFORMS, normalize_url, download_link, is_short_link, resolve_short_link, playlist_link
from platform_adapters import InstagramIE, PLAYLIST_LIMIT, youtube_playlist_preview
from network_settings import windows_system_proxy
from parallel_http import AcceleratedYoutubeDL
from bilibili_adapter import BiliBiliIE
from douyin_adapter import DouyinIE, prefer_playback_formats
from douyin_gallery import AssetRefreshNeeded, download_gallery, refreshed_gallery
from download_options import (ASSET_KINDS, QUALITIES, bilibili_parts, download_cover, image_indices,
                              limit_resolution, preview_data, selector)
from subtitle_export import SUBTITLE_FORMATS, publish_subtitle, read_subtitle
from runtime_paths import configure_tools, output_dir, tool, js_runtime_options
from media_export import (AUDIO_BITRATES, AUDIO_FORMATS, EXPORT_IMAGE_FORMATS, VIDEO_FORMATS, extract_audio,
                          export_video, probe_media, require_tools, validate_options,
                          verify_audio, verify_video)

ROOT = Path(__file__).resolve().parent
configure_tools()
OUTPUT = output_dir()
OPTIONAL_DURATION_SITES = {"instagram", "xiaohongshu", "weibo", "ixigua", "tiktok", "pinterest"}


def emit(event: str, **data):
    if event in {"log", "error"} and "message" in data:
        # Signed share/CDN queries are needed for a transfer, never for diagnostics.
        data["message"] = re.sub(r'(https?://[^\s?#]+)[?#][^\s]+', r'\1', str(data["message"]))
    print(json.dumps({"event": event, **data}, ensure_ascii=False), flush=True)


def verify_media(path: Path, expected: float, probe: dict | None = None, *, require_audio=True) -> dict:
    return verify_video(path, expected, probe, require_audio=require_audio)


def instagram_access_error(message: str) -> str | None:
    """Explain Instagram's access gates without claiming the post is deleted."""
    message = message.lower().replace("\u2019", "'")
    if any(reason in message for reason in (
            "not available to everyone", "isn't available to everyone", "certain audiences",
            "restricted video", "age-restricted", "age restricted", "inappropriate for some audiences")):
        return ("Instagram 限制了这条视频的访问。请在「设置 → 账号与登录」选择 Instagram，"
                "打开网页登录，确认登录后能播放这条视频，再返回重试。登录后仍不可见的视频无法下载。")
    if any(reason in message for reason in ("login", "log in", "sign in", "authenticate", "private", "cookies")):
        return ("Instagram 要求登录或验证。请在「设置 → 账号与登录」选择 Instagram，"
                "打开网页登录，确认这条视频可以播放后再重试。")
    return None


class Logger:
    def debug(self, message):
        if not message.startswith("[debug]"):
            emit("log", message=message)

    def warning(self, message):
        emit("log", message=message)

    def error(self, message):
        emit("log", message=message)


def media_candidates(prepared):
    path = Path(prepared)
    return list(dict.fromkeys([path, *(path.with_suffix(ext) for ext in
                                      (".mp4", ".mkv", ".webm", ".mov", ".m4a", ".mp3", ".opus", ".ogg", ".aac", ".flv"))]))


def preserve_incomplete(path):
    """Retire a bad worker input so a retry fetches fresh bytes."""
    path = Path(path)
    if not path.is_file():
        return
    backup = path.parent / "未通过校验"
    backup.mkdir(exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    destination = backup / f"{path.stem} [{stamp}]{path.suffix}"
    path.replace(destination)
    receipt = path.with_suffix(path.suffix + ".info.json")
    if receipt.is_file():
        receipt.replace(destination.with_suffix(destination.suffix + ".info.json"))
    emit("log", message="发现旧文件不完整，已保留到「未通过校验」文件夹，正在重新下载。")


def quarantine_incomplete(info, ydl, expected, directory=None, *, kind="video", require_audio=True):
    """A failed final file must not make every retry reuse the same bad media."""
    prepared = ydl.prepare_filename(info)
    if directory is not None:
        prepared = Path(directory) / Path(prepared).name
    for path in media_candidates(prepared):
        if not path.is_file():
            continue
        try:
            if kind == "audio":
                verify_audio(path, expected)
            else:
                verify_media(path, expected, require_audio=require_audio)
        except ValueError:
            preserve_incomplete(path)


def download(url: str, cookie_file: str | None = None, *, auto_cookies=True, browser_source=None,
             session_cookies=None, user_agent=None, mode="video", video_format="mp4", image_format="png",
             audio_bitrate=192, quality=0, high_fps=False, audio_format="mp3", asset_kind="all",
             gallery_indices="", inspect_post=False, subtitle="off", subtitle_lang="auto") -> dict:
    validate_options(mode, video_format, image_format, audio_bitrate, audio_format)
    if asset_kind not in ASSET_KINDS or subtitle not in SUBTITLE_FORMATS:
        raise ValueError("请选择支持的下载内容和字幕格式。")
    if inspect_post:
        mode, asset_kind, gallery_indices = "video", "all", ""
    if mode == "audio" and asset_kind not in ("all", "music"):
        raise ValueError("提取音频时请选择完整音轨或配乐。")
    if asset_kind == "music":
        mode = "audio"
    indices = image_indices(gallery_indices)
    if mode == "audio" and indices:
        raise ValueError("提取音频时请取消图片序号。")
    playlist = playlist_link(url) if inspect_post else None
    url, platform, source_key = playlist or download_link(url)
    if playlist:
        # Only list what YouTube exposes to a signed-out visitor. No account
        # scan, browser snapshot or saved session participates in this preview.
        cookie_file, auto_cookies, session_cookies, user_agent = None, False, None, None
    emit("platform", platform=platform.key, label=platform.label)
    if not inspect_post:
        require_tools()
    if is_short_link(url):
        emit("stage", message=f"正在展开{platform.label}分享短链接…")
        url, platform, source_key = download_link(resolve_short_link(url))
    if cookie_file and not Path(cookie_file).is_file():
        raise ValueError("选择的 Cookie 文件不存在。")
    # Existing interrupted default transfers keep their paths. Different
    # export settings can be queued concurrently without sharing worker inputs.
    selection = (video_format, image_format, audio_bitrate, quality, high_fps, audio_format,
                 asset_kind, indices, subtitle, subtitle_lang)
    defaults = ("mp4", "png", 192, 0, False, "mp3", "all", (), "off", "auto")
    cache_key = source_key + "|" + mode + ("" if selection == defaults else json.dumps(selection))
    temporary = OUTPUT / ".downloads" / hashlib.sha256(cache_key.encode()).hexdigest()[:20]
    final_paths = []
    last_progress = [0.0]
    selection_format, sort = selector(mode, quality, high_fps)
    audio_name = "原始音轨" if audio_format == "original" else audio_format.upper()

    def progress(data):
        import time
        now = time.monotonic()
        if data["status"] == "downloading" and now - last_progress[0] >= 0.25:
            last_progress[0] = now
            emit("progress", downloaded=data.get("downloaded_bytes", 0),
                 total=data.get("total_bytes") or data.get("total_bytes_estimate"),
                 speed=data.get("speed"), eta=data.get("eta"), filename=Path(data.get("filename", "")).name)
        elif data["status"] == "finished":
            emit("stage", message=f"音轨下载完成，正在提取 {audio_name}…" if mode == "audio" else "分轨下载完成，正在合并与校验…")

    def postprocess(data):
        if data["status"] == "started":
            emit("stage", message="正在处理音轨…" if mode == "audio" else "正在合并画面与声音…")
        if data["status"] == "finished":
            path = data.get("info_dict", {}).get("filepath")
            if path:
                final_paths.append(path)

    options = {
        "format": selection_format, "format_sort": sort, "format_sort_force": bool(high_fps or quality),
        "outtmpl": "%(title).100B [%(id)s] [%(format_id)s].%(ext)s",
        "paths": {"home": str(temporary), "temp": str(temporary)},
        "merge_output_format": "mp4/mkv",
        "noplaylist": True, "windowsfilenames": True,
        "continuedl": True, "retries": 8, "fragment_retries": 8,
        "concurrent_fragment_downloads": 8, "noprogress": True,
        "socket_timeout": 30, "quiet": True, "no_warnings": False,
        "logger": Logger(), "progress_hooks": [progress], "postprocessor_hooks": [postprocess],
        "writeinfojson": False, "writethumbnail": False,
        "writesubtitles": subtitle != "off" or inspect_post,
        "writeautomaticsub": subtitle != "off" or inspect_post,
        "ignore_no_formats_error": inspect_post or asset_kind == "cover",
    }
    if playlist:
        options.update(noplaylist=False, extract_flat=True, playlist_items=f"1:{PLAYLIST_LIMIT}",
                       writesubtitles=False, writeautomaticsub=False)
    elif platform.key == "youtube":
        options["js_runtimes"] = js_runtime_options()
        if not options["js_runtimes"]:
            raise ValueError("缺少 YouTube 解析运行环境，请安装包含完整组件的新版软件。")
    if tool("ffmpeg") != "ffmpeg":
        options["ffmpeg_location"] = tool("ffmpeg")
    proxy = windows_system_proxy()
    if proxy:
        options["proxy"] = proxy
        emit("log", message="已自动使用 Windows 系统代理。")
    if cookie_file:
        options["cookiefile"] = cookie_file
    if user_agent:
        options["http_headers"] = {"User-Agent": user_agent}
    jar, chosen = None, None
    web_jar = session_cookie_jar(session_cookies, platform.key) if session_cookies else None
    if web_jar and cookie_summary(web_jar)[platform.key]["login_found"] and not cookie_file:
        jar = web_jar
        emit("login_source", message="正在使用程序内网页登录状态")
    elif auto_cookies and not cookie_file:
        emit("stage", message=f"正在读取本机浏览器中的 {platform.label} 登录信息…")
        report, jars = scan_accounts(platform.key, browser_source,
                                     lambda message: emit("stage", message=message))
        jar, chosen = select_account(platform.key, report, jars)
        emit("accounts", sources=report, selected=chosen["label"] if chosen else None,
             platform=platform.key)
        if chosen:
            emit("log", message=f"本次使用 {chosen['label']} 的 {platform.label} 站点信息。")
        else:
            emit("log", message="未读取到可用的浏览器登录信息，尝试公开访问；可点击「扫描登录状态」查看原因。")
        if web_jar and (not chosen or not chosen["sites"][platform.key]["login_found"]):
            jar = web_jar
            emit("login_source", message="正在使用程序内的网页访问状态")
    elif web_jar and not cookie_file:
        jar = web_jar
        emit("login_source", message="正在使用程序内的网页访问状态")
    if inspect_post:
        emit("stage", message="正在读取公开播放列表…" if playlist else f"正在预览 {platform.label} 作品…")
    else:
        emit("stage", message=f"正在解析 {platform.label}，自动选择最高可用音质…" if mode == "audio" else
             f"正在解析 {platform.label}，自动选择最高可用画质和音质…")
    with AcceleratedYoutubeDL(options) as ydl:
        if quality and mode == "video" and not inspect_post and asset_kind in ("all", "video"):
            limit_resolution(ydl, quality)
        if platform.key == "bilibili":
            ydl.add_info_extractor(BiliBiliIE())
        if platform.key == "instagram":
            ydl.add_info_extractor(InstagramIE())
        if platform.key == "douyin":
            extractor = DouyinIE()
            extractor.metadata_only = inspect_post or asset_kind == "cover"
            if not inspect_post:
                extractor.asset_kind = "music" if mode == "audio" else asset_kind
                extractor.gallery_indices = indices
            ydl.add_info_extractor(extractor)
        if jar is not None:
            for cookie in jar:
                ydl.cookiejar.set_cookie(cookie)
        try:
            raw = platform.key in ("douyin", "instagram")
            info = ydl.extract_info(url, download=False, process=not raw)
            if playlist:
                preview = youtube_playlist_preview(info, source_key)
                emit("preview", **preview)
                return preview
            if info and raw and "_douyin_gallery" not in info and "_gallery_assets" not in info:
                if platform.key == "douyin":
                    prefer_playback_formats(info)
                info = ydl.process_ie_result(info, download=False)
        except yt_dlp.utils.DownloadError as exc:
            message = str(exc).lower()
            if playlist:
                raise ValueError("无法预览 YouTube 播放列表，请确认列表对外公开、网络可用，或粘贴单条视频链接。") from exc
            if quality and "requested format is not available" in message:
                raise ValueError(f"没有可确认的 {quality}p 及以下画质，请选择自动或提高画质上限。") from exc
            if platform.key == "bilibili" and any(status in message for status in
                                                   ("http error 412", "http 412", "status code 412")):
                raise ValueError("Bilibili 暂时拒绝访问（HTTP 412）。请稍后重试，或点「网页登录」打开该视频、完成验证后再试。") from exc
            if platform.key == "douyin" and ("Fresh cookies" in str(exc) or "cookies" in str(exc).lower()):
                raise ValueError("抖音需要有效的网页访问状态。请点「网页登录」打开这条视频并完成验证，返回后重新下载。") from exc
            if platform.key == "x":
                if any(word in message for word in ("timed out", "timeout", "connect", "network")):
                    raise ValueError("连接 X 失败，请确认本机网络能够打开 x.com，然后重新下载。") from exc
                if any(word in message for word in ("login", "authenticate", "sign in", "unauthorized")):
                    raise ValueError("X 要求有效登录，请点击「网页登录」完成登录后重试。") from exc
            if platform.key == "instagram":
                access_error = instagram_access_error(message)
                if access_error:
                    raise ValueError(access_error) from exc
            if platform.key in OPTIONAL_DURATION_SITES | {"youtube"}:
                if "no video formats" in message or "no formats found" in message:
                    raise ValueError(f"{platform.label} 未返回可下载的视频，请确认这是一条可访问的视频作品。") from exc
                if any(word in message for word in ("login", "log in", "sign in", "authenticate", "private", "cookies")):
                    raise ValueError(f"{platform.label} 要求登录或验证，请通过「网页登录」完成后重试。") from exc
                if any(word in message for word in ("timed out", "timeout", "connect", "network")):
                    raise ValueError(f"连接 {platform.label} 失败，请确认系统代理和网络能够打开该链接后重试。") from exc
            raise
        if info and info.get("_type") in {"playlist", "multi_video"} and platform.key == "x":
            entries = [entry for entry in info.get("entries", []) if entry]
            if entries:
                info = entries[0]
                emit("log", message="这条帖子包含多个视频，当前下载第一个；可粘贴带 /video/2 等序号的链接选择其他视频。")
        gallery = bool(info and (("_douyin_gallery" in info and platform.key == "douyin")
                                or ("_gallery_assets" in info and platform.key == "instagram")))
        if not info or (not gallery and info.get("_type") in {"playlist", "multi_video"}):
            raise ValueError("请提供单个视频链接。")
        identity = {"platform": platform.key, "id": str(info.get("id") or ""),
                    "author": info.get("uploader") or info.get("channel") or info.get("uploader_id") or "",
                    "source_url": source_key, "timestamp": info.get("timestamp")}
        if inspect_post:
            preview = preview_data(info, identity)
            if platform.key == "bilibili":
                preview["parts"] = bilibili_parts(ydl, source_key)
            emit("preview", **preview)
            return preview
        if subtitle != "off" and (gallery or asset_kind == "cover"):
            raise ValueError("图文和封面不提供字幕，请关闭字幕导出。")
        if gallery:
            def export_album(album):
                return download_gallery(album, ydl, OUTPUT, emit, probe_media, mode=mode, identity=identity,
                                        video_format=video_format, image_format=image_format, audio_bitrate=audio_bitrate,
                                        source_key=source_key, asset_kind=asset_kind, gallery_indices=indices,
                                        audio_format=audio_format)

            try:
                return export_album(info)
            except AssetRefreshNeeded:
                if platform.key != "douyin":
                    raise
            emit("stage", message="素材暂未取到，正在刷新抖音作品信息并重试一次…")
            fresh = ydl.extract_info(url, download=False, process=False)
            return export_album(refreshed_gallery(info, fresh))
        if indices or asset_kind in ("images", "live"):
            raise ValueError("所选作品不包含可单独保存的图文图片或实况。")
        if asset_kind == "cover":
            emit("metadata", **identity, title=info.get("title"), content_type="image")
            OUTPUT.mkdir(parents=True, exist_ok=True)
            result = download_cover(info, ydl, OUTPUT, image_format)
            result.update(identity, title=info.get("title"), source_key=source_key, content_type="image")
            emit("complete", **result)
            return result
        if subtitle != "off":
            emit("stage", message="正在读取平台字幕…")
            subtitle_lang, subtitle_text = read_subtitle(ydl, info, subtitle, subtitle_lang)
            # We publish a single chosen track next to the verified export.
            # yt-dlp must not also write its default track to the worker cache.
            if hasattr(ydl, "params"):
                ydl.params.update(writesubtitles=False, writeautomaticsub=False)
        expected = float(info.get("duration") or 0)
        # Some public pages can provide complete media but omit duration.
        # Keep transport completion and full decoding mandatory; derive the
        # export reference from the downloaded source instead of rejecting it.
        unknown_duration = platform.key in OPTIONAL_DURATION_SITES and expected == 0
        if not math.isfinite(expected) or expected < 0 or (not expected and not unknown_duration):
            raise ValueError("无法获取完整时长，请检查视频链接或重新扫描浏览器登录状态。")
        if info.get("is_live"):
            raise ValueError("当前仅支持已经发布的完整视频，暂不支持直播。")
        silent = (platform.key in OPTIONAL_DURATION_SITES and info.get("acodec") == "none"
                  and not any(f.get("acodec") not in (None, "none") for f in info.get("formats", [])))
        if silent:
            if mode == "audio":
                raise ValueError(f"{platform.label} 当前提供的视频流没有音轨，无法提取 {audio_name}。可尝试登录后重试。")
            emit("log", message=f"{platform.label} 当前提供的视频流没有音轨，将保存无声视频。")
        temporary.mkdir(parents=True, exist_ok=True)
        if not unknown_duration:
            quarantine_incomplete(info, ydl, expected, kind=mode, require_audio=not silent)
        else:
            # Unknown-length sources must be freshly transferred, never reused
            # from an interrupted attempt merely because a filename exists.
            for candidate in media_candidates(ydl.prepare_filename(info)):
                if candidate.is_file():
                    preserve_incomplete(candidate)
        emit("metadata", **identity, title=info.get("title"), duration=expected,
             height=info.get("height"), formats=[{
                 "id": f.get("format_id"), "height": f.get("height"), "abr": f.get("abr"),
                 "vcodec": f.get("vcodec"), "acodec": f.get("acodec")
             } for f in info.get("requested_formats", [])])
        # Reuse the resolved metadata so selection and the downloaded media are identical.
        existing = next((candidate for candidate in media_candidates(ydl.prepare_filename(info))
                         if candidate.is_file()), None)
        if existing:
            if mode == "audio":
                verify_audio(existing, expected)
            path = existing
            emit("log", message="已找到同画质、同音质的完整文件，正在复用并重新校验。")
        else:
            ydl.process_info(info)
        candidates = [info.get("filepath"), *reversed(final_paths), ydl.prepare_filename(info)]
        path = existing or next((Path(p) for p in candidates if p and Path(p).is_file()
                                and Path(p).suffix.lower() in {".mp4", ".mkv", ".webm", ".mov", ".flv", ".m4a", ".mp3", ".opus", ".ogg", ".aac"}), None)
        if path is None:
            path = next((candidate for candidate in media_candidates(ydl.prepare_filename(info))
                         if candidate.is_file()), None)
        if path is None:
            raise ValueError("未找到下载后的媒体文件，请查看详细日志。")
    duration_source = "platform"
    if unknown_duration:
        expected = float(probe_media(path).get("format", {}).get("duration") or 0)
        if not math.isfinite(expected) or expected <= 0:
            raise ValueError("已下载的媒体没有有效时长，请重试。")
        duration_source = "downloaded_media"
    emit("stage", message=f"正在提取并校验 {audio_name}…" if mode == "audio" else "正在导出并校验视频…")
    try:
        if mode == "audio":
            verify_audio(path, expected)
            result = extract_audio(path, OUTPUT, bitrate=audio_bitrate, audio_format=audio_format,
                                   progress=lambda message: emit("stage", message=message))
            result.pop("source_path", None)
        else:
            result = export_video(path, OUTPUT, video_format=video_format, expected=expected,
                                  require_audio=not silent,
                                  progress=lambda message: emit("stage", message=message))
    except ValueError:
        # Packet corruption can pass ffprobe but fail decoding; do not reuse
        # these worker-owned bytes forever on every retry.
        preserve_incomplete(path)
        raise
    result.update(identity, title=info.get("title"), expected_duration=expected, duration_source=duration_source,
                  source_key=source_key, selected_formats=[f.get("format_id") for f in info.get("requested_formats", [])]
                  or [info.get("format_id")])
    if subtitle != "off":
        result.update(subtitle_path=publish_subtitle(result["path"], subtitle, subtitle_text),
                      subtitle_lang=subtitle_lang)
    try:
        path.unlink(missing_ok=True)  # Only the worker-owned downloaded input is removed.
    except OSError:
        emit("log", message="媒体已完整导出；下载缓存暂时无法清理，稍后可重试清理。")
    try:
        temporary.rmdir()
    except OSError:
        pass
    emit("complete", **result)
    return result


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stdin.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="自动识别单条作品，预览、下载并校验媒体。")
    parser.add_argument("url", nargs="?")
    parser.add_argument("--cookies", default=None)
    parser.add_argument("--no-browser-cookies", action="store_true")
    parser.add_argument("--browser-source", default=None)
    parser.add_argument("--scan-browsers", action="store_true")
    parser.add_argument("--session-stdin", action="store_true", help="Read an in-memory web login snapshot from stdin")
    parser.add_argument("--mode", choices=("video", "audio"), default="video")
    parser.add_argument("--video-format", choices=VIDEO_FORMATS, default="mp4")
    parser.add_argument("--image-format", choices=EXPORT_IMAGE_FORMATS, default="png")
    parser.add_argument("--audio-bitrate", choices=AUDIO_BITRATES, type=int, default=192)
    parser.add_argument("--audio-format", choices=AUDIO_FORMATS, default="mp3")
    parser.add_argument("--quality", type=int, choices=QUALITIES, default=0)
    parser.add_argument("--high-fps", action="store_true")
    parser.add_argument("--asset-kind", choices=ASSET_KINDS, default="all")
    parser.add_argument("--gallery-indices", default="")
    parser.add_argument("--inspect-post", action="store_true")
    parser.add_argument("--subtitle", choices=SUBTITLE_FORMATS, default="off")
    parser.add_argument("--subtitle-lang", default="auto")
    parser.add_argument("--extract-audio", metavar="PATH", help="Export a local video's audio without modifying the video")
    args = parser.parse_args()
    try:
        if args.scan_browsers:
            report, _ = scan_accounts(on_progress=lambda message: emit("scan_progress", message=message))
            emit("accounts", sources=report)
        elif args.extract_audio:
            result = extract_audio(args.extract_audio, OUTPUT, bitrate=args.audio_bitrate, audio_format=args.audio_format,
                                   progress=lambda message: emit("stage", message=message))
            result.update(platform="local")
            emit("complete", **result)
        elif args.url:
            session = json.load(sys.stdin) if args.session_stdin else {}
            if isinstance(session, list):
                session = {"cookies": session}
            download(args.url, args.cookies, auto_cookies=not args.no_browser_cookies,
                     browser_source=args.browser_source,
                     session_cookies=session.get("cookies"), user_agent=session.get("user_agent"),
                     mode=args.mode, video_format=args.video_format, image_format=args.image_format,
                     audio_bitrate=args.audio_bitrate, audio_format=args.audio_format,
                     quality=args.quality, high_fps=args.high_fps, asset_kind=args.asset_kind,
                     gallery_indices=args.gallery_indices, inspect_post=args.inspect_post,
                     subtitle=args.subtitle, subtitle_lang=args.subtitle_lang)
        else:
            parser.error("请提供视频链接，或使用 --scan-browsers 扫描登录状态")
    except Exception as exc:
        emit("error", message=str(exc))
        sys.exit(1)
