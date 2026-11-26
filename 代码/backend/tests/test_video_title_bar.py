"""视频顶部标题条（`video.render_title_bar_image`、`--title-bar` CLI/jobs/run-settings）测试。"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_BACKEND = Path(__file__).resolve().parent.parent
for _p in (_BACKEND / "src", _BACKEND, Path(__file__).resolve().parent):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from lectio import ppt, video  # noqa: E402
import cli  # noqa: E402
import jobs  # noqa: E402

try:
    from test_server import HAS_FLASK, ServerTestCase
except ImportError:  # pragma: no cover
    HAS_FLASK = False
    ServerTestCase = unittest.TestCase  # type: ignore[misc,assignment]


class TestVideoTitleBar(unittest.TestCase):
    def test_clip_hash_changes_when_title_bar_toggled(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            img = root / "Slide001.png"
            aud = root / "page_001.mp3"
            img.write_bytes(b"img")
            aud.write_bytes(b"aud")

            h_off = video.clip_hash(img, aud, 5, "192k", 23, 10.0)
            h_default = video.clip_hash(img, aud, 5, "192k", 23, 10.0, title_bar="")
            h_on = video.clip_hash(img, aud, 5, "192k", 23, 10.0, title_bar="第1章|媒质与媒介")
            self.assertEqual(h_off, h_default)
            self.assertNotEqual(h_off, h_on)

    @unittest.skipUnless(ppt.has_pillow(), "需要 Pillow")
    def test_render_title_bar_image_composites_top_band(self):
        from PIL import Image

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "Slide001.png"
            out = root / "out" / "page_001.png"
            # 纯白 1280x720 课件图
            Image.new("RGB", (1280, 720), (255, 255, 255)).save(src, "PNG")

            result = video.render_title_bar_image(src, out, "第1章 数字媒体基础", "媒质与媒介")
            self.assertTrue(result.is_file())
            with Image.open(result) as im:
                self.assertEqual(im.size, (1280, 720))
                # 顶部区域变暗（合成了半透明深色标题条），中部仍保持纯白
                top_pixel = im.getpixel((5, 5))
                mid_pixel = im.getpixel((640, 360))
                self.assertLess(sum(top_pixel), 300)
                self.assertEqual(mid_pixel, (255, 255, 255))

    @unittest.skipUnless(ppt.has_pillow(), "需要 Pillow")
    def test_render_video_uses_title_bar_image_when_enabled(self):
        from PIL import Image

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            img = root / "Slide001.png"
            aud = root / "page_001.mp3"
            Image.new("RGB", (640, 360), (255, 255, 255)).save(img, "PNG")
            aud.write_bytes(b"fake-mp3")

            seen_cmds: list[list[str]] = []

            def fake_runner(cmd: list[str]):
                seen_cmds.append(cmd)
                Path(cmd[-1]).write_bytes(b"fake-mp4")
                return 0, "", ""

            with mock.patch.object(video, "find_ffmpeg", return_value="ffmpeg"):
                report = video.render_video(
                    [{"page": 1, "image": str(img), "audio": str(aud), "seconds": 3.0}],
                    root,
                    subtitle_mode=video.SUBTITLE_NONE,
                    runner=fake_runner,
                    verbose=False,
                    merge_full=False,
                    title_bar=True,
                    chapter_title="第1章",
                )
            self.assertEqual(len(report.clips), 1)
            self.assertEqual(report.clips[0].error, "")
            self.assertTrue(any(".titlebar" in arg for arg in seen_cmds[0]))

    def test_cli_parser_and_jobs_whitelist_title_bar(self):
        args = cli.build_parser().parse_args(["--ppt", "a.pptx", "--title-bar"])
        self.assertTrue(args.title_bar)

        argv, _ = jobs.build_argv("full", {"ppt": "a.pptx", "titleBar": True})
        self.assertIn("--title-bar", argv)

        argv_off, _ = jobs.build_argv("full", {"ppt": "a.pptx", "titleBar": False})
        self.assertNotIn("--title-bar", argv_off)


@unittest.skipUnless(HAS_FLASK, "没装 Flask")
class TestTitleBarRunSettingsApi(ServerTestCase):
    def test_run_settings_persists_title_bar(self):
        r1 = self.client.post("/api/courses/测试课/run-settings", json={"titleBar": True})
        self.assertEqual(r1.status_code, 200)
        self.assertTrue(r1.get_json()["titleBar"])

        _, got = self.get_json("/api/courses/测试课/run-settings")
        self.assertTrue(got["titleBar"])


if __name__ == "__main__":
    unittest.main()
