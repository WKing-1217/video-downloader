"""Queued QProcess downloads and unchanged site-scoped browser authentication."""
from collections import deque
from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path
import subprocess
import time
import uuid
from types import SimpleNamespace

from PySide6.QtCore import QObject, QProcess, QProcessEnvironment, QTimer, Signal
from async_jobs import BackgroundPool
from export_preferences import export_preferences
from platform_links import PLATFORMS, download_link, is_short_link, resolve_short_link
from queue_store import MAX_TASKS, QueueJournal, equivalent_keys, export_key, extra_arguments, friendly_failure, gallery_intact
from runtime_paths import APP_DIR, data_dir, read_settings, save_settings, worker_command


class AccountService(QObject):
    changed = Signal()
    log = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        saved = read_settings()
        self.auto_login = saved.get("auto_login", True) is not False
        self.source_id = str(saved.get("browser_source") or "")
        self.sources = []
        self.status = "下载时自动读取可用的浏览器登录状态"
        self.process = None
        self.web = None

    def configure(self, auto_login, source_id):
        self.auto_login, self.source_id = bool(auto_login), source_id or ""
        save_settings(auto_login=self.auto_login, browser_source=self.source_id)
        self.changed.emit()

    def accept_sources(self, sources, platform=None):
        if platform:
            previous = {item["id"]: item for item in self.sources}
            for item in sources:
                item["sites"] = {**previous.get(item["id"], {}).get("sites", {}), **item.get("sites", {})}
        self.sources = sources
        logged = [item for item in sources if any(site.get("login_found") for site in item.get("sites", {}).values())]
        if logged:
            self.status = "已发现可用登录信息 · " + logged[0]["label"]
        elif any(item["status"] in {"protected", "locked"} for item in sources):
            self.status = "部分浏览器登录信息受保护或占用，可使用程序内网页登录。"
        else:
            self.status = "未发现有效账号登录，可直接尝试下载公开作品。"
        for item in sources:
            self.log.emit(f"{item['label']}：{item['message']}")
        self.changed.emit()

    def scan(self):
        if self.process and self.process.state() != QProcess.NotRunning:
            return
        self.status = "正在扫描本机浏览器的登录状态…"
        self.changed.emit()
        process = self.process = QProcess(self)
        process._buffer = b""
        process.setWorkingDirectory(str(APP_DIR))
        process.readyReadStandardOutput.connect(lambda: self._read(process))
        process.finished.connect(lambda code, status: self._finished(process, code))
        process.errorOccurred.connect(lambda error: self._error(process, error))
        executable, args = worker_command(["--scan-browsers"])
        process.start(executable, args)

    def _read(self, process):
        process._buffer += bytes(process.readAllStandardOutput())
        while b"\n" in process._buffer:
            line, process._buffer = process._buffer.split(b"\n", 1)
            try:
                event = json.loads(line)
            except (ValueError, UnicodeError):
                continue
            if event.get("event") == "accounts":
                self.accept_sources(event["sources"])
            elif event.get("event") == "scan_progress":
                self.status = event["message"]
                self.changed.emit()

    def _error(self, process, error):
        if error == QProcess.FailedToStart:
            self.status = "扫描服务未启动，请检查安装是否完整。"
            self.process = None
            self.changed.emit()
            process.deleteLater()

    def _finished(self, process, code):
        self._read(process)
        if code:
            self.status = "扫描失败，可使用网页登录；详情见诊断日志。"
            self.log.emit(bytes(process.readAllStandardError()).decode("utf-8", errors="replace")[-3000:])
        if self.process is process:
            self.process = None
        self.changed.emit()
        process.deleteLater()

    def ensure_web(self):
        if self.web is None:
            from web_login import WebLogin
            self.web = WebLogin(self)
            self.web.changed.connect(self.changed)
        return self.web

    def open_login(self, platform_key, url=None):
        self.ensure_web().open(platform_key, url if platform_key not in {"bilibili", "x"} else None)

    def arguments(self, platform):
        if self.auto_login and self.source_id:
            return ["--browser-source", self.source_id], None
        snapshot = self.web.for_platform(platform.key) if self.web else None
        if snapshot:
            # This setting controls automatic reads from other browsers. A
            # session the user opened inside the app is still an explicit login.
            args = [] if self.auto_login else ["--no-browser-cookies"]
            return [*args, "--session-stdin"], {
                "cookies": snapshot, "user_agent": self.web.profile.httpUserAgent()}
        return ([] if self.auto_login else ["--no-browser-cookies"]), None

    def stop(self):
        if self.process and self.process.state() != QProcess.NotRunning:
            self.process.kill()
        if self.web:
            self.web.close()


