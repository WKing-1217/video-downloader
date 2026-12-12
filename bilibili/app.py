"""Windows v2: paste downloads, a local media library, and an update workbench."""
from collections import deque
import json
import os
from pathlib import Path
import sys

from PySide6.QtCore import QProcess, QTimer, Qt, QUrl, Signal, QSize
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtGui import QAction, QActionGroup, QColor, QDesktopServices, QFont, QIcon, QKeySequence, QShortcut
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog,
    QFileDialog, QGraphicsDropShadowEffect, QHBoxLayout, QLineEdit, QListWidgetItem, QMainWindow, QMessageBox,
    QPlainTextEdit, QProgressBar, QPushButton, QScrollArea, QSplitter, QStackedWidget, QToolButton, QVBoxLayout, QWidget, QFrame, QSizePolicy)

from app_version import APP_VERSION
from async_jobs import BackgroundPool
from download_service import AccountService, DownloadManager
from export_preferences import AUDIO_BITRATES, IMAGE_FORMATS, VIDEO_FORMATS, export_preferences
from library_page import LibraryPage
from media_library import LibraryStore
from platform_links import PLATFORMS, download_link, download_links, playlist_link
from transfer_ui import OptionsDialog, QueueDialog, combo
from queue_store import friendly_failure
from runtime_paths import APP_DIR, FROZEN, data_dir, output_dir, read_settings, save_output, save_settings
from storage_ui import StorageController
from ui_theme import COLORS, DIALOG, HOME, METRICS, RAIL, ROOT, SPACE, icon, stylesheet
from ui_navigation import MediaSearchDialog, NavigationSidebar, NAVIGATION_ITEMS
from ui_widgets import (ComposerFrame, ElidedLabel, IconBadge, LoginSourceComboBox,
    LocationBar, NoWheelComboBox, PasteLinkEdit, RecentDelegate, RecentList, clock_text, divider, panel, set_tone, size_text, text_label)
from updater import UpdateController, UpdatePage


