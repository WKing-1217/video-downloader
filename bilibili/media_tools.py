"""Local FFmpeg jobs shared by the desktop and Android workers."""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import tempfile

import media_export as media
from runtime_paths import tool

OPERATIONS = {
    "trim": "剪裁", "compress": "压缩", "gif": "转 GIF", "snapshot": "截图",
    "merge": "合并", "mute": "静音", "convert": "格式转换", "slideshow": "图片配乐转 MP4",
    "extract_subtitles": "提取字幕", "embed_subtitles": "嵌入字幕",
}
VIDEO_ENCODING = ["-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p"]
AUDIO_ENCODING = ["-c:a", "aac", "-b:a", "128k"]
EVEN_FRAME = "pad=ceil(iw/2)*2:ceil(ih/2)*2"


def _ffmpeg(arguments, destination):
    media._run([tool("ffmpeg"), "-nostdin", "-hide_banner", "-v", "error", "-xerror",
                *arguments, "-map_metadata", "-1", "-y", str(destination)])


def _input(value):
    path = Path(value).resolve()
    if not path.is_file():
        raise ValueError("找不到源文件，请重新选择。")
    return path


def _stream(data, kind):
    return next((s for s in data["streams"] if s.get("codec_type") == kind
                 and not s.get("disposition", {}).get("attached_pic")), None)


def _seconds(value, label, *, minimum=0):
    number = float(value)
    if not math.isfinite(number) or number < minimum:
        raise ValueError(f"{label}无效。")
    return number


