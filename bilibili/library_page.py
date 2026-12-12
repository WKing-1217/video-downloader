"""Virtualized thumbnail cards, background scanning, safe catalogue actions."""
from collections import OrderedDict
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import subprocess
import threading

from PySide6.QtCore import QAbstractListModel, QEvent, QFileSystemWatcher, QModelIndex, QPoint, QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QDesktopServices, QFont, QImageReader, QPainter, QPainterPath, QPixmap, QPen
from PySide6.QtCore import QItemSelection, QItemSelectionModel, QUrl
from PySide6.QtWidgets import (QAbstractItemView, QFileDialog, QHBoxLayout, QLineEdit, QListView, QMenu,
                              QMessageBox, QPushButton, QStackedWidget, QStyle, QStyledItemDelegate,
                              QToolButton, QVBoxLayout, QWidget)
from async_jobs import BackgroundPool
from media_library import AUDIO_EXTENSIONS, gallery_assets
from library_organizer import (KINDS, SORTS, annotate, details, duplicate_groups, filtered, purge,
                               recycled, source_url, transfer)
from library_tools import FilterDialog, OrganizeDialog, RecycleDialog, SourceDialog
from media_tools import OPERATIONS, run_tool
from tool_dialog import ToolDialog, available_tools
from runtime_paths import data_dir, tool
from ui_theme import COLORS, METRICS, SPACE, icon
from ui_widgets import EmptyState, LocationBar, NoWheelComboBox, clock_text, size_text, text_label


