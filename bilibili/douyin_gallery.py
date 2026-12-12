"""Export verified assets of a Douyin photo/LivePhoto or Instagram photo post.

Photos, LivePhoto clips and background music remain separate media files.
An album never passes through the complete-video duration check.
"""
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import tempfile
import time
from urllib.parse import urlparse

from yt_dlp.networking import Request
from yt_dlp.networking.exceptions import CertificateVerifyError, HTTPError, IncompleteRead, RequestError, TransportError
from yt_dlp.utils import sanitize_filename
from network_settings import windows_system_proxy
from parallel_http import RangeUnavailable, content_range
import media_export
from media_export import (export_image, export_video, extract_audio, full_decode,
                          validate_options)


class AssetRefreshNeeded(ValueError):
    """All addresses failed and fresh post metadata may provide new ones."""


def _refreshable(exc):
    if isinstance(exc, HTTPError):
        return exc.status in (403, 404, 408, 410, 500, 502, 503, 504)
    if isinstance(exc, TransportError):
        return not isinstance(exc, CertificateVerifyError)
    # Expired signed URLs can also return HTTP 200 with an HTML error page.
    return isinstance(exc, ValueError) and any(marker in str(exc).lower() for marker in (
        "invalid data found when processing input", "moov atom not found", "end of file",
        "实况视频大小与源站不一致", "实况视频或背景音乐时长不完整"))


def refreshed_gallery(original, fresh):
    """Keep the original validation contract even if signed addresses change."""
    before = original["_douyin_gallery"]
    after = (fresh or {}).get("_douyin_gallery") or []
    if (not fresh or str(fresh.get("id")) != str(original["id"]) or len(before) != len(after)
            or any((a["kind"], a.get("index")) != (b["kind"], b.get("index"))
                   for a, b in zip(before, after))):
        raise ValueError("图文作品的素材信息已变化，请重新预览后再试。")
    return {**original, "_douyin_gallery": [
        {**a, "urls": b["urls"]} for a, b in zip(before, after)]}


def gallery_proxies():
    # Keep explicit proxy environment variables, but fetch domestic photo/music
    # resources directly when only an automatic Windows proxy is configured.
    # An overseas exit can make otherwise available background music disappear.
    android_auto = (bool(os.environ.get("VIDEO_DOWNLOADER_NATIVE_LIBS"))
                    and os.environ.get("VIDEO_DOWNLOADER_AUTO_PROXY") == "1")
    return {"all": None, "http": None, "https": None} if windows_system_proxy() or android_auto else None


def _urls(value):
    if isinstance(value, dict):
        value = value.get("url_list") or value.get("url") or value.get("uri") or []
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        return []
    return list(dict.fromkeys(u for u in value if isinstance(u, str)
                             and urlparse(u).scheme in {"http", "https"} and urlparse(u).hostname))


def _images(detail):
    post = detail.get("image_post_info") or {}
    if not isinstance(post, dict):
        post = {}
    for group in (post, detail):
        for key in ("images", "image_list", "image_infos", "original_images"):
            images = group.get(key)
            if isinstance(images, list) and images:
                return images
    return []


