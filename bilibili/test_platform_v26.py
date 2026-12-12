"""Single-post routes and redirect handling, without live network requests."""
import io
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from yt_dlp.extractor import get_info_extractor

import downloader
from platform_adapters import youtube_playlist_preview
from platform_links import download_link, download_links, playlist_link, resolve_short_link


def redirect(url):
    return HTTPError("https://v.douyin.com/abc/", 302, "", {"Location": url}, io.BytesIO())


class ExplicitPlaylistTests(unittest.TestCase):
    source = "https://www.youtube.com/playlist?list=PLExample_123"
    entry = {"ie_key": "Youtube", "id": "ABCDEFGHIJK", "url": "https://www.youtube.com/watch?v=ABCDEFGHIJK",
             "title": "示例", "availability": "public"}

    def test_list_is_preview_only_and_watch_links_stay_single(self):
        for text in (self.source, "分享 https://m.youtube.com/playlist/?list=PLExample_123&si=tracking"):
            link, platform, key = playlist_link(text)
            self.assertEqual((link, platform.key, key), (self.source, "youtube", self.source))
            self.assertTrue(get_info_extractor("YoutubeTab").suitable(link))
            self.assertEqual(download_links(text), [])
            with self.assertRaises(ValueError):
                downloader.download(text, auto_cookies=False)
        watch = self.entry["url"] + "&list=PLExample_123"
        self.assertEqual(download_link(watch)[0], self.entry["url"])
        for text in (watch, self.source + "&v=ABCDEFGHIJK", self.source + "&list=another",
                     self.source + " " + watch, self.source.replace("www.youtube.com", "youtube.com.example"),
                     self.source.replace("www.youtube.com", "youtu.be"), self.source.replace("playlist", "user")):
            self.assertIsNone(playlist_link(text))

    @patch("downloader.windows_system_proxy", return_value=None)
    @patch("downloader.scan_accounts")
    @patch("downloader.session_cookie_jar")
    @patch("downloader.emit")
    @patch("downloader.AcceleratedYoutubeDL")
    def test_flat_public_preview_without_browser_access_or_media_transfer(self, factory, emit, jar, scan, _proxy):
        session = factory.return_value.__enter__.return_value
        session.extract_info.return_value = {
            "_type": "playlist", "id": "PLExample_123", "availability": "public", "title": "作品集",
            "entries": [None, self.entry, self.entry, dict(self.entry, id="01234567890", url=None,
                                                          availability=None, channel="样例", duration=12)]}
        result = downloader.download(self.source, inspect_post=True, session_cookies=[{"name": "fixture"}])
        opts = factory.call_args.args[0]
        self.assertEqual(opts["playlist_items"], "1:100")
        self.assertTrue(opts["extract_flat"])
        self.assertFalse(opts["noplaylist"])
        self.assertEqual(result["title"], "作品集")
        self.assertEqual([part["index"] for part in result["parts"]], [2, 4])
        self.assertEqual(result["parts"][0]["url"], self.entry["url"])
        self.assertEqual(emit.call_args.args, ("preview",))
        session.extract_info.assert_called_once_with(self.source, download=False, process=True)
        session.process_info.assert_not_called()
        scan.assert_not_called()
        jar.assert_not_called()

    def test_private_or_unavailable_entries_and_misdirected_urls_are_skipped(self):
        entries = [dict(self.entry, availability=status) for status in
                   ("private", "subscriber_only", "needs_auth", "unlisted", "premium_only", None)]
        entries.extend([dict(self.entry, live_status="is_upcoming"), dict(self.entry, title="[Deleted video]"),
                        dict(self.entry, url="https://example.com/watch?v=ABCDEFGHIJK"),
                        dict(self.entry, url="https://youtube.com/watch?v=01234567890")])
        with self.assertRaisesRegex(ValueError, "没有可识别"):
            youtube_playlist_preview({"_type": "playlist", "entries": entries}, self.source)
        with self.assertRaisesRegex(ValueError, "指定的公开"):
            youtube_playlist_preview({"_type": "playlist", "availability": "private", "entries": [self.entry]},
                                     self.source)

    def test_iteration_stops_before_entry_101(self):
        def entries():
            for i in range(100):
                yield dict(self.entry, id=f"{i:011d}", url=None)
            self.fail("requested more than 100 entries")
        result = youtube_playlist_preview({"_type": "playlist", "entries": entries()}, self.source)
        self.assertEqual(len(result["parts"]), 100)
        self.assertEqual(result["parts"][-1]["index"], 100)


