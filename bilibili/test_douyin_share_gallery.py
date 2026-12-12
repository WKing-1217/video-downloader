"""Public share-page fallback for Douyin notes with filtered slides data."""
import json
import unittest
from unittest.mock import Mock, patch

from yt_dlp.utils import ExtractorError
from douyin_adapter import DouyinIE, share_note_detail


def mobile_page(*items, item_id="123", status=0):
    page = {"itemId": item_id}
    if items:
        page["videoInfoRes"] = {"status_code": status, "item_list": items}
    data = {"loaderData": {"note_(id)/page": page}}
    return "<script>window._ROUTER_DATA = " + json.dumps(data) + "; window.other = 1;</script>"


class ShareGalleryTests(unittest.TestCase):
    url = "https://www.douyin.com/note/123"
    mp3 = "https://sf11-cdn-tos.douyinstatic.com/obj/ies-music/987.mp3"
    photo = "https://p26-sign.douyinpic.com/tos-cn-i-0813/photo.jpeg"

    def setUp(self):
        self.item = {
            "aweme_id": "123", "desc": "Test } ; {",
            "images": [{"uri": "tos-cn-i-0813/photo", "url_list": [self.photo],
                        "width": 1080, "height": 1089}],
            "video": {"play_addr": {"uri": self.mp3, "url_list": ["https://example.org/player"]}},
            "music": {"duration": 80, "title": "Track"},
        }
        self.ie = DouyinIE()
        self.ie._download_json = Mock(return_value={"aweme_details": [], "filter_list": [{"reason": 8}]})
        self.ie._download_webpage = Mock(return_value=mobile_page(self.item))
        self.ie.to_screen = Mock()
        sleep = patch("douyin_adapter.time.sleep")
        sleep.start()
        self.addCleanup(sleep.stop)

    def test_empty_slides_then_shell_then_exact_photo_and_soundtrack(self):
        self.ie._download_webpage.side_effect = [
            mobile_page(), mobile_page({"aweme_id": 999}, self.item)]
        info = self.ie._real_extract(self.url)
        self.assertEqual(self.ie._download_json.call_count, 2)
        self.assertEqual(self.ie._download_webpage.call_count, 2)
        self.assertEqual(self.ie._download_webpage.call_args.args[0].url,
                         "https://www.iesdouyin.com/share/note/123/")
        self.assertEqual(info["id"], "123")
        self.assertEqual(info["image_count"], 1)
        photo, music = info["_douyin_gallery"]
        self.assertEqual((photo["kind"], photo["urls"], photo["height"]), ("image", [self.photo], 1089))
        self.assertEqual((music["kind"], music["urls"], music["duration"]), ("music", [self.mp3], 80))

    def test_primary_gallery_still_wins_including_live_video(self):
        self.item["images"][0]["video"] = {"play_addr": {"url_list": ["https://cdn.example/live"]},
                                           "duration": 3200}
        self.item["music"]["play_url"] = {"url_list": [self.mp3]}
        self.ie._download_json.return_value = {"aweme_details": [self.item]}
        info = self.ie._real_extract(self.url)
        self.assertEqual([a["kind"] for a in info["_douyin_gallery"]], ["image", "live_photo", "music"])
        self.ie._download_webpage.assert_not_called()

    def test_no_match_or_restricted_page_is_not_a_gallery(self):
        for html in (mobile_page({"aweme_id": "987"}), mobile_page(self.item, item_id="987"),
                     mobile_page(self.item, status=1), "window._ROUTER_DATA = {",
                     mobile_page(dict(self.item, risk_infos={"reflow_unplayable": 1})),
                     "<html>verification</html>"):
            with self.subTest(html=html):
                self.assertIsNone(share_note_detail(html, "123"))

    def test_shell_retries_are_bounded(self):
        self.ie._download_webpage.return_value = mobile_page()
        with self.assertRaisesRegex(ExtractorError, "暂未返回"):
            self.ie._real_extract(self.url)
        self.assertEqual(self.ie._download_webpage.call_count, 5)

    def test_do_not_retry_a_verification_page(self):
        self.ie._download_webpage.return_value = "<html>verification</html>"
        with self.assertRaises(ExtractorError):
            self.ie._real_extract(self.url)
        self.ie._download_webpage.assert_called_once()

    def test_incomplete_live_album_is_never_reported_as_static(self):
        for fields in ({"clip_type": 3}, {"video": {"duration": 2000}}, {"uri": "tos-cn-p-0015/clip"},
                       {"video_play_addr": "https://example.org/clip"}, {"uri": "unknown"}):
            self.item["images"] = [self.item["images"][0], dict(self.item["images"][0], **fields)]
            self.ie._download_webpage.return_value = mobile_page(self.item)
            with self.subTest(fields=fields), self.assertRaisesRegex(ExtractorError, "实况"):
                self.ie._real_extract(self.url)

    def test_no_silent_loss_of_audio_or_unrelated_player_url(self):
        for uri in (None, "http://localhost/obj/ies-music/987.mp3",
                    "https://sf.douyinstatic.com.example/obj/ies-music/987.mp3",
                    "https://sf.douyinstatic.com/obj/ies-music/987.mp4"):
            self.item["video"]["play_addr"]["uri"] = uri
            self.ie._download_webpage.return_value = mobile_page(self.item)
            with self.subTest(uri=uri), self.assertRaisesRegex(ValueError, "背景音乐地址缺失"):
                self.ie._real_extract(self.url)

    def test_slides_url_and_album_without_music(self):
        del self.item["music"]
        del self.item["video"]
        self.ie._download_webpage.return_value = mobile_page(self.item)
        assets = self.ie._real_extract("https://www.douyin.com/slides/123")["_douyin_gallery"]
        self.assertEqual([a["kind"] for a in assets], ["image"])

    def test_prefer_explicit_share_music_and_preserve_order(self):
        second = self.photo.replace("photo.jpeg", "second.jpeg")
        self.item["images"].append(dict(self.item["images"][0], url_list=[second]))
        track = self.mp3.replace("987", "456")
        self.item["music"]["play_url"] = {"url_list": [track]}
        self.ie._download_webpage.return_value = mobile_page(self.item)
        assets = self.ie._real_extract(self.url)["_douyin_gallery"]
        self.assertEqual([a["urls"] for a in assets], [[self.photo], [second], [track]])

    def test_malformed_share_data_and_unknown_music_host(self):
        for changed in ({"music": "invalid"}, {"images": [None]},
                        {"music": {"play_url": "https://example.org/track.mp3"}}):
            self.ie._download_webpage.return_value = mobile_page(dict(self.item, **changed))
            with self.subTest(changed=changed), self.assertRaises(ExtractorError):
                self.ie._real_extract(self.url)

    def test_ordinary_video_does_not_use_share_gallery(self):
        self.ie._download_json.return_value = {"aweme_list": [{"aweme_id": "123", "video": {"duration": 5}}]}
        self.ie._parse_aweme_video_app = Mock(return_value={"formats": [{"format_id": "play"}]})
        self.ie._real_extract("https://www.douyin.com/video/123")
        self.ie._download_webpage.assert_not_called()

    def test_unsupported_image_host_is_not_downloaded(self):
        self.item["images"][0]["url_list"] = ["https://p.douyinpic.com.example/photo"]
        self.ie._download_webpage.return_value = mobile_page(self.item)
        with self.assertRaises(ExtractorError):
            self.ie._real_extract(self.url)


if __name__ == "__main__":
    unittest.main()