def gallery_info(detail, *, asset_kind="all", indices=()):
    """Keep exact ordered assets, including LivePhoto clips hidden in /note/."""
    images = _images(detail)
    if not images:
        return None
    if any(index < 1 or index > len(images) for index in indices):
        raise ValueError("选中的图片序号已变化，请重新预览。")
    assets = []
    for index, image in enumerate(images, 1):
        if asset_kind == "music" or (indices and index not in indices):
            continue
        if asset_kind == "cover" and assets:
            break
        if not isinstance(image, dict):
            raise ValueError(f"第 {index} 张图片信息不完整，不能判定整条作品已导出。")
        origin = image.get("origin_image") or {}
        if not isinstance(origin, dict):
            origin = {}
        urls = (_urls(origin) or list(reversed(_urls(image))) or
                _urls(image.get("display_image")) or _urls(image.get("download_addr")) or
                _urls(image.get("download_url_list")))
        if not urls and asset_kind != "live":
            raise ValueError(f"第 {index} 张图片没有可用地址，请登录抖音后重试。")
        if urls:
            assets.append({"kind": "image", "index": index, "name": f"{index:03d}_图片",
                           "urls": urls, "width": origin.get("width") or image.get("width"),
                           "height": origin.get("height") or image.get("height")})
        if asset_kind in ("images", "cover"):
            continue
        video = image.get("video") or {}
        if not isinstance(video, dict):
            video = {}
        live = bool(video or image.get("clip_type") == 3 or image.get("video_play_addr"))
        if not live:
            continue
        choices = []
        for stream in video.get("bit_rate") or []:
            if isinstance(stream, dict) and _urls(stream.get("play_addr")):
                choices.append((stream["play_addr"], stream.get("bit_rate") or 0))
        for key in ("play_addr", "play_addr_h264", "play_addr_lowbr"):
            if _urls(video.get(key)):
                choices.append((video[key], 0))
        if _urls(image.get("video_play_addr")):
            address = image["video_play_addr"]
            choices.append((address if isinstance(address, dict) else {"url_list": _urls(address)}, 0))
        if not choices:
            raise ValueError(f"第 {index} 张是实况照片，但实况视频地址缺失；请登录抖音后重试。")
        address, _ = max(choices, key=lambda c: ((c[0].get("width") or video.get("width") or 0)
                                               * (c[0].get("height") or video.get("height") or 0), c[1]))
        duration = float(video.get("duration") or 0) / 1000
        if not math.isfinite(duration) or duration <= 0:
            raise ValueError(f"无法确认第 {index} 张实况照片的原始时长。")
        assets.append({"kind": "live_photo", "index": index, "name": f"{index:03d}_实况",
                       "urls": _urls(address), "duration": duration,
                       "width": address.get("width") or video.get("width"),
                       "height": address.get("height") or video.get("height"),
                       "expected_size": address.get("data_size")})
    music = (detail.get("music") or {}) if asset_kind in ("all", "music") else {}
    music_urls = _urls(music.get("play_url"))
    if music.get("duration") and not music_urls:
        if music.get("offline_desc"):
            raise ValueError("作品配乐暂不可用：" + music["offline_desc"])
        raise ValueError("作品背景音乐地址缺失，请登录抖音后重试。")
    if music_urls:
        assets.append({"kind": "music", "name": "背景音乐", "urls": music_urls,
                       "duration": music.get("duration"), "title": music.get("title")})
    # A playlist marker lets yt-dlp preserve album metadata without selecting a
    # fictitious video format. downloader.py handles this before normal playlists.
    author = detail.get("author")
    return {"_type": "playlist", "id": str(detail["aweme_id"]),
            "uploader": author.get("nickname") if isinstance(author, dict) else None,
            "timestamp": detail.get("create_time"),
            "title": detail.get("desc") or f"抖音图文 {detail['aweme_id']}", "entries": [],
            "_douyin_gallery": assets, "image_count": len(images)}


def verify_asset(path, asset, probe):
    """Validate real media type, dimensions and original clip/music duration."""
    streams = probe.get("streams", [])
    kind = asset["kind"]
    track = next((s for s in streams if s.get("codec_type") == ("audio" if kind == "music" else "video")), None)
    if not track:
        raise ValueError("文件缺少应有的图片、实况画面或配乐音轨。")
    result = {"kind": kind, "size": path.stat().st_size, "codec": track.get("codec_name")}
    if kind != "music":
        width, height = int(track.get("width") or 0), int(track.get("height") or 0)
        if width <= 0 or height <= 0:
            raise ValueError("无法确认图片或实况画面的尺寸。")
        if width < (asset.get("width") or 0) or height < (asset.get("height") or 0):
            raise ValueError("图片或实况画面小于源站声明的尺寸。")
        result.update(width=width, height=height, index=asset["index"])
    if kind != "image":
        duration = float(probe.get("format", {}).get("duration") or 0)
        expected = float(asset.get("duration") or 0)
        tolerance = max(0.25 if kind == "live_photo" else 2, expected * 0.01)
        if not math.isfinite(duration) or duration <= 0 or (expected and abs(duration - expected) > tolerance):
            raise ValueError("实况视频或背景音乐时长不完整。")
        stream_duration = track.get("duration")
        if expected and stream_duration not in (None, "N/A"):
            actual = float(stream_duration)
            if not math.isfinite(actual) or abs(actual - expected) > tolerance:
                raise ValueError("实况视频或背景音乐的音画轨时长不完整。")
        result.update(duration=duration, expected_duration=expected)
        if kind == "music":
            result.update(title=asset.get("title"), bitrate=int(track.get("bit_rate") or 0))
    return result


