"""Exercise actual process cancellation, deferred restart and signed engine rollback."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def run(tmp, worker, bundle):
    os.environ.update(LOCALAPPDATA=tmp, VIDEO_DOWNLOADER_OUTPUT=tmp, QT_QPA_PLATFORM="offscreen")
    from PySide6.QtCore import QCoreApplication
    from PySide6.QtTest import QTest
    from download_service import DownloadManager
    import engine_update as engine

    app = QCoreApplication([])

    def wait(predicate):
        until = time.monotonic() + 25
        while not predicate():
            assert time.monotonic() < until, "worker timeout"
            QTest.qWait(25)

    store = Mock()
    store.find_source.return_value = None
    accounts = Mock()
    accounts.arguments.return_value = [], None
    def command(_):
        return sys.executable, ["-c", "import time; time.sleep(30)"]
    m = DownloadManager(store, accounts, tmp, command_factory=command)
    m.workers = 2
    posts = ["https://www.douyin.com/note/1000000000000000001", "https://www.youtube.com/watch?v=aqz-KE-bpKQ",
             "https://www.bilibili.com/video/BV1bK411W797"]
    a, b, c = m.submit_batch(posts, mode="video", options={"quality": 1080})
    try:
        wait(lambda: len(m.running) == 2 and all(p.processId() for t, p in m.running.values()))
        assert c.state == "queued"
        m.interrupt(a, pause=True)
        wait(lambda: a.state == "paused" and c.state == "running")
        m.interrupt(b)
        wait(lambda: b.state == "cancelled")
    finally:
        m.shutdown()
        wait(lambda: not m.busy())
    other = DownloadManager(store, accounts, tmp, command_factory=command)
    assert other.restore() == 2
    assert {t.key for t in other.queue} == {a.key, c.key}
    assert all(t.state == "paused" and t.options["quality"] == 1080 for t in other.queue)
    assert not other.busy()
    other.clear_queue()
    print("PASS two workers, pause, cancel, next job and restart without network")
    if not bundle:
        return
    binary = [str(worker.resolve())] if worker else [sys.executable, "-B", str(ROOT / "engine_runner.py")]
    raw = bundle.read_bytes()
    payload = engine.verified(raw)
    for key, source in payload["modules"].items():
        assert (ROOT / (key+".py")).read_text(encoding="utf-8") == source, key
    with patch.object(engine, "worker_command", lambda args: (binary[0], [*binary[1:], *args])):
        assert engine.install(raw) == payload["revision"]
        assert engine.active_bundle()["revision"] == payload["revision"]
        tampered = json.loads(raw)
        tampered["payload"]["revision"] += 1
        try:
            engine.install(json.dumps(tampered).encode())
        except ValueError:
            pass
        else:
            raise AssertionError("tampering was not rejected")
        check = subprocess.run([*binary, "--help"], capture_output=True, timeout=30)
        assert check.returncode == 0 and b"--inspect-post" in check.stdout and b"failed to initialise" not in check.stdout
        engine.rollback()
        assert engine.active_bundle() is None
    print("PASS signed candidate, exact sources, worker startup, rejection after alteration and rollback")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--worker", type=Path)
    parser.add_argument("--bundle", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as temp:
        run(temp, args.worker, args.bundle)