class TransferPage(QWidget):
    show_library = Signal()
    open_requested = Signal(object)
    submitted = Signal(str)
    retry = Signal()
    login = Signal()
    cancel = Signal()
    clear_queue = Signal()
    local_audio_requested = Signal()

    def __init__(self, parent=None, *, audio=False):
        super().__init__(parent)
        self.audio_mode = audio
        self.last_task = None
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        canvas = QWidget()
        canvas.setObjectName("pageCanvas")
        self.scroll.setWidget(canvas)
        outer.addWidget(self.scroll)
        center = QHBoxLayout(canvas)
        center.setContentsMargins(0, 0, 0, 0)
        center.setSpacing(0)
        center.addStretch()
        self.composition = QWidget()
        self.composition.setMaximumWidth(HOME["content_width"])
        self.composition.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        layout = QVBoxLayout(self.composition)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(HOME["greeting_gap"])
        layout.addStretch(1)
        self.greeting = text_label("提取 MP3" if audio else "你好，今天想保存什么？", role="greeting")
        self.greeting.setAlignment(Qt.AlignCenter)
        layout.addWidget(self.greeting)
        entry = QVBoxLayout()
        entry.setSpacing(SPACE["sm"])
        self.composer = ComposerFrame()
        self.composer.setMinimumHeight(HOME["composer_height"])
        shadow = QGraphicsDropShadowEffect(self.composer)
        shadow.setBlurRadius(HOME["shadow_blur"])
        shadow.setOffset(0, HOME["shadow_offset"])
        shadow.setColor(QColor(0, 0, 0, HOME["shadow_alpha"]))
        self.composer.setGraphicsEffect(shadow)
        row = QHBoxLayout(self.composer)
        pad = HOME["composer_inset"]
        row.setContentsMargins(pad, pad, pad, pad)
        row.setSpacing(SPACE["sm"])
        self.url = PasteLinkEdit()
        self.url.setObjectName("linkInput")
        self.url.setPlaceholderText("输入链接")
        self.url.setAccessibleName("提取 MP3 的作品链接" if audio else "视频链接")
        self.url.setMinimumWidth(0)
        self.url.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        row.addWidget(self.url, 1)
        self.options_button = QToolButton()
        self.options_button.setObjectName("pasteAction")
        self.options_button.setIcon(icon("options", COLORS["text"]))
        self.options_button.setIconSize(QSize(METRICS["nav_icon"], METRICS["nav_icon"]))
        self.options_button.setFixedSize(HOME["action_size"], HOME["action_size"])
        self.options_button.setToolTip("下载选项与预览")
        self.options_button.setAccessibleName("下载选项与预览")
        self.options_button.hide()
        self.url.textChanged.connect(lambda text: self.options_button.setVisible(bool(text.strip())))
        row.addWidget(self.options_button)
        self.paste = QToolButton()
        self.paste.setObjectName("pasteAction")
        self.paste.setIcon(icon("clipboard", COLORS["text"]))
        self.paste.setIconSize(QSize(METRICS["nav_icon"], METRICS["nav_icon"]))
        self.paste.setFixedSize(HOME["action_size"], HOME["action_size"])
        self.paste.setToolTip("粘贴")
        self.paste.setAccessibleName("粘贴链接")
        self.paste.clicked.connect(self.url.paste)
        row.addWidget(self.paste)
        self.submit = QPushButton()
        self.submit.setObjectName("sendAction")
        self.submit.setIcon(icon("arrow-up", COLORS["white"]))
        self.submit.setIconSize(QSize(METRICS["nav_icon"], METRICS["nav_icon"]))
        self.submit.setFixedSize(HOME["action_size"], HOME["action_size"])
        self.submit.setToolTip("提取 MP3" if audio else "下载")
        self.submit.setAccessibleName("开始提取 MP3" if audio else "开始下载")
        self.submit.clicked.connect(lambda: self.submitted.emit(self.url.text()))
        self.url.returnPressed.connect(lambda: self.submitted.emit(self.url.text()))
        row.addWidget(self.submit)
        entry.addWidget(self.composer)
        if audio:
            self.local_audio = QPushButton("选择本地视频")
            self.local_audio.setObjectName("link")
            self.local_audio.setAccessibleName("选择本地视频提取 MP3")
            self.local_audio.clicked.connect(self.local_audio_requested)
            entry.addWidget(self.local_audio, 0, Qt.AlignRight)
        self.input_message = text_label("", role="error", wrap=True)
        self.input_message.hide()
        self.url.textEdited.connect(self.input_message.hide)
        entry.addWidget(self.input_message)
        layout.addLayout(entry)
        self.task_panel, body = panel("taskPanel")
        body.setContentsMargins(SPACE["lg"], SPACE["lg"], SPACE["lg"], SPACE["lg"])
        body.setSpacing(SPACE["sm"])
        heading = QHBoxLayout()
        heading.setSpacing(SPACE["md"])
        self.task_icon = IconBadge("audio" if audio else "nav-download")
        self.task_icon.setFixedSize(SPACE["page"], SPACE["page"])
        heading.addWidget(self.task_icon)
        labels = QVBoxLayout()
        labels.setSpacing(SPACE["xs"])
        self.task_title = ElidedLabel("", role="taskTitle")
        labels.addWidget(self.task_title)
        self.task_status = text_label("", role="muted", wrap=True)
        labels.addWidget(self.task_status)
        heading.addLayout(labels, 1)
        self.task_badge = text_label("", role="statusBadge")
        heading.addWidget(self.task_badge, 0, Qt.AlignTop)
        body.addLayout(heading)
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.setAccessibleName("MP3 提取进度" if audio else "下载进度")
        self.progress.setValue(0)
        self.progress.hide()
        body.addWidget(self.progress)
        self.details = text_label("", role="muted", wrap=True)
        self.details.hide()
        body.addWidget(self.details)
        actions = QHBoxLayout()
        self.pause_button = QPushButton("暂停")
        self.pause_button.hide()
        actions.addWidget(self.pause_button)
        self.cancel_button = QPushButton("取消")
        self.cancel_button.clicked.connect(self.cancel)
        self.cancel_button.hide()
        actions.addWidget(self.cancel_button)
        self.retry_button = QPushButton("重试")
        self.retry_button.setObjectName("primary")
        self.retry_button.clicked.connect(self.retry)
        self.retry_button.hide()
        actions.addWidget(self.retry_button)
        self.login_button = QPushButton("登录")
        self.login_button.clicked.connect(self.login)
        self.login_button.hide()
        actions.addWidget(self.login_button)
        self.view_button = QPushButton("查看")
        self.view_button.setObjectName("link")
        self.view_button.clicked.connect(self.show_library)
        self.view_button.hide()
        actions.addWidget(self.view_button)
        self.fix_button = QPushButton("更改目录")
        self.fix_button.hide()
        actions.addWidget(self.fix_button)
        actions.addStretch()
        self.tasks_button = QPushButton("任务列表")
        self.tasks_button.setObjectName("link")
        actions.addWidget(self.tasks_button)
        body.addLayout(actions)
        queue_row = QHBoxLayout()
        self.queue_label = text_label("", role="muted", wrap=True)
        self.queue_label.hide()
        queue_row.addWidget(self.queue_label, 1)
        self.clear_queue_button = QPushButton("清空")
        self.clear_queue_button.setObjectName("link")
        self.clear_queue_button.clicked.connect(self.clear_queue)
        self.clear_queue_button.hide()
        queue_row.addWidget(self.clear_queue_button)
        body.addLayout(queue_row)
        self.task_panel.hide()
        layout.addWidget(self.task_panel)
        if not audio:
            self.recent = RecentList()
            self.recent.setObjectName("recentList")
            self.recent.setAccessibleName("最近三个作品")
            self.recent.setItemDelegate(RecentDelegate(self.recent))
            self.recent.open_requested.connect(self.open_recent)
            layout.addWidget(self.recent)
        layout.addStretch(1)
        center.addWidget(self.composition, 1)
        center.addStretch()

    def open_recent(self, item):
        row = item.data(RecentDelegate.Row)
        if row:
            self.open_requested.emit(row)

    def update_recent(self, identifier, values):
        for number in range(self.recent.count()):
            row = self.recent.item(number)
            record = row.data(RecentDelegate.Row)
            if record and record["id"] == identifier:
                row.setData(RecentDelegate.Row, {**record, **values})

    def reject_input(self, message):
        self.input_message.setText(message)
        self.input_message.show()

    def render(self, task):
        self.last_task = task
        self.task_panel.show()
        self.task_title.setText(task.platform.label + " · 解析未完成" if task.state == "failed" and task.title == "正在解析作品" else task.title)
        self.task_status.setText(task.message)
        active = task.state in {"running", "saving", "resolving"}
        percentage = min(100, round(task.downloaded * 100 / task.total)) if task.total else 0
        label, tone, image = {
            "running": ("下载中", "active", "nav-download"),
            "saving": ("正在入库", "active", "nav-library"),
            "resolving": ("解析中", "active", "nav-download"),
            "skipped": ("已跳过", "neutral", "check"),
            "paused": ("已暂停", "neutral", "pause"),
            "pausing": ("暂停中", "neutral", "pause"),
            "cancelling": ("取消中", "neutral", "nav-download"),
            "done": ("已完成", "success", "check"),
            "failed": ("下载失败", "danger", "alert"),
            "cancelled": ("已取消", "neutral", "nav-download"),
        }.get(task.state, ("等待中", "neutral", "nav-download"))
        if self.audio_mode and image == "nav-download":
            image = "audio"
        self.task_badge.setText(label)
        set_tone(self.task_badge, tone)
        set_tone(self.progress, tone)
        self.task_icon.set_icon(image, tone)
        self.progress.setVisible(active or task.state == "done")
        self.pause_button.setVisible(task.state in {"queued", "running", "paused", "resolving"})
        self.pause_button.setText("继续" if task.state == "paused" else "暂停")
        self.cancel_button.setVisible(task.state in {"running", "resolving", "queued", "paused"})
        self.cancel_button.setEnabled(not task.cancelled)
        self.retry_button.setVisible(task.state in {"failed", "cancelled"})
        problem = getattr(task, "problem", "") or friendly_failure(task.message)[0]
        self.login_button.setVisible(task.state == "failed" and problem == "login" and not task.local_path)
        self.fix_button.setVisible(task.state == "failed" and problem in {"disk", "engine", "unavailable"})
        self.fix_button.setText({"disk": "更改目录", "engine": "解析内核", "unavailable": "打开原作品"}.get(problem, ""))
        if getattr(task, "mode", "video") == "audio" and task.state == "running":
            self.task_badge.setText("提取中")
        elif getattr(task, "mode", "video") == "audio" and task.state == "failed":
            self.task_badge.setText("提取失败")
        self.view_button.setVisible(task.state == "done")
        if active and not task.total:
            self.progress.setRange(0, 0)
        else:
            self.progress.setRange(0, 100)
            self.progress.setValue(100 if task.state == "done" else percentage)
        if task.state == "done" and task.result:
            result = task.result
            if result.get("content_type") == "gallery":
                values = [f"{result[key]} {unit}" for key, unit in (
                    ("image_count", "张图片"), ("live_photo_count", "段实况"), ("music_count", "首配乐")) if result.get(key)]
            elif result.get("duration"):
                values = [clock_text(result["duration"])]
            else:
                values = ["封面"]
            if result.get("subtitle_path"):
                values.append("含字幕")
            self.details.setText(" · ".join(values + [size_text(result["size"])]))
        elif task.total:
            details = f"{size_text(task.downloaded)} / {size_text(task.total)} · {percentage}%"
            if active:
                details += f" · {task.speed / 1024 ** 2:.1f} MB/s"
                if task.eta is not None:
                    details += " · 剩余 " + clock_text(task.eta)
            self.details.setText(details)
        else:
            self.details.setText("")
        self.details.setVisible(bool(self.details.text()))

    def render_recent(self, rows):
        current = self.recent.currentRow()
        self.recent.clear()
        for item in rows[:3]:
            row = QListWidgetItem(item["title"])
            row.setData(RecentDelegate.Row, item)
            row.setToolTip(item["title"])
            self.recent.addItem(row)
        self.recent.setVisible(bool(rows))
        self.recent.update_grid()
        if rows and current >= 0:
            self.recent.setCurrentRow(min(current, len(rows[:3]) - 1))


