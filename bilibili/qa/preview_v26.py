"""Render actual Qt windows with an isolated library, optionally testing a public gallery link."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def render(profile, output, url, video, worker):
    os.environ.update(QT_QPA_PLATFORM="offscreen", LOCALAPPDATA=str(profile), VIDEO_DOWNLOADER_OUTPUT=str(profile / "video"))
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QFont
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
    from app import DownloadWindow, SettingsDialog
    from ai_subtitles import TranscribeDialog
    from desktop_verify import prepare_fonts
    from engine_ui import EngineDialog
    from library_tools import FilterDialog
    from tool_dialog import ToolDialog
    from transfer_ui import OptionsDialog, QueueDialog
    app = QApplication([])
    prepare_fonts()
    app.setFont(QFont("Microsoft YaHei UI", 10))
    folder = profile / "video"
    folder.mkdir()
    if video:
        shutil.copyfile(video, folder / ("实况片段" + video.suffix))
    else:
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=576x324:d=6", "-c:v",
                        "libx264", str(folder / "测试片段.mp4")], check=True)
    w = DownloadWindow(auto_scan=False, restore_web_login=False, check_updates=False)
    w.accounts.auto_login = False
    w.resize(1140, 780)
    w.show()
    if worker:
        w.downloads.command_factory = lambda args: (str(worker.resolve()), args)

    def wait(condition, seconds=15):
        until = time.monotonic()+seconds
        while not condition():
            assert time.monotonic() < until, "Timed out"
            QTest.qWait(80)

    def grab(widget, name, close=False):
        widget.show()
        QTest.qWait(180)
        assert widget.grab().save(str(output / (name + ".png")))
        if close:
            widget.close()

    try:
        wait(lambda: w.library.model.all_rows)
        video_row = w.library.model.all_rows[0]
        links = "\n".join([url or "https://www.douyin.com/note/7547315780212772138",
                           "https://www.bilibili.com/video/BV1bK411W797?p=2",
                           "https://www.youtube.com/watch?v=aqz-KE-bpKQ"])
        grab(OptionsDialog(w, links, "video"), "batch", True)
        grab(OptionsDialog(w, links.splitlines()[0], "video"), "options", True)
        if url:
            w.url.setText(url)
            d = OptionsDialog(w, url, "video")
            d.show()
            d.inspect()
            wait(lambda: d.go.isEnabled(), 100)
            assert d.preview_data and d.images, d.notice.text()
            wait(lambda: not w.background.active, 45)
            grab(d, "post")
            print("preview", len(d.images), "icons", sum(not d.gallery.item(i).icon().isNull() for i in range(len(d.images))))
            d.kind.setCurrentIndex(d.kind.findData("images"))
            d.confirm()
            task = w.downloads.submit(d.selected[0], options=d.result_options)
            wait(lambda: task.state in {"done", "failed"}, 150)
            print("transfer", task.state, task.message)
            assert task.state == "done"
            wait(lambda: len(w.library.model.all_rows) >= 2)
            wait(lambda: not w.library.scanning and not w.library.pool.active, 15)
            w.download_page.recent.viewport().update()
            QTest.qWait(650)
            grab(w, "main")
        tasks = w.downloads.submit_batch(links.splitlines(), mode="video", options={"quality": 1080})
        for task in tasks:
            w.downloads.interrupt(task, pause=True)
        assert len(tasks) >= 2
        grab(QueueDialog(w), "queue", True)
        for task in tasks:
            w.downloads.interrupt(task)
        w.set_page(1)
        wait(lambda: not w.library.scanning and not w.library.pool.active)
        grab(w, "library")
        grab(FilterDialog(w.library.model.all_rows, {}, w.library), "filter", True)
        grab(ToolDialog("trim", [video_row], w.library), "cut", True)
        grab(TranscribeDialog(w, video_row), "transcribe", True)
        grab(SettingsDialog(w), "settings", True)
        grab(EngineDialog(w), "engine", True)
    finally:
        w.install_exit = True
        w.close()
        wait(lambda: not w._jobs_running(), 40)
        QTest.qWait(300)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    parser.add_argument("--url")
    parser.add_argument("--video", type=Path)
    parser.add_argument("--worker", type=Path)
    opt = parser.parse_args()
    opt.output.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(dir=opt.output, ignore_cleanup_errors=True) as path:
        render(Path(path).resolve(), opt.output, opt.url, opt.video, opt.worker)
