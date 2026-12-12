"""Library organization, recoverable operations and Qt action coverage."""
from pathlib import Path
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import library_organizer as org
from media_library import LibraryStore, gallery_assets
from media_storage import MediaMigration, MigrationError
from runtime_paths import tool


class CatalogueCase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.out = self.root / "media"
        self.out.mkdir()
        self.store = LibraryStore(self.root / "app" / "db.sqlite3")
        self.store.add_root(self.out)

    def record(self, name, data=b"fixture", **fields):
        path = self.out / name
        path.write_bytes(data)
        identifier = self.store.upsert(path, fields, completed=True)
        return self.store.get(identifier)

    def gallery(self):
        folder = self.out / "两张照片"
        folder.mkdir()
        assets = []
        for index in (1, 2):
            image = folder / f"图片 {index}.png"
            image.write_bytes(bytes([index]) * 128)
            assets.append(dict(kind="image", path=str(image)))
        return self.store.get(self.store.upsert(folder, {"assets": assets}, completed=True))


class OrganizerTests(CatalogueCase):
    def test_prioritize_latest_download_and_fall_back_to_remaining_file(self):
        with patch("media_library.time.time", return_value=100):
            old = self.record("one.mp4", source_key="one")
            new = self.record("two.mp4", source_key="one")
        self.assertEqual(self.store.find_source("one")["id"], new["id"])
        Path(new["path"]).unlink()
        self.assertEqual(self.store.find_source("one")["id"], old["id"])

    def test_changed_recycled_member_blocks_entire_selection_and_migration(self):
        album, video = self.gallery(), self.record("other.mp4")
        paths, errors = org.transfer(self.store, [video, album], "trash")
        self.assertFalse(errors)
        movie, folder = paths
        sample = folder / "图片 2.png"
        timestamp = sample.stat().st_mtime_ns
        backup = sample.with_suffix(".bak")
        sample.rename(backup)
        sample.write_bytes(b"x" * 128)
        os.utime(sample, ns=(timestamp, timestamp))
        rows = [self.store.get(row["id"]) for row in (video, album)]
        with self.assertRaisesRegex(ValueError, "替换"):
            org.purge(self.store, rows)
        self.assertTrue(movie.is_file())
        self.assertTrue((folder / "图片 1.png").is_file())
        self.assertEqual(len(org.recycled(self.store)), 2)
        restored, errors = org.transfer(self.store, [rows[1]], "restore")
        self.assertTrue(errors)
        self.assertFalse(restored)
        migration = MediaMigration(self.store, save=lambda **_: None, settings=lambda: {"output": str(self.out)})
        with self.assertRaises(MigrationError):
            migration.run(self.root / "new")
        self.assertEqual(sample.read_bytes(), b"x" * 128)
        self.assertEqual(backup.read_bytes(), b"\x02" * 128)

    def test_no_record_and_added_receipt_do_not_allow_purge(self):
        paths, errors = org.transfer(self.store, [self.record("one.mp4")], "trash")
        self.assertFalse(errors)
        sidecar = paths[0].with_suffix(".mp4.info.json")
        sidecar.write_text("unrelated")
        with self.assertRaises(ValueError):
            org.purge(self.store, org.recycled(self.store))
        self.assertEqual(sidecar.read_text(), "unrelated")
        sidecar.unlink()
        db = self.store.connect()
        with db:
            db.execute("DELETE FROM recycle_members")
        db.close()
        with self.assertRaises(ValueError):
            org.purge(self.store, org.recycled(self.store))
        self.assertTrue(paths[0].is_file())

    def test_in_place_album_edit_with_restored_timestamp_blocks_purge(self):
        paths, errors = org.transfer(self.store, [self.gallery()], "trash")
        self.assertFalse(errors)
        member = paths[0] / "图片 2.png"
        timestamp = member.stat().st_mtime_ns
        member.write_bytes(b"z" * 128)
        os.utime(member, ns=(timestamp, timestamp))
        with self.assertRaisesRegex(ValueError, "替换"):
            org.purge(self.store, org.recycled(self.store))
        self.assertTrue((paths[0] / "图片 1.png").exists())
        self.assertEqual(member.read_bytes(), b"z" * 128)

    def test_album_and_receipt_can_be_purged_after_global_migration(self):
        row = self.gallery()
        (Path(row["path"]) / "作品信息.json").write_text(row["metadata"], encoding="utf-8")
        _, errors = org.transfer(self.store, [row], "trash")
        self.assertFalse(errors)
        migration = MediaMigration(self.store, save=lambda **_: None, settings=lambda: {"output": str(self.out)})
        migration.run(self.root / "new")
        rows = org.recycled(self.store)
        folder = Path(rows[0]["path"])
        self.assertTrue((folder / "作品信息.json").exists())
        org.purge(self.store, rows)
        self.assertFalse(folder.exists())
        self.assertFalse(org.recycled(self.store))

    def test_original_mka_track_and_thumbnail_race(self):
        from tool_dialog import available_tools
        from library_page import thumbnail_and_metadata
        track = self.out / "原始音轨.mka"
        subprocess.run([tool("ffmpeg"), "-nostdin", "-v", "error", "-f", "lavfi", "-i",
                        "sine=duration=1", "-c:a", "flac", str(track)], check=True)
        self.store.scan()
        row, = self.store.rows()
        self.assertEqual(row["kind"], "audio")
        self.assertEqual(available_tools([row]), ["trim", "convert"])
        identifier, fields = thumbnail_and_metadata(row, self.root)
        self.assertAlmostEqual(fields["duration"], 1, delta=0.1)
        self.assertNotIn("thumb", fields)
        self.store.upsert(track, {"author": "A"}, completed=True)
        self.assertFalse(self.store.update(identifier, expected=row, metadata="{}"))
        self.assertEqual(org.details(self.store.get(identifier))[1], "A")

    def test_filters_survive_refresh_and_reopen(self):
        first = self.record("作品.mp4", platform="douyin", author="Nori", height=1080, width=1920)
        self.record("大视频.mp4", b"a" * 22, author="Test", duration=21)
        org.annotate(self.store, [first["id"]], tags="  咖啡,咖啡、旅行", collection="生活", favorite=True, pinned=True)
        self.store.scan()
        rows = LibraryStore(self.store.path).rows()
        self.assertEqual(org.filtered(rows, sort=2)[0]["id"], first["id"])
        chosen = org.filtered(rows, "nori 旅行", favorite=True, platform="抖音", collection="生活",
                              author="Nori", tag="咖啡", kind="video")
        self.assertEqual([row["tags"] for row in chosen], ["咖啡、旅行"])
        org.annotate(self.store, [first["id"]], pinned=False)
        self.assertNotEqual(org.filtered(self.store.rows(), sort=2)[0]["id"], first["id"])
        self.assertEqual(org.filtered(self.store.rows(), sort=6)[0]["id"], first["id"])

    def test_source_url_excludes_arbitrary_destinations(self):
        for bad in ["file:///C:/secret", "https://example.net/watch", "shell:calc"]:
            self.assertEqual(org.source_url({"metadata": json.dumps({"source_url": bad})}), "")
        src = "https://www.douyin.com/note/1234567890123456789"
        self.assertEqual(org.source_url({"source_key": src + "|audio:192"}), src)

    def test_restore_never_overwrites_a_new_download(self):
        row = self.record("作品.mp4")
        org.annotate(self.store, [row["id"]], favorite=True)
        moved, errors = org.transfer(self.store, [row], "trash")
        self.assertFalse(errors)
        self.assertFalse(Path(row["path"]).exists())
        self.assertTrue(moved[0].exists())
        self.store.scan()
        self.assertFalse(self.store.rows())
        replacement = self.record("作品.mp4", b"brand new")
        restored, errors = org.transfer(self.store, org.recycled(self.store), "restore")
        self.assertFalse(errors)
        self.assertEqual(restored[0].read_bytes(), b"fixture")
        self.assertNotEqual(restored[0], Path(replacement["path"]))
        self.assertEqual(Path(replacement["path"]).read_bytes(), b"brand new")
        self.assertEqual(self.store.get(row["id"])["favorite"], 1)
        self.assertFalse(org.recycled(self.store))

    def test_bin_moves_with_global_directory_then_restores(self):
        row = self.record("图.png")
        org.transfer(self.store, [row], "trash")
        target = self.root / "other"
        migration = MediaMigration(self.store, save=lambda **_: None, settings=lambda: {"output": str(self.out)})
        migration.run(target)
        moved, errors = org.transfer(self.store, org.recycled(self.store), "restore")
        self.assertFalse(errors)
        self.assertEqual(moved, [target / "图.png"])
        self.assertTrue(moved[0].is_file())

    def test_bin_outside_roots_remains_recoverable_after_migration(self):
        row = self.record("单独移动.mp4")
        folder = self.root / "external"
        folder.mkdir()
        org.transfer(self.store, [row], "move", folder)
        org.transfer(self.store, [self.store.get(row["id"])], "trash")
        target = self.root / "new"
        migration = MediaMigration(self.store, save=lambda **_: None, settings=lambda: {"output": str(self.out)})
        migration.run(target)
        self.assertFalse((target / "单独移动.mp4").exists())
        restored, errors = org.transfer(self.store, org.recycled(self.store), "restore")
        self.assertFalse(errors)
        self.assertEqual(restored, [target / "单独移动.mp4"])
        self.assertEqual(restored[0].read_bytes(), b"fixture")

    def test_unsafe_album_receipt_cannot_remove_notes(self):
        row = self.gallery()
        notes = Path(row["path"]) / "私人日记.txt"
        notes.write_text("retain me")
        data = org.metadata(row)
        data["assets"].append({"kind": "image", "path": str(notes)})
        self.store.update(row["id"], metadata=json.dumps(data))
        moved, errors = org.transfer(self.store, [self.store.get(row["id"])], "trash")
        self.assertTrue(errors)
        self.assertFalse(moved)
        self.assertEqual(notes.read_text(), "retain me")
        self.assertTrue(all(Path(asset["path"]).is_file() for asset in data["assets"]))

    def test_album_keeps_unrelated_files_and_can_restore(self):
        row = self.gallery()
        notes = Path(row["path"]) / "私人日记.txt"
        notes.write_text("retain me")
        org.transfer(self.store, [row], "trash")
        self.assertEqual(notes.read_text(), "retain me")
        self.store.scan()
        self.assertFalse(self.store.rows())
        _, errors = org.transfer(self.store, org.recycled(self.store), "restore")
        self.assertFalse(errors)
        saved = self.store.get(row["id"])
        self.assertTrue(all(Path(a["path"]).exists() for a in gallery_assets(saved["path"], org.metadata(saved))))

    def test_purge_deletes_only_bin_files(self):
        row = self.record("one.mp4")
        moved, errors = org.transfer(self.store, [row], "trash")
        self.assertFalse(errors)
        other = moved[0].with_name("someone-else.txt")
        other.write_text("keep")
        org.purge(self.store, org.recycled(self.store))
        self.assertFalse(moved[0].exists())
        self.assertEqual(other.read_text(), "keep")
        self.assertFalse(org.recycled(self.store))
        alive = self.record("two.mp4")
        with self.assertRaises(ValueError):
            org.purge(self.store, [alive])
        self.assertTrue(Path(alive["path"]).exists())

    def test_partial_album_transfer_cleans_own_copies_only(self):
        row = self.gallery()
        target = self.root / "target"
        target.mkdir()
        paths = [Path(asset["path"]) for asset in org.metadata(row)["assets"]]
        paths[1].unlink()
        moved, errors = org.transfer(self.store, [row], "move", target)
        self.assertFalse(moved)
        self.assertTrue(errors)
        self.assertTrue(paths[0].exists())
        self.assertFalse(list(target.iterdir()))

    def test_non_link_transfer_preserves_ids_and_recognizes_duplicates(self):
        one = self.record("first.mp4")
        self.record("second.mp4")
        self.record("same-size.mp4", b"differ!")
        self.assertEqual(sorted(org.duplicate_groups(self.store.rows())[0]), [1, 2])
        target = self.root / "target"
        target.mkdir()
        with patch("library_organizer.os.link", side_effect=OSError("different volume")):
            moved, errors = org.transfer(self.store, [one], "move", target)
        self.assertFalse(errors)
        self.assertEqual(self.store.get(one["id"])["path"], str(moved[0]))
        self.assertEqual(moved[0].read_bytes(), b"fixture")


