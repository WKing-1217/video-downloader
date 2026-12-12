"""Exercise the real local conversion pipeline with tiny self-generated media."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from media_export import probe_media
from media_tools import run_tool
from runtime_paths import tool


class MediaToolsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temp.cleanup)
        cls.root = Path(cls.temp.name)
        cls.source = cls.root / "片源 [1] ' data.mp4"
        cls.score = cls.root / "配乐.wav"
        cls.subs = cls.root / "文字.srt"
        cls.subs.write_text("1\n00:00:00,100 --> 00:00:00,950\n测试字幕\n", encoding="utf8")
        cls.ffmpeg("-f", "lavfi", "-i", "sine=duration=2", cls.score)
        cls.ffmpeg("-f", "lavfi", "-i", "testsrc2=size=120x100:rate=30:duration=2",
                   "-i", cls.score, "-c:v", "libx264", "-c:a", "aac", cls.source)
        cls.original = hashlib.sha256(cls.source.read_bytes()).digest()

    @staticmethod
    def ffmpeg(*args):
        subprocess.run([tool("ffmpeg"), "-v", "error", "-nostdin", *map(str, args)], check=True)

    def setUp(self):
        self.output = self.root / self._testMethodName

    def tearDown(self):
        self.assertEqual(hashlib.sha256(self.source.read_bytes()).digest(), self.original)
        self.assertFalse(list(self.output.glob(".tool-*")))

    def job(self, action, *files, **values):
        result = run_tool(action, files or [self.source], self.output, **values)
        self.assertTrue(Path(result["path"]).is_file())
        self.assertEqual(result["size"], Path(result["path"]).stat().st_size)
        if result["kind"] != "subtitle":
            self.assertTrue(result["full_decode"])
        return result

    def test_trim_and_convert(self):
        for source in [self.source, self.score]:
            result = self.job("trim", source, start=0.45, end=1.5)
            self.assertAlmostEqual(result["duration"], 1.05, delta=0.1)
        self.assertEqual(self.job("convert", self.score, fmt="flac")["audio_codec"], "flac")
        self.assertEqual(self.job("convert", fmt="mkv")["format"], "mkv")

    def test_slides_and_gif(self):
        one = self.job("snapshot", start=0.2)["path"]
        two = self.job("snapshot", start=1.4)["path"]
        self.assertNotEqual(one, two)
        result = self.job("slideshow", one, two, seconds=1.5, music=self.score)
        self.assertAlmostEqual(result["duration"], 3, delta=0.12)
        self.assertEqual(result["audio_codec"], "aac")
        gif = self.job("gif", end=1.5)
        self.assertGreater(int(probe_media(gif["path"])["streams"][0]["nb_frames"]), 1)
        still = self.job("slideshow", gif["path"], seconds=0.5)
        self.assertAlmostEqual(still["duration"], 0.5, delta=0.1)

    def test_subtitle_roundtrip(self):
        packed = self.job("embed_subtitles", subtitle=self.subs)
        text = self.job("extract_subtitles", packed["path"])
        self.assertIn("测试字幕", Path(text["path"]).read_text(encoding="utf-8"))
        with self.assertRaisesRegex(ValueError, "内封字幕"):
            self.job("extract_subtitles")

    def test_audio_and_silent_merge(self):
        muted = self.job("mute")
        self.assertIsNone(muted["audio_codec"])
        mixed = self.job("merge", self.source, muted["path"])
        self.assertAlmostEqual(mixed["duration"], 4, delta=0.12)
        self.assertEqual(mixed["audio_codec"], "aac")

    def test_compress(self):
        result = self.job("compress", target_mb=0.12)
        self.assertLess(result["size"], 0.12 * 1024 * 1024)

    def test_invalid_ranges_rejected_no_output(self):
        for start, end in [(1, 0.5), (float("nan"), 1), (0, 10), (-1, 1)]:
            with self.assertRaises(ValueError):
                self.job("trim", start=start, end=end)
        self.assertFalse(list(self.output.iterdir()))

    def test_cli(self):
        cmd = [sys.executable, "-B", "-X", "utf8", str(Path(__file__).with_name("media_tools.py")),
               "--op", "snapshot", "--output", str(self.output), str(self.source)]
        event = json.loads(subprocess.check_output(cmd).decode("utf8").splitlines()[-1])
        self.assertEqual(event["event"], "complete")
        self.assertEqual(event["kind"], "image")
