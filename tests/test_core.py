"""Offline unit tests - no network, no ffmpeg required."""

import json
import os
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import threads_dl as tdl  # noqa: E402

MPD = """<?xml version="1.0" encoding="UTF-8"?>
<MPD xmlns="urn:mpeg:dash:schema:mpd:2011" type="static">
  <Period id="0" duration="PT2S">
    <AdaptationSet id="0" contentType="video" par="3:4">
      <Representation id="v1" bandwidth="800000" codecs="vp09.00.31.08" width="720" height="960">
        <BaseURL>https://cdn.example/v1.mp4?a=1&amp;b=2</BaseURL>
        <SegmentBase indexRange="818-861"/>
      </Representation>
      <Representation id="v2" bandwidth="500000" codecs="vp09.00.40.08" width="1200" height="1600">
        <BaseURL>https://cdn.example/v2.mp4</BaseURL>
      </Representation>
    </AdaptationSet>
    <AdaptationSet id="1" contentType="audio" lang="en">
      <Representation id="a1" bandwidth="64000" codecs="mp4a.40.2">
        <BaseURL>https://cdn.example/a1.mp4</BaseURL>
      </Representation>
      <Representation id="a2" bandwidth="128000" codecs="mp4a.40.2">
        <BaseURL>https://cdn.example/a2.mp4</BaseURL>
      </Representation>
    </AdaptationSet>
  </Period>
</MPD>"""


def ssr(*nodes):
    """Fake the page's <script type="application/json"> payloads."""
    return [{"require": [{"__bbox": {"result": {"data": n}}}]} for n in nodes]


X_TWEET = {
    "__typename": "Tweet",
    "id_str": "999",
    "user": {"screen_name": "tester"},
    "mediaDetails": [
        {
            "type": "video",
            "media_url_https": "https://pbs.twimg.com/thumb.jpg",
            "original_info": {"width": 1920, "height": 1080},
            "video_info": {"variants": [
                {"content_type": "application/x-mpegURL",
                 "url": "https://video.twimg.com/x/pl/master.m3u8"},
                {"content_type": "video/mp4", "bitrate": 256000,
                 "url": "https://video.twimg.com/x/vid/avc1/480x270/a.mp4"},
                {"content_type": "video/mp4", "bitrate": 2176000,
                 "url": "https://video.twimg.com/x/vid/avc1/1280x720/b.mp4"},
            ]},
        },
        {
            "type": "photo",
            "media_url_https": "https://pbs.twimg.com/media/p.jpg",
            "original_info": {"width": 1200, "height": 900},
        },
    ],
}


class MpdTests(unittest.TestCase):
    def test_groups_by_kind_and_unescapes_url(self):
        plan = tdl.parse_mpd(MPD)
        self.assertEqual(len(plan["video"]), 2)
        self.assertEqual(len(plan["audio"]), 2)
        self.assertTrue(plan["video"][0]["url"].endswith("a=1&b=2"))

    def test_picks_biggest_frame_regardless_of_bitrate(self):
        best = tdl.best_rendition(tdl.parse_mpd(MPD)["video"], None)
        self.assertEqual((best["width"], best["height"]), (1200, 1600))

    def test_max_height_caps_resolution(self):
        best = tdl.best_rendition(tdl.parse_mpd(MPD)["video"], 1080)
        self.assertEqual((best["width"], best["height"]), (720, 960))

    def test_max_height_falls_back_to_smallest_when_nothing_fits(self):
        best = tdl.best_rendition(tdl.parse_mpd(MPD)["video"], 100)
        self.assertEqual(best["height"], 960)

    def test_audio_uses_highest_bitrate(self):
        best = tdl.best_rendition(tdl.parse_mpd(MPD)["audio"], None, by_bandwidth=True)
        self.assertEqual(best["bandwidth"], 128000)

    def test_manifest_without_audio(self):
        plan = tdl.parse_mpd(MPD.split("<AdaptationSet id=\"1\"")[0] + "</Period></MPD>")
        self.assertEqual(plan["audio"], [])
        self.assertEqual(len(plan["video"]), 2)

    def test_malformed_manifest_is_not_fatal(self):
        self.assertEqual(tdl.parse_mpd("not xml"), {"video": [], "audio": []})


