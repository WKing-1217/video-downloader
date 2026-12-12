"""Album selection, verified retry caching and independent publication."""
from io import BytesIO
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, PropertyMock, patch

from yt_dlp.networking.exceptions import HTTPError, CertificateVerifyError, SSLError
from yt_dlp.utils import DownloadCancelled, ExtractorError

import downloader

from douyin_adapter import DouyinIE, share_note_gallery
from douyin_gallery import _download_asset, download_gallery, gallery_info, select_assets
from download_options import image_indices, preview_data
from media_export import probe_media
from platform_adapters import InstagramIE
from runtime_paths import configure_tools, tool


IMAGE1 = "https://p1.douyinpic.com/one.jpg"
IMAGE2 = "https://p1.douyinpic.com/two.jpg"
ALBUM = {"aweme_id": 123, "desc": "图文", "author": {"nickname": "作者"},
         "images": [{"url_list": [IMAGE1]}, {"url_list": [IMAGE2]}]}


def instagram_post():
    photos = []
    for index in (1, 2):
        photos.append({"pk": str(index), "media_type": 1, "image_versions2": {"candidates": [
            {"width": 32, "height": 24, "url": "https://scontent.cdninstagram.com/small.jpg"},
            {"width": 128, "height": 96, "url": f"https://scontent.cdninstagram.com/{index}.jpg"}]}})
    # The installed Instagram extractor maps this numeric media PK to EtaH.
    return {"pk": "1234567", "media_type": 8, "carousel_media_count": 2, "carousel_media": photos,
            "user": {"username": "author"}, "caption": {"text": "照片"}}


class AndroidRangeTests(unittest.TestCase):
    body = b"a" * 65536 + b"b" * 4700

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "music.part"
        self.ydl = Mock()

    def response(self, start=None, interrupted=False):
        end = min((start or 0) + 65536, len(self.body)) if start is not None else len(self.body)
        part = self.body[start or 0:end]
        response = BytesIO(part)
        response.status = 206 if start is not None else 200
        response.headers = {"Content-Length": str(len(part)), "ETag": '"abc"'}
        if start is not None:
            response.headers["Content-Range"] = f"bytes {start}-{end - 1}/{len(self.body)}"
        if interrupted:
            response.read = Mock(side_effect=[b"bad prefix", SSLError("record layer failure")])
        return response

    def run_asset(self, responses, android=True):
        self.ydl.reset_mock()
        self.ydl.urlopen.side_effect = responses
        with patch.dict(os.environ, VIDEO_DOWNLOADER_NATIVE_LIBS="/lib" if android else ""), \
                patch("douyin_gallery.gallery_proxies", return_value={"all": None}), \
                patch("douyin_gallery.time.sleep"):
            _download_asset(self.ydl, IMAGE1, self.path, {"name": "背景音乐"}, Mock())

    def test_interrupted_range_retries_only_that_segment(self):
        self.run_asset([self.response(interrupted=True), self.response(0),
                        self.response(65536, True), self.response(65536)])
        self.assertEqual(self.path.read_bytes(), self.body)
        requests = [call.args[0] for call in self.ydl.urlopen.call_args_list]
        self.assertEqual([r.headers.get("Range") for r in requests],
                         [None, "bytes=0-65535", "bytes=65536-70235", "bytes=65536-70235"])
        self.assertTrue(all(r.headers["If-Range"] == '"abc"' for r in requests[1:]))
        self.assertTrue(all(r.proxies == requests[0].proxies for r in requests))

    def test_first_partial_response_binds_version_when_initial_response_has_none(self):
        for key, first, second in (("ETag", '"A"', '"B"'), ("ETag", '"A"', None),
                                   ("ETag", None, '"B"'), ("Last-Modified", "date1", "date2"),
                                   ("Last-Modified", "date1", None), ("ETag", '"A"', '"A"'),
                                   ("ETag", None, None)):
            responses = [self.response(interrupted=True), self.response(0), self.response(65536)]
            for response, value in zip(responses, (None, first, second)):
                response.headers.pop("ETag")
                if value:
                    response.headers[key] = value
            with self.subTest(key=key, first=first, second=second):
                if first == second:
                    self.run_asset(responses)
                    self.assertEqual(self.path.read_bytes(), self.body)
                else:
                    with self.assertRaisesRegex(ValueError, "版本"):
                        self.run_asset(responses)
                    self.assertEqual(self.path.read_bytes(), self.body[:65536])
                self.assertEqual(self.ydl.urlopen.call_args.args[0].headers.get("If-Range"), first)

    def test_invalid_response_never_committed(self):
        for name, value in (("Content-Range", "bytes 0-65535/70237"), ("Content-Range", "bad"),
                            ("Content-Length", "1"), ("ETag", '"xyz"'), ("Content-Encoding", "gzip"),
                            ("status", 200)):
            response = self.response(0)
            if name == "status":
                response.status = value
            else:
                response.headers[name] = value
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.run_asset([self.response(interrupted=True), response])
            self.assertEqual(self.path.read_bytes(), b"")
        with self.assertRaises(CertificateVerifyError):
            self.run_asset([self.response(interrupted=True), CertificateVerifyError("certificate")])
        self.assertEqual(self.ydl.urlopen.call_count, 2)
        with self.assertRaises(SSLError):
            self.run_asset([self.response(interrupted=True)] + [self.response(0, True) for _ in range(3)])
        self.assertEqual(self.ydl.urlopen.call_count, 4)

    def test_success_desktop_and_unknown_size_do_not_segment(self):
        self.run_asset([self.response()])
        self.assertEqual(self.ydl.urlopen.call_count, 1)
        for android in (False, True):
            first = self.response(interrupted=True)
            if android:
                first.headers.pop("Content-Length")
            self.run_asset([first, self.response()], android)
            self.assertNotIn("Range", self.ydl.urlopen.call_args.args[0].headers)

    @patch("douyin_adapter.time.sleep")
    @patch("douyin_adapter.gallery_proxies", return_value=None)
    def test_share_page_retries_only_confirmed_transport_errors(self, _proxy, _sleep):
        ie = DouyinIE()
        failure = ExtractorError("read", cause=SSLError("record layer failure"))
        ie._download_webpage = Mock(side_effect=[failure, "<html>verification</html>"])
        self.assertIsNone(ie._share_gallery("123"))
        self.assertEqual(ie._download_webpage.call_count, 2)
        for error, count in ((failure, 2), (ExtractorError("blocked"), 1),
                             (ExtractorError("tls", cause=CertificateVerifyError("cert")), 1)):
            ie._download_webpage = Mock(side_effect=error)
            with self.assertRaises(ExtractorError):
                ie._share_gallery("123")
            self.assertEqual(ie._download_webpage.call_count, count)


