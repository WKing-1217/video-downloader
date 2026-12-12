"""Choose a local media transformation; conversion itself runs in the library pool."""
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QAbstractItemView, QDialog, QDoubleSpinBox, QFileDialog,
                                QFormLayout, QHBoxLayout, QListWidget, QListWidgetItem,
                                QPushButton, QVBoxLayout)
from media_library import gallery_assets
from library_organizer import metadata
from media_tools import OPERATIONS
from ui_theme import COLORS, DIALOG, METRICS, SPACE
from ui_widgets import ElidedLabel, NoWheelComboBox, text_label

TOOL_VIEW = {"width": DIALOG["search_min_width"] + SPACE["page"] * 2,
             "list_height": METRICS["control_height"] * 4,
             "item_height": METRICS["control_height"]}


def available_tools(records):
    kinds = {row["kind"] for row in records}
    if len(records) > 1:
        return ["merge"] if kinds == {"video"} else ["slideshow"] if kinds == {"image"} else []
    if kinds == {"video"}:
        return ["trim", "compress", "gif", "snapshot", "merge", "mute", "convert",
                "extract_subtitles", "embed_subtitles"]
    if kinds == {"audio"}:
        return ["trim", "convert"]
    if kinds == {"image"} or (kinds == {"gallery"} and any(
            a.get("kind") == "image" for a in metadata(records[0]).get("assets", []))):
        return ["slideshow"]
    return []