def _video_filter(stream):
    width, height = stream["width"], stream["height"]
    if any(int(s.get("rotation", 0)) % 180 == 90 for s in stream.get("side_data_list", [])):
        width, height = height, width
    ratio = min(1, 1920 / max(width, height))
    w, h = max(2, round(width * ratio / 2) * 2), max(2, round(height * ratio / 2) * 2)
    return (f"scale={w}:{h}:force_original_aspect_ratio=decrease,"
            f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,setsar=1,format=yuv420p,fps=30")


def _combine(paths, first, target, *, slides, music, seconds, progress):
    """Normalize before concatenation, retaining audio when only some clips have it."""
    if not slides and len(paths) < 2:
        raise ValueError("合并至少需要两个视频。")
    frames = _video_filter(_stream(first, "video"))
    probes = [first] if slides else [first, *(media.probe_media(p) for p in paths[1:])]
    audio = not slides and any(_stream(p, "audio") for p in probes)
    duration = 0
    static = target.parent / "still.png"
    # Fixed ASCII names in a private folder, never interpolate user paths into ffconcat.
    playlist = target.parent / "segments.txt"
    with playlist.open("w", encoding="ascii") as listing:
        for i, path in enumerate(paths):
            if progress:
                progress(f"正在处理 {i + 1}/{len(paths)}…")
            part = target.parent / f"clip{i}.mkv"
            if slides:
                length = seconds
                # Some image containers (AVIF, GIF) lack image2's -loop option.
                # Decode once so every slide has the same time base and duration.
                _ffmpeg(["-i", str(path), "-map", "0:V:0", "-frames:v", "1", "-update", "1"], static)
                args = ["-loop", "1", "-framerate", "30", "-i", str(static), "-an"]
            else:
                probe = probes[i]
                if not _stream(probe, "video"):
                    raise ValueError(f"第 {i+1} 个文件没有视频画面。")
                length = media._duration(probe)
                args = ["-i", str(path)]
                if audio:
                    if not _stream(probe, "audio"):
                        args += ["-f", "lavfi", "-i", "anullsrc=sample_rate=48000:channel_layout=stereo"]
                    args += ["-map", "0:a:0" if _stream(probe, "audio") else "1:a:0",
                             "-af", "apad", "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le"]
            _ffmpeg([*args, "-map", "0:V:0", "-vf", frames, *VIDEO_ENCODING, "-t", str(length)], part)
            listing.write(f"file '{part.name}'\n")
            duration += length
    args = ["-f", "concat", "-safe", "1", "-i", str(playlist)]
    if music and slides:
        score = _input(music)
        if not _stream(media.probe_media(score), "audio"):
            raise ValueError("配乐文件没有音轨。")
        args += ["-stream_loop", "-1", "-i", str(score), "-map", "0:v:0", "-map", "1:a:0",
                 "-c:v", "copy", *AUDIO_ENCODING, "-t", str(duration)]
        audio = True
    elif audio:
        # Encode once so AAC priming samples cannot overlap at clip boundaries.
        args += ["-c:v", "copy", *AUDIO_ENCODING]
    else:
        args += ["-c", "copy"]
    _ffmpeg(args, target)
    return media.verify_video(target, duration, require_audio=audio)


def _frame(source, target, start, length):
    args = ["-ss", str(start), "-i", str(source), "-map", "0:V:0", "-an"]
    if length is None:
        args += ["-frames:v", "1"]
    else:
        args += ["-t", str(length), "-vf", "fps=12,scale='min(640,iw)':-1:flags=lanczos", "-loop", "0"]
    _ffmpeg(args, target)
    image = _stream(media.probe_media(target), "video")
    if not image or not image.get("width") or not image.get("height"):
        raise ValueError("截图导出不完整。")
    return dict(kind="image", width=image["width"], height=image["height"], codec=image["codec_name"])


def _render(operation, paths, output, *, start, end, target_mb, fmt, subtitle, music, seconds, progress):
    source = paths[0]
    probe = media.probe_media(source)
    video, audio = _stream(probe, "video"), _stream(probe, "audio")
    if not video and (not audio or operation not in {"trim", "convert"}):
        raise ValueError("这个操作需要视频画面。")
    title = f"{source.stem} · {OPERATIONS[operation]}"
    if operation == "convert":
        if video:
            return media.export_video(source, output, video_format=fmt or "mp4", require_audio=bool(audio),
                                      title=title, progress=progress)
        fmt = fmt or "mp3"
        if fmt not in {"mp3", "flac", "wav", "m4a"}:
            raise ValueError("请选择 MP3、FLAC、WAV 或 M4A。")
    ext = {"snapshot": "png", "gif": "gif", "extract_subtitles": "srt", "embed_subtitles": "mkv",
           "convert": fmt}.get(operation, "mp4" if video else "mp3")
    expected = media._duration(probe) if operation != "slideshow" else None
    if operation in {"trim", "gif", "snapshot"}:
        start = _seconds(start, "开始时间")
        stop = expected if end is None or operation == "snapshot" else _seconds(end, "结束时间")
        if start >= stop or stop > expected + 0.05:
            raise ValueError(f"请在 0 至 {expected:.2f} 秒内选择有效时间范围。")
        expected = stop - start
        if operation == "gif" and expected > 60:
            raise ValueError("GIF 最长 60 秒，请缩短选取范围。")

    with tempfile.TemporaryDirectory(prefix=".tool-", dir=output) as directory:
        staged = Path(directory) / ("export." + ext)
        args = ["-i", str(source)]
        if operation in {"merge", "slideshow"}:
            result = _combine(paths, probe, staged, slides=operation == "slideshow",
                              music=music, seconds=_seconds(seconds, "每张时长", minimum=0.1), progress=progress)
        elif operation in {"snapshot", "gif"}:
            result = _frame(source, staged, start, expected if operation == "gif" else None)
        elif operation == "extract_subtitles":
            if not _stream(probe, "subtitle"):
                raise ValueError("此视频没有内封字幕，可改用语音识别。")
            _ffmpeg([*args, "-map", "0:s:0", "-c:s", "srt"], staged)
            if "-->" not in staged.read_text(encoding="utf-8-sig"):
                raise ValueError("未提取到有效的文字字幕。")
            result = dict(kind="subtitle")
        elif operation == "embed_subtitles":
            text = _input(subtitle)
            if text.suffix.lower() not in {".srt", ".vtt", ".ass", ".ssa"}:
                raise ValueError("请选择 SRT、VTT、ASS 或 SSA 字幕。")
            _ffmpeg([*args, "-i", str(text), "-map", "0:V:0", "-map", "0:a?", "-map", "1:s:0",
                     "-c", "copy", "-c:s", "srt", "-disposition:s:0", "default"], staged)
            packed = media.probe_media(staged)
            if not _stream(packed, "subtitle"):
                raise ValueError("字幕轨道未写入。")
            result = media.verify_video(staged, expected, packed, require_audio=bool(audio))
        elif operation == "mute":
            _ffmpeg([*args, "-map", "0:V:0", "-an", "-c:v", "copy"], staged)
            result = media.verify_video(staged, expected, require_audio=False)
            if result["audio_codec"]:
                raise ValueError("静音处理未完成。")
        elif operation == "compress":
            budget = int(_seconds(target_mb, "目标大小", minimum=0.1) * 1024 ** 2)
            # Reserve container overhead; the bitrate is a target, not a promise.
            rate = int(0.94 * budget * 8 / expected) - (128000 if audio else 0)
            if rate < 64000:
                raise ValueError("文件时长过长，请增加目标大小。")
            limits = [*VIDEO_ENCODING, "-b:v", str(rate), "-vf", EVEN_FRAME,
                      "-passlogfile", str(Path(directory) / "stats")]
            _ffmpeg([*args, "-map", "0:V:0", *limits, "-pass", "1", "-an", "-f", "null"], Path(directory) / "null")
            _ffmpeg([*args, "-map", "0:V:0", "-map", "0:a:0?", *limits, "-pass", "2", *AUDIO_ENCODING], staged)
            result = media.verify_video(staged, expected, require_audio=bool(audio))
        else:
            if operation == "trim":
                args = ["-ss", str(start), *args, "-t", str(expected)]
            if video:
                _ffmpeg([*args, "-map", "0:V:0", "-map", "0:a:0?", "-vf", EVEN_FRAME,
                         *VIDEO_ENCODING, *AUDIO_ENCODING], staged)
                result = media.verify_video(staged, expected, require_audio=bool(audio))
            else:
                _ffmpeg([*args, "-map", "0:a:0", "-vn"], staged)
                result = media.verify_audio(staged, expected)
        if progress:
            progress("正在检查导出文件…")
        if result["kind"] != "subtitle":
            media.full_decode(staged)
            result["full_decode"] = True
        final = media.publish_unique(staged, output / media._filename(source, title, ext))
        result.update(path=str(final.resolve()), size=final.stat().st_size, format=ext, title=title,
                      content_type=result["kind"])
        return result


def run_tool(operation, sources, output, *, start=0, end=None, target_mb=20, fmt="", subtitle="",
             music="", seconds=3, progress=None):
    if operation not in OPERATIONS or not sources:
        raise ValueError("请选择目标文件和有效的处理操作。")
    if operation not in {"merge", "slideshow"} and len(sources) != 1:
        raise ValueError("此操作一次只处理一个文件。")
    paths = [_input(value) for value in sources]
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    media.require_tools()
    return _render(operation, paths, output, start=start, end=end, target_mb=target_mb, fmt=fmt,
                   subtitle=subtitle, music=music, seconds=seconds, progress=progress)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--op", required=True, choices=OPERATIONS)
    parser.add_argument("--output", required=True)
    parser.add_argument("--start", type=float, default=0)
    parser.add_argument("--end", type=float)
    parser.add_argument("--target-mb", type=float, default=20)
    parser.add_argument("--format", dest="fmt", default="")
    parser.add_argument("--subtitle", default="")
    parser.add_argument("--music", default="")
    parser.add_argument("--seconds", type=float, default=3)
    parser.add_argument("sources", nargs="+")
    options = vars(parser.parse_args())

    def emit(event, **values):
        print(json.dumps(dict(event=event, **values), ensure_ascii=False), flush=True)

    try:
        result = run_tool(options.pop("op"), progress=lambda message: emit("stage", message=message), **options)
        emit("complete", **result)
    except Exception as exc:
        emit("error", message=str(exc))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