class MediaTests(unittest.TestCase):
    def test_progressive_url_dedupes_identical_types(self):
        item = {"video_versions": [{"type": 101, "url": "u"}, {"type": 102, "url": "u"}]}
        self.assertEqual(tdl.progressive_url(item), "u")

    def test_progressive_url_missing(self):
        self.assertIsNone(tdl.progressive_url({"video_versions": None}))

    def test_find_media_merges_partial_payloads(self):
        blocks = ssr(
            {"code": "ABC", "carousel_media": [{"pk": "1"}, {"pk": "2"}]},
            {"code": "ABC", "carousel_media": [{"pk": "2", "video_dash_manifest": "x"}]},
        )
        media = tdl.find_media(blocks, "ABC")
        self.assertEqual(len(media["carousel_media"]), 2)
        richest = [i for i in media["carousel_media"] if i["pk"] == "2"][0]
        self.assertIn("video_dash_manifest", richest)

    def test_find_media_ignores_related_posts(self):
        blocks = ssr(
            {"code": "OTHER", "video_versions": [{"url": "related"}]},
            {"code": "ABC", "video_versions": [{"url": "wanted"}]},
        )
        media = tdl.find_media(blocks, "ABC")
        self.assertEqual(media["video_versions"][0]["url"], "wanted")

    def test_find_media_raises_on_login_wall(self):
        with self.assertRaises(tdl.PostError):
            tdl.find_media(ssr({"nothing": 1}), "ABC")

    def test_best_image_picks_largest(self):
        item = {"image_versions2": {"candidates": [
            {"width": 640, "height": 800, "url": "small"},
            {"width": 1440, "height": 1800, "url": "big"},
        ]}}
        self.assertEqual(tdl.best_image(item)["url"], "big")

    def test_best_image_prefers_original_dimensions(self):
        item = {
            "original_width": 1440,
            "original_height": 1800,
            "image_versions2": {"candidates": [
                {"width": 2880, "height": 3600, "url": "upscaled"},
                {"width": 1440, "height": 1800, "url": "original"},
            ]},
        }
        self.assertEqual(tdl.best_image(item)["url"], "original")

    def test_image_extension_preserves_native_format(self):
        self.assertEqual(tdl.image_extension("https://cdn/x.webp"), ".webp")
        self.assertEqual(tdl.image_extension("https://cdn/x.JPG?stp=1"), ".jpg")
        self.assertEqual(tdl.image_extension("https://cdn/x.jpeg"), ".jpg")
        self.assertEqual(
            tdl.image_extension("https://pbs.twimg.com/media/x?format=png&name=orig"),
            ".png")
        self.assertEqual(tdl.image_extension("https://cdn/x"), ".jpg")


class SelectionTests(unittest.TestCase):
    def test_single_number(self):
        self.assertEqual(tdl.parse_selection("2"), {2})

    def test_list_and_ranges(self):
        self.assertEqual(tdl.parse_selection("1, 3-5"), {1, 3, 4, 5})

    def test_none_means_every_video(self):
        self.assertIsNone(tdl.parse_selection(None))

    def test_rejects_bad_specs(self):
        for spec in ("", "0", "-1", "3-1", "x", "1-", "1,0"):
            with self.subTest(spec=spec):
                with self.assertRaises(ValueError):
                    tdl.parse_selection(spec)

    def test_video_indexes_filters_carousel_items(self):
        items = [
            {"video_dash_manifest": "x"},
            {"image_versions2": {"candidates": []}},
            {"video_versions": [{"url": "u"}]},
        ]
        self.assertEqual(tdl.video_indexes(items), [1, 3])
        self.assertEqual(tdl.video_indexes(items, {2, 3}), [3])
        self.assertEqual(tdl.video_indexes(items, {9}), [])


