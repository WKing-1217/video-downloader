"""Optional batch, media selection and queue windows. No background clipboard polling."""
import json
from urllib.parse import urlsplit

import requests

from PySide6.QtCore import QProcess, QSize, Qt, QTimer
from PySide6.QtGui import QIcon, QImage, QPixmap
from PySide6.QtWidgets import (QApplication, QCheckBox, QDialog, QFormLayout, QHBoxLayout,
    QHeaderView, QListView, QListWidget, QListWidgetItem, QPushButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout)

from export_preferences import export_preferences
from platform_links import download_links, playlist_link
from queue_store import diagnostic, friendly_failure
from runtime_paths import APP_DIR
from ui_theme import COLORS, DIALOG, SPACE, METRICS
from ui_widgets import ElidedLabel, NoWheelComboBox, text_label


STATES = dict(queued="等待中", resolving="展开中", running="进行中", saving="入库中", pausing="暂停中",
              cancelling="取消中", paused="已暂停", done="完成", failed="失败", cancelled="已取消", skipped="已跳过")
PREVIEW = QSize(96, 84)
ROW = METRICS["control_height"] + SPACE["sm"]
LIST_STYLE = f"""
QTreeWidget, QListWidget {{background: {COLORS['surface']}; border: 1px solid {COLORS['border']};
    border-radius: {METRICS['control_radius']}px; padding: 4px; outline: none;}}
QTreeWidget::item, QListWidget::item {{padding: 6px; border-radius: 5px;}}
QTreeWidget::item:selected, QListWidget::item:selected {{background: {COLORS['tint']}; color: {COLORS['text']};}}
QTreeWidget::item:hover, QListWidget::item:hover {{background: {COLORS['hover']};}}
QHeaderView::section {{padding: 10px; border: none; color: {COLORS['muted']}; background: {COLORS['surface']};}}
"""


def button(row, text, callback, style=""):
    btn = QPushButton(text)
    if style:
        btn.setObjectName(style)
    btn.clicked.connect(callback)
    row.addWidget(btn)
    return btn


def combo(label, entries, selected=None):
    field = NoWheelComboBox()
    field.setAccessibleName(label)
    for title, data in entries:
        field.addItem(title, data)
    field.setCurrentIndex(max(0, field.findData(selected)))
    return field


def download_dialog(dialog, name):
    dialog.setWindowTitle(name)
    dialog.setStyleSheet(LIST_STYLE)
    dialog.resize(DIALOG["settings_width"], DIALOG["settings_height"] - SPACE["page"] * 3)
    root = QVBoxLayout(dialog)
    root.setContentsMargins(*([SPACE["xxl"]] * 4))
    root.setSpacing(SPACE["lg"])
    header = QHBoxLayout()
    header.addWidget(text_label(name, role="pageTitle"))
    header.addStretch()
    root.addLayout(header)
    return root, header