def thumbnail_and_metadata(item, cache):
    path = Path(item["path"])
    if not path.exists():
        return item["id"], {"state": "missing"}
    metadata = json.loads(item["metadata"])
    is_audio = item["kind"] == "audio" or path.suffix.casefold() in AUDIO_EXTENSIONS
    source = path
    result = {}
    if item["kind"] == "gallery":
        assets = gallery_assets(path, metadata)
        source = next((Path(asset["path"]) for asset in assets if asset["kind"] == "image" and Path(asset["path"]).is_file()), path)
    elif item["state"] == "pending":
        probe = subprocess.run([tool("ffprobe"), "-v", "error", "-show_format", "-show_streams", "-of", "json", str(path)],
                               capture_output=True, encoding="utf-8", errors="replace", timeout=12,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        try:
            data = json.loads(probe.stdout)
            duration = float(data.get("format", {}).get("duration") or 0)
            stream_kind = "audio" if is_audio else "video"
            valid = any(stream.get("codec_type") == stream_kind for stream in data.get("streams", []))
            if probe.returncode or not valid or duration <= 0:
                return item["id"], {"state": "unreadable"}
            result.update(duration=duration, size=path.stat().st_size, state="ready")
            if not is_audio:
                video = next(s for s in data["streams"] if s.get("codec_type") == "video")
                metadata.update(width=video.get("width"), height=video.get("height"))
                result["metadata"] = json.dumps(metadata, ensure_ascii=False)
        except (ValueError, TypeError):
            return item["id"], {"state": "unreadable"}
    if is_audio:
        # Audio has no video frame. Resolve its pending duration once, then keep
        # the library's lightweight placeholder instead of invoking FFmpeg.
        return item["id"], result
    if item["kind"] in {"image", "gallery"} and not details(item)[2]:
        dimensions = QImageReader(str(source)).size()
        if dimensions.isValid():
            metadata.update(width=dimensions.width(), height=dimensions.height())
            result["metadata"] = json.dumps(metadata, ensure_ascii=False)
    signature = f"{path}|{item['mtime']}|{item['size']}"
    final = Path(cache) / (hashlib.sha256(signature.encode()).hexdigest() + ".jpg")
    if final.is_file():
        return item["id"], {**result, "thumb": str(final)}
    temporary = final.with_suffix(".tmp.jpg")
    command = [tool("ffmpeg"), "-v", "error", "-nostdin", "-y"]
    if item["kind"] != "gallery":
        command += ["-ss", str(min(4, (result.get("duration") or item["duration"] or 0) / 10))]
    command += ["-i", str(source), "-frames:v", "1", "-vf",
                "scale=480:270:force_original_aspect_ratio=decrease,pad=480:270:(ow-iw)/2:(oh-ih)/2:color=0x18202d",
                "-q:v", "3", "-threads", "1", str(temporary)]
    try:
        run = subprocess.run(command, capture_output=True, timeout=15,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if run.returncode == 0 and temporary.is_file() and temporary.stat().st_size:
            temporary.replace(final)
            result["thumb"] = str(final)
    finally:
        temporary.unlink(missing_ok=True)
    return item["id"], result


class MediaModel(QAbstractListModel):
    Row = Qt.UserRole + 1
    record_changed = Signal(int, object)

    def __init__(self, store, pool, parent=None):
        super().__init__(parent)
        self.store, self.pool = store, pool
        self.rows = []
        self.all_rows = []
        self.query = ""
        self.oldest = False
        self.sort_index = 0
        self.criteria = {}
        self.requested = set()
        self.pixmaps = OrderedDict()
        self.cache = data_dir() / "thumbnails"
        self.cache.mkdir(exist_ok=True)
        self.closing = False
        self.paused = False

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid() or not 0 <= index.row() < len(self.rows):
            return None
        item = self.rows[index.row()]
        if role == Qt.DisplayRole:
            return item["title"]
        if role == self.Row:
            return item
        if role == Qt.ToolTipRole:
            return item["title"] + "\n" + item["path"]

    def set_rows(self, rows):
        self.all_rows = rows
        self.filter(self.query, self.sort_index)

    def filter(self, query, oldest=False):
        self.query, self.sort_index = query.strip().casefold(), int(oldest)
        self.oldest = self.sort_index == 1
        rows = filtered(self.all_rows, self.query, self.sort_index, **self.criteria)
        self.beginResetModel()
        self.rows = rows
        self.endResetModel()

    def thumbnail(self, item):
        thumb = item.get("thumb")
        if thumb and Path(thumb).is_file():
            if thumb not in self.pixmaps:
                self.pixmaps[thumb] = QPixmap(thumb)
                while len(self.pixmaps) > 100:
                    self.pixmaps.popitem(last=False)
            else:
                self.pixmaps.move_to_end(thumb)
            return self.pixmaps[thumb]
        key = (item["id"], item["path"], item["mtime"], item["size"], hash(item["metadata"]))
        if key not in self.requested and item["state"] != "missing" and not self.closing and not self.paused:
            # The delegate calls this for visible rows, not for every file.
            self.requested.add(key)
            def work(record=dict(item)):
                result = thumbnail_and_metadata(record, self.cache)
                if result[1] and not self.store.update(result[0], expected=record, **result[1]):
                    return result[0], {}
                return result
            self.pool.submit(work, self._thumbnail_ready)
        return None

    def _thumbnail_ready(self, result):
        identifier, values = result
        if not values or self.closing:
            return
        for item in self.all_rows:
            if item["id"] == identifier:
                item.update(values)
        for row, item in enumerate(self.rows):
            if item["id"] == identifier:
                self.dataChanged.emit(self.index(row), self.index(row))
        self.record_changed.emit(identifier, values)


class MediaDelegate(QStyledItemDelegate):
    @staticmethod
    def delete_rect(rect):
        return QRect(rect.right() - METRICS["card_inset"] - 40, rect.top() + METRICS["card_inset"] + 8, 32, 32)

    def sizeHint(self, option, index):
        view = self.parent()
        size = view.gridSize() if isinstance(view, QListView) else QSize()
        return size if size.isValid() else QSize(METRICS["card_width"], METRICS["card_height"])

    def paint(self, painter, option, index):
        item = index.data(MediaModel.Row)
        if not item:
            return
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        inset_size = METRICS["card_inset"]
        card = option.rect.adjusted(inset_size, inset_size, -inset_size, -SPACE["sm"])
        selected = bool(option.state & (QStyle.State_Selected | QStyle.State_HasFocus))
        hovered = bool(option.state & QStyle.State_MouseOver)
        painter.setPen(QPen(QColor(COLORS["accent"] if selected else COLORS["border"]), 2 if selected else 1))
        painter.setBrush(QColor(COLORS["surface"]))
        radius = METRICS["radius"]
        painter.drawRoundedRect(card, radius, radius)
        picture = QRect(card.left(), card.top(), card.width(), round(card.width() * 9 / 16))
        clip = QPainterPath()
        clip.addRoundedRect(card.adjusted(1, 1, -1, -1), radius, radius)
        painter.setClipPath(clip)
        pixmap = index.model().thumbnail(item)
        if pixmap and not pixmap.isNull():
            painter.drawPixmap(picture, pixmap)
        else:
            painter.fillRect(picture, QColor(COLORS["thumb"]))
            placeholder = QRect(0, 0, METRICS["badge_icon"], METRICS["badge_icon"])
            placeholder.moveCenter(picture.center())
            icon("play" if item["kind"] == "video" else "nav-library", COLORS["muted"]).paint(painter, placeholder)
        font = QFont("Segoe UI")
        font.setPixelSize(METRICS["caption"])
        font.setWeight(QFont.Medium)
        painter.setFont(font)
        duration = clock_text(item["duration"]) if item["duration"] else KINDS.get(item["kind"], "作品")
        badge_width = painter.fontMetrics().horizontalAdvance(duration) + SPACE["lg"]
        badge = QRect(picture.right() - badge_width - SPACE["sm"], picture.bottom() - 30, badge_width, SPACE["xxl"])
        overlay = QColor(COLORS["overlay"])
        overlay.setAlpha(210)
        painter.setPen(Qt.NoPen)
        painter.setBrush(overlay)
        painter.drawRoundedRect(badge, SPACE["xs"], SPACE["xs"])
        painter.setPen(QColor(COLORS["white"]))
        painter.drawText(badge, Qt.AlignCenter, duration)
        flags = " · ".join(label for label, prop in (("置顶", "pinned"), ("收藏", "favorite")) if item.get(prop))
        if flags:
            mark = QRect(picture.left() + SPACE["sm"], picture.top() + SPACE["sm"],
                         painter.fontMetrics().horizontalAdvance(flags) + SPACE["lg"], SPACE["xxl"])
            painter.setPen(Qt.NoPen)
            painter.setBrush(overlay)
            painter.drawRoundedRect(mark, SPACE["xs"], SPACE["xs"])
            painter.setPen(QColor(COLORS["white"]))
            painter.drawText(mark, Qt.AlignCenter, flags)
        if hovered or selected:
            play = QRect(0, 0, 36, 36)
            play.moveCenter(picture.center())
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(COLORS["surface"]))
            painter.drawEllipse(play)
            icon("play", COLORS["accent"]).paint(painter, play.adjusted(8, 8, -8, -8))
            delete = self.delete_rect(option.rect)
            painter.setBrush(QColor(COLORS["surface"]))
            painter.drawRoundedRect(delete, SPACE["sm"], SPACE["sm"])
            icon("trash", COLORS["text"]).paint(painter, delete.adjusted(7, 7, -7, -7))
        painter.setClipping(False)
        inset = card.adjusted(SPACE["md"], picture.height() + SPACE["sm"], -SPACE["md"], -SPACE["sm"])
        painter.setPen(QColor(COLORS["text"]))
        font = QFont("Microsoft YaHei UI")
        font.setPixelSize(METRICS["body"])
        font.setWeight(QFont.Medium)
        painter.setFont(font)
        metrics = painter.fontMetrics()
        text = metrics.elidedText(item["title"], Qt.ElideRight, inset.width())
        painter.drawText(QRect(inset.left(), inset.top(), inset.width(), SPACE["xxl"]), Qt.AlignVCenter, text)
        font.setPixelSize(METRICS["caption"])
        font.setWeight(QFont.Normal)
        painter.setFont(font)
        painter.setPen(QColor(COLORS["muted"]))
        platform, author, _, _ = details(item)
        description = platform if platform != "本地" else "本地" + KINDS.get(item["kind"], "作品")
        if item["kind"] in {"image", "audio"}:
            description = Path(item["path"]).suffix.lstrip(".").upper() + (" · " + platform if platform != "本地" else "")
        if author:
            description += " · " + author
        duplicates = index.model().criteria.get("duplicates")
        if isinstance(duplicates, dict) and item["id"] in duplicates:
            description = f"重复组 {duplicates[item['id']]} · " + description
        if item["state"] == "missing":
            description = "文件已移动或删除"
            painter.setPen(QColor(COLORS["danger"]))
        elif item["state"] == "unreadable":
            description = "无法读取，点击查看原因"
            painter.setPen(QColor(COLORS["danger"]))
        painter.drawText(QRect(inset.left(), inset.top() + 28, inset.width(), SPACE["xl"]), Qt.AlignVCenter,
                         painter.fontMetrics().elidedText(description + " · " + size_text(item["size"]), Qt.ElideRight, inset.width()))
        painter.setPen(QColor(COLORS["muted"]))
        painter.drawText(QRect(inset.left(), inset.top() + 50, inset.width(), SPACE["xl"]), Qt.AlignVCenter,
                         datetime.fromtimestamp(item["completed"]).strftime("%Y.%m.%d  %H:%M"))
        painter.restore()


class MediaGrid(QListView):
    open_requested = Signal(object)
    delete_requested = Signal(object)
    delete_selection = Signal()
    multi = False

    def mouseReleaseEvent(self, event):
        super().mouseReleaseEvent(event)
        if event.button() == Qt.LeftButton:
            index = self.indexAt(event.position().toPoint())
            if index.isValid():
                if MediaDelegate.delete_rect(self.visualRect(index)).contains(event.position().toPoint()):
                    self.delete_requested.emit(index.data(MediaModel.Row))
                elif not self.multi and not event.modifiers() & (Qt.ControlModifier | Qt.ShiftModifier):
                    self.open_requested.emit(index.data(MediaModel.Row))

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Delete and self.currentIndex().isValid():
            self.delete_selection.emit()
            event.accept()
        elif event.key() in {Qt.Key_Return, Qt.Key_Enter} and self.currentIndex().isValid():
            self.open_requested.emit(self.currentIndex().data(MediaModel.Row))
            event.accept()
        else:
            super().keyPressEvent(event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.update_grid()

    def viewportEvent(self, event):
        if event.type() == QEvent.Resize:
            QTimer.singleShot(0, self.update_grid)
        return super().viewportEvent(event)

    def update_grid(self):
        width = max(220, self.viewport().width())
        columns = max(1, width // METRICS["card_width"])
        # Keep enough space for a scrollbar even while a hidden page's layout
        # still reports its previous viewport width.
        cell = (width - METRICS["gap"]) // columns
        size = QSize(cell, round((cell - METRICS["card_inset"] * 2) * 9 / 16) + METRICS["card_footer"])
        if self.gridSize() != size:
            self.setGridSize(size)


class LibraryPage(QWidget):
    open_requested = Signal(object)
    extract_audio_requested = Signal(object)
    download_requested = Signal()
    output_changed = Signal(str)
    refreshed = Signal(object)
    log = Signal(str)
    before_delete = Signal(object)
    redownload_requested = Signal(str)
    transcribe_requested = Signal(object)

    def __init__(self, store, output, parent=None):
        super().__init__(parent)
        self.store, self.output = store, Path(output)
        self.pool = BackgroundPool(self, 2)
        self.scan_cancel = threading.Event()
        self.scanning = False
        self.closing = False
        self.storage_busy = False
        self.can_delete = lambda: True
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(SPACE["lg"])
        toolbar = QHBoxLayout()
        toolbar.setSpacing(SPACE["md"])
        self.search = QLineEdit()
        self.search.setObjectName("searchInput")
        self.search.setPlaceholderText("搜索作品、作者或标签")
        self.search.setAccessibleName("搜索作品、作者或标签")
        self.search.installEventFilter(self)
        self.search.setMinimumWidth(METRICS["control_height"] * 2)
        self.search.addAction(icon("search", COLORS["muted"]), QLineEdit.LeadingPosition)
        self.search.setClearButtonEnabled(True)
        toolbar.addWidget(self.search, 1)
        self.sort = NoWheelComboBox()
        self.sort.setAccessibleName("作品排序")
        self.sort.setMaximumWidth(METRICS["control_height"] * 4)
        self.sort.addItems(SORTS)
        toolbar.addWidget(self.sort)
        self.filter_button = QPushButton("筛选")
        self.filter_button.clicked.connect(self.show_filters)
        toolbar.addWidget(self.filter_button)
        self.manage = QPushButton("管理")
        self.manage.clicked.connect(self.management_menu)
        toolbar.addWidget(self.manage)
        self.refresh_button = QToolButton()
        self.refresh_button.setObjectName("sidebarAction")
        self.refresh_button.setFixedSize(METRICS["control_height"], METRICS["control_height"])
        self.refresh_button.setIcon(icon("nav-update", COLORS["muted"]))
        self.refresh_button.setToolTip("刷新")
        self.refresh_button.setAccessibleName("刷新")
        self.refresh_button.clicked.connect(self.refresh)
        toolbar.addWidget(self.refresh_button)
        layout.addLayout(toolbar)
        status = QHBoxLayout()
        status.setSpacing(SPACE["sm"])
        self.notice = text_label("正在导入原有视频…", role="muted", wrap=True)
        status.addWidget(self.notice, 1)
        self.clear_filter = QPushButton("重置筛选")
        self.clear_filter.setObjectName("link")
        self.clear_filter.clicked.connect(self.reset_filters)
        status.addWidget(self.clear_filter)
        self.multi = QPushButton("多选")
        self.multi.setObjectName("link")
        self.multi.setCheckable(True)
        self.multi.toggled.connect(self.toggle_multi)
        status.addWidget(self.multi)
        self.audio_button = QPushButton("MP3")
        self.audio_button.setAccessibleName("将所选视频导出为 MP3")
        self.audio_button.setToolTip("将所选视频导出为 MP3")
        self.audio_button.setEnabled(False)
        self.audio_button.clicked.connect(self.extract_selected_audio)
        self.audio_button.setObjectName("link")
        status.addWidget(self.audio_button)
        self.delete_button = QToolButton()
        self.delete_button.setObjectName("sidebarAction")
        self.delete_button.setFixedSize(METRICS["control_height"], METRICS["control_height"])
        self.delete_button.setIcon(icon("trash", COLORS["text"]))
        self.delete_button.setAccessibleName("删除所选作品")
        self.delete_button.setToolTip("删除所选作品 · Delete")
        self.delete_button.setEnabled(False)
        self.delete_button.clicked.connect(self.delete_selected)
        status.addWidget(self.delete_button)
        layout.addLayout(status)
        self.model = MediaModel(store, self.pool, self)
        self.grid = MediaGrid()
        self.grid.setObjectName("libraryGrid")
        self.grid.setAccessibleName("作品列表，回车打开，Delete 删除，右键管理文件")
        self.grid.setMouseTracking(True)
        self.grid.setViewMode(QListView.IconMode)
        self.grid.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.grid.setResizeMode(QListView.Adjust)
        self.grid.setMovement(QListView.Static)
        self.grid.setWrapping(True)
        self.grid.setUniformItemSizes(True)
        self.grid.setVerticalScrollMode(QListView.ScrollPerPixel)
        self.grid.setModel(self.model)
        self.grid.setItemDelegate(MediaDelegate(self.grid))
        self.grid.open_requested.connect(self.open_requested)
        self.grid.delete_requested.connect(self.delete_file)
        self.grid.delete_selection.connect(self.delete_selected)
        self.grid.selectionModel().selectionChanged.connect(self.update_actions)
        self.grid.selectionModel().currentChanged.connect(self.update_actions)
        self.grid.setContextMenuPolicy(Qt.CustomContextMenu)
        self.grid.customContextMenuRequested.connect(self.context_menu)
        self.empty = EmptyState("暂无视频", "", action="下载")
        self.empty.activated.connect(self._empty_action)
        self.results = QStackedWidget()
        self.results.addWidget(self.grid)
        self.results.addWidget(self.empty)
        layout.addWidget(self.results, 1)
        self.search.textChanged.connect(self.filter)
        self.sort.currentIndexChanged.connect(self.filter)
        self.location_bar = LocationBar(self.output)
        self.location = self.location_bar.location
        self.folder_button = self.location_bar.folder_button
        self.choose_button = self.location_bar.choose_button
        self.location_bar.open_requested.connect(self.open_folder)
        self.location_bar.change_requested.connect(self.choose_output)
        layout.addWidget(self.location_bar)
        self.watcher = QFileSystemWatcher(self)
        self.debounce = QTimer(self)
        self.debounce.setSingleShot(True)
        self.debounce.setInterval(1200)
        self.debounce.timeout.connect(self.refresh)
        self.watcher.directoryChanged.connect(lambda _: self.debounce.start())
        self.periodic = QTimer(self)
        self.periodic.setInterval(25000)
        self.periodic.timeout.connect(self.refresh)
        self.periodic.start()
        self.store.add_root(self.output)
        self.reload()

    def eventFilter(self, watched, event):
        if watched is getattr(self, "search", None) and event.type() == QEvent.Resize:
            width = event.size().width()
            hint = "搜索作品、作者或标签" if width >= 210 else "搜索作品" if width >= 128 else "搜索"
            self.search.setPlaceholderText(hint)
        return super().eventFilter(watched, event)

    def filter(self, *_):
        self.model.filter(self.search.text(), self.sort.currentIndex())
        self._notice()

    def _notice(self):
        missing = sum(item["state"] == "missing" for item in self.model.all_rows)
        text = f"共 {len(self.model.all_rows)} 个作品"
        if missing:
            text += f"，其中 {missing} 个文件已移动或删除"
        if self.search.text() or self.model.criteria:
            text += f" · 找到 {len(self.model.rows)} 个"
        if "duplicates" in self.model.criteria:
            text += " · 内容重复"
        self.clear_filter.setVisible(bool(self.model.criteria))
        self.filter_button.setText("已筛选" if self.model.criteria else "筛选")
        self.notice.setText(text)
        self.results.setCurrentWidget(self.grid if self.model.rows else self.empty)
        searching = bool(self.search.text() or self.model.criteria)
        self.empty.title.setText("未找到作品" if searching else "暂无作品")
        self.empty.hint.setText("")
        self.empty.button.setText("重置筛选" if searching else "下载")
        self.update_actions()

    def update_actions(self, *_):
        records = self.selected()
        item = records[0] if len(records) == 1 else None
        self.manage.setText(f"管理 ({len(records)})" if len(records) > 1 else "管理")
        self.delete_button.setEnabled(bool(records) and not self.storage_busy)
        self.audio_button.setEnabled(bool(item) and item["kind"] == "video"
                                     and Path(item["path"]).is_file() and not self.storage_busy)

    def extract_selected_audio(self):
        records = self.selected()
        if len(records) == 1 and records[0]["kind"] == "video" and not self.storage_busy:
            self.extract_audio_requested.emit(records[0])

    def _empty_action(self):
        if self.search.text() or self.model.criteria:
            self.reset_filters()
        else:
            self.download_requested.emit()

    def reload(self):
        if not self.closing:
            selection = {r["id"] for r in self.selected()}
            self.model.set_rows(self.store.rows())
            if selection:
                selected = QItemSelection()
                for index, row in enumerate(self.model.rows):
                    if row["id"] in selection:
                        selected.select(self.model.index(index), self.model.index(index))
                self.grid.selectionModel().select(selected, QItemSelectionModel.ClearAndSelect)
            self._notice()
            self.refreshed.emit(self.model.all_rows)

    def refresh(self):
        if self.scanning or self.closing or self.storage_busy:
            return
        self.scanning = True
        self.refresh_button.setEnabled(False)
        self.notice.setText("正在同步本地文件…")
        self.pool.submit(lambda: self.store.scan(self.scan_cancel), self._scanned, self._scan_error)

    def _scanned(self, count):
        self.scanning = False
        self.refresh_button.setEnabled(not self.storage_busy)
        self.reload()
        roots = [path for path in self.store.roots() if Path(path).is_dir()]
        existing = set(self.watcher.directories())
        removed = list(existing - set(roots))
        if removed:
            self.watcher.removePaths(removed)
        added = [path for path in roots if path not in existing][:128]
        if added:
            self.watcher.addPaths(added)

    def _scan_error(self, error):
        self.scanning = False
        self.refresh_button.setEnabled(not self.storage_busy)
        self.notice.setText("同步未完成，可点击刷新重试。已有记录仍保留。")
        self.log.emit("视频库扫描：" + error)

    def open_folder(self):
        try:
            self.output.mkdir(parents=True, exist_ok=True)
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.output)))
        except OSError as error:
            self.notice.setText("无法打开目录：" + str(error))

    def choose_output(self):
        folder = QFileDialog.getExistingDirectory(self, "选择视频下载位置", str(self.output))
        if folder:
            self.output_changed.emit(folder)

    def set_output(self, folder):
        self.output = Path(folder)
        self.store.add_root(self.output)
        self.location.setText(str(self.output))
        self.refresh()

    def set_storage_busy(self, busy):
        self.storage_busy = self.model.paused = busy
        self.grid.setEnabled(not busy)
        self.search.setEnabled(not busy)
        self.sort.setEnabled(not busy)
        self.filter_button.setEnabled(not busy)
        self.clear_filter.setEnabled(not busy)
        self.manage.setEnabled(not busy)
        self.multi.setEnabled(not busy)
        self.choose_button.setEnabled(not busy)
        self.refresh_button.setEnabled(not busy and not self.scanning)
        self.update_actions()
        self.watcher.blockSignals(busy)
        if busy:
            self.periodic.stop()
            self.debounce.stop()
        elif not self.closing:
            self.periodic.start()

    def selected(self):
        indices = sorted(self.grid.selectionModel().selectedIndexes(), key=lambda idx: idx.row())
        return [index.data(MediaModel.Row) for index in indices if index.isValid()]

    def toggle_multi(self, enabled):
        self.grid.multi = enabled
        self.multi.setText("完成" if enabled else "多选")
        self.grid.setSelectionMode(QAbstractItemView.MultiSelection if enabled else QAbstractItemView.ExtendedSelection)
        if not enabled:
            self.grid.clearSelection()

    def reset_filters(self):
        self.model.criteria = {}
        self.search.clear()
        self.filter()

    def show_filters(self):
        dialog = FilterDialog(self.model.all_rows, self.model.criteria, self)
        if dialog.exec():
            self.model.criteria = dialog.options()
            self.filter()
        dialog.deleteLater()

    def management_menu(self):
        menu = QMenu(self)
        records = self.selected()
        if records:
            self.populate_menu(menu, records)
            menu.addSeparator()
        menu.addAction("全选当前作品", self.grid.selectAll).setEnabled(bool(self.model.rows))
        menu.addAction("查找重复文件", self.find_duplicates)
        menu.addAction("回收站", self.show_recycle)
        menu.exec(self.manage.mapToGlobal(QPoint(0, self.manage.height())))
        menu.deleteLater()

    def context_menu(self, point):
        index = self.grid.indexAt(point)
        item = index.data(MediaModel.Row)
        if not item:
            return
        menu = QMenu(self)
        records = self.selected() if self.grid.selectionModel().isSelected(index) else [item]
        self.populate_menu(menu, records)
        menu.exec(self.grid.viewport().mapToGlobal(point))
        menu.deleteLater()

    def populate_menu(self, menu, records):
        item = records[0] if len(records) == 1 else None
        if item:
            menu.addAction("播放 / 查看作品", lambda: self.open_requested.emit(item))
            menu.addAction("作品详情", lambda: self.show_details(item))
            url = source_url(item)
            if url:
                menu.addAction("重新下载", lambda: self.redownload_requested.emit(url))
            if item["kind"] == "video":
                extract = menu.addAction("导出 MP3", lambda: self.extract_audio_requested.emit(item))
                extract.setEnabled(Path(item["path"]).is_file() and not self.storage_busy)
        tools = available_tools(records)
        if tools:
            submenu = menu.addMenu("媒体工具")
            for operation in tools:
                submenu.addAction(OPERATIONS[operation] + "…",
                                  lambda checked=False, op=operation: self.show_tool(op, records))
            if item and item["kind"] in {"audio", "video"}:
                submenu.addSeparator()
                submenu.addAction("语音识别与翻译…", lambda: self.transcribe_requested.emit(item))
        menu.addSeparator()
        for key, label in (("favorite", "收藏"), ("pinned", "置顶")):
            enabled = not all(record.get(key) for record in records)
            menu.addAction(label if enabled else "取消" + label,
                           lambda checked=False, field=key, value=enabled: self.annotate(records, {field: value}))
        menu.addAction("分组与标签…", lambda: self.organize(records))
        menu.addAction("移动到文件夹…", lambda: self.choose_folder(records))
        if item:
            menu.addAction("打开所在文件夹", lambda: self.reveal(item))
            menu.addAction("复制文件路径", lambda: self._copy_path(item))
        menu.addSeparator()
        if item:
            menu.addAction("移除记录，保留文件", lambda: self.remove_record(item))
        menu.addAction("移至回收站…", lambda: self.trash(records))

    def show_details(self, item):
        dialog = SourceDialog(item, self)
        dialog.exec()
        dialog.deleteLater()

    def annotate(self, records, changes):
        if changes:
            annotate(self.store, [r["id"] for r in records], **changes)
            self.reload()

    def organize(self, records):
        dialog = OrganizeDialog(records, self.model.all_rows, self)
        if dialog.exec():
            self.annotate(records, dialog.options())
        dialog.deleteLater()

    def _job(self, message, operation, done):
        """Serialize mutations with thumbnail/scan jobs and output migration."""
        if self.closing or self.storage_busy:
            return False
        self.set_storage_busy(True)
        self.notice.setText(message)

        def finish(result=None, error=None):
            if self.closing:
                return
            self.set_storage_busy(False)
            self.reload()
            if error:
                self.notice.setText("操作未完成。")
                self.log.emit(str(error))
                QMessageBox.warning(self, "操作未完成", str(error))
            else:
                done(result)

        def start():
            if self.closing:
                return
            if self.pool.active:
                QTimer.singleShot(50, start)
                return
            self.notice.setText(message)
            self.pool.submit(operation, finish, lambda error: finish(error=error))

        start()
        return True

    def show_tool(self, operation, records):
        dialog = ToolDialog(operation, records, self)
        if dialog.exec():
            options = dialog.options()
            self.process_media(options)
        dialog.deleteLater()

    def process_media(self, options):
        output = self.output

        def run():
            result = run_tool(output=output, **options)
            if result["kind"] != "subtitle":
                self.store.upsert(result["path"], result, completed=True)
            return result

        def done(result):
            self.notice.setText("已保存 · " + Path(result["path"]).name)

        self._job("正在处理并校验新文件…", run, done)

    def find_duplicates(self):
        rows = list(self.model.all_rows)

        def done(groups):
            self.search.clear()
            identifiers = {identifier: number for number, group in enumerate(groups, 1) for identifier in group}
            self.model.criteria = {"duplicates": identifiers} if groups else {}
            self.filter()
            if groups:
                self.notice.setText(f"找到 {len(groups)} 组相同文件 · 共 {len(self.model.rows)} 个")
            else:
                self.notice.setText("未发现内容相同的文件。")

        self._job("正在比对文件内容…", lambda: duplicate_groups(rows, self.scan_cancel), done)

    def show_recycle(self):
        dialog = RecycleDialog(recycled(self.store), self)
        if dialog.exec():
            self.transfer(dialog.selected, dialog.action)
        dialog.deleteLater()

    def choose_folder(self, records):
        target = QFileDialog.getExistingDirectory(self, "选择作品的新文件夹", str(self.output))
        if not target:
            return
        if QMessageBox.question(self, "移动作品", f"将 {len(records)} 个作品移动到以下位置？\n{target}",
                                QMessageBox.Yes | QMessageBox.Cancel, QMessageBox.Cancel) == QMessageBox.Yes:
            self.transfer(records, "move", target)

    def transfer(self, records, action, target=None):
        if self.storage_busy or self.closing:
            return False
        if not self.can_delete():
            self.notice.setText("请先完成目录迁移或旧文件清理。")
            return False
        for item in records:
            self.before_delete.emit(item)

        def done(result):
            if action == "purge":
                self.notice.setText("已彻底删除。")
                return
            saved, errors = result
            status = {"trash": "已移至回收站", "move": "移动完成", "restore": "还原完成"}
            self.notice.setText(f"{status[action]} · {len(saved)} 个作品")
            if errors:
                QMessageBox.warning(self, "部分作品未处理", "\n\n".join(errors[:5]))

        def run():
            if action == "purge":
                return purge(self.store, records)
            return transfer(self.store, records, action, target)

        return self._job("正在整理文件…", run, done)

    def _copy_path(self, item):
        from PySide6.QtWidgets import QApplication
        QApplication.clipboard().setText(item["path"])

    def reveal(self, item):
        path = Path(item["path"])
        if os.name == "nt" and path.exists():
            # Explorer's /select argument is passed as one literal argv item.
            subprocess.Popen(["explorer.exe", "/select,", str(path)], creationflags=subprocess.CREATE_NO_WINDOW)
        else:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.parent)))

    def remove_record(self, item):
        self.store.remove_record(item["id"])
        self.reload()
        self.notice.setText("已移除下载记录，本地文件保留。")

    def delete_selected(self):
        self.trash(self.selected())

    def delete_file(self, item):
        return self.trash([item] if item else [])

    def trash(self, records):
        if self.storage_busy or not records:
            return False
        if not self.can_delete():
            self.notice.setText("请先完成目录迁移或旧文件清理，再删除作品。")
            return False
        dialog = QMessageBox(self)
        dialog.setWindowTitle("移至回收站")
        dialog.setTextFormat(Qt.PlainText)
        description = records[0]["title"] if len(records) == 1 else f"已选 {len(records)} 个作品"
        dialog.setText("将作品和本地文件移至回收站？可从「管理」中还原。\n\n" + description)
        dialog.setStandardButtons(QMessageBox.Yes | QMessageBox.Cancel)
        dialog.setDefaultButton(QMessageBox.Cancel)
        if dialog.exec() != QMessageBox.Yes:
            return False
        return self.transfer(records, "trash")

    def after_media_idle(self, action):
        self.set_storage_busy(True)
        self.notice.setText("正在准备删除…")
        def perform():
            if self.closing:
                return
            if self.pool.active:
                QTimer.singleShot(50, perform)
                return
            try:
                action()
            finally:
                self.set_storage_busy(False)
                self.reload()
                self.refresh()
        perform()

    def shutdown(self):
        self.closing = self.model.closing = True
        self.scan_cancel.set()
        self.pool.discard_queued()
        self.periodic.stop()
        self.debounce.stop()