class AudioTests(unittest.TestCase):
    def _transcode_cmd(self, keep_audio):
        with mock.patch.object(tdl.shutil, "which", return_value="/usr/bin/ffmpeg"), \
                mock.patch.object(tdl, "run") as run:
            tdl.transcode_h264("in.mp4", "out.mp4", delete_src=False,
                               keep_audio=keep_audio)
        return run.call_args[0][0]

    def test_transcode_keeps_audio_by_default(self):
        cmd = self._transcode_cmd(True)
        self.assertIn("-c:a", cmd)
        self.assertNotIn("-an", cmd)

    def test_transcode_can_drop_audio(self):
        cmd = self._transcode_cmd(False)
        self.assertIn("-an", cmd)
        self.assertNotIn("-c:a", cmd)

    def test_strip_audio_remuxes_without_reencoding(self):
        with mock.patch.object(tdl.shutil, "which", return_value="/usr/bin/ffmpeg"), \
                mock.patch.object(tdl, "run") as run:
            tdl.strip_audio("in.mp4", "out.mp4", delete_src=False)
        cmd = run.call_args[0][0]
        self.assertIn("-an", cmd)
        self.assertIn("-c", cmd)

    def _run_post(self, no_audio, name=None, start=None, end=None, items=None,
                  images=False):
        items = items or [{"pk": "1", "video_dash_manifest": MPD}]
        page = '<script type="application/json">' + json.dumps(
            {"code": "AAA", "carousel_media": items}) + "</script>"
        args = SimpleNamespace(
            output_dir=".", images=images, progressive=False, max_height=None,
            list=False, force=False, copy=False, h264=False, crf=15,
            preset="slow", video=None, no_audio=no_audio, start=start,
            end=end, name=name,
        )
        calls = []

        def fake_download(url, dest, label="", cookie_header=None):
            calls.append(url)
            with open(dest, "wb") as fh:
                fh.write(b"x")
            return dest

        def fake_mux(video, audio, out):
            with open(out, "wb") as fh:
                fh.write(b"x")
            return out

        def fake_transcode(src, out, **kwargs):
            with open(out, "wb") as fh:
                fh.write(b"x")
            return out

        url = "https://www.threads.com/@u/post/AAA"
        with tempfile.TemporaryDirectory() as tmp:
            args.output_dir = tmp
            with mock.patch.object(tdl, "fetch",
                                   return_value=(url, page.encode())), \
                    mock.patch.object(tdl, "download", side_effect=fake_download), \
                    mock.patch.object(tdl, "mux", side_effect=fake_mux), \
                    mock.patch.object(tdl, "transcode_h264",
                                      side_effect=fake_transcode):
                saved, _ = tdl.process_post(url, args, None)
            files = sorted(os.listdir(tmp))
            videos = len(tdl.video_indexes(items))
            images = len(items) - videos
            if isinstance(args.images, set):
                expected_images = sum(
                    1 for i, item in enumerate(items, 1)
                    if not tdl.has_video(item) and i in args.images)
            elif args.images is True or args.images == "all":
                expected_images = images
            elif not videos:
                expected_images = images
            else:
                expected_images = 0
            self.assertEqual(saved, videos + expected_images)
            if videos:
                self.assertIn("v2.mp4", calls[0])
        return calls, files

    def test_video_only_does_not_fetch_audio(self):
        calls, _ = self._run_post(no_audio=True)
        self.assertEqual(len(calls), 1)

    def test_audio_is_fetched_by_default(self):
        calls, _ = self._run_post(no_audio=False)
        self.assertEqual(len(calls), 2)
        self.assertIn("a2.mp4", calls[1])

    def test_custom_name_is_used_verbatim(self):
        _, files = self._run_post(no_audio=True, name="myclip")
        self.assertEqual(files, ["myclip.mp4"])

    def test_custom_name_ignores_trim_suffix(self):
        _, files = self._run_post(no_audio=True, name="myclip",
                                  start=1.0, end=3.0)
        self.assertEqual(files, ["myclip.mp4"])

    def test_multi_video_post_indexes_custom_names(self):
        items = [
            {"pk": "1", "video_dash_manifest": MPD},
            {"pk": "2", "video_dash_manifest": MPD},
        ]
        _, files = self._run_post(no_audio=True, name="myclip", items=items)
        self.assertEqual(files, ["myclip_01.mp4", "myclip_02.mp4"])

    def test_threads_image_only_post_downloads_without_flag(self):
        items = [{
            "pk": "1",
            "image_versions2": {"candidates": [{
                "width": 100, "height": 100,
                "url": "https://cdn.example/pic.webp",
            }]},
        }]
        calls, files = self._run_post(no_audio=True, items=items)
        self.assertEqual(calls, ["https://cdn.example/pic.webp"])
        self.assertEqual(files, ["u_AAA_01.webp"])

    def test_mixed_post_needs_images_flag(self):
        items = [
            {"pk": "1", "video_dash_manifest": MPD},
            {"pk": "2", "image_versions2": {"candidates": [{
                "width": 100, "height": 100,
                "url": "https://cdn.example/pic.webp",
            }]}},
        ]
        _, files = self._run_post(no_audio=True, items=items)
        self.assertEqual(files, ["u_AAA_01_1200x1600.mp4"])
        _, files = self._run_post(no_audio=True, items=items, images=True)
        self.assertEqual(files, ["u_AAA_01_1200x1600.mp4",
                                 "u_AAA_02.webp"])

    def test_image_selection_downloads_only_chosen(self):
        def image(url):
            return {"image_versions2": {"candidates": [{
                "width": 100, "height": 100, "url": url,
            }]}}

        items = [
            {"pk": "1", "video_dash_manifest": MPD},
            {"pk": "2", **image("https://cdn.example/one.jpg")},
            {"pk": "3", **image("https://cdn.example/two.webp")},
            {"pk": "4", **image("https://cdn.example/three.jpg")},
        ]
        _, files = self._run_post(no_audio=True, items=items,
                                  images={2, 3})
        self.assertEqual(files, ["u_AAA_01_1200x1600.mp4",
                                 "u_AAA_02.jpg",
                                 "u_AAA_03.webp"])