class QueueDialog(QDialog):
    def __init__(self, window):
        super().__init__(window)
        self.window, self.manager = window, window.downloads
        root, header = download_dialog(self, "下载任务")
        header.addWidget(text_label("同时下载", role="muted"))
        limit = combo("同时下载数量", [(f"{v} 项", v) for v in range(1, 5)], self.manager.workers)
        limit.currentIndexChanged.connect(lambda: self.manager.set_limit(limit.currentData()))
        header.addWidget(limit)
        self.list = QTreeWidget()
        self.list.setAccessibleName("全部任务")
        self.list.setRootIsDecorated(False)
        self.list.setHeaderLabels(["作品", "类型", "进度", "状态"])
        self.list.setTextElideMode(Qt.ElideRight)
        self.list.header().setStretchLastSection(False)
        self.list.header().setSectionResizeMode(0, QHeaderView.Stretch)
        for i, width in enumerate((92, 116, 104), 1):
            self.list.header().resizeSection(i, width)
        root.addWidget(self.list, 1)
        self.detail = ElidedLabel()
        root.addWidget(self.detail)
        row = QHBoxLayout()
        root.addLayout(row)
        self.controls = {}
        for name, title in [("up", "上移"), ("down", "下移"), ("toggle", "暂停"), ("cancel", "取消"),
                            ("retry", "重试"), ("remove", "移除"), ("copy", "复制诊断")]:
            self.controls[name] = button(row, title, lambda checked=False, op=name: self.action(op))
        row.addStretch()
        self.all_button = button(row, "全部继续", self.resume_all, "primary")
        button(row, "完成", self.accept)
        self.list.itemSelectionChanged.connect(self.selection)
        self.timer = QTimer(self)
        self.timer.setInterval(500)
        self.timer.timeout.connect(self.refresh)
        self.refresh()

    def showEvent(self, event):
        super().showEvent(event)
        self.timer.start()

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)

    def current(self):
        item = self.list.currentItem()
        if item:
            return next((t for t in self.manager.tasks() if t.id == item.data(0, Qt.UserRole)), None)
        return None

    def refresh(self):
        tasks = self.manager.tasks()
        old = self.current()
        self.list.blockSignals(True)
        self.list.setUpdatesEnabled(False)
        while self.list.topLevelItemCount() > len(tasks):
            self.list.takeTopLevelItem(self.list.topLevelItemCount() - 1)
        for row, t in enumerate(tasks):
            item = self.list.topLevelItem(row) or QTreeWidgetItem(self.list)
            item.setSizeHint(0, QSize(0, ROW))
            item.setData(0, Qt.UserRole, t.id)
            title = t.key.split("|")[0] if t.title == "正在解析作品" else " ".join(t.title.split())
            item.setText(0, title)
            item.setToolTip(0, title)
            item.setText(1, "音频" if t.mode == "audio" else t.platform.label)
            item.setText(2, "100%" if t.state == "done" else
                         f"{min(100, round(100*t.downloaded/t.total))}%" if t.total else "—")
            item.setText(3, STATES.get(t.state, "等待中"))
            if t is old:
                self.list.setCurrentItem(item)
        if not old and tasks:
            self.list.setCurrentItem(self.list.topLevelItem(0))
        self.list.setUpdatesEnabled(True)
        self.list.blockSignals(False)
        self.all_button.setVisible(any(t.state == "paused" for t in tasks))
        self.selection()

    def selection(self):
        task = self.current()
        state = task.state if task else ""
        self.detail.setText(task.message if task else "暂无任务")
        for name, btn in self.controls.items():
            btn.setVisible(state in {
                "up": ("queued", "paused"), "down": ("queued", "paused"),
                "toggle": ("queued", "paused", "resolving", "running"),
                "cancel": ("queued", "paused", "resolving", "running"),
                "remove": ("cancelled", "failed", "skipped", "done"),
                "retry": ("failed", "cancelled"), "copy": ("failed",)
            }[name])
        self.controls["toggle"].setText("继续" if state == "paused" else "暂停")
        if task in self.manager.queue:
            self.controls["up"].setEnabled(task is not self.manager.queue[0])
            self.controls["down"].setEnabled(task is not self.manager.queue[-1])

    def action(self, name):
        task = self.current()
        if not task:
            return
        if name in ("up", "down"):
            self.manager.reorder(task, -1 if name == "up" else 1)
        if name == "toggle":
            if task.state == "paused":
                self.manager.resume(task)
            else:
                self.manager.interrupt(task, pause=True)
        if name == "cancel":
            self.manager.interrupt(task)
        if name == "retry":
            self.manager.retry(task)
        if name == "remove":
            self.manager.dismiss(task)
        if name == "copy":
            QApplication.clipboard().setText(diagnostic(task))
            self.detail.setText("已复制脱敏诊断")
            return
        self.refresh()

    def resume_all(self):
        for task in list(self.manager.queue):
            if task.state == "paused":
                self.manager.resume(task)
        self.refresh()


