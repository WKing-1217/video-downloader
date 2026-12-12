"""Library annotations and non-overwriting moves of explicitly recorded media."""
from __future__ import annotations

from collections import defaultdict
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import time
import uuid

from media_library import (LIBRARY_QUERY, MEDIA_EXTENSIONS, file_identity, gallery_assets, member_signature,
                           path_key, record_members, regular_path, validate_members)
from media_storage import remap, stamp
from platform_links import PLATFORMS, download_link

BIN = ".vd-recycle"
KINDS = {"video": "视频", "gallery": "图文", "image": "图片", "audio": "音频"}
SORTS = ("最近下载优先", "最早下载优先", "体积从大到小", "体积从小到大",
         "时长从长到短", "时长从短到长", "分辨率从高到低", "按作者排序")


def metadata(item):
    try:
        parsed = json.loads(item.get("metadata") or "{}")
        return parsed if isinstance(parsed, dict) else {}
    except (TypeError, ValueError):
        return {}


def source_url(item):
    """A local receipt must never get to launch an arbitrary URL, file or command."""
    data = metadata(item)
    for candidate in (data.get("source_url"), str(item.get("source_key", "")).split("|")[0]):
        if not isinstance(candidate, str) or not candidate.startswith(("https://", "http://")):
            continue
        try:
            return download_link(candidate)[0]
        except ValueError:
            continue
    return ""


def details(item):
    data = metadata(item)
    site = PLATFORMS.get(str(data.get("platform", "")))
    if not site and (data.get("source_url") or str(item.get("source_key", "")).startswith("http")):
        link = source_url(item)
        if link:
            site = download_link(link)[1]
    author = str(data.get("author") or data.get("uploader") or "")
    try:
        width = int(data.get("width") or 0)
        height = int(data.get("height") or 0)
        if not (width and height) and item["kind"] == "gallery":
            images = [v for v in data.get("assets") or [] if isinstance(v, dict) and v.get("kind") == "image"]
            if images:
                width, height = int(images[0].get("width") or 0), int(images[0].get("height") or 0)
    except (ValueError, TypeError, OverflowError):
        width, height = 0, 0
    return site.label if site else "本地", author, width, height


def filtered(rows, search="", sort=0, *, favorite=False, collection="", kind="", platform="", author="",
             tag="", duplicates=None):
    terms = str(search).casefold().split()
    rows_with_keys = []
    for item in rows:
        if (favorite and not item.get("favorite") or kind and item["kind"] != kind
                or collection and item.get("collection") != collection
                or tag and tag not in item.get("tags", "").split("、")
                or duplicates is not None and item["id"] not in duplicates):
            continue
        site, by, width, height = details(item)
        if (platform and site != platform) or (author and by != author):
            continue
        fields = (item["title"], by, site, item.get("tags", ""), item.get("collection", ""))
        haystack = " ".join(fields).casefold()
        if terms and not all(term in haystack for term in terms):
            continue
        size, duration, date = item["size"] or 0, item["duration"] or 0, item["completed"]
        order = (-date, date, -size, size, -duration, duration, -(width * height), by.casefold() or "\uffff")[sort]
        group = duplicates.get(item["id"], 0) if isinstance(duplicates, dict) else 0
        key = (group, not item.get("pinned"), order, item["id"] if sort == 1 else -item["id"])
        rows_with_keys.append((key, item))
    return [row for _, row in sorted(rows_with_keys, key=lambda pair: pair[0])]


def annotate(store, identifiers, **changes):
    if not changes or not changes.keys() <= {"favorite", "pinned", "collection", "tags"}:
        raise ValueError("无效的整理字段。")
    for key in ("favorite", "pinned"):
        if key in changes:
            changes[key] = int(bool(changes[key]))
    if "collection" in changes:
        changes["collection"] = changes["collection"].strip()[:80]
    if "tags" in changes:
        tokens = [tag.strip()[:40] for tag in re.split(r"[,，、;\n；]+", changes["tags"]) if tag.strip()]
        changes["tags"] = "、".join(dict.fromkeys(tokens[:30]))
    with closing(store.connect()) as db, db:
        for identifier in set(identifiers):
            db.execute("INSERT OR IGNORE INTO organization(media_id) SELECT id FROM media WHERE id=? AND hidden=0",
                       (identifier,))
            db.execute("UPDATE organization SET " + ",".join(k + "=?" for k in changes) + " WHERE media_id=?",
                       (*changes.values(), identifier))


def _digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").digest()