class ToolDialog(QDialog):
    """Only expose parameters applicable to the operation the user chose."""
    def __init__(self, operation, records, parent=None):
        super().__init__(parent)
        self.operation = operation
        self.setWindowTitle(OPERATIONS[operation])
        self.setMinimumWidth(TOOL_VIEW["width"])
        self.layout_box = layout = QVBoxLayout(self)
        layout.setContentsMargins(*[SPACE["xxl"]] * 4)
        layout.setSpacing(SPACE["lg"])
        self.sources = [row["path"] for row in records]
        self.params = {}
        self.music = self.subtitle = ""
        first = records[0]
        if first["kind"] == "gallery":
            assets = gallery_assets(first["path"], metadata(first))
            self.sources = [a["path"] for a in assets if a["kind"] == "image"]
            self.music = next((a["path"] for a in assets if a["kind"] == "music"), "")
        if operation in {"merge", "slideshow"}:
            layout.addWidget(text_label("拖动调整顺序", role="muted"))
            self.files = QListWidget()
            self.files.setObjectName("assetList")
            self.files.setAccessibleName("处理顺序")
            self.files.setMinimumHeight(TOOL_VIEW["list_height"])
            self.files.setDragDropMode(QAbstractItemView.InternalMove)
            self.files.setDefaultDropAction(Qt.MoveAction)
            self.add_files(self.sources)
            layout.addWidget(self.files)
            row = QHBoxLayout()
            add = QPushButton("添加视频" if operation == "merge" else "添加图片")
            add.clicked.connect(self.browse)
            row.addWidget(add)
            remove = QPushButton("移出列表")
            remove.clicked.connect(self.remove_row)
            row.addWidget(remove)
            row.addStretch()
            layout.addLayout(row)
        else:
            layout.addWidget(ElidedLabel(first["title"], role="sectionTitle"))
        self.form = form = QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        form.setSpacing(SPACE["md"])
        duration = float(first.get("duration") or 0)
        if operation in {"trim", "gif", "snapshot"}:
            self.number("start", "截图时间" if operation == "snapshot" else "开始时间", 0, 0,
                        duration or 86400)
        if operation in {"trim", "gif"}:
            self.number("end", "结束时间", min(duration or 5, 5) if operation == "gif" else duration,
                        0, duration or 86400)
            self.params["end"].setSpecialValueText("到结尾")
        if operation == "compress":
            # Do not default to making a small clip substantially larger.
            self.number("target_mb", "目标大小", max(0.1, round(first["size"] / 2097152, 2)),
                        0.1, 65536, " MiB")
        if operation == "convert":
            self.format = NoWheelComboBox()
            self.format.setAccessibleName("输出格式")
            self.format.addItems(["MP3", "FLAC", "WAV", "M4A"] if first["kind"] == "audio"
                                 else ["MP4", "MKV", "MOV", "WEBM"])
            form.addRow("输出格式", self.format)
        if operation == "slideshow":
            self.number("seconds", "每张时长", 3, 0.1, 600)
            self.select_file("music", "配乐")
        if operation == "embed_subtitles":
            existing = metadata(first).get("subtitle_path")
            if existing and Path(existing).is_file():
                self.subtitle = existing
            self.select_file("subtitle", "字幕")
        if operation == "extract_subtitles":
            form.addRow(text_label("将第一条文字字幕保存为 SRT。", role="muted"))
        if form.rowCount():
            layout.addLayout(form)
        self.error = text_label("", role="muted", wrap=True)
        self.error.hide()
        layout.addWidget(self.error)
        buttons = QHBoxLayout()
        buttons.addStretch()
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        buttons.addWidget(cancel)
        self.submit = QPushButton("导出 MKV" if operation == "embed_subtitles" else "导出新文件")
        self.submit.setObjectName("primary")
        self.submit.setDefault(True)
        self.submit.clicked.connect(self.validate)
        buttons.addWidget(self.submit)
        layout.addLayout(buttons)

    def add_files(self, paths):
        for path in paths:
            item = QListWidgetItem(Path(path).name)
            item.setData(Qt.UserRole, str(path))
            item.setToolTip(str(path))
            self.files.addItem(item)

    def browse(self):
        pattern = ("视频 (*.mp4 *.mkv *.mov *.webm *.avi *.flv *.m4v *.ts)" if self.operation == "merge"
                   else "图片 (*.png *.jpg *.jpeg *.webp *.bmp *.avif *.heic *.heif *.gif *.tif *.tiff)")
        paths, _ = QFileDialog.getOpenFileNames(self, "添加文件", "", pattern)
        self.add_files(paths)

    def remove_row(self):
        if self.files.currentRow() >= 0:
            self.files.takeItem(self.files.currentRow())

    def number(self, key, label, value, minimum, maximum, suffix=" 秒"):
        control = QDoubleSpinBox()
        control.setAccessibleName(label)
        control.setMinimumHeight(METRICS["control_height"])
        control.setButtonSymbols(QDoubleSpinBox.NoButtons)
        control.setStyleSheet("""
            QDoubleSpinBox {background: %(surface)s; border: 1px solid %(border)s;
                border-radius: %(control_radius)spx; padding: 0 %(md)spx;}
            QDoubleSpinBox:hover {border-color: %(border_hover)s;}
            QDoubleSpinBox:focus {border-color: %(accent)s;}
        """ % {**COLORS, **METRICS, **SPACE})
        control.setDecimals(2)
        control.setRange(minimum, maximum)
        control.setSuffix(suffix)
        control.setValue(value)
        self.params[key] = control
        self.form.addRow(label, control)

    def select_file(self, key, title):
        row = QHBoxLayout()
        current = ElidedLabel(Path(getattr(self, key)).name or "未选择")
        row.addWidget(current, 1)
        browse = QPushButton("选择")
        browse.setAccessibleName("选择" + title)
        row.addWidget(browse)
        pattern = ("字幕 (*.srt *.vtt *.ass *.ssa)" if key == "subtitle"
                   else "音频 (*.mp3 *.m4a *.aac *.wav *.flac *.ogg *.opus *.mka *.weba *.wma)")

        def change(value):
            setattr(self, key, value)
            current.setText(Path(value).name or "未选择")

        def choose():
            path, _ = QFileDialog.getOpenFileName(self, "选择" + title, "", pattern)
            if path:
                change(path)

        browse.clicked.connect(choose)
        if key == "music":
            clear = QPushButton("移除")
            clear.clicked.connect(lambda: change(""))
            row.addWidget(clear)
        self.form.addRow(title, row)

    def validate(self):
        if hasattr(self, "files"):
            self.sources = [self.files.item(i).data(Qt.UserRole) for i in range(self.files.count())]
        if self.operation == "merge" and len(self.sources) < 2:
            self.error.setText("请至少选择两个视频。")
        elif not self.sources:
            self.error.setText("请添加图片。")
        elif self.operation == "embed_subtitles" and not self.subtitle:
            self.error.setText("请选择要嵌入的字幕文件。")
        elif self.params.get("end") and 0 < self.params["end"].value() <= self.params["start"].value():
            self.error.setText("结束时间需要晚于开始时间。")
        else:
            self.accept()
            return
        self.error.show()

    def options(self):
        params = {key: control.value() for key, control in self.params.items()}
        if params.get("end") == 0:
            params["end"] = None
        if self.operation == "convert":
            params["fmt"] = self.format.currentText().lower()
        return dict(operation=self.operation, sources=list(self.sources),
                    music=self.music, subtitle=self.subtitle, **params)