class ImageSelectionTests(unittest.TestCase):
    def _image(self, url="https://cdn.example/pic.jpg"):
        return {"image_versions2": {"candidates": [{
            "width": 100, "height": 100, "url": url,
        }]}}

    def _args(self, images):
        return SimpleNamespace(images=images, list=False)

    def test_image_argument_accepts_selection_or_all(self):
        self.assertEqual(tdl._images_arg("2,3-4"), {2, 3, 4})
        self.assertIs(tdl._images_arg("all"), True)
        self.assertIs(tdl._images_arg("*"), True)

    def test_image_only_post_selects_all_by_default(self):
        items = [self._image(), self._image()]
        self.assertEqual(tdl.choose_images(items, self._args(None)), {1, 2})

    def test_mixed_post_requires_images_flag(self):
        items = [{"video_dash_manifest": MPD}, self._image()]
        self.assertEqual(tdl.choose_images(items, self._args(None)), set())
        self.assertEqual(tdl.choose_images(items, self._args(True)), {2})

    def test_list_includes_images_without_flag(self):
        items = [{"video_dash_manifest": MPD}, self._image()]
        args = SimpleNamespace(images=None, list=True)
        self.assertEqual(tdl.choose_images(items, args), {2})

    def test_explicit_selection_filters_images(self):
        items = [{"video_dash_manifest": MPD}, self._image(), self._image()]
        self.assertEqual(tdl.choose_images(items, self._args({3})), {3})


class TrimTests(unittest.TestCase):
    def test_parse_timestamp_formats(self):
        self.assertEqual(tdl.parse_timestamp("90"), 90.0)
        self.assertEqual(tdl.parse_timestamp("1:30"), 90.0)
        self.assertEqual(tdl.parse_timestamp("01:02:03.5"), 3723.5)

    def test_parse_timestamp_rejects_bad_values(self):
        for spec in ("", "x", "1::2", "-1", "1:-2", "1:2:3:4", "1.5:30"):
            with self.subTest(spec=spec):
                with self.assertRaises(ValueError):
                    tdl.parse_timestamp(spec)

    def test_fmt_timestamp(self):
        self.assertEqual(tdl.fmt_timestamp(5), "00:05")
        self.assertEqual(tdl.fmt_timestamp(90.5), "01:30.5")
        self.assertEqual(tdl.fmt_timestamp(3723), "1:02:03")

    def test_trim_suffix_is_filename_safe(self):
        self.assertEqual(tdl.trim_suffix(None, 3.5), "_trim_0s-3.5s")
        self.assertEqual(tdl.trim_suffix(12, 34), "_trim_12s-34s")
        self.assertEqual(tdl.trim_suffix(1.25, None), "_trim_1.25s-end")

    def test_transcode_passes_trim_window(self):
        with mock.patch.object(tdl.shutil, "which", return_value="/usr/bin/ffmpeg"), \
                mock.patch.object(tdl, "run") as run:
            tdl.transcode_h264("in.mp4", "out.mp4", delete_src=False,
                               start=5, end=12.5)
        cmd = run.call_args[0][0]
        self.assertEqual(cmd[cmd.index("-ss") + 1], "5.000")
        self.assertEqual(cmd[cmd.index("-t") + 1], "7.500")
        self.assertLess(cmd.index("-ss"), cmd.index("-i"))
        self.assertGreater(cmd.index("-t"), cmd.index("-i"))

    def test_trim_remux_copies_streams(self):
        with mock.patch.object(tdl.shutil, "which", return_value="/usr/bin/ffmpeg"), \
                mock.patch.object(tdl, "run") as run:
            tdl.remux("in.mp4", "out.mp4", start=5, end=12, delete_src=False)
        cmd = run.call_args[0][0]
        self.assertIn("-ss", cmd)
        self.assertIn("-t", cmd)
        self.assertIn("copy", cmd)
        self.assertNotIn("-an", cmd)


