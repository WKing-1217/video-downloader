"""Secondary library controls: filtering, organizing, source details and recovery."""
from datetime import datetime

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QCheckBox, QDialog,
                               QFormLayout, QHBoxLayout, QLineEdit, QListWidget,
                               QListWidgetItem, QMessageBox, QPushButton, QVBoxLayout)

from library_organizer import KINDS, details, source_url
from ui_theme import DIALOG, SPACE
from ui_widgets import ElidedLabel, NoWheelComboBox, size_text, text_label


class LibraryDialog(QDialog):
    def __init__(self, title, parent):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(DIALOG["search_min_width"])
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(*[SPACE["xxl"]] * 4)
        self.body.setSpacing(SPACE["lg"])
        self.form = QFormLayout()
        self.form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        self.form.setSpacing(SPACE["md"])
        self.actions = QHBoxLayout()

    def button(self, label, slot, primary=False):
        btn = QPushButton(label)
        if primary:
            btn.setObjectName("primary")
            btn.setDefault(True)
        btn.clicked.connect(slot)
        self.actions.addWidget(btn)
        return btn

    def finish(self, submit="保存"):
        if self.form.rowCount():
            self.body.addLayout(self.form)
        self.actions.addStretch()
        self.button("取消" if submit else "完成", self.reject)
        if submit:
            self.button(submit, self.accept, True)
        self.body.addLayout(self.actions)


class FilterDialog(LibraryDialog):
    def __init__(self, rows, current, parent=None):
        super().__init__("筛选作品", parent)
        self.values = {}
        self.favorite = QCheckBox("只看收藏")
        self.favorite.setChecked(bool(current.get("favorite")))
        self.body.addWidget(self.favorite)
        fields = [details(item) for item in rows]
        self.choice("kind", "类型", KINDS, current)
        self.choice("platform", "平台", [f[0] for f in fields], current)
        self.choice("author", "作者", [f[1] for f in fields], current)
        self.choice("collection", "分组", [r.get("collection", "") for r in rows], current)
        self.choice("tag", "标签", [tag for r in rows for tag in r.get("tags", "").split("、")], current)
        self.button("重置", self.reset)
        self.finish("应用")

    def choice(self, key, label, options, current):
        field = NoWheelComboBox()
        field.setAccessibleName(label)
        field.setSizeAdjustPolicy(NoWheelComboBox.AdjustToMinimumContentsLengthWithIcon)
        field.addItem("全部", "")
        if not isinstance(options, dict):
            options = {opt: opt for opt in sorted(set(options)) if opt}
        for value, text in options.items():
            field.addItem(text, value)
        field.setCurrentIndex(max(0, field.findData(current.get(key, ""))))
        self.form.addRow(label, field)
        self.values[key] = field

    def reset(self):
        self.favorite.setChecked(False)
        for field in self.values.values():
            field.setCurrentIndex(0)

    def options(self):
        values = {k: field.currentData() for k, field in self.values.items() if field.currentData()}
        if self.favorite.isChecked():
            values["favorite"] = True
        return values