@dataclass
class DownloadTask:
    url: str
    platform: object
    key: str
    output: Path
    mode: str = "video"
    options: dict = field(default_factory=dict)
    local_path: str = ""
    created: float = field(default_factory=time.monotonic)
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    title: str = "正在解析作品"
    state: str = "queued"
    message: str = "等待下载"
    downloaded: int = 0
    total: int = 0
    speed: float = 0
    eta: float | None = None
    updated: float = field(default_factory=time.monotonic)
    result: dict | None = None
    error: str = ""
    cancelled: bool = False
    force: bool = False
    resolved: bool = False
    problem: str = ""


class DownloadManager(QObject):
    changed = Signal(object)
    completed = Signal(object)
    duplicate = Signal(object)
    rejected = Signal(str)
    log = Signal(str)
    queue_changed = Signal()
    idle = Signal()

    def __init__(self, store, accounts, output, parent=None, command_factory=worker_command):
        super().__init__(parent)
        self.store, self.accounts, self.output = store, accounts, Path(output)
        self.command_factory = command_factory
        self.queue = deque()
        self.history = deque(maxlen=MAX_TASKS)
        self.running = {}
        self.resolving = {}
        self.saving = {}
        self.last = None
        self.journal = QueueJournal()
        self.batching = False
        self.restoring = False
        self.workers = self._limit(read_settings().get("max_parallel", 1))
        self.lookup_jobs = BackgroundPool(self, 2)
        self.closing = False
        self.output_locked = False
        self.catalogue_jobs = BackgroundPool(self, 1)
        self.pending_keys = set()

    @property
    def active(self):
        return next((t for t, _ in self.running.values()), next(iter(self.resolving.values()), None))

    @property
    def process(self):
        return next((p for _, p in self.running.values()), None)

    @staticmethod
    def _limit(value):
        return value if type(value) is int and 1 <= value <= 4 else 1

    def set_limit(self, value):
        self.workers = self._limit(value)
        save_settings(max_parallel=self.workers)
        QTimer.singleShot(0, self._next)

    def tasks(self):
        return [*(t for t, _ in self.running.values()), *self.resolving.values(), *self.saving.values(),
                *self.queue, *reversed(self.history)]

    def busy(self):
        return bool(self.active or any(t.state == "queued" for t in self.queue)
                    or self.catalogue_jobs.active or self.lookup_jobs.active)

    def _changed(self):
        if not self.restoring:
            try:
                self.journal.write(self.tasks())
            except OSError:
                self.log.emit("无法保存任务进度，下次启动可能无法恢复。")
            self.queue_changed.emit()

    def restore(self):
        """Validate the saved entries again. A new session never starts transfers on its own."""
        self.restoring = True
        try:
            records = self.journal.read()
            for row in records:
                args = dict(force=row.get("force") is True, options=row["options"])
                try:
                    if row.get("local") is True:
                        task = self.extract_audio(row["url"], **args)
                    else:
                        task = self.submit(row["url"], mode=row["mode"], **args)
                except (ValueError, TypeError, OSError):
                    continue
                if task:
                    task.state, task.message = "paused", "上次未完成，点击继续。"
                    task.title = task.platform.label + " · 等待恢复"
        except (OSError, ValueError):
            self.log.emit("未完成的任务记录无法读取。")
        finally:
            self.restoring = False
        self.queue_changed.emit()
        return len(self.queue)

    def submit_batch(self, links, *, mode, options):
        accepted = []
        self.batching = True
        try:
            for link in links:
                task = self.submit(link, mode=mode, options=options)
                if task:
                    accepted.append(task)
        finally:
            self.batching = False
            if accepted:
                self._changed()
                QTimer.singleShot(0, self._next)
        return accepted

    def submit(self, text, *, force=False, mode="video", options=None):
        if self.output_locked and not self.restoring:
            self.rejected.emit("正在迁移视频，完成后即可下载。")
            return None
        try:
            url, platform, key = download_link(text)
        except ValueError as error:
            self.rejected.emit(str(error))
            return None
        if mode not in {"video", "audio"}:
            self.rejected.emit("请选择视频或 MP3。")
            return None
        settings = export_preferences(options)
        if mode == "audio":
            for option in ("quality", "high_fps", "asset_kind", "subtitle", "subtitle_lang", "gallery_indices"):
                settings.pop(option, None)
        key = export_key(key, mode, settings)
        task = DownloadTask(url, platform, key, self.output, mode=mode, options=settings)
        return self._enqueue(task, force=force)

    def extract_audio(self, path, *, force=False, options=None):
        if self.output_locked and not self.restoring:
            self.rejected.emit("正在迁移作品，完成后即可提取 MP3。")
            return None
        source = Path(path).resolve()
        try:
            if not source.is_file() or source.suffix.lower() not in {".mp4", ".mkv", ".mov", ".webm", ".m4v", ".avi", ".flv", ".ts"}:
                raise ValueError("请选择可用的本地视频文件。")
            stat = source.stat()
        except (OSError, ValueError) as error:
            self.rejected.emit(str(error))
            return None
        settings = export_preferences(options)
        settings = {k: v for k, v in settings.items() if k in {"video_format", "audio_bitrate", "image_format"}}
        identity = f"{source}|{stat.st_size}|{stat.st_mtime_ns}"
        key = "local:" + hashlib.sha256(identity.encode()).hexdigest() + f"|audio:{settings['audio_bitrate']}"
        task = DownloadTask(str(source), SimpleNamespace(key="local", label="本地视频"), key, self.output,
                            mode="audio", options=settings, local_path=str(source), title=source.stem,
                            message="等待提取 MP3")
        return self._enqueue(task, force=force)

    def _enqueue(self, task, *, force=False):
        if self.closing:
            return None
        if len(self.pending_keys) >= MAX_TASKS:
            self.rejected.emit(f"待处理任务已达 {MAX_TASKS} 项，请稍后添加。")
            return None
        task.force = force
        key = task.key
        if not self.pending_keys.isdisjoint(equivalent_keys(key)):
            self.rejected.emit("这条链接已在任务中，不会重复创建下载。")
            return None
        if not force:
            existing = self._existing_export(key, task)
            if existing:
                if not self.restoring:
                    self.duplicate.emit(existing)
                return None
        self.pending_keys.add(key)
        self.queue.append(task)
        aliases = set(equivalent_keys(task.key))
        self.history = deque((t for t in self.history if t.key not in aliases or t.state == "done"), maxlen=MAX_TASKS)
        if not self.restoring and not self.batching:
            self._changed()
            QTimer.singleShot(0, self._next)
        return task

    def _existing_export(self, key, task):
        for alias in equivalent_keys(key):
            existing = self.store.find_source(alias)
            if existing and self._compatible_export(existing, task):
                return existing
        return None

    @staticmethod
    def _compatible_export(item, task):
        if task.mode == "audio" or task.options.get("asset_kind") == "music":
            extension = Path(item.get("path", "")).suffix.lower()
            fmt = task.options.get("audio_format", "mp3")
            return extension in {"mp3": {".mp3"}, "flac": {".flac"}, "aac": {".m4a", ".aac"},
                                  "original": {".mp3", ".m4a", ".aac", ".opus", ".ogg", ".wav", ".flac", ".webm", ".mka"}}[fmt]
        if task.options.get("asset_kind") == "cover":
            return item.get("kind") == "image"
        if item.get("kind") == "gallery":
            try:
                metadata = json.loads(item.get("metadata") or "{}")
            except (ValueError, TypeError):
                return False
            if not isinstance(metadata, dict) or not gallery_intact(item.get("path"), metadata):
                return False
            if metadata.get("image_format") != task.options["image_format"] or metadata.get("video_format") != task.options["video_format"]:
                return False
            if task.options.get("audio_format", "mp3") != "mp3":
                return True
            music = [asset for asset in metadata.get("assets", []) if asset.get("kind") == "music"]
            return all(asset.get("audio_bitrate") == task.options["audio_bitrate"] * 1000 for asset in music)
        if task.options.get("subtitle", "off") != "off":
            try:
                metadata = json.loads(item.get("metadata") or "{}")
                path = Path(metadata["subtitle_path"])
                if not path.is_file() or path.stat().st_size == 0:
                    return False
            except (KeyError, TypeError, ValueError, OSError):
                return False
        return Path(item.get("path", "")).suffix.lower() == "." + task.options["video_format"]

    @staticmethod
    def _resource(task):
        # A worker's resume cache is shared by all export formats of the same source.
        return min(equivalent_keys(task.key.partition("|")[0]))

    def _next(self):
        if self.closing or self.output_locked:
            return
        resources = {self._resource(t) for t, _ in self.running.values()}
        for task in list(self.queue):
            if len(self.running) + len(self.resolving) >= self.workers:
                break
            if task.state != "queued" or self._resource(task) in resources:
                continue
            self.queue.remove(task)
            if not task.local_path and not task.resolved and is_short_link(task.url):
                task.state, task.message = "resolving", "正在展开分享链接…"
                self.resolving[task.id] = task
                self.lookup_jobs.submit(lambda t=task: resolve_short_link(t.url),
                                        lambda url, t=task: self._resolved(t, url),
                                        lambda error, t=task: self._resolved(t, None))
                self.changed.emit(task)
                self._changed()
            else:
                resources.add(self._resource(task))
                self._start(task)
        if not self.busy():
            self.idle.emit()

    def _resolved(self, task, url):
        if self.resolving.pop(task.id, None) is not task:
            return
        task.resolved = True
        if url:
            url, platform, key = download_link(url)
            key = export_key(key, task.mode, task.options)
            self.pending_keys.discard(task.key)
            if (not self.pending_keys.isdisjoint(equivalent_keys(key))
                    or (not task.force and self._existing_export(key, task))):
                task.state, task.message = "skipped", "同一作品已保存或正在下载，已跳过。"
                task.title = platform.label + " · 重复作品"
                self.history.append(task)
                self.changed.emit(task)
                self._changed()
                QTimer.singleShot(0, self._next)
                return
            task.key, task.url, task.platform = key, url, platform
            self.pending_keys.add(key)
        # The native extractor may succeed even if the anonymous redirect failed.
        task.state = "queued"
        self.queue.appendleft(task)
        self._changed()
        QTimer.singleShot(0, self._next)

    def _start(self, task):
        self.last = task
        task.output = self.output
        task.state, task.message = "running", "正在提取 MP3…" if task.local_path else "正在连接 " + task.platform.label
        process = QProcess(self)
        self.running[task.id] = task, process
        process._buffer, process._stderr = b"", b""
        process.setWorkingDirectory(str(APP_DIR))
        environment = QProcessEnvironment.systemEnvironment()
        environment.insert("VIDEO_DOWNLOADER_OUTPUT", str(task.output))
        environment.insert("PYTHONIOENCODING", "utf-8")
        process.setProcessEnvironment(environment)
        process.readyReadStandardOutput.connect(lambda: self._read(process, task))
        process.readyReadStandardError.connect(lambda: self._errors(process))
        process.finished.connect(lambda code, status: self._finished(process, task, code))
        process.errorOccurred.connect(lambda error: self._process_error(process, task, error))
        extra, snapshot = ([], None) if task.local_path else self.accounts.arguments(task.platform)
        if snapshot:
            def send():
                process.write(json.dumps(snapshot, ensure_ascii=False).encode("utf-8"))
                process.closeWriteChannel()
            process.started.connect(send)
        arguments = ["--extract-audio", task.local_path] if task.local_path else [task.url, *extra]
        arguments += ["--mode", task.mode, "--video-format", task.options.get("video_format", "mp4"),
                      "--image-format", task.options.get("image_format", "png"),
                      "--audio-bitrate", str(task.options.get("audio_bitrate", 192))]
        arguments.extend(extra_arguments(task.options))
        executable, args = self.command_factory(arguments)
        process.start(executable, args)
        self.changed.emit(task)
        self._changed()

    def _read(self, process, task):
        process._buffer += bytes(process.readAllStandardOutput())
        while b"\n" in process._buffer:
            line, process._buffer = process._buffer.split(b"\n", 1)
            self._consume(line, task)

    def _errors(self, process):
        data = bytes(process.readAllStandardError())
        process._stderr = (process._stderr + data)[-16000:]
        if data:
            self.log.emit(data.decode("utf-8", errors="replace"))

    def _consume(self, line, task):
        try:
            event = json.loads(line)
        except (ValueError, UnicodeError):
            self.log.emit(line.decode("utf-8", errors="replace"))
            return
        kind = event.get("event")
        if kind == "accounts":
            self.accounts.accept_sources(event["sources"], event.get("platform"))
        elif kind in {"stage", "login_source"}:
            task.message = event["message"]
            if kind == "stage":
                task.total = task.downloaded = 0
                task.speed = 0
        elif kind == "metadata":
            task.title = event.get("title") or task.title
        elif kind == "progress":
            task.downloaded = int(event.get("downloaded") or 0)
            task.total = int(event.get("total") or 0)
            task.speed = float(event.get("speed") or 0)
            task.eta = event.get("eta")
            task.message = "正在下载音频…" if task.mode == "audio" else "正在下载视频 / 音频"
        elif kind == "complete":
            task.result = event
            task.title = event.get("title") or task.title
            task.message = "完整性检查通过，正在保存到视频库…"
        elif kind == "error":
            task.error = task.message = str(event["message"])
        elif kind == "log":
            self.log.emit(str(event.get("message", "")))
        task.updated = time.monotonic()
        self.changed.emit(task)

    def _process_error(self, process, task, error):
        if error == QProcess.FailedToStart and task.id in self.running:
            task.error = "下载服务未能启动，请重新安装视频下载器。"
            self._finished(process, task, -1)

    def _finished(self, process, task, code):
        if task.id not in self.running or self.running[task.id][1] is not process:
            return
        self._read(process, task)
        self._errors(process)
        if process._buffer.strip():
            self._consume(process._buffer, task)
        self.running.pop(task.id)
        process.deleteLater()
        if task.result and Path(task.result["path"]).exists() and (code == 0 or task.state in {"pausing", "cancelling"}):
            task.cancelled = False
            task.state = "saving"
            self.saving[task.id] = task
            result = {**task.result, "source_key": task.key}
            self.catalogue_jobs.submit(lambda: self.store.upsert(result["path"], result, source_key=task.key, completed=True),
                                       lambda identifier: self._saved(task, identifier), lambda error: self._save_error(task, error))
        elif task.state == "pausing" and not task.cancelled:
            task.state, task.message = "paused", "已暂停，继续时将复用可用缓存。"
            self.queue.appendleft(task)
        else:
            if task.cancelled:
                task.state, task.message = "cancelled", "已取消下载。"
            else:
                task.state = "failed"
                task.problem, task.message = friendly_failure(task.error)
                if task.title == "正在解析作品":
                    task.title = task.platform.label + " · 解析未完成"
            self.pending_keys.discard(task.key)
            self.history.append(task)
        self.changed.emit(task)
        self._changed()
        QTimer.singleShot(0, self._next)

    def _saved(self, task, identifier):
        self.saving.pop(task.id, None)
        self.history.append(task)
        self.pending_keys.discard(task.key)
        task.state, task.message = "done", "音频已保存，可前往我的视频查看。" if task.mode == "audio" else "下载完成，可前往我的视频查看。"
        if task.result.get("platform") == "instagram" and task.result.get("kind") == "video" and not task.result.get("audio_codec"):
            task.message = "已保存视频；Instagram 当前提供的媒体不含音轨。"
        task.result["library_id"] = identifier
        self.changed.emit(task)
        self.completed.emit(task.result)
        self._changed()

    def _save_error(self, task, error):
        self.saving.pop(task.id, None)
        self.history.append(task)
        self.pending_keys.discard(task.key)
        task.state, task.message = "done", "文件已完整保存，但入库失败；请打开保存文件夹或刷新视频库。"
        self.log.emit("视频库：" + error)
        self.changed.emit(task)
        self.completed.emit(task.result)
        self._changed()

    def reorder(self, task, direction):
        if task not in self.queue:
            return
        i = self.queue.index(task)
        new = max(0, min(len(self.queue) - 1, i + direction))
        self.queue.remove(task)
        self.queue.insert(new, task)
        self._changed()

    def resume(self, task):
        if self.output_locked:
            self.rejected.emit("请在目录迁移完成后继续。")
            return
        if not self.closing and task in self.queue and task.state == "paused":
            task.state, task.message = "queued", "等待继续"
            task.resolved = False
            task.updated = time.monotonic()
            self.changed.emit(task)
            self._changed()
            QTimer.singleShot(0, self._next)

    def retry(self, task):
        if task.local_path:
            return self.extract_audio(task.local_path, force=True, options=task.options)
        return self.submit(task.url, force=True, mode=task.mode, options=task.options)

    def dismiss(self, task):
        if task in self.history:
            self.history.remove(task)
            self._changed()

    def cancel_current(self):
        if self.active:
            self.interrupt(self.active)

    def interrupt(self, task, *, pause=False):
        if task.id in self.resolving or task in self.queue:
            if task.id in self.resolving:
                self.resolving.pop(task.id)
                self.queue.appendleft(task)
            if pause:
                task.state, task.message = "paused", "已暂停。"
            else:
                self.queue.remove(task)
                self.pending_keys.discard(task.key)
                task.cancelled = True
                task.state, task.message = "cancelled", "已移出队列。"
                self.history.append(task)
            self.changed.emit(task)
            self._changed()
            QTimer.singleShot(0, self._next)
            return
        if task.id not in self.running or task.cancelled or task.state == "pausing" or task.result:
            return
        process = self.running[task.id][1]
        task.cancelled = not pause
        task.state = "pausing" if pause else "cancelling"
        task.message = "正在暂停…" if pause else "正在取消…"
        self.changed.emit(task)
        self._changed()
        pid = int(process.processId())
        if os.name == "nt" and pid:
            try:
                subprocess.Popen(["taskkill", "/PID", str(pid), "/T", "/F"],
                                 creationflags=subprocess.CREATE_NO_WINDOW,
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except OSError:
                process.kill()
        else:
            process.kill()
        QTimer.singleShot(2000, lambda: process.state() != QProcess.NotRunning and process.kill() if task.id in self.running else None)

    def clear_queue(self, mode=None):
        kept = deque()
        for task in self.queue:
            if mode is None or task.mode == mode:
                self.pending_keys.discard(task.key)
                task.state, task.message, task.cancelled = "cancelled", "已移出队列，可重试。", True
                self.changed.emit(task)
            else:
                kept.append(task)
        self.queue = kept
        self._changed()

    def shutdown(self):
        self.closing = True
        for task in list(self.resolving.values()):
            self.interrupt(task, pause=True)
        for task, _process in list(self.running.values()):
            self.interrupt(task, pause=True)
        self._changed()