def _extension(asset, probe):
    kind = asset["kind"]
    stream = next(s for s in probe["streams"] if s.get("codec_type") == ("audio" if kind == "music" else "video"))
    codec = stream.get("codec_name")
    container = probe.get("format", {}).get("format_name", "")
    if kind == "image":
        suffix = {"mjpeg": "jpg", "png": "png", "webp": "webp", "gif": "gif", "av1": "avif", "hevc": "heic"}.get(codec)
        if not suffix:
            raise ValueError("源站返回了无法确认格式的图片。")
        return suffix
    if kind == "live_photo":
        return "mkv" if "matroska" in container else "mp4"
    if "mp4" in container or "mov" in container:
        return "m4a"
    return {"mp3": "mp3", "flac": "flac", "opus": "opus", "vorbis": "ogg"}.get(codec, "wav" if "wav" in container else "aac")


def _range_validator(headers):
    return next(((key, headers[key]) for key in ("ETag", "Last-Modified")
                 if headers.get(key) and not headers[key].startswith("W/")), None)


def _android_ranges(ydl, url, temporary, total, headers, proxies, validator):
    # Never trust the interrupted stream's prefix. Start at byte zero and
    # commit a piece only after its exact bounds, size and EOF are verified.
    deadline = time.monotonic() + 60
    step = 64 * 1024
    with temporary.open("wb") as out:
        for start in range(0, total, step):
            end = min(total, start + step) - 1
            length = end - start + 1
            request_headers = {**headers, "Range": f"bytes={start}-{end}"}
            if validator:
                request_headers["If-Range"] = validator[1]
            for attempt in range(3):
                left = deadline - time.monotonic()
                if left <= 0:
                    raise TransportError("素材分段读取超时。")
                try:
                    req = Request(url, proxies=proxies, headers=request_headers, extensions={"timeout": min(8, left)})
                    with ydl.urlopen(req) as response:
                        h = response.headers
                        if (response.status != 206 or content_range(h.get("Content-Range")) != (start, end, total)
                                or h.get("Content-Encoding", "identity").lower() != "identity"
                                or int(h.get("Content-Length", length)) != length
                                or (validator and h.get(validator[0]) != validator[1])):
                            raise ValueError("素材分段范围或版本发生变化。")
                        current = _range_validator(h)
                        if current != validator:
                            if start:
                                raise ValueError("素材分段版本标识发生变化。")
                            # The 200 may omit validators. Bind even retries of
                            # the first 206 to the version it actually supplied.
                            validator = current
                            request_headers["If-Range"] = validator[1]
                        data = bytearray()
                        while len(data) < length:
                            chunk = response.read(length - len(data))
                            if not chunk:
                                raise IncompleteRead(len(data), length - len(data))
                            data.extend(chunk)
                        if len(data) != length or response.read(1):
                            raise ValueError("素材分段长度异常。")
                    break
                except RangeUnavailable as exc:
                    raise ValueError("素材分段范围无效。") from exc
                except CertificateVerifyError:
                    raise
                except TransportError:
                    if attempt == 2:
                        raise
                    time.sleep(0.1 * (attempt + 1))
            out.write(data)
        if out.tell() != total:
            raise ValueError("素材分段总长度异常。")


def _download_asset(ydl, url, temporary, asset, emit):
    # Android's native TLS stack can lose a CDN connection after its headers.
    # Restart interrupted transfers instead of appending an unverified prefix.
    instagram = asset.get("platform") == "instagram"
    referer = "https://www.instagram.com/" if instagram else "https://www.douyin.com/"
    headers = {"Referer": referer, "Accept-Encoding": "identity"}
    proxies = None if instagram else gallery_proxies()
    android = not instagram and os.environ.get("VIDEO_DOWNLOADER_NATIVE_LIBS") and urlparse(url).scheme == "https"
    for attempt in range(3):
        can_segment = False
        try:
            with ydl.urlopen(Request(url, proxies=proxies, headers=headers)) as response, temporary.open("wb") as out:
                expected_size = int(response.headers.get("Content-Length") or 0)
                if (android and 0 < expected_size <= 32 * 1024 * 1024 and response.status == 200
                        and response.headers.get("Content-Encoding", "identity").lower() == "identity"
                        and (not asset.get("expected_size") or int(asset["expected_size"]) == expected_size)):
                    validator = _range_validator(response.headers)
                    can_segment = True
                written = 0
                while chunk := response.read(256 * 1024):
                    out.write(chunk)
                    written += len(chunk)
                if not written or (expected_size and written != expected_size):
                    raise IncompleteRead(written, expected_size or None)
                if asset.get("expected_size") and written != int(asset["expected_size"]):
                    raise ValueError("实况视频大小与源站不一致。")
            return
        except CertificateVerifyError:
            raise
        except TransportError:
            if can_segment:
                emit("log", message="素材传输中断，正在分段重试并校验…")
                return _android_ranges(ydl, url, temporary, expected_size, headers, proxies, validator)
            if attempt == 2:
                raise
            emit("log", message=f"网络连接中断，正在重新下载 {asset['name']}（{attempt + 1}/2）…")
            time.sleep(0.25 * (attempt + 1))


