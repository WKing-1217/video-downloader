"""Optional CPU transcription and English translation with the bundled FFmpeg Whisper filter."""
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import threading
import time

import requests
from PySide6.QtCore import Qt
from PySide6.QtGui import QDesktopServices
from PySide6.QtCore import QUrl
from PySide6.QtWidgets import QDialog, QFormLayout, QHBoxLayout, QMessageBox

from media_export import publish_unique
from network_settings import windows_system_proxy
from runtime_paths import data_dir, tool
from transfer_ui import button, combo, download_dialog
from ui_widgets import ElidedLabel, text_label

WEIGHTS = "ggml-tiny.bin"
SHA256 = "be07e048e1e599ad46341c8d2a135645097a538221678b7acdd1b1919c6e1b21"
MODEL_URL = "https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-tiny.bin"


def model_path():
    return data_dir() / "models" / WEIGHTS


def model_ready(path):
    if not path.is_file():
        return False
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest() == SHA256


def prepare_model(cancel):
    path = model_path()
    if model_ready(path):
        return path
    path.parent.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(dir=path.parent) as folder:
        tmp = Path(folder) / "weights"
        for url in (MODEL_URL, MODEL_URL.replace("huggingface.co", "hf-mirror.com")):
            started = time.monotonic()
            if cancel.is_set():
                raise ValueError("已取消。")
            try:
                with requests.Session() as s:
                    proxy = windows_system_proxy()
                    if proxy and url == MODEL_URL:
                        s.proxies.update(https=proxy)
                    elif url != MODEL_URL and proxy:
                        s.trust_env = False
                    with s.get(url, stream=True, timeout=(7, 18)) as r, tmp.open("wb") as dest:
                        r.raise_for_status()
                        for chunk in r.iter_content(32768):
                            if url == MODEL_URL and time.monotonic() - started > 35 and dest.tell() < 8_000_000:
                                break
                            if cancel.is_set():
                                raise ValueError("已取消。")
                            dest.write(chunk)
                            if dest.tell() > 80_000_000:
                                break
                if model_ready(tmp):
                    tmp.replace(path)
                    return path
            except requests.RequestException:
                continue
    raise ValueError("语音模型未能下载或校验失败，请检查网络后重试。")


def read_segments(text):
    segments = []
    for block in re.split(r"\n\s*\n", text.strip().replace("\r\n", "\n")):
        lines = block.splitlines()
        if len(lines) < 3 or " --> " not in lines[1]:
            continue
        ticks = re.findall(r"(\d+):(\d\d):(\d\d)[,.](\d{3})", lines[1])
        if len(ticks) != 2:
            continue
        start, end = [(int(h)*3600 + int(m)*60 + int(s))*1000 + int(ms) for h, m, s, ms in ticks]
        if end > start:
            segments.append([start, end, lines[1], " ".join(lines[2:]).strip()])
    if not segments:
        raise ValueError("未识别到可用语音。")
    return segments


def render_segments(segments, fmt, translated=()):
    lines = [s[3] for s in segments]
    # Align each English cue with the source cue with the greatest time overlap.
    j = 0
    for start, end, _, text in translated:
        while j + 1 < len(segments) and segments[j][1] <= start:
            j += 1
        k, best, overlap = j, j, 0
        while k < len(segments) and segments[k][0] < end:
            score = min(end, segments[k][1]) - max(start, segments[k][0])
            if score > overlap:
                best, overlap = k, score
            k += 1
        if text and text not in lines[best].splitlines():
            lines[best] += "\n" + text
    if fmt == "txt":
        return "\n".join(lines) + "\n"
    result = "WEBVTT\n\n" if fmt == "vtt" else ""
    for n, (cue, line) in enumerate(zip(segments, lines), 1):
        times = cue[2].replace(",", ".") if fmt == "vtt" else cue[2]
        result += f"{n}\n{times}\n{line}\n\n"
    return result


