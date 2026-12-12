"""Opt-in, anonymous extractor checks. No attachments, signed URLs or titles in output."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from platform_links import download_link, playlist_link
from queue_store import friendly_failure


def check(command, text, env, timeout):
    try:
        link, platform, _ = playlist_link(text) or download_link(text)
    except ValueError:
        return {"site": "unknown", "status": "unsupported"}
    record = {"site": platform.key, "status": "no_preview"}
    try:
        completed = subprocess.run([*command, link, "--inspect-post", "--no-browser-cookies"], cwd=ROOT, env=env,
                                   timeout=timeout, capture_output=True, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return {**record, "status": "timeout"}
    for line in completed.stdout.splitlines():
        try:
            evt = json.loads(line)
        except (ValueError, UnicodeError):
            continue
        if not isinstance(evt, dict):
            continue
        if evt.get("event") == "error":
            record["status"] = friendly_failure(evt.get("message", ""))[0]
        if evt.get("event") == "preview" and completed.returncode == 0:
            return {**record, "status": "ok", **{k: len(evt.get(k) or []) for k in ("images", "parts", "heights", "subtitles")}}
    return record


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url", nargs="+")
    parser.add_argument("--worker", type=Path)
    parser.add_argument("--timeout", type=int, default=90)
    opts = parser.parse_args()
    command = [str(opts.worker.resolve())] if opts.worker else [sys.executable, "-B", str(ROOT / "engine_runner.py")]
    with tempfile.TemporaryDirectory() as tmp:
        env = dict(os.environ, LOCALAPPDATA=tmp, VIDEO_DOWNLOADER_OUTPUT=tmp, PYTHONIOENCODING="utf-8")
        records = [check(command, text, env, opts.timeout) for text in opts.url]
    print(json.dumps(records, ensure_ascii=False, indent=2))
    return int(any(row["status"] != "ok" for row in records))


if __name__ == "__main__":
    raise SystemExit(main())