class LibraryControls(CatalogueCase):
    def setUp(self):
        super().setUp()
        env = patch.dict(os.environ, QT_QPA_PLATFORM="offscreen", LOCALAPPDATA=str(self.root))
        env.start()
        self.addCleanup(env.stop)
        from PySide6.QtWidgets import QApplication
        self.qt = QApplication.instance() or QApplication([])
        self.first = self.record("a.mp4", author="A", duration=3)
        self.second = self.record("b.mp4", author="B", duration=4)
        from library_page import LibraryPage
        from ui_theme import stylesheet
        self.page = page = LibraryPage(self.store, self.out)
        page.setStyleSheet(stylesheet())
        page.resize(540, 500)
        page.show()
        self.addCleanup(self.release)
        self.qt.processEvents()

    def release(self):
        self.page.shutdown()
        self.page.pool.pool.waitForDone(5000)
        self.qt.processEvents()
        self.page.close()
        self.page.deleteLater()
        self.qt.processEvents()

    def wait(self, condition):
        deadline = time.monotonic() + 15
        while not condition() and time.monotonic() < deadline:
            self.qt.processEvents()
            time.sleep(0.01)  # Let the Python jobs in QThreadPool acquire the GIL.
        self.assertTrue(condition())

    def test_actions_and_combined_filters(self):
        page = self.page
        page.grid.setCurrentIndex(page.model.index(0))
        self.assertTrue(page.audio_button.isEnabled())
        page.multi.click()
        page.grid.selectAll()
        self.assertEqual(len(page.selected()), 2)
        self.assertFalse(page.audio_button.isEnabled())
        page.annotate(page.selected(), {"tags": "收藏夹", "favorite": True})
        page.model.criteria = {"author": "A", "favorite": True}
        page.search.setText("收藏夹")
        self.assertEqual(len(page.model.rows), 1)
        page.reload()
        self.assertEqual(len(page.model.rows), 1)
        page.reset_filters()
        self.assertEqual(len(page.model.rows), 2)

    def test_context_signals_and_cancelled_delete(self):
        from PySide6.QtWidgets import QMenu, QMessageBox
        url = "https://www.douyin.com/note/1000000000000000001"
        item = self.record("source.mp4", source_url=url)
        links, requests = [], []
        self.page.redownload_requested.connect(links.append)
        self.page.transcribe_requested.connect(requests.append)
        menu = QMenu(self.page)
        self.page.populate_menu(menu, [item])
        actions = {a.text(): a for a in menu.actions()}
        actions["重新下载"].trigger()
        actions["媒体工具"].menu().actions()[-1].trigger()
        self.assertEqual(links, [url])
        self.assertEqual(requests, [item])
        with patch.object(QMessageBox, "exec", return_value=QMessageBox.Cancel):
            self.assertFalse(self.page.delete_file(item))
        self.assertTrue(Path(item["path"]).is_file())
        self.assertFalse(org.recycled(self.store))

    def test_create_all_secondary_dialogs(self):
        from library_tools import FilterDialog, OrganizeDialog, SourceDialog, RecycleDialog
        from tool_dialog import ToolDialog, available_tools
        from PySide6.QtWidgets import QMenu
        records = self.page.model.rows
        dialogs = [FilterDialog(records, {}, self.page), OrganizeDialog(records, records, self.page),
                   SourceDialog(self.first, self.page), RecycleDialog([], self.page)]
        for row in [self.first, self.gallery(), self.record("sound.mp3"), self.record("photo.jpg")]:
            menu = QMenu(self.page)
            self.page.populate_menu(menu, [row])
            for op in available_tools([row]):
                dialog = ToolDialog(op, [row], self.page)
                self.assertEqual(dialog.options()["operation"], op)
                dialogs.append(dialog)
        for dialog in dialogs:
            dialog.show()
            self.qt.processEvents()
            dialog.close()

    def test_background_trash_and_restore(self):
        self.assertTrue(self.page.transfer([self.first], "trash"))
        self.wait(lambda: not self.page.storage_busy)
        self.assertEqual(len(self.page.model.rows), 1)
        self.page.transfer(org.recycled(self.store), "restore")
        self.wait(lambda: not self.page.storage_busy)
        self.assertEqual(len(self.page.model.rows), 2)

    def test_slideshow_skips_music(self):
        from media_player import GalleryDialog
        row = self.gallery()
        content = org.metadata(row)
        content["assets"].append({"kind": "music", "path": "music.mp3"})
        row["metadata"] = json.dumps(content)
        from PySide6.QtGui import QImage
        image = QImage(64, 64, QImage.Format_RGB32)
        image.fill(0)
        for asset in content["assets"][:2]:
            image.save(asset["path"])
        dialog = GalleryDialog(row, self.page)
        dialog.show()
        self.qt.processEvents()
        dialog.slide_button.click()
        self.assertTrue(dialog.slides.isActive())
        dialog.next_image()
        self.assertEqual(dialog.list.currentRow(), 1)
        dialog.next_image()
        self.assertEqual(dialog.list.currentRow(), 0)
        dialog.close()

    def test_real_snapshot_is_indexed(self):
        source = self.out / "movie.mp4"
        subprocess.run([tool("ffmpeg"), "-nostdin", "-v", "error", "-f", "lavfi", "-i",
                        "testsrc2=d=1:size=96x72", "-c:v", "libx264", str(source)], check=True)
        self.page.process_media(dict(operation="snapshot", sources=[str(source)], start=0.4))
        self.wait(lambda: not self.page.storage_busy)
        self.assertTrue(any(r["kind"] == "image" for r in self.store.rows()))


def load_tests(loader, tests, pattern):
    # Other suites use QCoreApplication. A process can only own one Qt app,
    # so keep widget tests in their own process during full discovery.
    if not pattern or pattern == "test_library_v26.py":
        return tests

    def controls():
        subprocess.run([sys.executable, "-B", "-X", "utf8", "-m", "unittest",
                        "test_library_v26.LibraryControls"], cwd=Path(__file__).parent,
                       timeout=90, check=True)

    result = loader.loadTestsFromTestCase(OrganizerTests)
    result.addTest(unittest.FunctionTestCase(controls))
    return result
