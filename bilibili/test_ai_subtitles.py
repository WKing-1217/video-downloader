import threading
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from ai_subtitles import prepare_model, read_segments, render_segments, transcribe


class SpeechTests(unittest.TestCase):
    def test_bilingual_timing_and_formats(self):
        cues = read_segments("1\r\n00:00:00,000 --> 00:00:01,500\r\n你好\r\n\r\n2\r\n00:00:01,500 --> 00:00:04,000\r\n再见")
        en = read_segments("1\n00:00:01,300 --> 00:00:03,000\nGoodbye")
        self.assertEqual(render_segments(cues, "txt", en), "你好\n再见\nGoodbye\n")
        self.assertIn("00:00:01.500", render_segments(cues, "vtt"))
        self.assertIn("00:00:01,500", render_segments(cues, "srt"))
        with self.assertRaises(ValueError):
            read_segments("empty")

    def test_cancel_before_network(self):
        event = threading.Event()
        event.set()
        with TemporaryDirectory() as tmp, patch("ai_subtitles.model_path", return_value=Path(tmp)/"tiny.bin"), \
             patch("ai_subtitles.requests.Session") as http:
            with self.assertRaisesRegex(ValueError, "已取消"):
                prepare_model(event)
            http.assert_not_called()

    def test_rejects_invalid_options(self):
        for lang, mode, fmt in [("xx", "both", "srt"), ("auto", "other", "txt"), ("zh", "source", "../srt")]:
            with self.assertRaises(ValueError):
                transcribe("", "", lang, mode, fmt, threading.Event())
