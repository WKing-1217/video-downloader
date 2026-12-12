"""Offline queue, identity and failure regression tests."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from download_service import DownloadManager
from queue_store import QueueJournal, diagnostic, extra_arguments, friendly_failure

POST = "https://www.douyin.com/note/1000000000000000001"
OTHER = "https://www.bilibili.com/video/BV1bK411W797?p=2"
SHORT = "https://v.douyin.com/SampleQA026/"


class QueueTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        for name, kwargs in [("download_service.QTimer", {}), ("download_service.read_settings", {"return_value": {}}),
                             ("queue_store.data_dir", {"return_value": self.path})]:
            p = patch(name, **kwargs)
            p.start()
            self.addCleanup(p.stop)
        self.store = Mock()
        self.store.find_source.return_value = None
        self.m = self.manager()

    def manager(self):
        return DownloadManager(self.store, Mock(), self.path)

    def test_batch_dedup_order_restore_consent(self):
        with patch.object(self.m.journal, "write", wraps=self.m.journal.write) as write:
            a, b = self.m.submit_batch([POST, OTHER, POST], mode="video",
                                       options={"quality": 1080, "high_fps": True, "password": "do-not-save"})
            write.assert_called_once()
        self.m.reorder(b, -1)
        self.m.interrupt(a, pause=True)
        self.assertNotIn("do-not-save", self.m.journal.path.read_text(encoding="utf8"))
        other = self.manager()
        self.assertEqual(other.restore(), 2)
        self.assertFalse(other.busy())
        self.assertEqual([t.key for t in other.queue], [b.key, a.key])
        for task in other.queue:
            self.assertEqual(task.state, "paused")
            self.assertTrue(task.options["high_fps"])
            self.assertEqual(task.options["quality"], 1080)
        other.resume(other.queue[0])
        self.assertTrue(other.busy())
        other.clear_queue()
        self.assertFalse(other.journal.path.exists())

    def test_douyin_routes_share_one_identity_without_changing_format(self):
        self.assertIsNotNone(self.m.submit(POST))
        self.assertIsNone(self.m.submit(POST.replace("/note/", "/slides/")))
        self.assertIsNone(self.m.submit(POST.replace("/note/", "/video/")))
        self.assertIsNotNone(self.m.submit(POST.replace("/note/", "/video/"), mode="audio"))
        self.m.clear_queue()
        self.store.find_source.side_effect = lambda key: {"path": "saved.mp4", "kind": "video"} if key == POST else None
        self.assertIsNone(self.m.submit(POST.replace("/note/", "/video/")))

    def test_album_dedup_requires_all_recorded_members(self):
        item = {"kind": "gallery", "path": str(self.path)}
        image = self.path / "a.png"
        image.write_bytes(b"123")
        fields = {"image_format": "png", "video_format": "mp4", "image_count": 1, "music_count": 0,
                  "live_photo_count": 0, "assets": [{"kind": "image", "path": "old/a.png", "size": 3}]}
        item["metadata"] = json.dumps(fields)
        self.store.find_source.return_value = item
        self.assertIsNone(self.m.submit(POST))
        item["metadata"] = json.dumps(dict(fields, image_count=2))
        self.assertIsNotNone(self.m.submit(POST))
        self.m.clear_queue()
        item["metadata"] = json.dumps(fields)
        image.unlink()
        self.assertIsNotNone(self.m.submit(POST))

    def test_migration_lock_does_not_erase_interrupted_queue(self):
        self.m.submit(POST)
        other = self.manager()
        other.output_locked = True
        self.assertEqual(other.restore(), 1)
        other.resume(other.queue[0])
        self.assertFalse(other.busy())
        self.assertIsNone(other.submit(OTHER))
        other.shutdown()
        self.assertEqual(self.manager().restore(), 1)

    def test_resolved_short_link_skips_duplicate(self):
        first = self.m.submit(POST)
        task = self.m.submit(SHORT)
        self.m.queue.remove(task)
        self.m.resolving[task.id] = task
        self.m._resolved(task, POST)
        self.assertEqual(task.state, "skipped")
        self.assertEqual(self.m.pending_keys, {first.key})

    def test_stale_callback_cannot_restart_cancelled_job(self):
        task = self.m.submit(SHORT)
        self.m.queue.remove(task)
        self.m.resolving[task.id] = task
        self.m.interrupt(task)
        self.m._resolved(task, POST)
        self.assertEqual(task.state, "cancelled")
        self.assertFalse(self.m.pending_keys)
        self.assertFalse(self.m.queue)

    def test_parallel_scheduling_serialises_one_source(self):
        one = self.m.submit(POST)
        two = self.m.submit(POST.replace("/note/", "/slides/"), options={"asset_kind": "images"})
        audio = self.m.submit(POST.replace("/note/", "/video/"), mode="audio")
        three = self.m.submit(OTHER)
        self.m.workers = 2
        def start(t):
            self.m.running[t.id] = (t, Mock())
        self.m._start = start
        self.m._next()
        self.assertEqual(list(self.m.running), [one.id, three.id])
        self.assertEqual(list(self.m.queue), [two, audio])

    def test_audio_and_selective_export_identity(self):
        a = self.m.submit(POST, options={"gallery_indices": "5,2,5"})
        self.assertIsNone(self.m.submit(POST, options={"gallery_indices": "2,5"}))
        self.assertIn("2,5", extra_arguments(a.options))
        b = self.m.submit(POST, options={"audio_format": "flac", "quality": 720}, mode="audio")
        self.assertNotIn("quality", b.options)
        self.assertIn("--audio-format", extra_arguments(b.options))
        self.assertIsNotNone(self.m.submit(POST, mode="audio"))

    def test_corrupt_records_and_limits(self):
        self.m.journal.path.write_text('{"schema":1,"items":[null,{"url":3}]}')
        self.assertEqual(self.m.restore(), 0)
        self.m.journal.path.write_text("bad json")
        self.assertEqual(self.m.restore(), 0)
        self.assertEqual([self.m._limit(v) for v in [True, "3", -1, 8, 4]], [1, 1, 1, 1, 4])

    def test_failure_advice_and_redaction(self):
        for reason, code in [("HTTP Error 429", "limited"), ("No space left", "disk"),
                             ("网络中断", "network"), ("需要登录", "login"), ("已下架", "unavailable"),
                             ("unable to extract", "engine"), ("完整实况未返回", "incomplete")]:
            self.assertEqual(friendly_failure(reason)[0], code)
        task = self.m.submit(POST + "?token=secret")
        task.error = "https://example.com/secret\nAuthorization: secret\nC:\\secret\\user"
        self.assertNotIn("secret", diagnostic(task))
        self.assertNotIn("secret", self.m.journal.path.read_text())