def load_thumbnail(url):
    """Fetch only the public preview, without cookies or redirects."""
    host = urlsplit(url).hostname or ""
    if urlsplit(url).scheme != "https" or not host.endswith((".douyinpic.com", ".byteimg.com",
            ".douyinstatic.com", ".xhscdn.com", ".cdninstagram.com", ".fbcdn.net")):
        return None
    referer = "https://www.instagram.com/" if host.endswith((".cdninstagram.com", ".fbcdn.net")) else "https://www.douyin.com/"
    with requests.get(url, headers={"Referer": referer}, allow_redirects=False, stream=True, timeout=(4, 7)) as r:
        if r.status_code != 200:
            return None
        body = bytearray()
        for chunk in r.iter_content(65536):
            body.extend(chunk)
            if len(body) > 12 * 1024 * 1024:
                return None
    image = QImage.fromData(bytes(body))
    if not image.isNull():
        return image.scaled(PREVIEW, Qt.KeepAspectRatio, Qt.SmoothTransformation)
    return None


class OptionsDialog(QDialog):
    def __init__(self, window, text, mode):
        super().__init__(window)
        self.window, self.mode = window, mode
        self.links = download_links(text)
        self.playlist = playlist_link(text) if not self.links else None
        if self.playlist:
            self.links = [self.playlist]
        self.result_options, self.selected, self.images = {}, [], []
        self.process = None
        self.preview_data = None
        self.closed = False
        self.requests = []
        audio = mode == "audio"
        self.batch = len(self.links) > 1
        root, header = download_dialog(self, "批量添加" if self.batch else "下载选项")
        self.summary = ElidedLabel()
        self.summary.setText(f"已识别 {len(self.links)} 条作品链接" if self.batch else self.links[0][2] if self.links else "请先粘贴作品链接")
        root.addWidget(self.summary)
        self.page_list = QListWidget()
        self.page_list.setAccessibleName("选择作品或分集")
        self.page_list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.page_list.setTextElideMode(Qt.ElideMiddle)
        self.page_list.setUniformItemSizes(True)
        if self.batch:
            for url, site, key in self.links:
                self.add_choice(f"{site.label}    {key}", url)
        self.all = button(header, "全选 / 取消全选", self.select_all, "link")
        self.all.setVisible(self.batch)
        self.page_list.setVisible(self.batch)
        root.addWidget(self.page_list, 1)
        self.gallery = QListWidget()
        self.gallery.setAccessibleName("勾选要保存的图片")
        self.gallery.setViewMode(QListView.IconMode)
        self.gallery.setMovement(QListView.Static)
        self.gallery.setResizeMode(QListView.Adjust)
        self.gallery.setIconSize(PREVIEW)
        self.gallery.setGridSize(QSize(PREVIEW.width()+SPACE["xxl"], PREVIEW.height()+ROW))
        self.gallery.setMinimumHeight(PREVIEW.height()+ROW+SPACE["xxl"])
        self.gallery.hide()
        root.addWidget(self.gallery, 1)
        opts = export_preferences()
        settings = QHBoxLayout()
        root.addLayout(settings)
        self.left, self.right = left, right = QFormLayout(), QFormLayout()
        for form in (left, right):
            form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
            form.setSpacing(SPACE["md"])
            settings.addLayout(form, 1)
        self.quality = combo("画质上限", [("自动最佳", 0), ("2160p · 4K", 2160), ("1440p", 1440),
                                           ("1080p", 1080), ("720p", 720)], opts.get("quality"))
        self.fps = QCheckBox("优先高帧率")
        self.fps.setChecked(opts.get("high_fps", False))
        self.kind = combo("下载内容", [("完整作品", "all"), ("仅视频", "video"), ("仅封面", "cover"),
                                      ("仅图片", "images"), ("仅实况", "live"), ("仅配乐", "music")])
        self.audio = combo("音频格式", [("MP3", "mp3"), ("原始音轨", "original"), ("AAC", "aac"), ("FLAC", "flac")])
        self.audio.setToolTip("提取音频或保存图文配乐时使用")
        self.subtitle = combo("平台字幕", [("不下载", "off"), ("SRT", "srt"), ("VTT", "vtt"), ("TXT", "txt")])
        self.lang = combo("字幕语言", [("自动选择", "auto"), ("中文", "zh"), ("英文", "en")])
        self.lang.setEnabled(False)
        self.subtitle.currentIndexChanged.connect(lambda: self.lang.setEnabled(self.subtitle.currentData() != "off"))
        if not audio:
            left.addRow("下载内容", self.kind)
            left.addRow("画质上限", self.quality)
            left.addRow("", self.fps)
            right.addRow("平台字幕", self.subtitle)
            right.addRow("字幕语言", self.lang)
        right.addRow("音频格式", self.audio)
        self.notice = text_label("", role="muted", wrap=True)
        self.notice.setTextFormat(Qt.PlainText)
        root.addWidget(self.notice)
        row = QHBoxLayout()
        root.addLayout(row)
        self.preflight = button(row, "预览作品", self.inspect)
        self.preflight.setVisible(len(self.links) == 1)
        row.addStretch()
        button(row, "取消", self.reject)
        self.go = button(row, "加入队列" if self.batch else "开始下载", self.confirm, "primary")
        self.go.setEnabled(bool(self.links) and not self.playlist)
        if self.playlist:
            self.preflight.setText("读取播放列表")
            self.notice.setText("仅列出前 100 项中的公开作品，勾选后加入队列。")
        if not self.batch:
            self.resize(DIALOG["settings_width"] - SPACE["page"] * 3, 372 if not audio else 252)

    def add_choice(self, label, url):
        item = QListWidgetItem(label, self.page_list)
        item.setData(Qt.UserRole, url)
        item.setSizeHint(QSize(0, METRICS["control_height"]))
        item.setToolTip(label)
        item.setCheckState(Qt.Checked)

    def select_all(self):
        items = [self.page_list.item(i) for i in range(self.page_list.count())]
        checked = not all(i.checkState() == Qt.Checked for i in items)
        for item in items:
            item.setCheckState(Qt.Checked if checked else Qt.Unchecked)

    def inspect(self):
        url, site, _ = self.links[0]
        args, snapshot = ([], None) if self.playlist else self.window.accounts.arguments(site)
        exe, args = self.window.downloads.command_factory([url, *args, "--inspect-post"])
        self.preflight.setEnabled(False)
        self.go.setEnabled(False)
        self.notice.setText("正在读取可用画质、图片与字幕…")
        self.process = QProcess(self)
        self.process.setWorkingDirectory(str(APP_DIR))
        self.process.finished.connect(self.inspected)
        self.process.errorOccurred.connect(self.process_error)
        self.process.start(exe, args)
        if snapshot:
            self.process.write(json.dumps(snapshot).encode())
            self.process.closeWriteChannel()

    def process_error(self, error):
        if error == QProcess.FailedToStart:
            self.notice.setText("预览进程启动失败，请检查安装。")
            self.preflight.setEnabled(True)
            self.go.setEnabled(not self.playlist)

    def inspected(self, *_):
        self.go.setEnabled(not self.playlist)
        self.preflight.setEnabled(True)
        self.notice.setText("未取得作品预览，仍可尝试直接下载。")
        for line in bytes(self.process.readAllStandardOutput()).splitlines():
            try:
                event = json.loads(line)
            except (ValueError, UnicodeError):
                continue
            if event.get("event") == "error":
                self.notice.setText(friendly_failure(event.get("message"))[1])
            elif event.get("event") == "preview":
                self.populate(event)
                return

    def populate(self, data):
        self.preview_data = data
        self.preflight.hide()
        self.summary.setText(" · ".join(str(x) for x in (data.get("author"), data.get("title")) if x) or self.links[0][2])
        self.notice.setText("")
        if data.get("heights"):
            self.quality.clear()
            self.quality.addItem("自动最佳", 0)
            for height in sorted(set(data["heights"]), reverse=True):
                if height in (720, 1080, 1440, 2160):
                    self.quality.addItem(f"{height}p", height)
            self.notice.setText("可用画质    " + "  /  ".join(str(h)+"p" for h in data["heights"]))
        if data.get("subtitles"):
            self.lang.clear()
            self.lang.addItem("自动选择", "auto")
            for lang in data["subtitles"]:
                self.lang.addItem(lang, lang)
        else:
            self.subtitle.setCurrentIndex(0)
            self.subtitle.setEnabled(False)
        parts = data.get("parts") or []
        if self.playlist and not parts:
            self.notice.setText("没有可选的公开作品。")
            return
        if len(parts) > 1 or self.playlist:
            self.all.show()
            self.go.setEnabled(True)
            self.go.setText("加入队列")
            if self.playlist:
                self.notice.setText(f"前 100 项中可选 {len(parts)} 项")
            for part in parts:
                self.add_choice(f"{part['index']}    {part['title']}", part["url"])
            self.page_list.show()
            self.resize(self.width(), DIALOG["settings_height"] - SPACE["xxl"])
        self.images = data.get("images") or []
        if not self.images or self.mode == "audio":
            return
        self.left.setRowVisible(self.quality, False)
        self.left.setRowVisible(self.fps, False)
        self.right.setRowVisible(self.subtitle, False)
        self.right.setRowVisible(self.lang, False)
        self.quality.setCurrentIndex(0)
        self.fps.setChecked(False)
        self.kind.removeItem(self.kind.findData("video"))
        if not any(i.get("live") for i in self.images):
            self.kind.removeItem(self.kind.findData("live"))
        if not data.get("music"):
            self.kind.removeItem(self.kind.findData("music"))
            self.right.setRowVisible(self.audio, False)
        self.gallery.show()
        self.resize(self.width(), 448 if len(self.images) < 5 else 600)
        self.notice.setText(f"{len(self.images)} 张图片 · {sum(bool(i.get('live')) for i in self.images)} 段实况"
                            + (" · 含配乐" if data.get("music") else ""))
        for im in self.images:
            item = QListWidgetItem(str(im["index"]) + (" · 实况" if im.get("live") else ""), self.gallery)
            item.setData(Qt.UserRole, im["index"])
            item.setCheckState(Qt.Checked)
            self.requests.append((item, im.get("url", "")))
        for _ in range(4):
            self.next_thumb()

    def next_thumb(self):
        if self.closed or not self.requests:
            return
        item, url = self.requests.pop(0)

        def ready(image):
            if self.closed:
                return
            if image is not None:
                item.setIcon(QIcon(QPixmap.fromImage(image)))
            else:
                item.setToolTip("缩略图不可用，仍可按序号选择")
            self.next_thumb()

        self.window.background.submit(lambda: load_thumbnail(url), ready, lambda _: ready(None))

    def confirm(self):
        opts = export_preferences()
        if self.mode == "video":
            opts.update(asset_kind=self.kind.currentData(), high_fps=self.fps.isChecked(),
                        quality=self.quality.currentData(), subtitle=self.subtitle.currentData(),
                        subtitle_lang=self.lang.currentData() if self.subtitle.currentData() != "off" else "auto")
        opts["audio_format"] = self.audio.currentData()
        if self.images and self.mode == "video" and self.kind.currentData() not in ("music", "cover"):
            selected = [self.gallery.item(i).data(Qt.UserRole) for i in range(self.gallery.count())
                        if self.gallery.item(i).checkState() == Qt.Checked]
            if not selected:
                self.notice.setText("请至少选择一张图片。")
                return
            if self.kind.currentData() == "live" and not any(im.get("live") and im["index"] in selected for im in self.images):
                self.notice.setText("请选择包含实况的图片。")
                return
            if len(selected) != len(self.images):
                opts["gallery_indices"] = ",".join(map(str, selected))
        self.selected = ([self.page_list.item(i).data(Qt.UserRole) for i in range(self.page_list.count())
                          if self.page_list.item(i).checkState() == Qt.Checked]
                         if self.page_list.count() else [entry[0] for entry in self.links])
        if not self.selected:
            self.notice.setText("请至少选择一个作品。")
            return
        self.result_options = opts
        self.accept()

    def done(self, code):
        self.closed = True
        self.requests.clear()
        if self.process and self.process.state() != QProcess.NotRunning:
            self.process.kill()
            self.process.waitForFinished(1000)
        super().done(code)