def select_assets(info, mode, asset_kind, indices):
    assets = info["_gallery_assets"] if "_gallery_assets" in info else info["_douyin_gallery"]
    if mode == "audio" or asset_kind == "music":
        assets = [asset for asset in assets if asset["kind"] == "music"]
        if not assets:
            raise ValueError("这条图文作品没有可提取的背景音乐，请选择带配乐的作品或视频。")
        return assets
    if asset_kind == "video":
        raise ValueError("这是图文作品，请选择完整作品、图片或实况。")
    if indices:
        missing = set(indices) - {a["index"] for a in assets if "index" in a}
        if missing:
            raise ValueError("选中的图片序号已变化，请重新预览。")
        assets = [a for a in assets if a.get("index") in indices or a["kind"] == "music"]
    if asset_kind == "live":
        assets = [a for a in assets if a["kind"] == "live_photo"]
        if not assets:
            raise ValueError("所选图文中没有可保存的实况视频。")
    if asset_kind in ("images", "cover"):
        assets = [a for a in assets if a["kind"] == "image"]
        if asset_kind == "cover":
            assets = assets[:1]
    if not assets:
        raise ValueError("没有可保存的素材，请重新选择。")
    return assets


def _digest(path):
    with path.open("rb") as source:
        digest = hashlib.sha256()
        for chunk in iter(lambda: source.read(256 * 1024), b""):
            digest.update(chunk)
        return digest.hexdigest()


def _cache_path(cache, asset):
    # Ignore refreshed URL signatures, not the identity or size of a clip.
    identity = {k: v for k, v in asset.items() if k != "urls"}
    identity["resources"] = sorted({urlparse(url).path for url in asset["urls"]})
    return cache / hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()[:32]


def _cached_input(cached, target):
    if not cached:
        return False
    checksum = cached.with_suffix(".sha256")
    if not cached.is_file() or not checksum.is_file() or cached.is_symlink() or checksum.is_symlink():
        return False
    try:
        if checksum.stat().st_size != 64:
            return False
        shutil.copyfile(cached, target)
        return _digest(target) == checksum.read_text(encoding="ascii")
    except (OSError, UnicodeError):
        return False


def _store_input(cached, source):
    cached.parent.mkdir(exist_ok=True)
    # Each replace has a private staging name. Digest mismatches from an
    # interrupted write are a cache miss. Only originals ever enter cache.
    staged = source.with_suffix(".cache")
    shutil.copyfile(source, staged)
    digest = _digest(staged)
    staged.replace(cached)
    staged.write_text(digest, encoding="ascii")
    staged.replace(cached.with_suffix(".sha256"))


def _clear_cache(cache, assets):
    if not cache or not cache.is_dir() or cache.is_symlink():
        return
    for asset in assets:
        cached = _cache_path(cache, asset)
        for path in (cached, cached.with_suffix(".sha256")):
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
    try:
        cache.rmdir()
    except OSError:
        pass