class RouteTests(unittest.TestCase):
    def test_douyin_paste_keeps_first_route_and_key_for_each_exact_work_id(self):
        aliases = [f"https://www.douyin.com/{kind}/1000000000000000001"
                   for kind in ("note", "slides", "video")]
        other = "https://www.douyin.com/note/7718262513058560384"
        short = "https://v.douyin.com/1000000000000000001/"
        self.assertEqual([download_link(url)[2] for url in aliases], aliases)
        for first in aliases:
            with self.subTest(first=first):
                text = " ".join([first, other, *aliases, short])
                self.assertEqual(download_links(text), [download_link(url) for url in (first, other, short)])

    def test_new_video_routes_have_dedicated_installed_extractors(self):
        for url, extractor in (
                ("https://xiaohongshu.com/discovery/item/65432101234567891234abcd", "XiaoHongShu"),
                ("https://weibo.com/12345678/AbCdEf123", "Weibo"),
                ("https://m.weibo.cn/status/12345678", "Weibo"),
                ("https://video.weibo.com/show?fid=1034:1234567890123456", "WeiboVideo"),
                ("https://tiktok.com/@creator/video/1234567890123456", "TikTok"),
                ("https://tiktok.com/share/video/1234567890123456", "TikTok"),
                ("https://m.ixigua.com/video/1234567890123456", "Ixigua"),
                ("https://pinterest.com/pin/title--12345678/", "Pinterest")):
            with self.subTest(url=url):
                canonical = download_link(url)[0]
                self.assertTrue(get_info_extractor(extractor).suitable(canonical), canonical)

    def test_aliases_and_tracking_collapse_without_losing_selected_parts(self):
        posts = download_links(
            "复制打开 https\\://v.douyin.com/abc/。https://v.douyin.com/abc/?share=1 "
            "https://bilibili.com/video/BV123?p=1 https://www.bilibili.com/video/BV123?p=2 "
            "https://bilibili.com/video/BV123?p=2&source=tracking "
            "https://m.ixigua.com/video/12345678/，https://www.ixigua.com/12345678/ "
            "https://www.tiktok.com/@creator/video/12345678 https://www.tiktok.com/share/video/12345678")
        self.assertEqual([p[1].key for p in posts], ["douyin", "bilibili", "bilibili", "ixigua", "tiktok"])
        self.assertEqual([p[2][-3:] for p in posts[1:3]], ["p=1", "p=2"])

    def test_share_token_only_retained_for_extraction(self):
        url, site, key = download_link(
            "https://xiaohongshu.com/explore/65432101234567891234abcd?xsec_token=public&track=abc")
        self.assertEqual(site.key, "xiaohongshu")
        self.assertEqual(url, key + "?xsec_token=public")
        self.assertNotIn("?", key)

    def test_skip_lists_unsupported_domains_and_deceptive_hosts(self):
        self.assertFalse(download_links(" ".join((
            "https://weibo.com/u/123", "https://pinterest.com/board/123",
            "https://xiaohongshu.com/explore", "https://m.ixigua.com/home/123",
            "https://tiktok.com/@creator", "https://kuaishou.com/short-video/123",
            "https://www.bilibili.com/bangumi/play/ss123", "https://bilibili.com/video/BV123?p=1&p=2",
            "https://user@xhslink.com/abc", "https://vm.tiktok.com:443/abc",
            "https://v.douyin.com.bad.example/abc/", "https://xhslink.com/"))))

    @patch("platform_links.windows_system_proxy", return_value=None)
    @patch("platform_links.build_opener")
    def test_expand_only_short_urls_with_bounded_same_platform_redirects(self, build, _proxy):
        final = "https://www.douyin.com/note/123"
        self.assertEqual(resolve_short_link(final), final)
        build.assert_not_called()
        opener = build.return_value
        opener.open.side_effect = [
            redirect("/abc2/"), redirect("https://www.iesdouyin.com/share/note/123/?share=1")]
        self.assertEqual(resolve_short_link("https://v.douyin.com/abc/"), final)
        self.assertEqual(opener.open.call_count, 2)
        self.assertLessEqual(opener.open.call_args.kwargs["timeout"], 5)

    @patch("platform_links.windows_system_proxy", return_value=None)
    @patch("platform_links.build_opener")
    def test_never_request_disallowed_redirect_targets(self, build, _proxy):
        for target in ("https://127.0.0.1/", "https://example.com", "file:///folder",
                       "https://www.douyin.com:443/note/123", "https://x.com/example/status/123"):
            with self.subTest(target=target):
                opener = build.return_value
                opener.reset_mock()
                opener.open.side_effect = redirect(target)
                with self.assertRaises(ValueError):
                    resolve_short_link("https://v.douyin.com/abc/")
                self.assertEqual(opener.open.call_count, 1)


if __name__ == "__main__":
    unittest.main()