class NameTests(unittest.TestCase):
    def test_output_base_sanitizes(self):
        self.assertEqual(tdl.output_base("My Clip"), "My_Clip")
        self.assertEqual(tdl.output_base("dir/clip.mp4"), "clip")
        self.assertEqual(tdl.output_base("clip.MP4"), "clip")

    def test_output_base_rejects_empty_names(self):
        for spec in ("", "   ", "!!!", ".mp4"):
            with self.subTest(spec=spec):
                with self.assertRaises(ValueError):
                    tdl.output_base(spec)


class PlatformTests(unittest.TestCase):
    def test_is_x_url(self):
        for url in ("https://x.com/a/status/1",
                    "http://www.twitter.com/a/status/1",
                    "https://mobile.x.com/a/status/1"):
            with self.subTest(url=url):
                self.assertTrue(tdl.is_x_url(url))
        self.assertFalse(tdl.is_x_url("https://www.threads.com/@a/post/AAA"))

    def test_x_status_id(self):
        self.assertEqual(
            tdl.x_status_id("https://x.com/a/status/123?s=20"), "123")
        self.assertEqual(
            tdl.x_status_id("https://twitter.com/i/web/status/456"), "456")
        self.assertIsNone(tdl.x_status_id("https://x.com/a"))

    def test_post_identity(self):
        self.assertEqual(
            tdl.post_identity("https://x.com/a/status/123"), "x:123")
        self.assertEqual(
            tdl.post_identity("https://www.threads.com/@a/post/ABC"),
            "threads:ABC")

    def test_collect_urls_dedupes_x_hosts(self):
        args = SimpleNamespace(
            urls=["x.com/a/status/123", "https://twitter.com/b/status/123?s=20"],
            file=None)
        self.assertEqual(tdl.collect_urls(args),
                         ["https://x.com/a/status/123"])

    def test_process_post_dispatches_by_platform(self):
        with mock.patch.object(tdl, "process_x_post", return_value=(1, 0)) as x, \
                mock.patch.object(tdl, "process_threads_post") as threads:
            self.assertEqual(
                tdl.process_post("https://x.com/a/status/1", None, None), (1, 0))
        x.assert_called_once()
        threads.assert_not_called()