class DownloadPage(TransferPage):
    def __init__(self, parent=None):
        super().__init__(parent)


class AudioExtractionPage(TransferPage):
    def __init__(self, parent=None):
        super().__init__(parent, audio=True)


class SettingsDialog(QDialog):
    def __init__(self, window):
        super().__init__(window)
        self.window, self.accounts = window, window.accounts
        self.setWindowTitle("设置与账号")
        self.resize(DIALOG["settings_width"], DIALOG["settings_height"])
        self.setMinimumSize(DIALOG["settings_min_width"], DIALOG["settings_min_height"])
        self.setSizeGripEnabled(True)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(DIALOG["inset"], DIALOG["inset"], DIALOG["inset"], DIALOG["inset"])
        layout.setSpacing(SPACE["xxl"])
        layout.addWidget(text_label("设置", role="pageTitle"))
        outer = layout
        scroll = QScrollArea()
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        canvas = QWidget()
        canvas.setObjectName("pageCanvas")
        layout = QVBoxLayout(canvas)
        layout.setContentsMargins(0, 0, SPACE["xs"], 0)
        layout.setSpacing(SPACE["lg"])
        scroll.setWidget(canvas)
        outer.addWidget(scroll, 1)
        storage, body = panel()
        body.addWidget(text_label("下载位置", role="sectionTitle"))
        self.location_bar = LocationBar(window.output, embedded=True)
        self.location_bar.open_requested.connect(window.library.open_folder)
        self.location_bar.change_requested.connect(window.library.choose_output)
        body.addWidget(self.location_bar)
        body.addWidget(text_label("更改后自动迁移作品，并清理空的旧目录。", role="muted", wrap=True))
        self.storage_status = text_label("", role="muted", wrap=True)
        body.addWidget(self.storage_status)
        self.storage_retry = QPushButton("继续迁移 / 清理")
        self.storage_retry.clicked.connect(window.storage.recover)
        body.addWidget(self.storage_retry, 0, Qt.AlignLeft)
        window.storage.changed.connect(self.render_storage)
        layout.addWidget(storage)
        exports, body = panel()
        body.addWidget(text_label("导出格式", role="sectionTitle"))
        chosen = export_preferences()
        self.video_format = NoWheelComboBox()
        for value in VIDEO_FORMATS:
            self.video_format.addItem(value.upper() + ("（默认）" if value == "mp4" else ""), value)
        self.image_format = NoWheelComboBox()
        for value in (*IMAGE_FORMATS, "original"):
            self.image_format.addItem({"png": "PNG（默认）", "jpg": "JPEG", "webp": "WebP", "original": "原始格式"}[value], value)
        self.audio_bitrate = NoWheelComboBox()
        for value in AUDIO_BITRATES:
            self.audio_bitrate.addItem(f"{value} kbps", value)
        for label, field, key in (("视频", self.video_format, "video_format"),
                                  ("图片", self.image_format, "image_format"),
                                  ("MP3 音质", self.audio_bitrate, "audio_bitrate")):
            field.setAccessibleName(label + "导出设置")
            field.setCurrentIndex(field.findData(chosen[key]))
            row = QHBoxLayout()
            row.addWidget(text_label(label), 1)
            row.addWidget(field, 1)
            body.addLayout(row)
            field.currentIndexChanged.connect(self.configure_exports)
        self.quality = combo("默认画质上限", [("自动最佳", 0), ("2160p · 4K", 2160), ("1440p", 1440),
                                             ("1080p", 1080), ("720p", 720)], chosen.get("quality", 0))
        self.parallel = combo("同时下载", [(f"{v} 项", v) for v in range(1, 5)], window.downloads.workers)
        for title, field in (("默认画质上限", self.quality), ("同时下载", self.parallel)):
            row = QHBoxLayout()
            row.addWidget(text_label(title), 1)
            row.addWidget(field, 1)
            body.addLayout(row)
        self.quality.currentIndexChanged.connect(lambda: save_settings(quality=self.quality.currentData()))
        self.parallel.currentIndexChanged.connect(lambda: window.downloads.set_limit(self.parallel.currentData()))
        layout.addWidget(exports)
        account, body = panel()
        body.addWidget(text_label("账号与登录", role="sectionTitle"))
        self.auto_login = QCheckBox("自动读取本机浏览器的登录状态")
        self.auto_login.setChecked(self.accounts.auto_login)
        body.addWidget(self.auto_login)
        row = QHBoxLayout()
        row.addWidget(text_label("登录来源"))
        self.source = LoginSourceComboBox()
        self.source.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.source.setMinimumContentsLength(12)
        row.addWidget(self.source, 1)
        body.addLayout(row)
        self.status = text_label(self.accounts.status, role="muted", wrap=True)
        body.addWidget(self.status)
        row = QHBoxLayout()
        self.scan = QPushButton("扫描登录状态")
        self.scan.clicked.connect(self.accounts.scan)
        row.addWidget(self.scan)
        self.platform = NoWheelComboBox()
        for key, site in PLATFORMS.items():
            self.platform.addItem(site.label, key)
        chosen = window.current_platform()
        self.platform.setCurrentIndex(max(0, self.platform.findData(chosen)))
        row.addWidget(self.platform)
        login = QPushButton("打开网页登录")
        login.clicked.connect(self.open_login)
        row.addWidget(login)
        body.addLayout(row)
        layout.addWidget(account)
        preferences, body = panel()
        body.addWidget(text_label("软件更新", role="sectionTitle"))
        self.auto_update = QCheckBox("启动时自动检查更新")
        self.auto_update.setChecked(read_settings().get("auto_update", True) is not False)
        self.auto_update.toggled.connect(lambda enabled: save_settings(auto_update=enabled))
        body.addWidget(self.auto_update)
        layout.addWidget(preferences)
        layout.addStretch()
        row = QHBoxLayout()
        logs = QPushButton("诊断日志")
        logs.clicked.connect(window.show_logs)
        row.addWidget(logs)
        kernel = QPushButton("解析内核")
        kernel.clicked.connect(window.engine_dialog)
        row.addWidget(kernel)
        tasks = QPushButton("任务列表")
        tasks.clicked.connect(window.show_tasks)
        row.addWidget(tasks)
        row.addStretch()
        close = QPushButton("完成")
        close.setObjectName("primary")
        close.setDefault(True)
        close.clicked.connect(self.close)
        row.addWidget(close)
        outer.addLayout(row)
        self.accounts.changed.connect(self.render)
        self.auto_login.toggled.connect(self.configure)
        self.source.currentIndexChanged.connect(self.configure)
        self.render()
        self.render_storage()

    def render_storage(self):
        self.location_bar.set_path(self.window.output)
        self.location_bar.choose_button.setEnabled(not self.window.storage.running)
        self.storage_status.setText(self.window.storage.message)
        self.storage_status.setVisible(bool(self.window.storage.message))
        self.storage_retry.setVisible(self.window.storage.service.pending())
        self.storage_retry.setEnabled(not self.window.storage.running)

    def render(self):
        self.status.setText(self.accounts.status)
        self.scan.setEnabled(self.accounts.process is None)
        selected = self.accounts.source_id
        self.source.blockSignals(True)
        self.source.clear()
        self.source.addItem("自动选择可用浏览器 / 程序网页登录", "")
        states = {"protected": "加密保护", "locked": "占用或无法打开", "empty": "无有效登录", "ready": "可读取", "partial": "部分可读取"}
        for item in self.accounts.sources:
            self.source.addItem(item["label"] + " · " + states.get(item["status"], item["status"]), item["id"])
        index = self.source.findData(selected)
        if selected and index < 0:
            self.source.addItem("原登录来源暂不可用，请重新扫描", selected)
            index = self.source.count() - 1
        self.source.setCurrentIndex(max(0, index))
        self.source.blockSignals(False)

    def configure(self, *_):
        self.accounts.configure(self.auto_login.isChecked(), self.source.currentData())

    def configure_exports(self, *_):
        save_settings(video_format=self.video_format.currentData(), image_format=self.image_format.currentData(),
                      audio_bitrate=self.audio_bitrate.currentData())

    def open_login(self):
        key = self.platform.currentData()
        url = None
        try:
            page = self.window.audio_page if self.window.pages.currentIndex() == 3 else self.window.download_page
            value, site, _ = download_link(page.url.text())
            if site.key == key:
                url = value
        except ValueError:
            pass
        try:
            self.accounts.open_login(key, url)
        except Exception as error:
            self.status.setText("网页登录组件未能打开：" + str(error))


