"""Export one explicit platform subtitle track. Never fabricate lines or timing."""
from html import escape, unescape
import json
from pathlib import Path
import re
import tempfile
from urllib.parse import urlparse

from yt_dlp.networking import Request
from yt_dlp.networking.exceptions import RequestError

import media_export

SUBTITLE_FORMATS = ("off", "srt", "vtt", "txt")
_TRACK_FORMATS = ("srt", "vtt", "json3")
_MAX_BYTES = 12 * 1024 * 1024
_TIME = r"(?:(?:\d+):)?\d{2}:\d{2}[.,]\d{3}"
_TIMING = re.compile(rf"^({_TIME})\s+-->\s+({_TIME})(?:\s|$)")


def _tracks(info):
    tracks = {}
    for mapping in (info.get("subtitles"), info.get("automatic_captions")):
        if not isinstance(mapping, dict):
            continue
        for lang, variants in mapping.items():
            if not isinstance(variants, list) or lang in tracks or lang in ("danmaku", "live_chat"):
                continue
            available = [v for v in variants if isinstance(v, dict) and v.get("ext") in _TRACK_FORMATS
                         and (v.get("data") or v.get("url"))]
            if available:
                tracks[lang] = available
    return tracks


def subtitle_languages(info):
    return list(_tracks(info))


def _milliseconds(stamp):
    hours, minutes, seconds, ms = ([0] + list(map(int, re.split(r"[:,.]", stamp))))[-4:]
    return ((hours * 60 + minutes) * 60 + seconds) * 1000 + ms


def _cues(text, ext):
    if ext == "json3":
        data = json.loads(text)
        for event in data.get("events", []):
            body = "".join(str(s.get("utf8", "")) for s in event.get("segs", [])).strip()
            start = int(event.get("tStartMs", -1))
            duration = int(event.get("dDurationMs") or 0)
            if body and start >= 0 and duration > 0:
                yield start, start + duration, body
        return
    for block in re.split(r"\n\s*\n", text.replace("\r\n", "\n").replace("\r", "\n")):
        lines = block.strip().splitlines()
        if not lines or lines[0].strip().startswith(("NOTE", "STYLE", "REGION")):
            continue
        for i, line in enumerate(lines[:2]):
            match = _TIMING.match(line.strip())
            if not match:
                continue
            body = unescape(re.sub(r"<[^>\n]+>", "", "\n".join(lines[i + 1:]))).strip()
            start, end = map(_milliseconds, match.groups())
            if body and end > start:
                yield start, end, body
            break


def _stamp(value, fmt):
    seconds, millis = divmod(value, 1000)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    separator = "," if fmt == "srt" else "."
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}{separator}{millis:03d}"


def convert_track(text, ext, fmt):
    lines = []
    for count, (start, end, body) in enumerate(_cues(text.lstrip("\ufeff"), ext), 1):
        if fmt == "txt":
            lines.append(body)
            continue
        if fmt == "srt":
            lines.append(str(count))
        lines.extend([f"{_stamp(start, fmt)} --> {_stamp(end, fmt)}", escape(body, quote=False), ""])
    if not lines:
        raise ValueError("平台字幕为空或时间轴无效。")
    return ("WEBVTT\n\n" if fmt == "vtt" else "") + "\n".join(lines) + "\n"


def read_subtitle(ydl, info, fmt, language):
    tracks = _tracks(info)
    if not tracks:
        raise ValueError("该作品未提供可用字幕，请关闭字幕导出后重试。")
    if language == "auto":
        language = next((code for code in tracks if code.lower().startswith(("zh", "ai-zh"))),
                        next(iter(tracks)))
    elif language not in tracks:
        requested = language.lower()
        language = next((code for code in tracks if code.lower() == requested or
                         code.lower().startswith(requested + "-")), language)
        if language not in tracks:
            # Bilibili labels its own automatically transcribed tracks ai-zh, ai-en, etc.
            language = next((code for code in tracks if code.lower() == "ai-" + requested), language)
    if language not in tracks:
        raise ValueError("平台未提供所选字幕语言，请预览后重新选择。")
    for track in sorted(tracks[language], key=lambda t: (t["ext"] != fmt, _TRACK_FORMATS.index(t["ext"]))):
        try:
            content = track.get("data")
            if not content:
                parsed = urlparse(track["url"])
                if parsed.scheme not in ("http", "https") or not parsed.hostname:
                    continue
                with ydl.urlopen(Request(track["url"])) as stream:
                    content = stream.read(_MAX_BYTES + 1)
            if len(content) > _MAX_BYTES:
                continue
            text = content.decode("utf-8-sig") if isinstance(content, bytes) else content
            return language, convert_track(text, track["ext"], fmt)
        except (ValueError, RequestError, OSError, TypeError, AttributeError):
            continue
    raise ValueError("字幕读取失败，请更换语言或关闭字幕导出后重试。")


def publish_subtitle(media, fmt, text):
    destination = Path(media).with_suffix("." + fmt)
    with tempfile.TemporaryDirectory(prefix=".export-subtitle-", dir=destination.parent) as folder:
        staged = Path(folder) / ("track." + fmt)
        staged.write_text(text, encoding="utf-8")
        return str(media_export.publish_unique(staged, destination).resolve())
