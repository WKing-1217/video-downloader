"""Manual engine updates; a signed parser bundle is activated only after a worker probe."""
from PySide6.QtWidgets import QDialog, QFileDialog, QHBoxLayout, QMessageBox
from PySide6.QtCore import Qt
from engine_update import active_bundle, available, fetch, install, read_file, rollback
from transfer_ui import button, download_dialog
from ui_widgets import text_label


class EngineDialog(QDialog):
    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.candidate = None
        self.busy = False
        root, header = download_dialog(self, "解析内核")
        self.resize(620, 258)
        self.revision = text_label("", role="sectionTitle")
        root.addWidget(self.revision)
        self.status = text_label("独立更新适用于 Windows，下次任务生效。", role="muted", wrap=True)
        self.status.setTextFormat(Qt.PlainText)
        root.addWidget(self.status, 1)
        row = QHBoxLayout()
        root.addLayout(row)
        self.local = button(row, "导入内核包", self.select)
        self.back = button(row, "回退", self.revert)
        row.addStretch()
        button(row, "关闭", self.reject)
        self.action = button(row, "检查更新", self.check, "primary")
        self.refresh()

    def refresh(self):
        bundle = active_bundle()
        self.revision.setText("当前版本   " + (f"独立内核 {bundle['revision']}" if bundle else "随软件内置"))
        self.back.setEnabled(bool(bundle) and not self.busy)
        self.action.setText("安装更新" if self.candidate else "检查更新")
        self.local.setEnabled(not self.busy)
        self.action.setEnabled(not self.busy)

    def run(self, worker, message):
        self.status.setText(message)
        self.busy = True
        self.refresh()
        self.window.background.submit(worker, self.ready, self.failed)

    def select(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择解析内核", "", "内核包 (*.vde)")
        if path:
            self.run(lambda: read_file(path), "正在检查签名…")

    def check(self):
        if self.candidate:
            self.run(lambda: install(self.candidate), "正在验证签名及运行环境…")
        else:
            self.run(fetch, "正在检查更新…")

    def ready(self, result):
        self.busy = False
        if isinstance(result, bytes):
            try:
                revision = available(result)
            except (ValueError, SyntaxError, OSError) as exc:
                self.failed(str(exc))
                return
            self.candidate = result
            self.status.setText(f"签名验证通过，可安装内核 {revision}。")
        else:
            self.candidate = None
            self.status.setText("内核已切换。")
        self.refresh()

    def failed(self, message):
        self.busy = False
        self.candidate = None
        self.status.setText(message[:160] if "http" not in message.lower() else "暂时无法检查更新，请稍后重试。")
        self.refresh()

    def revert(self):
        if QMessageBox.question(self, "回退内核", "恢复上一次使用的解析内核？") == QMessageBox.Yes:
            self.run(rollback, "正在恢复…")

    def reject(self):
        if not self.busy:
            super().reject()