class XTests(unittest.TestCase):
    def test_x_media_items_normalizes_video_and_photo(self):
        items = tdl.x_media_items(X_TWEET)
        self.assertEqual(len(items), 2)
        video, photo = items
        self.assertEqual(video["hls_url"],
                         "https://video.twimg.com/x/pl/master.m3u8")
        self.assertEqual(len(video["video_versions"]), 2)
        best = tdl.best_rendition(video["video_versions"], None)
        self.assertEqual((best["width"], best["height"]), (1280, 720))
        capped = tdl.best_rendition(video["video_versions"], 300)
        self.assertEqual((capped["width"], capped["height"]), (480, 270))
        self.assertEqual(photo["image_versions2"]["candidates"][0]["url"],
                         "https://pbs.twimg.com/media/p.jpg?name=orig")

    def test_x_image_url_upgrades_existing_size(self):
        self.assertEqual(
            tdl.x_image_url("https://pbs.twimg.com/media/p.jpg?format=jpg&name=small"),
            "https://pbs.twimg.com/media/p.jpg?format=jpg&name=orig")

    def test_hls_only_video_is_kept_as_fallback(self):
        tweet = {"mediaDetails": [{
            "type": "video",
            "original_info": {"width": 1280, "height": 720},
            "video_info": {"variants": [{
                "content_type": "application/x-mpegURL",
                "url": "https://video.twimg.com/x/pl/master.m3u8",
            }]},
        }]}
        items = tdl.x_media_items(tweet)
        self.assertEqual(len(items), 1)
        self.assertTrue(tdl.has_video(items[0]))
        self.assertEqual(items[0]["video_versions"], [])
        self.assertEqual(items[0]["hls_url"],
                         "https://video.twimg.com/x/pl/master.m3u8")

    def test_hls_only_download_uses_ffmpeg_path(self):
        tweet = {"id_str": "999", "user": {"screen_name": "tester"},
                 "mediaDetails": [{
                     "type": "video",
                     "original_info": {"width": 1280, "height": 720},
                     "video_info": {"variants": [{
                         "content_type": "application/x-mpegURL",
                         "url": "https://video.twimg.com/x/pl/master.m3u8",
                     }]},
                 }]}

        def fake_hls(url, dest, label=""):
            with open(dest, "wb") as fh:
                fh.write(b"x")
            return dest

        with tempfile.TemporaryDirectory() as tmp:
            args = self._args(tmp)
            with mock.patch.object(tdl, "fetch_x_post", return_value=tweet), \
                    mock.patch.object(tdl, "download_hls",
                                      side_effect=fake_hls) as hls:
                saved, _ = tdl.process_x_post(
                    "https://x.com/tester/status/999", args, None)
            files = os.listdir(tmp)
        self.assertEqual(saved, 1)
        self.assertEqual(files, ["tester_999_01_1280x720.mp4"])
        self.assertEqual(hls.call_args[0][0],
                         "https://video.twimg.com/x/pl/master.m3u8")

    def test_png_photo_keeps_native_extension(self):
        tweet = {
            "id_str": "999",
            "user": {"screen_name": "tester"},
            "mediaDetails": [{
                "type": "photo",
                "media_url_https": "https://pbs.twimg.com/media/p.png",
                "original_info": {"width": 100, "height": 100},
            }],
        }

        def fake_download(url, dest, label="", cookie_header=None,
                          referer=None):
            with open(dest, "wb") as fh:
                fh.write(b"x")
            return dest

        with tempfile.TemporaryDirectory() as tmp:
            args = self._args(tmp)
            with mock.patch.object(tdl, "fetch_x_post", return_value=tweet), \
                    mock.patch.object(tdl, "download",
                                      side_effect=fake_download):
                saved, _ = tdl.process_x_post(
                    "https://x.com/tester/status/999", args, None)
            files = os.listdir(tmp)
        self.assertEqual(saved, 1)
        self.assertEqual(files, ["tester_999_01.png"])

    def _args(self, tmp, **overrides):
        values = dict(
            output_dir=tmp, images=False, video=None, list=False, force=False,
            name=None, start=None, end=None, no_audio=False, copy=True,
            h264=False, crf=15, preset="slow", max_height=None,
            progressive=False,
        )
        values.update(overrides)
        return SimpleNamespace(**values)

    def _run(self, tmp, **overrides):
        args = self._args(tmp, **overrides)
        calls = []

        def fake_download(url, dest, label="", cookie_header=None,
                          referer=None):
            calls.append(url)
            with open(dest, "wb") as fh:
                fh.write(b"x")
            return dest

        with mock.patch.object(tdl, "fetch_x_post", return_value=X_TWEET), \
                mock.patch.object(tdl, "download", side_effect=fake_download):
            saved, skipped = tdl.process_x_post(
                "https://x.com/tester/status/999", args, None)
        return saved, skipped, calls, sorted(os.listdir(tmp))

    def test_downloads_best_mp4(self):
        with tempfile.TemporaryDirectory() as tmp:
            saved, skipped, calls, files = self._run(tmp)
        self.assertEqual((saved, skipped), (1, 0))
        self.assertEqual(files, ["tester_999_01_1280x720.mp4"])
        self.assertIn("1280x720/b.mp4", calls[0])

    def test_max_height_selects_smaller_variant(self):
        with tempfile.TemporaryDirectory() as tmp:
            _, _, calls, files = self._run(tmp, max_height=300)
        self.assertEqual(files, ["tester_999_01_480x270.mp4"])
        self.assertIn("480x270/a.mp4", calls[0])

    def test_custom_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            _, _, _, files = self._run(tmp, name="clip")
        self.assertEqual(files, ["clip.mp4"])

    def test_images_are_downloaded_on_request(self):
        with tempfile.TemporaryDirectory() as tmp:
            saved, _, calls, files = self._run(tmp, images=True)
        self.assertEqual(saved, 2)
        self.assertEqual(files, ["tester_999_01_1280x720.mp4",
                                 "tester_999_02.jpg"])
        self.assertIn("name=orig", calls[1])

    def test_trim_is_forwarded(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(tdl, "finish_video") as finish:
                self._run(tmp, start=1, end=3, copy=False)
        self.assertTrue(finish.call_args[0][2])


class InputTests(unittest.TestCase):
    def test_collect_urls_strips_comments_and_duplicates(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "links.txt")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("# comment\nhttps://www.threads.com/@a/post/AAA\n\n"
                         "https://www.threads.com/@a/post/AAA  # again\n")
            args = SimpleNamespace(urls=[], file=[path])
            urls = tdl.collect_urls(args)
        self.assertEqual(urls, ["https://www.threads.com/@a/post/AAA"])

    def test_collect_urls_adds_scheme(self):
        args = SimpleNamespace(urls=["threads.com/@a/post/AAA"], file=None)
        self.assertEqual(tdl.collect_urls(args), ["https://threads.com/@a/post/AAA"])

    def test_cookie_file_parsing(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "cookies.txt")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("# Netscape HTTP Cookie File\n")
                fh.write(".threads.com\tTRUE\t/\tTRUE\t0\tsessionid\tabc123\n")
                fh.write(".threads.com\tTRUE\t/\tTRUE\t0\tds_user_id\t42\n")
            header = tdl.cookie_header_from_file(path)
        self.assertIn("sessionid=abc123", header)
        self.assertIn("ds_user_id=42", header)

    def test_safe_filename(self):
        self.assertEqual(tdl.safe("weird/user name!"), "weird_user_name")

    def test_source_has_no_non_ascii(self):
        """Windows consoles and CI logs must not choke on the output markers."""
        with open(tdl.__file__, "rb") as fh:
            self.assertTrue(all(b < 128 for b in fh.read()))


class CliTests(unittest.TestCase):
    def test_version(self):
        with self.assertRaises(SystemExit) as ctx:
            tdl.main(["--version"])
        self.assertEqual(ctx.exception.code, 0)

    def test_missing_links_is_an_error(self):
        with mock.patch.object(sys, "argv", ["threads-dl"]):
            with self.assertRaises(SystemExit) as ctx:
                tdl.main([])
        self.assertEqual(ctx.exception.code, 2)

    def test_bad_video_selection_is_an_error(self):
        with self.assertRaises(SystemExit) as ctx:
            tdl.main(["https://www.threads.com/@a/post/AAA", "--video", "0"])
        self.assertEqual(ctx.exception.code, 2)

    def test_bad_image_selection_is_an_error(self):
        with self.assertRaises(SystemExit) as ctx:
            tdl.main(["https://www.threads.com/@a/post/AAA", "--images", "0"])
        self.assertEqual(ctx.exception.code, 2)

    def test_images_before_url_is_accepted(self):
        with mock.patch.object(tdl, "process_post", return_value=(0, 0)) as proc:
            code = tdl.main(["--images",
                             "https://www.threads.com/@a/post/AAA"])
        self.assertEqual(code, 0)
        self.assertIs(proc.call_args[0][1].images, True)

    def test_images_equals_selection_is_parsed(self):
        with mock.patch.object(tdl, "process_post", return_value=(0, 0)) as proc:
            code = tdl.main(["https://www.threads.com/@a/post/AAA",
                             "--images=2,3,4"])
        self.assertEqual(code, 0)
        self.assertEqual(proc.call_args[0][1].images, {2, 3, 4})

    def test_bad_trim_window_is_an_error(self):
        with self.assertRaises(SystemExit) as ctx:
            tdl.main(["https://www.threads.com/@a/post/AAA",
                      "--start", "10", "--end", "5"])
        self.assertEqual(ctx.exception.code, 2)

    def test_trim_requires_ffmpeg(self):
        with mock.patch.object(tdl.shutil, "which", return_value=None):
            with self.assertRaises(SystemExit) as ctx:
                tdl.main(["https://www.threads.com/@a/post/AAA", "--start", "1"])
        self.assertEqual(ctx.exception.code, 2)

    def test_bad_name_is_an_error(self):
        with self.assertRaises(SystemExit) as ctx:
            tdl.main(["https://www.threads.com/@a/post/AAA", "--name", "!!!"])
        self.assertEqual(ctx.exception.code, 2)

    def test_name_with_multiple_posts_is_an_error(self):
        with self.assertRaises(SystemExit) as ctx:
            tdl.main(["https://www.threads.com/@a/post/AAA",
                      "https://www.threads.com/@a/post/BBB",
                      "--name", "clip"])
        self.assertEqual(ctx.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