class DownloadWindow(QMainWindow):
    def __init__(self, *, auto_scan=True, restore_web_login=True, check_updates=None,
                 store=None, command_factory=None, update_client_factory=None):
        super().__init__()
        self.setWindowTitle("视频下载器")
        self.setWindowIcon(QIcon(str(ROOT / "assets/app.ico")))
        self.resize(METRICS["default_width"], METRICS["default_height"])
        self.setMinimumSize(METRICS["min_width"], METRICS["min_height"])
        self.closing = self.install_exit = False
        self.output = output_dir()
        self.store = store or LibraryStore()
        self.search_dialog = None
        self.store.add_root(self.output)
        for old_root in read_settings().get("library_roots", []):
            if isinstance(old_root, str):
                self.store.add_root(old_root)
        if not read_settings().get("output") and not os.environ.get("VIDEO_DOWNLOADER_OUTPUT"):
            save_settings(output=str(self.output), library_roots=self.store.roots())
        self.logs = deque(maxlen=800)
        self.background = BackgroundPool(self, 1)
        self.accounts = AccountService(self)
        self.accounts.log.connect(self.add_log)
        manager_options = {"command_factory": command_factory} if command_factory else {}
        self.downloads = DownloadManager(self.store, self.accounts, self.output, self, **manager_options)
        self.downloads.log.connect(self.add_log)
        self.central = QWidget()
        self.central.setObjectName("windowRoot")
        shell = QHBoxLayout(self.central)
        shell.setContentsMargins(0, 0, 0, 0)
        shell.setSpacing(0)
        self.icon_rail = NavigationSidebar()
        self.icon_rail.page_requested.connect(self.set_page)
        self.icon_rail.search_requested.connect(self.show_search)
        self.icon_rail.settings_requested.connect(self.open_settings)
        self.icon_rail.open_requested.connect(self.open_media)
        self.menu_button = self.icon_rail.logo
        self.rail_navigation = self.icon_rail.navigation
        self.account_button = self.icon_rail.account_button
        self.navigation = [None] * len(NAVIGATION_ITEMS)
        self.group = QActionGroup(self)
        self.group.setExclusive(True)
        for index, title, image in NAVIGATION_ITEMS:
            action = QAction(icon(image, COLORS["text"]), title, self)
            action.setCheckable(True)
            action.triggered.connect(lambda checked=False, page=index: self.set_page(page))
            self.group.addAction(action)
            self.navigation[index] = action
        try:
            self.sidebar_width = int(read_settings().get("sidebar_width", RAIL["expanded_width"]))
        except (ValueError, TypeError):
            self.sidebar_width = RAIL["expanded_width"]
        self.sidebar_width = max(RAIL["expanded_min"], min(RAIL["expanded_max"], self.sidebar_width))
        self.splitter = QSplitter(Qt.Horizontal)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.setHandleWidth(RAIL["resize_handle"])
        self.splitter.addWidget(self.icon_rail)
        self.splitter.splitterMoved.connect(self.sidebar_resized)
        self.icon_rail.expanded_changed.connect(self.layout_sidebar)
        shell.addWidget(self.splitter)
        self.search_shortcut = QShortcut(QKeySequence("Ctrl+K"), self)
        self.search_shortcut.activated.connect(self.show_search)
        self.sidebar_shortcut = QShortcut(QKeySequence("Ctrl+B"), self)
        self.sidebar_shortcut.activated.connect(self.icon_rail.toggle)
        self.body_canvas = QWidget()
        self.body_canvas.setMinimumWidth(RAIL["content_min"])
        body_shell = QVBoxLayout(self.body_canvas)
        body_shell.setContentsMargins(0, 0, 0, 0)
        body_shell.setSpacing(0)
        page_header = QWidget()
        page_header.setFixedHeight(RAIL["header_height"])
        header = QHBoxLayout(page_header)
        header.setContentsMargins(METRICS["page_inset"], SPACE["xl"], METRICS["page_inset"], SPACE["xs"])
        self.page_title = text_label("", role="pageTitle")
        header.addWidget(self.page_title)
        header.addStretch()
        body_shell.addWidget(page_header)
        content = QVBoxLayout()
        content.setContentsMargins(METRICS["page_inset"], 0, METRICS["page_inset"], SPACE["page"])
        content.setSpacing(0)
        self.pages = QStackedWidget()
        self.download_page = DownloadPage()
        self.url = self.download_page.url
        self.download_page.submitted.connect(self.submit_link)
        self.pages.addWidget(self.download_page)
        self.library = LibraryPage(self.store, self.output)
        self.download_page.recent.itemDelegate().thumbnail_provider = self.library.model.thumbnail
        self.library.model.record_changed.connect(self.download_page.update_recent)
        self.library.open_requested.connect(self.open_media)
        self.library.extract_audio_requested.connect(self.extract_audio)
        self.library.redownload_requested.connect(self.redownload)
        self.library.transcribe_requested.connect(self.transcribe)
        self.download_page.open_requested.connect(self.open_media)
        self.library.download_requested.connect(lambda: self.set_page(0))
        self.library.output_changed.connect(self.choose_output)
        self.library.before_delete.connect(self.release_media)
        self.library.refreshed.connect(self.download_page.render_recent)
        self.library.refreshed.connect(self.icon_rail.set_rows)
        self.library.refreshed.connect(self.refresh_search)
        self.library.log.connect(self.add_log)
        self.pages.addWidget(self.library)
        self.update_page = UpdatePage()
        self.pages.addWidget(self.update_page)
        self.audio_page = AudioExtractionPage()
        self.audio_page.submitted.connect(self.submit_audio_link)
        self.audio_page.local_audio_requested.connect(self.choose_local_audio)
        self.pages.addWidget(self.audio_page)
        self._feedback_page = self.download_page
        update_options = {"client_factory": update_client_factory} if update_client_factory else {}
        self.updater = UpdateController(self.update_page, self, **update_options)
        self.updater.navigate.connect(lambda: self.set_page(2))
        self.updater.available_changed.connect(self.update_available)
        self.updater.log.connect(self.add_log)
        content.addWidget(self.pages, 1)
        body_shell.addLayout(content, 1)
        self.splitter.addWidget(self.body_canvas)
        self.splitter.setStretchFactor(0, 0)
        self.splitter.setStretchFactor(1, 1)
        self.setCentralWidget(self.central)
        self.setStyleSheet(stylesheet())
        self.layout_sidebar(False)
        self.downloads.changed.connect(self.render_task)
        self.downloads.rejected.connect(lambda message: self._feedback_page.reject_input(message))
        self.downloads.duplicate.connect(self.already_downloaded)
        self.downloads.queue_changed.connect(self.render_queue)
        self.downloads.completed.connect(self.download_completed)
        for page, mode in ((self.download_page, "video"), (self.audio_page, "audio")):
            page.cancel.connect(lambda mode=mode: self.cancel_transfer(mode))
            page.retry.connect(lambda page=page: self.retry_download(page))
            page.login.connect(lambda p=page: self.login_for_task(p))
            page.pause_button.clicked.connect(lambda checked=False, p=page: self.toggle_task(p))
            page.fix_button.clicked.connect(lambda checked=False, p=page: self.fix_task(p))
            page.tasks_button.clicked.connect(self.show_tasks)
            page.options_button.clicked.connect(lambda checked=False, p=page, m=mode: self.options(p, m))
            page.show_library.connect(lambda: self.set_page(1))
            page.clear_queue.connect(lambda mode=mode: self.downloads.clear_queue(mode))
        self.set_page(0)
        self.download_page.render_recent(self.store.rows())
        self.icon_rail.set_rows(self.store.rows())
        self.last_result = None
        self.player_dialog = None
        self.settings_dialog = None
        self.storage = StorageController(self)
        self.library.can_delete = lambda: not self.storage.service.pending()
        self.storage.location_changed.connect(self.output_migrated)
        if self.storage.service.pending():
            self.downloads.output_locked = True
            QTimer.singleShot(0, self.storage.recover)
        self.queue_shortcut = QShortcut(QKeySequence("Ctrl+J"), self)
        self.queue_shortcut.activated.connect(self.show_tasks)
        if not command_factory:
            self.downloads.restore()
            for page, mode in ((self.download_page, "video"), (self.audio_page, "audio")):
                first = next((t for t in self.downloads.queue if t.mode == mode), None)
                if first:
                    page.render(first)
        self.stall_timer = QTimer(self)
        self.stall_timer.setInterval(1000)
        self.stall_timer.timeout.connect(self.update_stall)
        self.stall_timer.start()
        QTimer.singleShot(100, self.library.refresh)
        if auto_scan:
            QTimer.singleShot(350, self.accounts.scan)
        if restore_web_login and (data_dir() / "WebProfile").is_dir():
            QTimer.singleShot(250, self.restore_web)
        if (auto_scan if check_updates is None else check_updates) and read_settings().get("auto_update", True) is not False:
            QTimer.singleShot(750, lambda: self.updater.check(manual=False))
        self.close_timer = QTimer(self)
        self.close_timer.setInterval(100)
        self.close_timer.timeout.connect(self._finish_close)
        result_path = data_dir() / "updates/install-result.json"
        if result_path.is_file():
            try:
                result = json.loads(result_path.read_text(encoding="utf-8"))
                self.update_page.status.setText(result.get("message", ""))
            except (OSError, ValueError):
                pass

    def layout_sidebar(self, expanded=None):
        if not hasattr(self, "splitter"):
            return
        total = self.splitter.width() - RAIL["resize_handle"]
        available = max(0, total - RAIL["content_min"])
        width = min(self.sidebar_width, max(RAIL["expanded_min"], available)) if self.icon_rail.expanded else RAIL["width"]
        self.splitter.setSizes([width, max(RAIL["content_min"], total - width)])
        self.splitter.handle(1).setEnabled(self.icon_rail.expanded)

    def sidebar_resized(self, *_):
        if self.icon_rail.expanded:
            self.sidebar_width = self.icon_rail.width()
            save_settings(sidebar_width=self.sidebar_width)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.layout_sidebar()

    def set_page(self, page):
        self.pages.setCurrentIndex(page)
        self.navigation[page].setChecked(True)
        self.icon_rail.set_page(page)
        self.page_title.setText(("", "我的视频", "软件更新", "")[page])
        self.page_title.setVisible(page in {1, 2})
        for index, _, name in NAVIGATION_ITEMS:
            self.navigation[index].setIcon(icon(name, COLORS["accent"] if index == page else COLORS["muted"]))
        if page == 0:
            self.url.setFocus(Qt.OtherFocusReason)
        elif page == 1:
            self.library.refresh()
        elif page == 3:
            self.audio_page.url.setFocus(Qt.OtherFocusReason)

    def show_search(self):
        if self.closing:
            return
        if self.search_dialog is None:
            self.search_dialog = MediaSearchDialog(self.store, self)
            self.search_dialog.open_requested.connect(self.open_media)
        self.search_dialog.refresh()
        self.search_dialog.show()
        self.search_dialog.raise_()
        self.search_dialog.activateWindow()
        self.search_dialog.search.setFocus(Qt.ShortcutFocusReason)
        self.search_dialog.search.selectAll()

    def refresh_search(self, rows):
        if self.search_dialog is not None:
            self.search_dialog.refresh(rows)

    def update_available(self, available):
        self.navigation[2].setText("软件更新 ●" if available else "软件更新")
        self.rail_navigation[2].setToolTip("软件更新 · 有新版本" if available else "软件更新")

    def show_tasks(self):
        dialog = QueueDialog(self)
        dialog.exec()
        dialog.deleteLater()

    def engine_dialog(self):
        from engine_ui import EngineDialog
        dialog = EngineDialog(self)
        dialog.exec()
        dialog.deleteLater()

    def transcribe(self, item):
        from ai_subtitles import TranscribeDialog
        if self.storage.running or self.closing:
            return
        dialog = TranscribeDialog(self, item)
        dialog.exec()
        dialog.deleteLater()

    def redownload(self, url):
        if not self.closing and not self.updater.installing:
            self.set_page(0)
            self._feedback_page = self.download_page
            self.url.setText(url)
            task = self.downloads.submit(url, force=True)
            if task:
                self.render_task(task)

    def login_for_task(self, page):
        task = page.last_task
        if task and not task.local_path:
            try:
                self.accounts.open_login(task.platform.key, task.url)
            except Exception as exc:
                page.reject_input("网页登录组件未能打开，" + str(exc))

    def fix_task(self, page):
        task = page.last_task
        if task and task.problem == "disk":
            self.library.choose_output()
        elif task and task.problem == "unavailable" and not task.local_path:
            QDesktopServices.openUrl(QUrl(task.url))
        else:
            self.engine_dialog()

    def toggle_task(self, page):
        task = page.last_task
        if task:
            if task.state == "paused":
                self.downloads.resume(task)
            else:
                self.downloads.interrupt(task, pause=True)

    def options(self, page, mode):
        self._feedback_page = page
        if self.closing or self.updater.installing or self.downloads.output_locked:
            page.reject_input("请等待当前更新或目录迁移完成。")
            return
        if not download_links(page.url.text()) and not playlist_link(page.url.text()):
            page.reject_input("请先粘贴有效作品链接。")
            return
        dialog = OptionsDialog(self, page.url.text(), mode)
        accepted = dialog.exec()
        dialog.deleteLater()
        if not accepted:
            return
        page.input_message.hide()
        tasks = self.downloads.submit_batch(dialog.selected, mode=mode, options=dialog.result_options)
        first, added = tasks[0] if tasks else None, len(tasks)
        if first:
            self.render_task(first)
        if len(dialog.selected) > 1:
            page.reject_input(f"已加入 {added} 项 · 已跳过 {len(dialog.selected)-added} 项")
        return first

    def submit_link(self, text):
        return self.submit_transfer(text, self.download_page, "video")

    def submit_audio_link(self, text):
        return self.submit_transfer(text, self.audio_page, "audio")

    def submit_transfer(self, text, page, mode):
        self._feedback_page = page
        if self.closing or self.updater.installing:
            page.reject_input("正在准备更新，请等待新版启动后再操作。")
            return None
        page.input_message.hide()
        if len(download_links(text)) > 1 or playlist_link(text):
            return self.options(page, mode)
        task = self.downloads.submit(text, mode=mode)
        if task:
            self.render_task(task)
        return task

    def choose_local_audio(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择要提取 MP3 的视频", str(self.output),
                                             "视频文件 (*.mp4 *.mkv *.mov *.webm *.m4v *.avi *.flv *.ts)")
        if path:
            self.extract_audio({"path": path})

    def extract_audio(self, item):
        self.set_page(3)
        self._feedback_page = self.audio_page
        if self.closing or self.updater.installing:
            self.audio_page.reject_input("正在准备更新，请等待新版启动后再提取。")
            return None
        self.audio_page.input_message.hide()
        task = self.downloads.extract_audio(item["path"])
        if task:
            self.render_task(task)
        return task

    def render_task(self, task):
        # A task updates its own page, including while the other page is active.
        page = self.audio_page if getattr(task, "mode", "video") == "audio" else self.download_page
        mode = getattr(task, "mode", "video")
        active = self.downloads.active
        if active and active.mode != mode:
            active = None
        lead = next((t for t, _ in getattr(self.downloads, "running", {}).values() if t.mode == mode), active)
        if lead and lead is not task:
            if page.last_task is not lead and getattr(lead, "state", "") == "running":
                page.render(lead)
            return
        newer = page.last_task
        if (not lead and newer and getattr(newer, "created", 0) > getattr(task, "created", 0)
                and getattr(task, "state", "") not in {"running", "queued", "resolving"}):
            return
        page.render(task)

    def cancel_transfer(self, mode):
        task = (self.audio_page if mode == "audio" else self.download_page).last_task
        if task and task.mode == mode:
            self.downloads.interrupt(task)
        elif self.downloads.active and self.downloads.active.mode == mode:
            self.downloads.cancel_current()

    def render_queue(self):
        for page, mode in ((self.download_page, "video"), (self.audio_page, "audio")):
            count = sum(t.mode == mode and t.state not in {"paused", "cancelled"} for t in self.downloads.queue)
            if hasattr(page, "tasks_button"):
                outstanding = sum(t.mode == mode and t.state in {"queued","running","resolving","paused","failed"} for t in self.downloads.tasks())
                page.tasks_button.setText("任务列表" + (f"  {outstanding}" if outstanding > 1 else ""))
            page.queue_label.setText(f"等待 {count}" if count else "")
            page.queue_label.setVisible(bool(count))
            page.clear_queue_button.setVisible(bool(count))

    def download_completed(self, result):
        self.last_result = result
        self.library.reload()
        self.library.refresh()

    def already_downloaded(self, item):
        self._feedback_page.reject_input("这条作品已保存，可前往我的视频查看。")
        self._feedback_page.view_button.show()

    def retry_download(self, page=None):
        page = page or (self.audio_page if self.pages.currentIndex() == 3 else self.download_page)
        self._feedback_page = page
        task = page.last_task
        if task:
            if task.local_path:
                retried = self.downloads.extract_audio(task.local_path, force=True, options=task.options)
            else:
                retried = self.downloads.submit(task.url, force=True, mode=task.mode, options=task.options)
            if retried:
                page.input_message.hide()
                self.render_task(retried)
            return retried

    def current_platform(self):
        page = self.audio_page if self.pages.currentIndex() == 3 else self.download_page
        try:
            return download_link(page.url.text())[1].key
        except ValueError:
            return page.last_task.platform.key if page.last_task and page.last_task.platform.key in PLATFORMS else "bilibili"

    def open_settings(self):
        if self.settings_dialog and self.settings_dialog.isVisible():
            self.settings_dialog.raise_()
            return
        self.settings_dialog = SettingsDialog(self)
        self.settings_dialog.show()

    def restore_web(self):
        try:
            self.accounts.ensure_web()
        except Exception as error:
            self.add_log("网页登录恢复：" + str(error))

    def choose_output(self, folder):
        return self.storage.start(folder)

    def output_migrated(self, folder, result):
        self.output = self.downloads.output = Path(folder)
        self.library.set_output(folder)
        if self.last_result and self.last_result.get("path") in result.get("paths", {}):
            self.last_result["path"] = result["paths"][self.last_result["path"]]

    def delete_gallery_asset(self, item, asset):
        if self.storage.running or self.library.storage_busy:
            return
        if self.storage.service.pending():
            QMessageBox.information(self.player_dialog or self, "迁移尚未完成", "请先在设置中完成目录迁移或旧文件清理，再删除图片。")
            return
        kind = {"image": "图片", "live_photo": "实况视频", "music": "配乐"}.get(asset["kind"], "文件")
        dialog = QMessageBox(self.player_dialog or self)
        dialog.setWindowTitle("删除" + kind)
        dialog.setTextFormat(Qt.PlainText)
        dialog.setText("删除这" + ("张" if asset["kind"] == "image" else "个") + kind + "？本地文件也会删除，无法撤销。")
        dialog.setStandardButtons(QMessageBox.Yes | QMessageBox.Cancel)
        dialog.setDefaultButton(QMessageBox.Cancel)
        if dialog.exec() != QMessageBox.Yes:
            return
        viewer = self.player_dialog
        viewer.release_selected_media()
        def remove():
            try:
                updated = self.store.delete_asset(item["id"], asset["path"])
                if updated["hidden"]:
                    self.release_media(item)
                else:
                    viewer.update_item(updated)
                self.library.notice.setText("已删除" + kind + "。")
            except (OSError, ValueError) as error:
                QMessageBox.information(self, "未能删除", str(error))
        self.library.after_media_idle(remove)

    def release_media(self, item=None):
        if not self.player_dialog:
            return
        try:
            if item and getattr(self.player_dialog, "media_id", None) != item["id"]:
                return
            self.player_dialog.close()
        except RuntimeError:
            pass
        self.player_dialog = None

    def open_media(self, item):
        if self.storage.running or self.library.storage_busy:
            return
        if not Path(item["path"]).exists():
            QMessageBox.information(self, "文件不可用", "文件已被移动或删除，请刷新视频库，或在保存文件夹中确认位置。")
            self.library.refresh()
            return
        if item["kind"] == "audio":
            if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(item["path"]).resolve()))):
                QMessageBox.information(self, "未能打开音频", "请为该音频选择默认播放器，或在保存文件夹中打开此文件。")
            return
        try:
            from media_player import GalleryDialog, PlayerDialog
            if self.player_dialog:
                try:
                    self.player_dialog.close()
                except RuntimeError:
                    pass
            if item["kind"] == "image":
                image_item = {**item, "path": str(Path(item["path"]).parent),
                              "metadata": json.dumps({"assets": [{"kind": "image", "path": item["path"]}]})}
                self.player_dialog = GalleryDialog(image_item, self)
                self.player_dialog.asset_delete_requested.connect(lambda *_: self.library.delete_file(item))
            else:
                self.player_dialog = GalleryDialog(item, self) if item["kind"] == "gallery" else PlayerDialog(item["path"], item["title"], self)
            self.player_dialog.media_id = item["id"]
            self.player_dialog.delete_requested.connect(lambda record=item: self.library.delete_file(record))
            if item["kind"] == "gallery":
                self.player_dialog.asset_delete_requested.connect(self.delete_gallery_asset)
            elif item["kind"] != "image":
                self.player_dialog.export_audio_requested.connect(lambda record=item: self.extract_audio(record))
            self.player_dialog.show()
        except (ImportError, RuntimeError) as error:
            reply = QMessageBox.question(self, "内置播放不可用", "播放组件未能打开：" + str(error) + "\n是否使用 Windows 默认播放器？")
            if reply == QMessageBox.Yes:
                QDesktopServices.openUrl(QUrl.fromLocalFile(item["path"]))

    def add_log(self, text):
        self.logs.append(str(text))

    def show_logs(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("诊断日志")
        dialog.resize(760, 430)
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(SPACE["xxl"], SPACE["xxl"], SPACE["xxl"], SPACE["xxl"])
        layout.setSpacing(SPACE["lg"])
        layout.addWidget(text_label("诊断日志", role="sectionTitle"))
        text = QPlainTextEdit("\n".join(self.logs))
        text.setPlaceholderText("暂无诊断日志。")
        text.setReadOnly(True)
        layout.addWidget(text, 1)
        done = QPushButton("完成")
        done.clicked.connect(dialog.close)
        layout.addWidget(done, 0, Qt.AlignRight)
        self.log_dialog = dialog
        dialog.show()

    def update_stall(self):
        import time
        task = self.downloads.active
        if task and time.monotonic() - task.updated > 2 and task.speed:
            task.speed = 0
            self.render_task(task)

    def closeEvent(self, event):
        if not self.closing:
            if not self.install_exit and (self.downloads.busy() or (self.updater.busy() and self.updater.mode == "downloading")):
                reply = QMessageBox.question(self, "任务进行中", "未完成的下载将在下次启动时等待继续。确定关闭？", QMessageBox.Yes | QMessageBox.Cancel, QMessageBox.Cancel)
                if reply != QMessageBox.Yes:
                    event.ignore()
                    return
            self.closing = True
            self.storage.service.cancelled.set()
            self.downloads.shutdown()
            self.updater.shutdown()
            self.accounts.stop()
            self.library.shutdown()
            self.stall_timer.stop()
            if self.player_dialog:
                try:
                    self.player_dialog.close()
                except RuntimeError:
                    pass
        if self._jobs_running():
            self.page_title.setText("正在安全结束后台任务…")
            event.ignore()
            self.close_timer.start()
            return
        self.close_timer.stop()
        event.accept()

    def _jobs_running(self):
        return bool(self.downloads.active or self.updater.busy() or self.background.active
                    or self.library.pool.active or self.downloads.catalogue_jobs.active or self.downloads.lookup_jobs.active
                    or (self.accounts.process and self.accounts.process.state() != QProcess.NotRunning))

    def _finish_close(self):
        if not self._jobs_running():
            self.close_timer.stop()
            self.close()


def main():
    if "--preview-2.6" in sys.argv and read_settings().get("output"):
        os.environ.pop("VIDEO_DOWNLOADER_OUTPUT", None)
    QApplication.setAttribute(Qt.AA_ShareOpenGLContexts)
    app = QApplication(sys.argv)
    app.setFont(QFont("Segoe UI", 10))
    verification = any(flag in sys.argv for flag in ("--verify-install", "--verify-storage", "--verify-export"))
    if verification:
        from desktop_verify import prepare_fonts
        prepare_fonts()
    # A per-user IPC server brings an existing v2 window forward without
    # monitoring the clipboard or starting a second copy of the same task.
    import hashlib
    server_name = "LocalVideoDownloader-" + hashlib.sha256(str(data_dir()).encode()).hexdigest()[:16]
    socket = QLocalSocket()
    socket.connectToServer(server_name)
    if socket.waitForConnected(200):
        socket.write(b"activate")
        socket.flush()
        socket.waitForBytesWritten(200)
        return 0
    QLocalServer.removeServer(server_name)
    server = QLocalServer()
    server.listen(server_name)
    try:
        startup = not verification and "--preview-2.6" not in sys.argv
        if "--preview-2.6" in sys.argv and "auto_login" not in read_settings():
            save_settings(auto_login=False, auto_update=False)
        window = DownloadWindow(auto_scan=startup, restore_web_login=startup)
    except Exception as error:
        QMessageBox.critical(None, "视频下载器未能启动", "无法读取本地视频库或配置，现有文件已保留。\n\n" + str(error))
        return 1

    def activate():
        connection = server.nextPendingConnection()
        connection.close()
        connection.deleteLater()
        window.showNormal()
        window.raise_()
        window.activateWindow()
    server.newConnection.connect(activate)
    window.show()
    if "--verify-export" in sys.argv:
        from export_verify import verify_export
        verify_export(app, window, sys.argv[sys.argv.index("--verify-export") + 1])
    elif "--verify-storage" in sys.argv:
        from storage_verify import verify_storage
        verify_storage(app, window, sys.argv[sys.argv.index("--verify-storage") + 1])
    elif verification:
        from desktop_verify import verify
        verify(app, window, sys.argv[sys.argv.index("--verify-install") + 1])
    elif len(sys.argv) > 1 and not sys.argv[1].startswith("--"):
        window.url.setText(sys.argv[1])
        QTimer.singleShot(0, lambda: window.submit_link(sys.argv[1]))
    handshake = os.environ.get("VIDEO_DOWNLOADER_UPDATE_HANDSHAKE")
    nonce = os.environ.get("VIDEO_DOWNLOADER_UPDATE_NONCE")
    if handshake and nonce:
        from update_agent import write_json
        QTimer.singleShot(2000, lambda: write_json(handshake, {"version": APP_VERSION, "nonce": nonce, "pid": os.getpid(),
                              "page": window.pages.currentIndex(), "output": str(window.output), "library_count": len(window.store.rows())}))
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