class OrganizeDialog(LibraryDialog):
    def __init__(self, records, rows, parent=None):
        super().__init__("分组与标签", parent)
        title = records[0]["title"] if len(records) == 1 else f"已选 {len(records)} 个作品"
        self.body.addWidget(ElidedLabel(title, role="sectionTitle"))
        self.group = NoWheelComboBox()
        self.group.setAccessibleName("分组")
        self.group.setEditable(True)
        self.group.setSizeAdjustPolicy(NoWheelComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.group.lineEdit().setMaxLength(80)
        self.group.addItems(sorted({row["collection"] for row in rows if row.get("collection")}))
        self.group.setCurrentIndex(-1)
        self.tags = QLineEdit()
        self.tags.setAccessibleName("标签")
        self.tags.setMaxLength(1200)
        self.multi = len(records) > 1
        if not self.multi:
            self.group.setEditText(records[0].get("collection", ""))
            self.tags.setText(records[0].get("tags", ""))
        self.group.lineEdit().setPlaceholderText("选择或输入新分组" if not self.multi else "留空保留原分组")
        self.tags.setPlaceholderText("多个标签用逗号分隔" if not self.multi else "留空保留原标签")
        self.form.addRow("分组", self.group)
        self.form.addRow("标签", self.tags)
        if self.multi:
            self.clear_group, self.clear_tags = QCheckBox("清除分组"), QCheckBox("清除标签")
            self.clear_group.toggled.connect(self.group.setDisabled)
            self.clear_tags.toggled.connect(self.tags.setDisabled)
            options = QHBoxLayout()
            options.addWidget(self.clear_group)
            options.addWidget(self.clear_tags)
            self.form.addRow(options)
        self.finish()

    def options(self):
        changes = {"collection": self.group.currentText().strip(), "tags": self.tags.text().strip()}
        if self.multi:
            for key, clear in (("collection", self.clear_group), ("tags", self.clear_tags)):
                if clear.isChecked():
                    changes[key] = ""
                elif not changes[key]:
                    del changes[key]
        return changes


class SourceDialog(LibraryDialog):
    def __init__(self, item, parent=None):
        super().__init__("作品详情", parent)
        self.body.addWidget(ElidedLabel(item["title"], role="sectionTitle"))
        site, author, width, height = details(item)
        for key, val in (("平台", site), ("作者", author), ("分组", item.get("collection")),
                         ("标签", item.get("tags")), ("大小", size_text(item["size"])),
                         ("分辨率", f"{width} × {height}" if width and height else ""),
                         ("文件", item["path"])):
            if val:
                self.form.addRow(key, ElidedLabel(val, role=""))
        link = source_url(item)
        if link:
            self.form.addRow("来源", ElidedLabel(link, role=""))
            self.button("打开原作品", lambda: QDesktopServices.openUrl(QUrl(link)))
            self.button("复制链接", lambda: QApplication.clipboard().setText(link))
        self.finish("")


class RecycleDialog(LibraryDialog):
    def __init__(self, items, parent=None):
        super().__init__("回收站", parent)
        self.resize(DIALOG["search_width"], DIALOG["search_height"])
        self.items = items
        self.selected = []
        self.action = ""
        self.list = QListWidget()
        self.list.setObjectName("assetList")
        self.list.setAccessibleName("回收站中的作品")
        self.list.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.list.setTextElideMode(Qt.ElideRight)
        for i, item in enumerate(items):
            date = datetime.fromtimestamp(item["recycled"]).strftime("%Y.%m.%d")
            entry = QListWidgetItem(f"{date}   ·   {size_text(item['size'])}    {item['title']}")
            entry.setData(Qt.UserRole, i)
            entry.setToolTip(item["title"])
            self.list.addItem(entry)
        self.body.addWidget(text_label(f"{len(items)} 个作品" if items else "回收站为空", role="muted"))
        self.body.addWidget(self.list)
        self.purge = self.button("彻底删除", self.confirm_purge)
        self.actions.addStretch()
        self.button("取消", self.reject)
        self.restore = self.button("还原", lambda: self.choose("restore"), True)
        self.body.addLayout(self.actions)
        self.list.itemSelectionChanged.connect(self.enable)
        self.enable()

    def enable(self):
        self.restore.setEnabled(bool(self.list.selectedItems()))
        self.purge.setEnabled(self.restore.isEnabled())

    def choose(self, op):
        self.selected = [self.items[item.data(Qt.UserRole)] for item in self.list.selectedItems()]
        self.action = op
        if self.selected:
            self.accept()

    def confirm_purge(self):
        count = len(self.list.selectedItems())
        if QMessageBox.question(self, "彻底删除", f"永久删除选中的 {count} 个作品？此操作无法撤销。",
                                QMessageBox.Yes | QMessageBox.Cancel, QMessageBox.Cancel) == QMessageBox.Yes:
            self.choose("purge")
