"""Shared video, audio, preview and timed text integration with local media."""
import copy
import io
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from yt_dlp import YoutubeDL

import downloader
from download_options import bilibili_parts, limit_resolution, preview_data, selector
from media_export import extract_audio
from runtime_paths import tool
from subtitle_export import convert_track, read_subtitle, subtitle_languages


VTT = "WEBVTT\r\n\r\n00:00.123 --> 00:01.234 align:start\r\n<b>示例</b> &amp; test\r\n"
CAPTIONS = {"subtitles": {"en": [{"ext": "srt", "data": "1\n00:00:00,010 --> 00:00:01,200\nHi"}],
                          "danmaku": [{"ext": "xml", "url": "https://fixture.invalid"}]},
            "automatic_captions": {"zh-Hans": [{"ext": "vtt", "data": VTT}]}}


class SelectionTests(unittest.TestCase):
    def test_portrait_short_edge_cap_and_framerate_with_real_selector(self):
        info = {"id": "123", "title": "测试", "formats": [
            {"format_id": name, "url": f"https://fixture.invalid/{name}.mp4", "width": w, "height": h,
             "fps": rate, "acodec": "aac", "vcodec": "h264", "ext": "mp4"}
            for name, w, h, rate in (("portrait", 720, 1280, 60), ("hd", 1920, 1080, 30),
                                     ("ultra", 3840, 2160, 24))]}
        self.assertEqual(preview_data(info, {})["heights"], [2160, 1080, 720])
        for cap, fps, expected in ((0, False, "ultra"), (1080, False, "hd"), (1080, True, "portrait"),
                                   (720, False, "portrait")):
            with self.subTest(cap=cap, fps=fps):
                fmt, sort = selector("video", cap, fps)
                with YoutubeDL({"format": fmt, "format_sort": sort, "quiet": True,
                                "format_sort_force": bool(cap or fps)}) as ydl:
                    if cap:
                        limit_resolution(ydl, cap)
                    result = ydl.process_ie_result(copy.deepcopy(info), download=False)
                    self.assertEqual(result["format_id"], expected)

    def test_explicit_part_urls_and_optional_metadata(self):
        ydl = Mock()
        source = "https://www.bilibili.com/video/BV123?p=1"
        doc = {"code": 0, "data": [{"page": 1, "part": "开头"}, {"page": 2, "part": "结尾"}]}
        ydl.urlopen.return_value = io.BytesIO(json.dumps(doc).encode())
        parts = bilibili_parts(ydl, source)
        self.assertEqual([p["title"] for p in parts], ["开头", "结尾"])
        self.assertEqual(parts[1]["url"], "https://www.bilibili.com/video/BV123?p=2")
        ydl.urlopen.side_effect = OSError("unavailable")
        self.assertEqual(bilibili_parts(ydl, source), [])

    def test_captions_are_real_language_tracks_and_keep_timing(self):
        self.assertEqual(subtitle_languages(CAPTIONS), ["en", "zh-Hans"])
        language, srt = read_subtitle(None, CAPTIONS, "srt", "auto")
        self.assertEqual(language, "zh-Hans")
        self.assertEqual(srt, "1\n00:00:00,123 --> 00:00:01,234\n示例 &amp; test\n\n")
        self.assertEqual(convert_track(srt, "srt", "txt"), "示例 & test\n")
        self.assertEqual(read_subtitle(None, CAPTIONS, "vtt", "en")[1],
                         "WEBVTT\n\n00:00:00.010 --> 00:00:01.200\nHi\n\n")
        bili = {"subtitles": {"ai-zh": [{"ext": "srt", "data": srt}]}}
        self.assertEqual(read_subtitle(None, bili, "txt", "zh"), ("ai-zh", "示例 & test\n"))
        json3 = {"events": [{"tStartMs": 2000, "dDurationMs": 500, "segs": [{"utf8": "Hi"}]}]}
        self.assertIn("00:00:02,000 --> 00:00:02,500", convert_track(json.dumps(json3), "json3", "srt"))

    def test_missing_language_empty_or_invalid_track_never_fabricates_text(self):
        for info, lang in (({}, "auto"), (CAPTIONS, "fr"),
                           ({"subtitles": {"en": [{"ext": "vtt", "data": "WEBVTT\n\n"}]}}, "en"),
                           ({"subtitles": {"en": [{"ext": "srt", "url": "file:///example"}]}}, "en")):
            with self.subTest(language=lang), self.assertRaises(ValueError):
                read_subtitle(None, info, "srt", lang)


class WorkerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not all(shutil.which(tool(name)) for name in ("ffmpeg", "ffprobe")):
            raise unittest.SkipTest("FFmpeg tools unavailable")
        fixtures = tempfile.TemporaryDirectory()
        cls.addClassCleanup(fixtures.cleanup)
        cls.source = Path(fixtures.name) / "movie.mp4"
        cls.image = Path(fixtures.name) / "cover.png"
        for args in (
                ["-f", "lavfi", "-i", "color=s=128x96:r=12:d=2", "-f", "lavfi", "-i",
                 "sine=frequency=440:duration=2", "-c:v", "libx264", "-c:a", "aac", str(cls.source)],
                ["-i", str(cls.source), "-frames:v", "1", str(cls.image)]):
            subprocess.run([tool("ffmpeg"), "-v", "error", "-nostdin", *args],
                           capture_output=True, check=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.output = Path(folder.name) / "new-output"
        self.info = {"id": "123", "title": "标题", "duration": 2, "uploader": "作者", "format_id": "hd",
                     "formats": [{"vcodec": "avc1", "height": 1080}, {"vcodec": "none", "height": 123}],
                     "thumbnail": "https://fixture.invalid/cover.png", **CAPTIONS}

    def worker(self, **settings):
        with patch.object(downloader, "OUTPUT", self.output), patch.object(downloader, "emit") as emit, \
                patch.object(downloader, "AcceleratedYoutubeDL") as ydl, \
                patch.object(downloader, "windows_system_proxy", return_value=None):
            self.worker_ydl = session = ydl.return_value.__enter__.return_value
            session.extract_info.return_value = copy.deepcopy(self.info)
            session.prepare_filename.side_effect = lambda _: str(
                Path(ydl.call_args.args[0]["paths"]["home"]) / "media.mp4")
            session.process_info.side_effect = lambda info: shutil.copyfile(self.source, session.prepare_filename(info))
            session.urlopen.return_value = io.BytesIO(self.image.read_bytes())
            session.urlopen.return_value.headers = {}
            result = downloader.download("https://weibo.com/1234/Abcd123", auto_cookies=False, **settings)
            self.event = emit.call_args.args[0]
            return result

    def test_preview_is_metadata_only(self):
        result = self.worker(inspect_post=True)
        self.assertEqual(self.event, "preview")
        self.assertEqual(result["heights"], [1080])
        self.assertEqual(result["subtitles"], ["en", "zh-Hans"])
        self.assertEqual(result["author"], "作者")
        self.assertFalse(self.output.exists())
        self.worker_ydl.process_info.assert_not_called()
        self.worker_ydl.urlopen.assert_not_called()

    def test_cover_does_not_fetch_movie_or_convert_original(self):
        result = self.worker(asset_kind="cover", image_format="original")
        self.worker_ydl.process_info.assert_not_called()
        self.assertEqual(result["content_type"], "image")
        self.assertEqual(Path(result["path"]).read_bytes(), self.image.read_bytes())

    def test_video_and_requested_sidecar_share_the_actual_export_name(self):
        result = self.worker(subtitle="txt", subtitle_lang="zh")
        self.assertEqual(self.event, "complete")
        self.assertEqual(result["source_url"], "https://weibo.com/1234/Abcd123")
        self.assertEqual(result["subtitle_lang"], "zh-Hans")
        path = Path(result["path"])
        self.assertTrue(path.is_file())
        self.assertEqual(path.with_suffix(".txt"), Path(result["subtitle_path"]))
        self.assertEqual(path.with_suffix(".txt").read_text(encoding="utf-8"), "示例 & test\n")

    def test_missing_subtitles_fail_before_transfer(self):
        with self.assertRaisesRegex(ValueError, "所选字幕语言"):
            self.worker(subtitle="vtt", subtitle_lang="fr")
        self.worker_ydl.process_info.assert_not_called()

    def test_audio_options_preserve_or_encode_track(self):
        for fmt, codec in (("original", "aac"), ("aac", "aac"), ("flac", "flac")):
            with self.subTest(fmt=fmt):
                result = extract_audio(self.source, self.output, audio_format=fmt)
                self.assertEqual(result["audio_codec"], codec)
                self.assertTrue(result["full_decode"])
                self.assertEqual(Path(result["path"]).suffix, ".flac" if codec == "flac" else ".m4a")


if __name__ == "__main__":
    unittest.main()