def duplicate_groups(rows, cancelled=None):
    """Only hash same-length files and never choose a deletion candidate."""
    sizes, matches = defaultdict(list), defaultdict(list)
    for item in rows:
        if not item.get("hidden") and item["kind"] != "gallery" and item["state"] != "missing":
            sizes[item["size"]].append(item)
    for size, group in sizes.items():
        if size and len(group) > 1:
            for item in group:
                if cancelled and cancelled.is_set():
                    return []
                try:
                    path = regular_path(item["path"])
                    before = stamp(path)
                    digest = _digest(path)
                    if stamp(path) == before:
                        matches[digest].append(item["id"])
                except OSError:
                    continue
    return [ids for ids in matches.values() if len(ids) > 1]


def recycled(store):
    with closing(store.connect()) as db:
        return [dict(row) for row in db.execute(LIBRARY_QUERY + " WHERE r.media_id IS NOT NULL ORDER BY r.removed DESC")]


def _members(row, source, dest):
    if row["kind"] == "gallery":
        for asset in gallery_assets(source, metadata(row)):
            member = regular_path(asset["path"])
            if member.parent != source or member.suffix.lower() not in MEDIA_EXTENSIONS:
                raise ValueError("图文路径异常，已停止操作。")
            yield member, dest / member.name
        receipt = source / "作品信息.json"
        if regular_path(receipt).is_file():
            yield receipt, dest / receipt.name
    else:
        yield source, dest
        receipt = source.with_suffix(source.suffix + ".info.json")
        if regular_path(receipt).is_file():
            yield receipt, dest.with_suffix(dest.suffix + ".info.json")


def _unique(db, target):
    candidate, number = target, 2
    while (os.path.lexists(candidate) or os.path.lexists(str(candidate) + ".info.json")
           or db.execute("SELECT 1 FROM media WHERE path_key=?", (path_key(candidate),)).fetchone()):
        candidate = target.with_name(f"{target.stem} ({number}){target.suffix}")
        number += 1
    return candidate


def _copy_verified(source, target):
    """Reserve without replacement and retain originals until the DB commits."""
    try:
        os.link(source, target)
    except FileExistsError:
        raise
    except OSError:  # Different volume, FAT/exFAT or a filesystem without hard links.
        with source.open("rb") as reader, target.open("xb") as writer:
            try:
                shutil.copyfileobj(reader, writer, 1024 * 1024)
                writer.flush()
                os.fsync(writer.fileno())
            except BaseException:
                writer.close()
                target.unlink(missing_ok=True)
                raise
        try:
            if _digest(source) != _digest(target):
                raise ValueError("副本校验失败，已保留源文件。")
        except BaseException:
            target.unlink(missing_ok=True)
            raise


def _cleanup(directory):
    try:
        directory.rmdir()
    except OSError:
        pass  # Also keeps unrelated, unrecorded user files.


def _bin_location(db, source, identifier):
    token = db.execute("SELECT token FROM recycle_bin WHERE media_id=?", (identifier,)).fetchone()
    if (not token or not re.fullmatch("[0-9a-f]{32}", token[0])
            or source.parent.name != token[0] or source.parent.parent.name != BIN):
        raise ValueError("回收站路径已变化，请先检查文件。")
    return source.parent.parent.parent


