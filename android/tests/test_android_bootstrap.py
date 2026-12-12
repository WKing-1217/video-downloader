"""Run a stub downloader through the production stdin handshake, without a network or account."""
import json
import pathlib
import subprocess
import sys
import unittest


ANDROID = pathlib.Path(__file__).resolve().parents[1]
SCRIPT = """
import json, os, runpy, signal, sys
from pathlib import Path
root = Path(sys.argv[1])
sys.path.insert(0, str(root.parent / "bilibili"))
sys.argv = [str(root / "android_bootstrap.py"), *sys.argv[2:], "--session-stdin"]
os.setsid = lambda: None
signal.signal = lambda *args: None

def stub(path, *, run_name):
    assert Path(path).name == "downloader.py"
    # downloader.py requires a reconfigurable stream rather than io.StringIO.
    sys.stdin.reconfigure(encoding="utf-8")
    assert json.load(sys.stdin) == {"cookies": []}
    print(json.dumps({"event": "stub", "url": sys.argv[1]}))

runner, runpy.run_path = runpy.run_path, stub
runner(sys.argv[0], run_name="__main__")
"""


class BootstrapTest(unittest.TestCase):
    def run_worker(self, *args, reused=False):
        result = subprocess.run(
            [sys.executable, "-B", "-X", "utf8", "-c", SCRIPT, str(ANDROID), *args],
            input="" if reused else '{"cookies":[]}', text=True, encoding="utf-8",
            timeout=20, check=True, capture_output=True,
        )
        return [json.loads(line) for line in result.stdout.splitlines()]

    def test_album(self):
        url = "https://www.douyin.com/note/1000000000000000001"
        resolved, completed = self.run_worker(url)
        self.assertEqual(resolved, {"event": "resolved", "platform": "douyin", "source_url": url})
        self.assertEqual(completed["url"], url)

    def test_reuse_ends_before_downloader(self):
        messages = self.run_worker("https://www.douyin.com/note/1000000000000000001", reused=True)
        self.assertEqual([m["event"] for m in messages], ["resolved"])

    def test_playlist_preview_only(self):
        url = "https://www.youtube.com/playlist?list=PL_1234"
        resolved, completed = self.run_worker(url, "--inspect-post")
        self.assertEqual(resolved["platform"], "youtube")
        self.assertEqual(completed["url"], url)


if __name__ == "__main__":
    unittest.main()
