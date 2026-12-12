"""Recover unfinished transfers without saving credentials, transient CDN URLs or cookies."""
import json
import os
from pathlib import Path
import re
from urllib.parse import urlsplit
import uuid

from runtime_paths import data_dir

MAX_TASKS = 200
DEFAULTS = {"quality": 0, "high_fps": False, "asset_kind": "all", "audio_format": "mp3",
            "subtitle": "off", "subtitle_lang": "auto", "gallery_indices": ""}


def extra_preferences(values):
    clean = {}
    for name, allowed in (("quality", (0, 720, 1080, 1440, 2160)),
                          ("audio_format", ("mp3", "original", "aac", "flac")),
                          ("asset_kind", ("all", "video", "cover", "images", "live", "music")),
                          ("subtitle", ("off", "srt", "vtt", "txt"))):
        if values.get(name) in allowed:
            clean[name] = values[name]
    clean["high_fps"] = values.get("high_fps") is True
    lang = values.get("subtitle_lang", "")
    if isinstance(lang, str) and re.fullmatch(r"[A-Za-z0-9][\w.-]{0,39}", lang):
        clean["subtitle_lang"] = lang
    indices = values.get("gallery_indices", "")
    if isinstance(indices, str) and re.fullmatch(r"[1-9]\d{0,3}(?:,[1-9]\d{0,3}){0,999}", indices):
        clean["gallery_indices"] = ",".join(map(str, sorted(set(map(int, indices.split(","))))))
    return {k: v for k, v in clean.items() if v != DEFAULTS[k]}


def extra_arguments(options):
    args = []
    for name, value in extra_preferences(options).items():
        args.append("--" + name.replace("_", "-"))
        if name != "high_fps":
            args.append(str(value))
    return args


def export_key(key, mode, options):
    if mode == "audio":
        key += f"|audio:{options['audio_bitrate']}"
    elif options["video_format"] != "mp4" or options["image_format"] != "png" or options["audio_bitrate"] != 192:
        key += f"|video:{options['video_format']}:{options['image_format']}:{options['audio_bitrate']}"
    for name, value in sorted(extra_preferences(options).items()):
        key += f"|{name}:{value}"
    return key


def equivalent_keys(key):
    """Treat different routes for one Douyin post as aliases without changing its actual URL."""
    yield key
    match = re.fullmatch(r"https://www\.douyin\.com/(note|slides|video)/(\d+)(\|.*)?", key)
    if match:
        for route in ("note", "slides", "video"):
            if route != match[1]:
                yield f"https://www.douyin.com/{route}/{match[2]}{match[3] or ''}"


def gallery_intact(folder, metadata):
    if not folder:
        return False
    assets = metadata.get("assets")
    if not isinstance(assets, list) or not assets or any(not isinstance(a, dict) for a in assets):
        return False
    for kind in ("image", "live_photo", "music"):
        if metadata.get(kind + "_count") != sum(a.get("kind") == kind for a in assets):
            return False
    seen = set()
    try:
        for asset in assets:
            if not isinstance(asset.get("path"), str) or not asset["path"]:
                return False
            path = Path(folder) / Path(asset["path"]).name
            if path in seen or path.is_symlink() or not path.is_file():
                return False
            size = path.stat().st_size
            if not size or asset.get("size", size) != size:
                return False
            seen.add(path)
    except (OSError, ValueError):
        return False
    return True


def friendly_failure(message):
    """Categorise actionable failures without treating every failure as a sign-in prompt."""
    raw = str(message).strip()
    reason = re.sub(r"^(?:ERROR:\s*)?(?:\[[^\]\r\n]+\]\s*)?(?:[\w-]+:\s*)?", "", raw).strip()
    hint = raw.casefold()
    def has(*words):
        return any(word in hint for word in words)
    if has("空间不足", "磁盘已满", "no space left", "errno 28", "winerror 112", "disk full"):
        return "disk", "保存位置空间不足，请清理空间或更改下载目录。"
    if has("permission denied", "winerror 5", "拒绝访问该路径", "无写入权限", "read-only file"):
        return "disk", "无法写入保存目录，请检查目录权限或更改下载位置。"
    if has("timed out", "timeout", "connection reset", "connection refused", "network", "连接超时",
           "网络", "getaddrinfo", "name resolution", "无法连接", "ssl:"):
        return "network", "网络连接中断，请检查网络后重试。"
    if has("http error 429", "请求过于频繁", "too many requests", "http 412", "限流"):
        return "limited", "平台暂时限制访问，请稍后重试。"
    if has("已删除", "已下架", "not found", "不可见", "不存在", "private video", "private account"):
        return "unavailable", reason[:175] or "作品暂时不可用，请打开原链接确认。"
    if has("暂未返回", "完整实况", "图文的完整信息", "完整性", "导出失败", "文件缺少", "配乐暂不可用"):
        return "incomplete", reason.split("，或点「登录」")[0].rstrip("。") + "。"
    if has("需要登录", "请登录", "网页登录", "请先登录", "需要有效的网页", "验证码", "sign in", "log in",
           "login required", "fresh cookies", "请先验证", "登录后"):
        return "login", "平台需要登录或验证，请打开网页登录后重试。"
    if has("unsupported url", "unable to extract", "extractor is broken"):
        return "engine", "该链接暂时无法解析，请确认作品地址或检查解析内核更新。"
    return "other", (reason or "下载未完成，请重试。")[:200]


def diagnostic(task):
    host = task.platform.label if task.local_path else urlsplit(task.url).hostname
    detail = task.error or task.message
    detail = re.sub(r'https?://\S+', '[链接]', detail)
    detail = re.sub(r'(?i)(?:cookie|token|authorization|sessionid|password)\s*[:=].*', '[已隐藏]', detail)
    detail = re.sub(r'(?i)[a-z]:[\\/][^\r\n]+', '[本地路径]', detail)
    return f"{host} · {task.mode} · {task.state}\n{detail[:600]}"


class QueueJournal:
    def __init__(self, path=None):
        self.path = Path(path) if path else data_dir() / "unfinished-v2.json"

    def write(self, tasks):
        records = []
        for t in tasks:
            if t.state not in {"queued", "resolving", "running", "pausing", "paused", "failed"} or t.cancelled:
                continue
            # The task key contains the allowlisted canonical post URL, never the original share text.
            records.append({"url": t.local_path or t.key.partition("|")[0], "local": bool(t.local_path),
                            "options": t.options, "mode": t.mode, "force": t.force,
                            "state": "failed" if t.state == "failed" else "paused"})
        if not records:
            self.path.unlink(missing_ok=True)
            return
        temp = self.path.with_name(self.path.name + "." + uuid.uuid4().hex)
        try:
            with temp.open("x", encoding="utf-8") as out:
                json.dump({"schema": 1, "items": records}, out, ensure_ascii=False)
                out.flush()
                os.fsync(out.fileno())
            temp.replace(self.path)
        finally:
            temp.unlink(missing_ok=True)

    def read(self):
        if not self.path.exists():
            return []
        if self.path.stat().st_size > 2_000_000:
            raise ValueError("未完成任务记录过大。")
        data = json.loads(self.path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or data.get("schema") != 1 or not isinstance(data.get("items"), list):
            raise ValueError("未完成任务记录格式不正确。")
        return [row for row in data["items"][:MAX_TASKS] if isinstance(row, dict)
                and isinstance(row.get("url"), str) and isinstance(row.get("options"), dict)
                and row.get("mode") in ("video", "audio")]