def _move_one(store, row, action, target=None):
    source = regular_path(row["path"])
    identifier = row["id"]
    latest = store.get(identifier)
    if (not latest or latest["path_key"] != row["path_key"] or latest["file_id"] != row["file_id"]
            or latest["hidden"] != int(action == "restore")
            or metadata(latest).get("assets") != metadata(row).get("assets")):
        raise ValueError("作品库已变化，请刷新后重试。")
    row = latest  # Thumbnail probing may have added dimensions since the dialog opened.
    if not source.exists() or row["file_id"] and row["file_id"] != file_identity(source):
        raise ValueError("文件已变化，请先刷新作品库。")
    if action not in {"trash", "move", "restore"}:
        raise ValueError("操作无效。")
    created, dest, token = [], None, uuid.uuid4().hex
    created_album = False
    album = row["kind"] == "gallery"
    try:
        with closing(store.connect()) as db, db:
            if action == "trash":
                folder = regular_path(source.parent / BIN / token)
            elif action == "restore":
                folder = _bin_location(db, source, identifier)
                validate_members(db, identifier, [path for path, _ in _members(row, source, source)])
            else:
                folder = regular_path(target)
                if not folder.is_dir() or any(part.casefold() in {BIN, ".downloads", ".downloader-temp"}
                                              for part in folder.parts):
                    raise ValueError("请选择普通的作品目录。")
                if folder == source.parent:
                    return source
                for record in db.execute("SELECT path FROM media WHERE kind='gallery' AND hidden=0"):
                    if folder.is_relative_to(Path(record["path"])):
                        raise ValueError("不能移动到图文作品内部。")
            folder.mkdir(parents=True, exist_ok=True)
            dest = _unique(db, folder / source.name)
            if album:
                dest.mkdir()
                created_album = True
            for before, after in _members(row, source, dest):
                if not before.is_file():
                    raise ValueError("作品中有文件缺失，请先刷新。")
                previous = stamp(before)
                _copy_verified(before, after)
                created.append((before, after, previous, stamp(after)))
                if previous != stamp(before):
                    raise ValueError("源文件发生变化，请重试。")
            if not created:
                raise ValueError("没有可移动的文件。")
            content = remap(metadata(row), [(source, dest)])
            cursor = db.execute("""
                UPDATE media SET path=?,path_key=?,file_id=?,metadata=?,mtime=?,thumb='',hidden=?
                WHERE id=? AND path_key=? AND hidden=? AND metadata=?""",
                (str(dest), path_key(dest), file_identity(dest), json.dumps(content, ensure_ascii=False),
                 dest.stat().st_mtime, int(action == "trash"), identifier, row["path_key"],
                 int(action == "restore"), row["metadata"]))
            if cursor.rowcount != 1:
                raise ValueError("作品库已变化，请刷新后重试。")
            if action == "trash":
                db.execute("INSERT INTO recycle_bin VALUES(?,?,?)", (identifier, time.time(), token))
                record_members(db, identifier, [after for _, after, _, _ in created])
                if any(stamp(after) != copied for _, after, _, copied in created):
                    raise ValueError("回收站文件已变化，原文件保留。")
            elif action == "restore":
                validate_members(db, identifier, [before for before, _, _, _ in created])
                db.execute("DELETE FROM recycle_members WHERE media_id=?", (identifier,))
                db.execute("DELETE FROM recycle_bin WHERE media_id=?", (identifier,))
    except BaseException:
        for _, after, _, copied in created:
            if after.exists() and stamp(after) == copied:
                after.unlink()
        if created_album:
            _cleanup(dest)
        raise
    for before, after, previous, copied in created:
        if stamp(regular_path(after)) != copied or stamp(regular_path(before)) != previous:
            raise ValueError("文件已变化，未清理原文件。")
        before.unlink()
    if album:
        _cleanup(source)
    if action == "restore":
        _cleanup(source.parent)
        _cleanup(source.parent.parent)
    return dest


def transfer(store, records, action, target=None):
    """Batch operations are independent; a locked item cannot lose successful peers."""
    paths, errors = [], []
    for row in records:
        try:
            paths.append(_move_one(store, row, action, target))
        except (ValueError, OSError) as exc:
            errors.append(f"{row['title']}\n{exc}")
    return paths, errors


def purge(store, rows):
    """Preflight the whole selection before unlinking any confirmed member."""
    prepared = []
    with closing(store.connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        for item in rows:
            saved = db.execute(LIBRARY_QUERY + " WHERE media.id=?", (item["id"],)).fetchone()
            row = dict(saved) if saved else {}
            if (not row.get("hidden") or not row["recycled"] or row["recycled"] != item.get("recycled")
                    or row["path_key"] != item["path_key"]):
                raise ValueError("回收站记录已变化。")
            source = regular_path(row["path"])
            _bin_location(db, source, row["id"])
            if row["file_id"] and file_identity(source) != row["file_id"]:
                raise ValueError("回收站中的文件已被替换，已停止删除。")
            members = [path for path, _ in _members(row, source, source)]
            signatures = validate_members(db, row["id"], members)
            prepared.append((row, source, members, signatures))
        for row, source, members, signatures in prepared:
            for path in members:
                if member_signature(path) != signatures[path.name]:
                    raise ValueError("回收站文件已变化，已停止删除。")
                path.unlink()
            if row["kind"] == "gallery":
                _cleanup(source)
            db.execute("DELETE FROM recycle_members WHERE media_id=?", (row["id"],))
            db.execute("DELETE FROM recycle_bin WHERE media_id=?", (row["id"],))
            db.execute("UPDATE media SET state='missing',thumb='' WHERE id=?", (row["id"],))
            _cleanup(source.parent)
            _cleanup(source.parent.parent)