class SelectionTests(unittest.TestCase):
    def test_instagram_rejects_mixed_or_incomplete_carousels(self):
        ie = InstagramIE()
        for reason in ("mixed", "missing", "fake_host", "unknown_type"):
            product = instagram_post()
            photo = product["carousel_media"][1]
            if reason == "mixed":
                photo.update(media_type=2, video_duration=5)
            elif reason == "missing":
                product["carousel_media_count"] = 3
            elif reason == "unknown_type":
                photo.pop("media_type")
            else:
                for candidate in photo["image_versions2"]["candidates"]:
                    candidate["url"] = "https://scontent.cdninstagram.com.example/file.jpg"
            with self.subTest(reason=reason), self.assertRaisesRegex(ExtractorError, "Instagram"):
                ie._extract_product(product, get_comments=False)

    def test_instagram_video_stays_a_video_and_single_photo_keeps_largest_size(self):
        ie = InstagramIE()
        product = instagram_post()["carousel_media"][0]
        video = dict(product, media_type=2, video_versions=[{"url": "https://scontent.cdninstagram.com/file.mp4"}])
        extracted = ie._extract_product(video, get_comments=False)
        self.assertTrue(extracted["formats"])
        self.assertNotIn("_gallery_assets", extracted)
        photo = ie._extract_product(product, get_comments=False)
        self.assertEqual(photo["_gallery_assets"][0]["width"], 128)

    def test_indices_are_positive_unique_and_bounded(self):
        self.assertEqual(image_indices("2,1,2"), (1, 2))
        self.assertEqual(image_indices([4, 3]), (3, 4))
        for value in ("0", "1,-2", "1..3", "1,2,", "123456", "abc"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                image_indices(value)
        with self.assertRaisesRegex(ValueError, "序号"):
            gallery_info(ALBUM, indices=(3,))

    def test_explicit_partial_selection_does_not_require_unselected_assets(self):
        detail = dict(ALBUM, images=[None, {"url_list": [IMAGE2], "uri": "tos-cn-i-0813/two", "clip_type": 3}],
                      music={"duration": 10})
        with self.assertRaisesRegex(ValueError, "第 1 张图片"):
            gallery_info(detail)
        with self.assertRaisesRegex(ValueError, "实况视频地址缺失"):
            gallery_info(detail, indices=(2,))
        for parse in (gallery_info, share_note_gallery):
            info = parse(detail, asset_kind="images", indices=(2,))
            self.assertEqual([a["index"] for a in info["_douyin_gallery"]], [2])
        with self.assertRaisesRegex(ValueError, "背景音乐地址缺失"):
            gallery_info(dict(ALBUM, music={"duration": 10}))

    def test_preview_and_selected_assets_use_the_actual_source_index(self):
        detail = dict(ALBUM, images=[ALBUM["images"][0],
                      {"url_list": [IMAGE2], "video": {"duration": 2000, "play_addr": {
                          "url_list": ["https://fixture.invalid/live"]}}}],
                      music={"play_url": "https://fixture.invalid/music", "duration": 10})
        info = gallery_info(detail)
        preview = preview_data(info, {})
        self.assertEqual(info["uploader"], "作者")
        self.assertTrue(preview["music"])
        self.assertEqual(preview["images"], [{"url": IMAGE1, "live": False, "index": 1},
                                             {"url": IMAGE2, "live": True, "index": 2}])
        for kind, indices, expected in (("all", (2,), ["image", "live_photo", "music"]),
                                        ("images", (2,), ["image"]), ("live", (2,), ["live_photo"]),
                                        ("cover", (), ["image"]), ("music", (), ["music"])):
            selected = select_assets(info, "video", kind, indices)
            self.assertEqual([a["kind"] for a in selected], expected)
        with self.assertRaisesRegex(ValueError, "没有可保存的实况"):
            select_assets(info, "video", "live", (1,))


class RetryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        configure_tools()
        if not all(shutil.which(tool(name)) for name in ("ffmpeg", "ffprobe")):
            raise unittest.SkipTest("FFmpeg tools unavailable")
        cls.jpeg = subprocess.run([tool("ffmpeg"), "-v", "error", "-nostdin", "-f", "lavfi", "-i",
                                   "color=s=128x96", "-frames:v", "1", "-c:v", "mjpeg", "-f", "image2pipe", "-"],
                                  capture_output=True, check=True,
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.output = Path(folder.name)
        self.ydl = Mock()
        self.info = gallery_info(ALBUM)
        self.requests = []
        self.fail_second = False

        def request(req):
            self.requests.append(req.url)
            if self.fail_second and req.url == IMAGE2:
                raise ValueError("second resource missing")
            stream = BytesIO(self.jpeg)
            stream.headers = {"Content-Length": str(len(self.jpeg))}
            return stream
        self.ydl.urlopen.side_effect = request

    def export(self, **options):
        with patch("douyin_gallery.gallery_proxies", return_value=None):
            return download_gallery(self.info, self.ydl, self.output, Mock(), probe_media,
                                    source_key="https://www.douyin.com/note/123",
                                    image_format="original", **options)

    def worker(self, initial, refreshed):
        with patch.object(downloader, "OUTPUT", self.output), patch.object(downloader, "emit") as emit, \
                patch.object(downloader, "AcceleratedYoutubeDL") as factory, \
                patch.object(downloader, "windows_system_proxy", return_value=None), \
                patch("douyin_gallery.gallery_proxies", return_value=None):
            self.events = emit
            factory.return_value.__enter__.return_value = self.ydl
            self.ydl.extract_info.reset_mock()
            self.ydl.extract_info.side_effect = [initial, refreshed]
            return downloader.download("https://www.douyin.com/note/123", auto_cookies=False,
                                       image_format="original", audio_format="original")

    def test_expired_music_refreshes_once_and_keeps_checked_photos(self):
        music = subprocess.run([tool("ffmpeg"), "-v", "error", "-nostdin", "-f", "lavfi", "-i",
                                "sine=frequency=440:duration=2", "-f", "mp3", "-"], capture_output=True,
                               check=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
        old = "https://cdn.example/music?temporary-secret-old"
        new = "https://cdn.example/music?temporary-secret-new"
        def album(url):
            return gallery_info(dict(ALBUM, images=ALBUM["images"][:1], music={"play_url": url, "duration": 2}))
        def request(req):
            self.requests.append(req.url)
            stream = BytesIO({IMAGE1: self.jpeg, old: b"<html>expired</html>", new: music}[req.url])
            stream.headers = {}
            return stream
        self.ydl.urlopen.side_effect = request
        result = self.worker(album(old), album(new))
        self.assertEqual(self.requests, [IMAGE1, old, new])
        self.assertEqual(self.ydl.extract_info.call_count, 2)
        self.assertEqual(result["music_count"], 1)
        self.assertTrue(all(asset["full_decode"] for asset in result["assets"]))
        self.assertNotIn("temporary-secret", str(self.events.call_args_list))

    def test_refresh_bounded_and_never_accepts_changed_post(self):
        self.ydl.urlopen.side_effect = HTTPError(Mock(status=403, reason="Forbidden"))
        with self.assertRaisesRegex(ValueError, "获取或校验失败"):
            self.worker(self.info, self.info)
        self.assertEqual(self.ydl.extract_info.call_count, 2)
        self.assertEqual(self.ydl.urlopen.call_count, 2)
        with self.assertRaisesRegex(ValueError, "素材信息已变化"):
            self.worker(self.info, dict(self.info, id="unrelated"))
        self.assertEqual(self.ydl.urlopen.call_count, 3)

    def test_no_refresh_on_disk_cancel_certificate_or_metadata_errors(self):
        for error in (PermissionError("disk"), DownloadCancelled("cancel"), CertificateVerifyError("invalid")):
            self.ydl.urlopen.side_effect = error
            with self.subTest(reason=type(error).__name__), self.assertRaises(type(error)):
                self.worker(self.info, self.info)
            self.assertEqual(self.ydl.extract_info.call_count, 1)
        with self.assertRaisesRegex(ValueError, "不可用"):
            self.worker(ValueError("作品不可用"), self.info)
        self.assertEqual(self.ydl.extract_info.call_count, 1)

    def interrupt(self):
        self.fail_second = True
        with self.assertRaisesRegex(ValueError, "尚未完整保存"):
            self.export()
        self.assertEqual([p.name for p in self.output.iterdir()], [".downloads"])
        self.assertEqual(self.requests, [IMAGE1, IMAGE2])
        self.fail_second = False
        self.requests.clear()

    def test_retry_revalidates_completed_assets_and_clears_cache_only_after_success(self):
        self.interrupt()
        self.info["_douyin_gallery"][0]["urls"] = [IMAGE1 + "?fresh=1"]
        result = self.export()
        self.assertEqual(self.requests, [IMAGE2])
        self.assertEqual(result["image_count"], 2)
        for asset in result["assets"]:
            self.assertEqual(Path(asset["path"]).read_bytes(), self.jpeg)
            self.assertTrue(asset["full_decode"])
        self.assertFalse(list((self.output / ".downloads").iterdir()))

    def test_corrupt_cache_is_discarded_and_refetched(self):
        self.interrupt()
        checksum, = (self.output / ".downloads").rglob("*.sha256")
        checksum.with_suffix("").write_bytes(b"modified")
        self.export()
        self.assertEqual(self.requests, [IMAGE1, IMAGE2])

    def test_explicit_partial_retry_never_restores_deleted_files_in_existing_album(self):
        album = self.export()
        deleted = Path(album["assets"][0]["path"])
        deleted.unlink()
        self.requests.clear()
        partial = self.export(asset_kind="images", gallery_indices=(2,))
        self.assertEqual(self.requests, [IMAGE2])
        self.assertNotEqual(album["path"], partial["path"])
        self.assertFalse(deleted.exists())
        self.assertEqual(partial["assets"][0]["index"], 2)

    def test_cover_is_a_single_image_not_an_album(self):
        result = self.export(asset_kind="cover")
        self.assertEqual(self.requests, [IMAGE1])
        self.assertEqual(result["content_type"], "image")
        self.assertEqual(Path(result["path"]).read_bytes(), self.jpeg)

    def test_instagram_real_extractor_dispatch_preview_and_selected_download(self):
        url = "https://www.instagram.com/p/EtaH/"
        with patch.object(InstagramIE, "_is_logged_in", new_callable=PropertyMock, return_value=True), \
                patch.object(InstagramIE, "_download_json", return_value={"items": [instagram_post()]}), \
                patch.object(downloader, "OUTPUT", self.output), patch.object(downloader, "emit"), \
                patch.object(downloader, "windows_system_proxy", return_value=None), \
                patch.object(downloader.AcceleratedYoutubeDL, "urlopen", self.ydl.urlopen):
            preview = downloader.download(url, inspect_post=True, auto_cookies=False)
            self.assertEqual([photo["index"] for photo in preview["images"]], [1, 2])
            self.assertEqual(preview["author"], "author")
            self.assertEqual(preview["id"], "EtaH")
            self.assertFalse(self.requests)
            self.assertFalse(list(self.output.iterdir()))
            album = downloader.download(url, auto_cookies=False, gallery_indices="2", image_format="original")
            self.assertEqual(self.requests, ["https://scontent.cdninstagram.com/2.jpg"])
            self.assertEqual(self.ydl.urlopen.call_args.args[0].headers["Referer"], "https://www.instagram.com/")
            self.assertEqual(album["platform"], "instagram")
            self.assertEqual(album["assets"][0]["index"], 2)
            self.assertEqual(Path(album["assets"][0]["path"]).read_bytes(), self.jpeg)


if __name__ == "__main__":
    unittest.main()