def transcribe(source, output, lang, mode, fmt, cancel):
    if lang not in {"auto", "zh", "en", "ja", "ko"} or mode not in ("source", "english", "both") or fmt not in ("srt", "vtt", "txt"):
        raise ValueError("不支持的字幕选项。")
    source, output = Path(source).resolve(), Path(output).resolve()
    if not source.is_file():
        raise ValueError("媒体文件不存在。")
    model = prepare_model(cancel)
    output.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(dir=output, prefix=".transcribe-") as folder:
        folder = Path(folder)
        try:
            os.link(model, folder / WEIGHTS)
        except OSError:
            shutil.copyfile(model, folder / WEIGHTS)

        def pass_one(translate):
            name = "en.srt" if translate else "source.srt"
            af = (f"whisper=model={WEIGHTS}:language={lang}:translate={int(translate)}:queue=12:"
                  f"use_gpu=false:format=srt:destination={name}")
            args = [tool("ffmpeg"), "-hide_banner", "-nostdin", "-v", "error", "-i", str(source),
                    "-map", "0:a:0", "-af", af, "-f", "null", "-"]
            with subprocess.Popen(args, cwd=folder, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as child:
                while child.poll() is None:
                    if cancel.wait(.2):
                        child.kill()
                        raise ValueError("已取消。")
                if child.returncode or not (folder / name).is_file():
                    raise ValueError("识别失败，请检查音轨和 FFmpeg 的 Whisper 支持。")
            return read_segments((folder / name).read_text(encoding="utf-8-sig"))

        original = pass_one(mode == "english")
        translated = pass_one(True) if mode == "both" else []
        body = render_segments(original, fmt, translated)
        if cancel.is_set():
            raise ValueError("已取消。")
        target = folder / ("export." + fmt)
        target.write_text(body, encoding="utf-8")
        return publish_unique(target, output / f"{source.stem}.{mode}.{fmt}")


class TranscribeDialog(QDialog):
    def __init__(self, window, item):
        super().__init__(window)
        self.window, self.item = window, item
        self.cancel = threading.Event()
        self.busy = False
        root, _ = download_dialog(self, "语音识别与翻译")
        self.resize(598, 390)
        root.addWidget(ElidedLabel(item["title"]))
        form = QFormLayout()
        self.lang = combo("音频语言", [("自动识别", "auto"), ("中文", "zh"), ("英语", "en"), ("日语", "ja"), ("韩语", "ko")])
        self.mode = combo("字幕内容", [("原文", "source"), ("翻译为英文", "english"), ("原文和英文对照", "both")])
        self.fmt = combo("导出格式", [("SRT", "srt"), ("WebVTT", "vtt"), ("TXT 文稿", "txt")])
        for key, field in (("音频语言", self.lang), ("字幕内容", self.mode), ("导出格式", self.fmt)):
            form.addRow(key, field)
        root.addLayout(form)
        self.notice = text_label("语音在本机处理，自动识别结果可能有误。", role="muted", wrap=True)
        self.notice.setTextFormat(Qt.PlainText)
        root.addWidget(self.notice, 1)
        row = QHBoxLayout()
        root.addLayout(row)
        self.reveal = button(row, "打开文件夹", lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.window.output))))
        self.reveal.hide()
        row.addStretch()
        self.close_btn = button(row, "关闭", self.reject)
        self.start = button(row, "生成字幕", self.run, "primary")

    def run(self):
        if not model_ready(model_path()) and QMessageBox.question(
                self, "下载语音模型", "首次使用需要下载 Whisper Tiny 模型（约 78 MB）。首选 Hugging Face，失败或过慢时使用 HF Mirror 并校验文件。继续吗？") != QMessageBox.Yes:
            return
        args = self.item["path"], self.window.output, self.lang.currentData(), self.mode.currentData(), self.fmt.currentData()
        self.cancel.clear()
        self.busy = True
        self.start.setEnabled(False)
        self.close_btn.setText("取消")
        self.notice.setText("正在准备语音模型并识别音频…")
        self.window.background.submit(lambda: transcribe(*args, self.cancel), self.complete, self.failed)

    def complete(self, file):
        self.failed("已保存 " + file.name)
        self.reveal.show()

    def failed(self, reason):
        self.busy = False
        self.start.setEnabled(True)
        self.close_btn.setText("关闭")
        self.notice.setText(reason)

    def reject(self):
        if self.busy:
            self.cancel.set()
            self.notice.setText("正在取消…")
        else:
            super().reject()