def download_gallery(info, ydl, output, emit, probe_media, *, mode="video", video_format="mp4",
                     image_format="png", audio_bitrate=192, source_key=None, audio_format="mp3",
                     asset_kind="all", gallery_indices=(), identity=None):
    validate_options(mode, video_format, image_format, audio_bitrate, audio_format)
    output = Path(output)
    assets = select_assets(info, mode, asset_kind, gallery_indices)
    default_title = "Instagram 图片" if "_gallery_assets" in info else "抖音图文"
    title = info.get("title") or default_title
    identity = identity or {"platform": "instagram" if "_gallery_assets" in info else "douyin", "id": info["id"]}
    single = mode == "audio" or asset_kind in ("music", "cover")
    content_type = "image" if asset_kind == "cover" else "audio" if single else "gallery"
    safe = sanitize_filename(title, restricted=False).encode("utf-8")[:100].decode("utf-8", errors="ignore").rstrip(" .")
    name = f"{safe or default_title} [{info['id']}]"
    output.mkdir(parents=True, exist_ok=True)
    emit("metadata", **identity, title=title, content_type=content_type,
         image_count=sum(a["kind"] == "image" for a in assets),
         live_photo_count=sum(a["kind"] == "live_photo" for a in assets))
    saved = []
    pending_root = output / ".downloads"
    pending_root.mkdir(parents=True, exist_ok=True)
    cache = None
    if source_key and not single:
        key = f"{identity['platform']}:{info['id']}"
        cache = pending_root / ("gallery-cache-" + hashlib.sha256(key.encode()).hexdigest()[:24])
        if cache.is_symlink() or getattr(cache, "is_junction", lambda: False)():
            raise ValueError("图文缓存位置无效。")
    with tempfile.TemporaryDirectory(prefix="gallery-" + str(info["id"]) + "-", dir=pending_root) as pending:
        folder = Path(pending) / "album"
        folder.mkdir(parents=True, exist_ok=True)
        for number, asset in enumerate(assets, 1):
            emit("stage", message=f"正在导出 {number}/{len(assets)} · {asset['name']}…")
            temporary = Path(pending) / (asset["name"] + ".part")
            cached = _cache_path(cache, asset) if cache else None
            failure = None
            refreshable = False
            prior = [None] if _cached_input(cached, temporary) else []
            for url in prior + asset["urls"]:
                try:
                    if url is not None:
                        _download_asset(ydl, url, temporary, asset, emit)
                    probe = probe_media(temporary)
                    verify_asset(temporary, asset, probe)
                    full_decode(temporary)
                    if url is None:
                        emit("log", message=f"已重新校验并复用 {asset['name']}。")
                    elif cached:
                        try:
                            _store_input(cached, temporary)
                        except OSError:
                            emit("log", message="无法保留本次图文缓存，仍会尝试完整导出。")
                    break
                except CertificateVerifyError:
                    raise
                except (RequestError, ValueError) as exc:
                    failure = exc
                    if url is not None:
                        refreshable = refreshable or _refreshable(exc)
            else:
                error = AssetRefreshNeeded if refreshable else ValueError
                raise error(f"{asset['name']}获取或校验失败，作品尚未完整保存，请重试。") from failure
            try:
                if asset["kind"] == "image":
                    verified = export_image(temporary, folder, image_format=image_format,
                                            title=name + "_封面" if single else asset["name"])
                elif asset["kind"] == "live_photo":
                    verified = export_video(temporary, folder, video_format=video_format,
                                            expected=asset["duration"], require_audio=False, title=asset["name"])
                else:
                    verified = extract_audio(temporary, folder, bitrate=audio_bitrate, audio_format=audio_format,
                                             title=name if single else asset["name"])
                    verified.pop("source_path", None)
                final = Path(verified["path"])
                verify_asset(final, asset, probe_media(final))
                verified.update(kind=asset["kind"], sha256=_digest(final))
                if asset.get("index"):
                    verified["index"] = asset["index"]
                saved.append(verified)
            except ValueError as exc:
                raise ValueError(f"{asset['name']}导出失败，作品尚未完整保存。{exc}") from exc
        if single:
            staged = Path(saved[0]["path"])
            saved[0]["path"] = str(media_export.publish_unique(staged, output / staged.name).resolve())
        else:
            destination, number = output / name, 2
            while True:
                if destination.exists():
                    destination = output / f"{name} ({number})"
                    number += 1
                    continue
                try:
                    folder.rename(destination)
                    break
                except FileExistsError:
                    destination = output / f"{name} ({number})"
                    number += 1
            folder = destination
            for asset in saved:
                asset["path"] = str((folder / Path(asset["path"]).name).resolve())
    _clear_cache(cache, assets)
    if single:
        result = {**saved[0], "kind": content_type, "content_type": content_type, **identity,
                  "title": title, "source_key": source_key}
        emit("complete", **result)
        return result
    result = {"content_type": "gallery", **identity, "title": title,
              "path": str(folder.resolve()), "image_count": sum(a["kind"] == "image" for a in saved),
              "live_photo_count": sum(a["kind"] == "live_photo" for a in saved),
              "music_count": sum(a["kind"] == "music" for a in saved), "assets": saved,
              "size": sum(a["size"] for a in saved), "source_key": source_key,
              "image_format": image_format, "video_format": video_format, "audio_format": audio_format}
    emit("complete", **result)
    return result
