"""视频合成的单元测试。

**不装 ffmpeg 也能跑**：命令组装、清单写出、缓存语义、失败处理都是纯逻辑，
真正执行命令的那一步用假 runner 替掉。

运行：
    cd 代码
    python -m unittest backend.tests.test_video -v
"""

from __future__ import annotations

import contextlib
import io
import json
import re
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parent.parent / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from lectio import video                                            # noqa: E402


class TestClipCommand(unittest.TestCase):
    """命令里的每个参数都有理由，改动会破坏音画同步或兼容性。"""

    def setUp(self):
        self.cmd = video.clip_command("ffmpeg", "a.png", "a.mp3", "out.mp4")

    def test_loop_image(self):
        """静态图要变成无限长的视频流：解码一次，用 loop 滤镜重复，不用 -loop 1 每帧重解 PNG。"""
        self.assertNotIn("-loop", self.cmd)
        vf = self.cmd[self.cmd.index("-vf") + 1]
        self.assertIn("loop=loop=-1:size=1", vf)
        self.assertIn(f"setpts=N/{video.DEFAULT_FPS}/TB", vf)

    def test_format_before_loop_and_subtitles_after(self):
        """缩放和转格式只做一次（放在循环前）；字幕每帧都要烧（放在循环后）。"""
        cmd = video.clip_command("ffmpeg", "a.png", "a.mp3", "o.mp4",
                                 subtitle=r"C:\a\page_001.srt")
        vf = cmd[cmd.index("-vf") + 1]
        self.assertLess(vf.index("scale="), vf.index("loop="))
        self.assertLess(vf.index("format=yuv420p"), vf.index("loop="))
        self.assertLess(vf.index("loop="), vf.index("subtitles="))

    def test_filter_format_matches_encoder(self):
        """滤镜里直接转成编码器要的格式，免得编码前每帧再转一次。"""
        cmd = video.clip_command("ffmpeg", "a.png", "a.mp3", "o.mp4", encoder="h264_qsv")
        self.assertIn("format=nv12", cmd[cmd.index("-vf") + 1])
        self.assertEqual(cmd[cmd.index("-pix_fmt") + 1], "nv12")

    def test_shortest_is_present(self):
        """不知道时长时靠 `-shortest` 收尾，否则 `-loop 1` 的图片流永远不结束。"""
        self.assertIn("-shortest", self.cmd)

    def test_video_frames_never_outlast_audio(self):
        """画面限到 floor(时长×fps) 帧：盖过音频结尾的话，拼接时后面每页都往后挪。

        限帧数靠 loop 的循环次数（帧数 - 1），不用 -frames:v：那个会连声音一起截掉。
        """
        def frames(d, fps=5):
            cmd = video.clip_command("ffmpeg", "a.png", "a.mp3", "o.mp4", fps=fps, duration=d)
            self.assertNotIn("-frames:v", cmd)
            m = re.search(r"loop=loop=(-?\d+):size=1", cmd[cmd.index("-vf") + 1])
            return int(m.group(1)) + 1
        self.assertEqual(frames(42.36), 211)          # 42.2 秒，不是 42.4
        self.assertEqual(frames(120.0), 600)          # 正好整除时不少给一帧
        self.assertEqual(frames(0.1), 1)
        self.assertEqual(frames(28.22, fps=25), 705)

    def test_no_shortest_when_duration_known(self):
        """5 帧/秒时画面最多比 -t 早 0.2 秒结束，-shortest 会跟着截掉声音尾巴（实测最多 0.10 秒）。"""
        cmd = video.clip_command("ffmpeg", "a.png", "a.mp3", "o.mp4", duration=90.08)
        self.assertNotIn("-shortest", cmd)
        self.assertIn("-t", cmd)

    def test_duration_is_hard_capped(self):
        """`-t` 才是真正管用的那个 —— 实测 `-shortest` 会多出约 2.7 秒。"""
        cmd = video.clip_command("ffmpeg", "a.png", "a.mp3", "o.mp4", duration=28.22)
        self.assertIn("-t", cmd)
        self.assertEqual(cmd[cmd.index("-t") + 1], "28.220")
        self.assertLess(cmd.index("-t"), cmd.index("-movflags"), "-t 要在输出参数区")

    def test_no_duration_flag_when_unknown(self):
        self.assertNotIn("-t", video.clip_command("ffmpeg", "a.png", "a.mp3", "o.mp4"))

    def test_zero_duration_is_ignored(self):
        cmd = video.clip_command("ffmpeg", "a.png", "a.mp3", "o.mp4", duration=0)
        self.assertNotIn("-t", cmd)

    def test_pix_fmt_yuv420p(self):
        """否则部分播放器（含浏览器）打不开。"""
        self.assertIn("yuv420p", self.cmd)

    def test_stillimage_tuning(self):
        self.assertIn("-tune", self.cmd)
        self.assertIn("stillimage", self.cmd)

    def test_audio_is_aac_stereo_44k(self):
        """所有片段必须一致，否则 concat -c copy 会失败。"""
        self.assertIn("aac", self.cmd)
        self.assertEqual(self.cmd[self.cmd.index("-ar") + 1], "44100")
        self.assertEqual(self.cmd[self.cmd.index("-ac") + 1], "2")

    def test_even_dimensions_filter(self):
        """yuv420p 要求宽高为偶数。"""
        vf = self.cmd[self.cmd.index("-vf") + 1]
        self.assertIn("trunc(iw/2)*2", vf)
        self.assertIn("trunc(ih/2)*2", vf)

    def test_output_is_last(self):
        self.assertEqual(self.cmd[-1], "out.mp4")

    def test_custom_params_land_in_command(self):
        cmd = video.clip_command("ffmpeg", "a.png", "a.mp3", "o.mp4",
                                 fps=30, audio_bitrate="128k", crf=18)
        self.assertEqual(cmd[cmd.index("-r") + 1], "30")
        self.assertEqual(cmd[cmd.index("-b:a") + 1], "128k")
        self.assertEqual(cmd[cmd.index("-crf") + 1], "18")

    def test_default_fps_is_low(self):
        """静态课件 2 帧够用；比 5 帧减少 60% 编解码负载且不影响字幕清晰度。"""
        self.assertEqual(video.DEFAULT_FPS, 2)
        self.assertEqual(self.cmd[self.cmd.index("-r") + 1], "2")
        self.assertIn("-threads", self.cmd)
        self.assertEqual(self.cmd[self.cmd.index("-threads") + 1], str(video.DEFAULT_FFMPEG_THREADS))

    def test_input_framerate_matches_output(self):
        """图片那一帧的时长和循环出来的时间戳都按同一个帧率，输出端 -r 才不用补帧丢帧。"""
        cmd = video.clip_command("ffmpeg", "a.png", "a.mp3", "o.mp4", fps=7)
        i = cmd.index("-framerate")
        self.assertEqual(cmd[i + 1], "7")
        self.assertLess(i, cmd.index("a.png"), "-framerate 是图片输入的选项，要写在它的 -i 前面")
        self.assertIn("setpts=N/7/TB", cmd[cmd.index("-vf") + 1])

    def test_fast_preset_by_default(self):
        self.assertEqual(self.cmd[self.cmd.index("-preset") + 1], video.DEFAULT_PRESET)
        self.assertEqual(video.DEFAULT_PRESET, "veryfast")

    def test_custom_preset(self):
        cmd = video.clip_command("ffmpeg", "a.png", "a.mp3", "o.mp4", preset="medium")
        self.assertEqual(cmd[cmd.index("-preset") + 1], "medium")


class TestVideoCodecArgs(unittest.TestCase):
    """GPU 编码器各有各的质量参数，数值都沿用 crf。"""

    def test_x264_default(self):
        args = video.video_codec_args()
        self.assertEqual(args[args.index("-c:v") + 1], "libx264")
        self.assertIn("stillimage", args)
        self.assertEqual(args[args.index("-pix_fmt") + 1], "yuv420p")

    def test_nvenc(self):
        cmd = video.clip_command("ffmpeg", "a.png", "a.mp3", "o.mp4", crf=21,
                                 encoder="h264_nvenc")
        self.assertEqual(cmd[cmd.index("-c:v") + 1], "h264_nvenc")
        self.assertEqual(cmd[cmd.index("-cq") + 1], "21")
        self.assertNotIn("-crf", cmd)
        self.assertNotIn("stillimage", cmd, "-tune stillimage 是 x264 专有的")

    def test_qsv_uses_nv12(self):
        args = video.video_codec_args("h264_qsv", 23)
        self.assertEqual(args[args.index("-pix_fmt") + 1], "nv12")
        self.assertEqual(args[args.index("-global_quality") + 1], "23")

    def test_amf(self):
        args = video.video_codec_args("h264_amf", 25)
        self.assertEqual(args[args.index("-c:v") + 1], "h264_amf")
        self.assertEqual(args[args.index("-qp_i") + 1], "25")

    def test_pix_fmt_appears_once(self):
        for enc in (video.ENCODER_X264, *video.GPU_ENCODERS):
            cmd = video.clip_command("ffmpeg", "a.png", "a.mp3", "o.mp4", encoder=enc)
            self.assertEqual(cmd.count("-pix_fmt"), 1, enc)

    def test_signature_differs_by_encoder_and_preset(self):
        sigs = {video.encoder_signature(e) for e in (video.ENCODER_X264, *video.GPU_ENCODERS)}
        self.assertEqual(len(sigs), 4)
        self.assertNotEqual(video.encoder_signature(preset="veryfast"),
                            video.encoder_signature(preset="medium"))


class TestConcatCommand(unittest.TestCase):
    def test_copy_without_reencode(self):
        cmd = video.concat_command("ffmpeg", "list.txt", "out.mp4")
        self.assertIn("-c", cmd)
        self.assertEqual(cmd[cmd.index("-c") + 1], "copy")

    def test_concat_demuxer_and_safe_zero(self):
        cmd = video.concat_command("ffmpeg", "list.txt", "out.mp4")
        self.assertEqual(cmd[cmd.index("-f") + 1], "concat")
        self.assertEqual(cmd[cmd.index("-safe") + 1], "0")


class TestConcatList(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_writes_one_line_per_clip(self):
        pairs = [(self.dir / "c1.mp4", self.dir / "a1.mp3"),
                 (self.dir / "c2.mp4", self.dir / "a2.mp3")]
        path = video.write_concat_list(pairs, self.dir / "list.txt")
        lines = path.read_text(encoding="utf-8").strip().splitlines()
        self.assertEqual(len(lines), 2)
        self.assertTrue(all(ln.startswith("file '") for ln in lines))

    def test_uses_forward_slashes(self):
        """Windows 的反斜杠会被 concat demuxer 当转义符，必须转成正斜杠。"""
        path = video.write_concat_list(
            [(self.dir / "c1.mp4", self.dir / "a1.mp3")], self.dir / "list.txt")
        content = path.read_text(encoding="utf-8")
        self.assertNotIn("\\", content)
        self.assertIn("file '", content)


class TestClipHash(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.img = self.dir / "a.png"
        self.aud = self.dir / "a.mp3"
        self.img.write_bytes(b"png")
        self.aud.write_bytes(b"mp3")

    def tearDown(self):
        self._tmp.cleanup()

    def test_same_inputs_same_hash(self):
        a = video.clip_hash(self.img, self.aud, 25, "192k", 23)
        b = video.clip_hash(self.img, self.aud, 25, "192k", 23)
        self.assertEqual(a, b)

    def test_changed_image_changes_hash(self):
        before = video.clip_hash(self.img, self.aud, 25, "192k", 23)
        self.img.write_bytes(b"png2")
        self.assertNotEqual(before, video.clip_hash(self.img, self.aud, 25, "192k", 23))

    def test_changed_audio_changes_hash(self):
        before = video.clip_hash(self.img, self.aud, 25, "192k", 23)
        self.aud.write_bytes(b"mp3-other")
        self.assertNotEqual(before, video.clip_hash(self.img, self.aud, 25, "192k", 23))

    def test_changed_params_change_hash(self):
        before = video.clip_hash(self.img, self.aud, 25, "192k", 23)
        self.assertNotEqual(before, video.clip_hash(self.img, self.aud, 30, "192k", 23))
        self.assertNotEqual(before, video.clip_hash(self.img, self.aud, 25, "128k", 23))
        self.assertNotEqual(before, video.clip_hash(self.img, self.aud, 25, "192k", 18))

    def test_changed_duration_changes_hash(self):
        """时长变了要重做 —— 它现在进了命令行（-t）。"""
        before = video.clip_hash(self.img, self.aud, 25, "192k", 23, 28.22)
        self.assertNotEqual(
            before, video.clip_hash(self.img, self.aud, 25, "192k", 23, 29.00))

    def test_missing_file_does_not_crash(self):
        self.assertTrue(video.clip_hash(self.dir / "nope.png", self.aud, 25, "192k", 23))

    def test_same_content_new_mtime_still_reuses(self):
        """内容没变、只是重新落盘 → 指纹不该变（所以不用 mtime）。"""
        before = video.clip_hash(self.img, self.aud, 25, "192k", 23)
        self.img.write_bytes(b"png")          # 同内容重写，mtime 变了
        self.assertEqual(before, video.clip_hash(self.img, self.aud, 25, "192k", 23))

    def test_same_size_different_content_changes_hash(self):
        """大小相同、内容不同也要认出来（mtime 方案会漏）。"""
        before = video.clip_hash(self.img, self.aud, 25, "192k", 23)
        self.img.write_bytes(b"pnx")          # 同样 3 字节
        self.assertNotEqual(before, video.clip_hash(self.img, self.aud, 25, "192k", 23))

    def test_encoder_changes_hash(self):
        """拼接是 -c copy：编码器或档位不同的片段不能拼在一起，必须重做。"""
        x264 = video.clip_hash(self.img, self.aud, 5, "192k", 23,
                               encoder=video.encoder_signature("libx264"))
        nvenc = video.clip_hash(self.img, self.aud, 5, "192k", 23,
                                encoder=video.encoder_signature("h264_nvenc"))
        medium = video.clip_hash(self.img, self.aud, 5, "192k", 23,
                                 encoder=video.encoder_signature("libx264", preset="medium"))
        old = video.clip_hash(self.img, self.aud, 5, "192k", 23)
        self.assertEqual(len({x264, nvenc, medium, old}), 4)


class _FakeRunner:
    """假 ffmpeg：把「片段」和「成片」按预期写到目标路径。"""

    def __init__(self, fail_pages: set[int] | None = None) -> None:
        self.calls: list[list[str]] = []
        self.fail_pages = fail_pages or set()

    def __call__(self, cmd: list[str]):
        self.calls.append(cmd)
        target = Path(cmd[-1])
        if "-f" in cmd:                      # 拼接
            target.write_bytes(b"final" * 100)
            return 0, "", ""
        # 文件名不一定叫 clip_NNN（导单页片段时是别的名字），解析不出来就跳过失败注入
        try:
            page = int(target.stem.split("_")[-1])
        except ValueError:
            page = -1
        if page in self.fail_pages:
            return 1, "", "模拟 ffmpeg 失败"
        target.write_bytes(b"clip" * 100)
        return 0, "", ""


def make_pages(dir_: Path, n: int = 3) -> list[dict]:
    rows = []
    for i in range(1, n + 1):
        img = dir_ / f"Slide{i:03d}.png"
        aud = dir_ / f"page_{i:03d}.mp3"
        img.write_bytes(b"png")
        aud.write_bytes(b"mp3")
        rows.append({"page": i, "image": str(img), "audio": str(aud),
                     "seconds": 2.0 + i})
    return rows


class TestRenderVideo(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.out = self.dir / "out"

    def tearDown(self):
        self._tmp.cleanup()

    def test_renders_clips_then_concat(self):
        runner = _FakeRunner()
        report = video.render_video(make_pages(self.dir, 3), self.out,
                                    runner=runner, verbose=False)

        self.assertEqual(len(report.clips), 3)
        self.assertEqual(report.failed_pages, [])
        self.assertTrue(Path(report.output).exists())
        # 3 个片段 + 1 次拼接
        self.assertEqual(len(runner.calls), 4)
        self.assertIn("-f", runner.calls[-1], "最后一步应该是 concat")
        self.assertEqual(report.total_seconds, 3 + 4 + 5)

    def test_writes_index_and_markdown(self):
        runner = _FakeRunner()
        report = video.render_video(make_pages(self.dir, 2), self.out,
                                    runner=runner, verbose=False)
        self.assertTrue((self.out / "clips" / "index.json").exists())
        md = video.render_markdown(report, "第1章")
        self.assertIn("视频清单", md)
        self.assertIn("**合计**", md)

    def test_second_run_reuses_clips(self):
        """图片和音频都没变 → 片段不该重做，但仍要重新拼接。"""
        video.render_video(make_pages(self.dir, 3), self.out,
                           runner=_FakeRunner(), verbose=False)
        runner = _FakeRunner()
        report = video.render_video(make_pages(self.dir, 3), self.out,
                                    runner=runner, verbose=False)

        self.assertEqual(report.cached_clips, 3)
        self.assertEqual(len(runner.calls), 1, "只该重跑拼接那一步")

    def test_burned_subtitles_still_reuse_clips(self):
        """烧字幕时也要能复用：以前存的指纹漏了字幕，改一页就要 28 页全部重新编码。"""
        subs = self.dir / "subtitle"
        subs.mkdir()
        for i in (1, 2, 3):
            (subs / f"page_{i:03d}.srt").write_text(f"1\n00:00:00,000 --> 00:00:01,000\n第{i}页\n",
                                                    encoding="utf-8")
        rows = make_pages(self.dir, 3)
        video.render_video(rows, self.out, runner=_FakeRunner(), verbose=False,
                           subtitle_mode=video.SUBTITLE_BURN, subtitle_dir=subs)
        runner = _FakeRunner()
        report = video.render_video(rows, self.out, runner=runner, verbose=False,
                                    subtitle_mode=video.SUBTITLE_BURN, subtitle_dir=subs)
        self.assertEqual(report.cached_clips, 3)
        self.assertEqual(len(runner.calls), 1)

        (subs / "page_002.srt").write_text("1\n00:00:00,000 --> 00:00:01,000\n改过的字幕\n",
                                           encoding="utf-8")
        report = video.render_video(rows, self.out, runner=_FakeRunner(), verbose=False,
                                    subtitle_mode=video.SUBTITLE_BURN, subtitle_dir=subs)
        self.assertEqual(report.cached_clips, 2, "只有字幕变了的那一页重做")

    def test_changed_audio_rebuilds_only_that_clip(self):
        rows = make_pages(self.dir, 3)
        video.render_video(rows, self.out, runner=_FakeRunner(), verbose=False)
        (self.dir / "page_002.mp3").write_bytes(b"mp3-changed")
        runner = _FakeRunner()
        report = video.render_video(rows, self.out, runner=runner, verbose=False)
        self.assertEqual(report.cached_clips, 2)
        self.assertEqual(len(runner.calls), 2, "1 个重做的片段 + 1 次拼接")

    def test_failed_clip_recorded_and_excluded(self):
        """失败的页不写进 concat 清单，但不能拖垮其他页。"""
        runner = _FakeRunner(fail_pages={2})
        report = video.render_video(make_pages(self.dir, 3), self.out,
                                    runner=runner, verbose=False)
        self.assertEqual(report.failed_pages, [2])
        self.assertIn("模拟 ffmpeg 失败", report.clips[1].error)

        list_file = self.out / "clips" / video.CONCAT_LIST
        content = list_file.read_text(encoding="utf-8")
        self.assertNotIn("clip_002", content)
        self.assertIn("clip_001", content)
        self.assertIn("clip_003", content)

    def test_missing_image_is_recorded_not_crash(self):
        rows = make_pages(self.dir, 2)
        rows[0]["image"] = str(self.dir / "不存在.png")
        report = video.render_video(rows, self.out, runner=_FakeRunner(), verbose=False)
        self.assertEqual(report.failed_pages, [1])
        self.assertIn("图片不存在", report.clips[0].error)

    def test_missing_audio_is_recorded_not_crash(self):
        rows = make_pages(self.dir, 2)
        rows[1]["audio"] = str(self.dir / "不存在.mp3")
        report = video.render_video(rows, self.out, runner=_FakeRunner(), verbose=False)
        self.assertEqual(report.failed_pages, [2])
        self.assertIn("音频不存在", report.clips[1].error)

    def test_all_failed_skips_concat(self):
        rows = make_pages(self.dir, 2)
        for r in rows:
            r["image"] = str(self.dir / "nope.png")
        runner = _FakeRunner()
        report = video.render_video(rows, self.out, runner=runner, verbose=False)
        self.assertEqual(report.failed_pages, [1, 2])
        self.assertEqual(len(runner.calls), 0, "没有可用片段时不该调 ffmpeg")
        self.assertFalse(report.output)

    def test_concat_failure_raises(self):
        class BadConcat(_FakeRunner):
            def __call__(self, cmd):
                if "-f" in cmd:
                    self.calls.append(cmd)
                    return 1, "", "拼接炸了"
                return super().__call__(cmd)

        with self.assertRaises(RuntimeError) as ctx:
            video.render_video(make_pages(self.dir, 2), self.out,
                               runner=BadConcat(), verbose=False)
        self.assertIn("拼接失败", str(ctx.exception))

    def test_total_seconds_is_sum_of_clips(self):
        report = video.render_video(make_pages(self.dir, 4), self.out,
                                    runner=_FakeRunner(), verbose=False)
        self.assertAlmostEqual(report.total_seconds, sum(2.0 + i for i in range(1, 5)))

    def test_clip_naming_is_page_aligned(self):
        """片段按页码命名，避免下标错位。"""
        report = video.render_video(make_pages(self.dir, 3), self.out,
                                    runner=_FakeRunner(), verbose=False)
        names = [Path(c.path).name for c in report.clips]
        self.assertEqual(names, ["clip_001.mp4", "clip_002.mp4", "clip_003.mp4"])

    def test_old_hash_without_encoder_is_not_reused(self):
        """升级前的指纹没记编码参数，片段是旧档位编的，不能和新片段拼在一起。"""
        rows = make_pages(self.dir, 2)
        clips = self.out / "clips"
        clips.mkdir(parents=True)
        items = {}
        for r in rows:
            (clips / f"clip_{r['page']:03d}.mp4").write_bytes(b"old" * 100)
            items[str(r["page"])] = {"hash": video.clip_hash(
                r["image"], r["audio"], video.DEFAULT_FPS, video.DEFAULT_AUDIO_BITRATE,
                video.DEFAULT_CRF, r["seconds"])}
        (clips / "index.json").write_text(json.dumps({"items": items}), encoding="utf-8")
        report = video.render_video(rows, self.out, runner=_FakeRunner(), verbose=False)
        self.assertEqual(report.cached_clips, 0)

    def test_report_records_encoder_and_workers(self):
        report = video.render_video(make_pages(self.dir, 3), self.out,
                                    runner=_FakeRunner(), verbose=False, workers=2)
        self.assertEqual(report.encoder, "libx264")
        self.assertEqual(report.workers, 2)
        index = json.loads((self.out / "clips" / "index.json").read_text(encoding="utf-8"))
        self.assertEqual(index["encoder"], "libx264")
        self.assertIn("libx264", video.render_markdown(report, "第1章"))


class _SlowRunner(_FakeRunner):
    """记录同时有几个 ffmpeg 在跑；页码越小睡得越久，让完成顺序和页码顺序反过来。"""

    def __init__(self, n_pages: int, fail_pages: set[int] | None = None,
                 boom_pages: set[int] | None = None) -> None:
        super().__init__(fail_pages)
        self.n_pages = n_pages
        self.boom_pages = boom_pages or set()
        self.lock = threading.Lock()
        self.running = 0
        self.peak = 0
        self.finished: list[int] = []

    def __call__(self, cmd):
        if "-f" in cmd:
            return super().__call__(cmd)
        page = int(Path(cmd[-1]).stem.split("_")[-1])
        with self.lock:
            self.running += 1
            self.peak = max(self.peak, self.running)
        try:
            time.sleep(0.02 * (self.n_pages - page + 1))
            if page in self.boom_pages:
                raise OSError("模拟 ffmpeg 起不来")
            return super().__call__(cmd)
        finally:
            with self.lock:
                self.running -= 1
                self.finished.append(page)


#: 和 jobs.py 解析任务进度用的同一个正则
_PROGRESS_RE = re.compile(r"(?:进度|片段)\s+(\d+)\s*/\s*(\d+)")


class TestParallelRender(unittest.TestCase):
    """逐页片段并行编码：顺序、缓存、失败、进度都要和串行时一样。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.out = self.dir / "out"

    def tearDown(self):
        self._tmp.cleanup()

    def render(self, rows, runner, **kw):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            report = video.render_video(rows, self.out, runner=runner, **kw)
        progress = [(int(a), int(b)) for a, b in _PROGRESS_RE.findall(err.getvalue())]
        return report, progress

    def test_default_workers_bounded(self):
        self.assertTrue(1 <= video.default_workers() <= 4)

    def test_runs_concurrently(self):
        runner = _SlowRunner(6)
        report, _ = self.render(make_pages(self.dir, 6), runner, workers=3, verbose=False)
        self.assertEqual(report.failed_pages, [])
        self.assertGreater(runner.peak, 1, "应该有多个片段同时在编")
        self.assertLessEqual(runner.peak, 3)
        self.assertEqual(report.workers, 3)

    def test_single_worker_is_serial(self):
        runner = _SlowRunner(4)
        report, _ = self.render(make_pages(self.dir, 4), runner, workers=1, verbose=False)
        self.assertEqual(runner.peak, 1)
        self.assertEqual(report.workers, 1)

    def test_workers_capped_by_jobs(self):
        report, _ = self.render(make_pages(self.dir, 2), _FakeRunner(), workers=4,
                                verbose=False)
        self.assertEqual(report.workers, 2)

    def test_order_follows_pages_not_completion(self):
        runner = _SlowRunner(5)
        report, _ = self.render(make_pages(self.dir, 5), runner, workers=5, verbose=False)
        self.assertNotEqual(runner.finished, sorted(runner.finished), "前提：完成顺序被打乱了")
        self.assertEqual([c.page for c in report.clips], [1, 2, 3, 4, 5])
        lines = (self.out / "clips" / video.CONCAT_LIST).read_text(encoding="utf-8").splitlines()
        self.assertEqual([ln.split("clip_")[1][:3] for ln in lines],
                         ["001", "002", "003", "004", "005"])

    def test_longest_page_starts_first(self):
        rows = make_pages(self.dir, 4)
        rows[2]["seconds"] = 500.0               # 第 3 页最长
        runner = _FakeRunner()
        self.render(rows, runner, workers=1, verbose=False)
        started = [Path(c[-1]).stem for c in runner.calls if "-f" not in c]
        self.assertEqual(started, ["clip_003", "clip_004", "clip_002", "clip_001"])

    def test_failures_recorded_while_others_finish(self):
        runner = _SlowRunner(5, fail_pages={2}, boom_pages={4})
        report, _ = self.render(make_pages(self.dir, 5), runner, workers=3, verbose=False)
        self.assertEqual(report.failed_pages, [2, 4])
        self.assertIn("模拟 ffmpeg 失败", report.clips[1].error)
        self.assertIn("起不来", report.clips[3].error)
        content = (self.out / "clips" / video.CONCAT_LIST).read_text(encoding="utf-8")
        self.assertNotIn("clip_002", content)
        self.assertNotIn("clip_004", content)
        self.assertIn("clip_005", content)

    def test_progress_lines_count_up_to_total(self):
        report, progress = self.render(make_pages(self.dir, 5), _SlowRunner(5),
                                       workers=3, verbose=True)
        self.assertEqual(progress, [(1, 5), (2, 5), (3, 5), (4, 5), (5, 5)])

    def test_progress_starts_after_cached_pages(self):
        rows = make_pages(self.dir, 4)
        video.render_video(rows, self.out, runner=_FakeRunner(), verbose=False)
        (self.dir / "page_002.mp3").write_bytes(b"mp3-changed")
        report, progress = self.render(rows, _FakeRunner(), verbose=True)
        self.assertEqual(report.cached_clips, 3)
        self.assertEqual(progress, [(4, 4)])

    def test_all_cached_prints_no_progress(self):
        rows = make_pages(self.dir, 3)
        video.render_video(rows, self.out, runner=_FakeRunner(), verbose=False)
        report, progress = self.render(rows, _FakeRunner(), verbose=True)
        self.assertEqual(report.cached_clips, 3)
        self.assertEqual(progress, [])


_ENCODERS_OUTPUT = """Encoders:
 V..... = Video
 A..... = Audio
 ------
 V....D libx264              libx264 H.264 / AVC / MPEG-4 AVC / MPEG-4 part 10 (codec h264)
 V....D h264_amf             AMD AMF H.264 Encoder (codec h264)
 V....D h264_nvenc           NVIDIA NVENC H.264 encoder (codec h264)
 V..... h264_qsv             H.264 / AVC / MPEG-4 AVC / MPEG-4 part 10 (Intel Quick Sync Video acceleration) (codec h264)
 A....D aac                  AAC (Advanced Audio Coding)
"""


class _GpuRunner(_FakeRunner):
    """假 ffmpeg，外加 `-encoders` 列表和「试编一帧」：`working` 里的编码器才试编成功。"""

    def __init__(self, working: set[str], listing: str = _ENCODERS_OUTPUT,
                 encoders_code: int = 0) -> None:
        super().__init__()
        self.working = working
        self.listing = listing
        self.encoders_code = encoders_code
        self.probed: list[str] = []

    def __call__(self, cmd):
        if "-encoders" in cmd:
            self.calls.append(cmd)
            return self.encoders_code, self.listing, ""
        if cmd[-1] == "-" and "null" in cmd:
            self.calls.append(cmd)
            enc = cmd[cmd.index("-c:v") + 1]
            self.probed.append(enc)
            return (0, "", "") if enc in self.working else (1, "", "No capable devices found")
        return super().__call__(cmd)


class TestEncoderDetection(unittest.TestCase):
    def test_list_encoders_parses_names(self):
        names = video.list_encoders("ffmpeg", _GpuRunner(set()))
        self.assertTrue({"libx264", "h264_nvenc", "h264_qsv", "h264_amf"} <= names)
        self.assertNotIn("aac", names, "只要视频编码器")
        self.assertNotIn("=", names)

    def test_list_encoders_failure_is_empty(self):
        self.assertEqual(video.list_encoders("ffmpeg", _GpuRunner(set(), encoders_code=1)),
                         set())

        def boom(cmd):
            raise OSError("没有这个程序")
        self.assertEqual(video.list_encoders("ffmpeg", boom), set())

    def test_x264_needs_no_probe(self):
        runner = _GpuRunner({"h264_nvenc"})
        self.assertEqual(video.resolve_encoder("ffmpeg", "libx264", runner), "libx264")
        self.assertEqual(video.resolve_encoder("ffmpeg", None, runner), "libx264")
        self.assertEqual(runner.calls, [])

    def test_auto_prefers_nvenc(self):
        runner = _GpuRunner({"h264_nvenc", "h264_qsv"})
        self.assertEqual(video.resolve_encoder("ffmpeg", "auto", runner), "h264_nvenc")

    def test_auto_skips_encoder_whose_probe_fails(self):
        """列在 -encoders 里不等于有显卡：试编失败就换下一个。"""
        runner = _GpuRunner({"h264_qsv"})
        self.assertEqual(video.resolve_encoder("ffmpeg", "auto", runner), "h264_qsv")
        self.assertEqual(runner.probed, ["h264_nvenc", "h264_qsv"])

    def test_auto_falls_back_to_x264(self):
        self.assertEqual(video.resolve_encoder("ffmpeg", "auto", _GpuRunner(set())), "libx264")

    def test_unlisted_encoder_not_probed(self):
        listing = " V....D libx264    libx264\n V....D h264_amf   AMF\n"
        runner = _GpuRunner({"h264_nvenc", "h264_amf"}, listing=listing)
        self.assertEqual(video.resolve_encoder("ffmpeg", "auto", runner), "h264_amf")
        self.assertEqual(runner.probed, ["h264_amf"])

    def test_named_encoder_alias(self):
        self.assertEqual(video.resolve_encoder("ffmpeg", "nvenc", _GpuRunner({"h264_nvenc"})),
                         "h264_nvenc")
        self.assertEqual(video.resolve_encoder("ffmpeg", "QSV", _GpuRunner(set())), "libx264")

    def test_unknown_name_falls_back(self):
        self.assertEqual(video.resolve_encoder("ffmpeg", "h265_magic", _GpuRunner(set())),
                         "libx264")

    def test_probe_command_encodes_one_frame_to_null(self):
        cmd = video.probe_command("ffmpeg", "h264_nvenc")
        self.assertEqual(cmd[cmd.index("-frames:v") + 1], "1")
        self.assertEqual(cmd[-3:], ["-f", "null", "-"])
        self.assertEqual(cmd[cmd.index("-c:v") + 1], "h264_nvenc")

    def test_render_with_gpu_uses_it_and_invalidates_x264_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            rows = make_pages(d, 3)
            video.render_video(rows, d / "out", runner=_FakeRunner(), verbose=False)
            runner = _GpuRunner({"h264_nvenc"})
            report = video.render_video(rows, d / "out", runner=runner, verbose=False,
                                        encoder="auto")
            self.assertEqual(report.encoder, "h264_nvenc")
            self.assertEqual(report.cached_clips, 0, "换编码器必须全部重编")
            clip_cmds = [c for c in runner.calls if str(c[-1]).endswith(".mp4")
                         and "-framerate" in c]
            self.assertEqual(len(clip_cmds), 3)
            self.assertTrue(all("h264_nvenc" in c for c in clip_cmds))


class TestSubtitleFilter(unittest.TestCase):
    """烧字幕的滤镜串：路径转义和样式都是踩过坑的。"""

    def test_escapes_windows_drive_colon(self):
        """`C:\\a\\b.srt` 直接塞进滤镜会被解析成乱码，冒号前必须加反斜杠。"""
        vf = video.subtitle_filter(r"C:\some\path\page_001.srt")
        self.assertIn(r"C\:/some/path/page_001.srt", vf)
        self.assertNotIn("\\some", vf, "路径要用正斜杠")

    def test_includes_default_style(self):
        vf = video.subtitle_filter(r"C:\a\b.srt")
        self.assertIn("force_style=", vf)
        self.assertIn("BorderStyle=3", vf, "要有底衬，否则深色幻灯片上看不清")

    def test_style_none_omits_force_style(self):
        vf = video.subtitle_filter(r"C:\a\b.srt", style="none")
        self.assertNotIn("force_style", vf)

    def test_custom_style_passed_through(self):
        vf = video.subtitle_filter(r"C:\a\b.srt", style="FontSize=30")
        self.assertIn("force_style='FontSize=30'", vf)

    def test_clip_command_includes_subtitle_filter(self):
        cmd = video.clip_command("ffmpeg", "a.png", "a.mp3", "o.mp4",
                                 subtitle=r"C:\a\page_001.srt")
        vf = cmd[cmd.index("-vf") + 1]
        self.assertIn("scale=", vf)
        self.assertIn("subtitles=", vf)
        self.assertIn("force_style=", vf)

    def test_clip_command_without_subtitle_has_no_filter(self):
        cmd = video.clip_command("ffmpeg", "a.png", "a.mp3", "o.mp4")
        self.assertNotIn("subtitles=", cmd[cmd.index("-vf") + 1])


class TestMuxSubtitleCommand(unittest.TestCase):
    def test_copies_video_and_remuxes_subtitle(self):
        cmd = video.mux_subtitle_command("ffmpeg", "v.mp4", "a.srt", "o.mp4")
        self.assertEqual(cmd[cmd.index("-c") + 1], "copy", "不该重新编码")
        self.assertEqual(cmd[cmd.index("-c:s") + 1], "mov_text")
        self.assertIn("language=chi", cmd)

    def test_maps_both_inputs(self):
        cmd = video.mux_subtitle_command("ffmpeg", "v.mp4", "a.srt", "o.mp4")
        self.assertEqual(cmd.count("-map"), 2)


class TestCutCommand(unittest.TestCase):
    """从成片切单页片段：流拷贝，边界靠关键帧对齐。"""

    def test_stream_copy(self):
        cmd = video.cut_command("ffmpeg", "v.mp4", 100.0, 30.0, "o.mp4")
        self.assertEqual(cmd[cmd.index("-c") + 1], "copy", "不该重新编码")

    def test_seek_before_input(self):
        """`-ss` 必须在 `-i` 前面（输入定位），否则切点会不准。"""
        cmd = video.cut_command("ffmpeg", "v.mp4", 100.0, 30.0, "o.mp4")
        self.assertLess(cmd.index("-ss"), cmd.index("-i"))

    def test_start_and_duration(self):
        cmd = video.cut_command("ffmpeg", "v.mp4", 100.5, 30.25, "o.mp4")
        self.assertEqual(cmd[cmd.index("-ss") + 1], "100.500")
        self.assertEqual(cmd[cmd.index("-t") + 1], "30.250")

    def test_maps_only_video_and_audio(self):
        """不要原字幕轨 —— 它的时间戳是绝对的，切完会错位。"""
        cmd = video.cut_command("ffmpeg", "v.mp4", 0.0, 5.0, "o.mp4")
        maps = [cmd[i + 1] for i, a in enumerate(cmd) if a == "-map"]
        self.assertEqual(maps, ["0:v:0", "0:a:0"])

    def test_negative_times_clamped(self):
        cmd = video.cut_command("ffmpeg", "v.mp4", -5.0, -1.0, "o.mp4")
        self.assertEqual(cmd[cmd.index("-ss") + 1], "0.000")
        self.assertEqual(cmd[cmd.index("-t") + 1], "0.000")


class TestExportPageClip(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.clip = self.dir / "clip_005.mp4"
        self.clip.write_bytes(b"clip-bytes")
        self.video = self.dir / "video.mp4"
        self.video.write_bytes(b"video-bytes")
        self.srt = self.dir / "page_005.srt"
        self.srt.write_text("1\n00:00:00,000 --> 00:00:02,000\n甲。\n", encoding="utf-8")

    def tearDown(self):
        self._tmp.cleanup()

    def test_prefers_existing_clip(self):
        """有逐页片段就用它，不用从成片切。"""
        runner = _FakeRunner()
        got = video.export_page_clip(5, 100.0, 30.0, self.dir / "out.mp4",
                                     video=self.video, clip=self.clip,
                                     srt=self.srt, runner=runner)
        self.assertEqual(got.source, "clip")
        self.assertFalse(got.error)
        self.assertTrue((self.dir / "out.mp4").exists())
        self.assertEqual(len(runner.calls), 1, "只该有一次封装（挂字幕）")
        self.assertIn("mov_text", runner.calls[0])

    def test_falls_back_to_cutting_from_video(self):
        self.clip.unlink()
        runner = _FakeRunner()
        got = video.export_page_clip(5, 100.0, 30.0, self.dir / "out.mp4",
                                     video=self.video, clip=self.clip,
                                     srt=self.srt, runner=runner)
        self.assertEqual(got.source, "cut")
        self.assertFalse(got.error)
        self.assertEqual(len(runner.calls), 2, "先切、再挂字幕")
        self.assertIn("-ss", runner.calls[0])

    def test_copies_when_no_subtitle(self):
        runner = _FakeRunner()
        got = video.export_page_clip(5, 0.0, 10.0, self.dir / "out.mp4",
                                     clip=self.clip, srt=None, runner=runner)
        self.assertFalse(got.error)
        self.assertEqual(len(runner.calls), 0, "没字幕就不用调 ffmpeg")
        self.assertEqual((self.dir / "out.mp4").read_bytes(), b"clip-bytes")

    def test_missing_sources_recorded(self):
        got = video.export_page_clip(5, 0.0, 10.0, self.dir / "out.mp4",
                                     video=self.dir / "nope.mp4",
                                     clip=self.dir / "nope.mp4")
        self.assertTrue(got.error)
        self.assertIn("做不出来", got.error)

    def test_markdown_lists_items(self):
        self.clip.unlink()
        runner = _FakeRunner()
        items = [video.export_page_clip(p, p * 10.0, 10.0,
                                        self.dir / f"o{p}.mp4",
                                        video=self.video, clip=None,
                                        srt=self.srt, runner=runner)
                 for p in (1, 2)]
        md = video.render_clip_markdown(items, "第1章", self.dir)
        self.assertIn("单页讲解片段", md)
        self.assertIn("从成片切", md)
        self.assertIn("不重新编码", md)


class TestFindFfmpeg(unittest.TestCase):
    def test_returns_path_or_none(self):
        got = video.find_ffmpeg()
        self.assertTrue(got is None or Path(got).exists())

    def test_describe_never_empty(self):
        self.assertTrue(video.describe_ffmpeg())


class TestGroupedVideoExport(unittest.TestCase):
    """按节 / 按知识点无损导出学习通分段视频与 SRT。"""

    def _prepare_course(self, root: Path, *, with_points: bool = True, with_clips: bool = True) -> Path:
        d = root / "第1章 测试课"
        (d / "clips").mkdir(parents=True)
        (d / "audio").mkdir(parents=True)
        (d / "subtitle").mkdir(parents=True)
        report_pages = [
            {"index": 1, "raw_text": "第一章 测试课"},
            {"index": 2, "raw_text": "1.1 媒体基础\n概念介绍"},
            {"index": 3, "raw_text": "续页内容"},
            {"index": 4, "raw_text": "1.2 数据压缩\n压缩方法"},
        ]
        (d / "report.json").write_text(json.dumps({"pages": report_pages}, ensure_ascii=False), encoding="utf-8")
        if with_points:
            kdoc = {
                "version": 2, "source": "model",
                "sections": [
                    {"number": "1.1", "title": "媒体基础", "pages": [2, 3], "points": [
                        {"title": "媒体分类", "pages": [2, 3], "brief": "简介"},
                        {"title": "空知识点", "pages": [], "brief": ""},
                    ]},
                    {"number": "1.2", "title": "数据压缩", "pages": [4], "points": [
                        {"title": "无损/有损:压缩", "pages": [4], "brief": ""},
                    ]},
                ],
            }
            (d / "知识点.json").write_text(json.dumps(kdoc, ensure_ascii=False), encoding="utf-8")
        manifest = {
            "items": {
                "1": {"seconds": 5.0},
                "2": {"seconds": 10.0},
                "3": {"seconds": 12.0},
                "4": {"seconds": 8.0},
            }
        }
        (d / "audio" / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        for p, txt in [(2, "第二页第一句。"), (3, "第三页第一句。"), (4, "第四页第一句。")]:
            (d / "subtitle" / f"page_{p:03d}.json").write_text(
                json.dumps([{"page": p, "start": 0.5, "end": 3.5, "text": txt}], ensure_ascii=False),
                encoding="utf-8",
            )
        if with_clips:
            for p in (1, 2, 3, 4):
                (d / "clips" / f"clip_{p:03d}.mp4").write_bytes(f"clip-{p}".encode())
        return d

    def test_export_by_section_concats_and_shifts_srt(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            course = self._prepare_course(root)
            out = root / "export_sec"
            runner = _FakeRunner()
            res = video.export_grouped_videos(course, out, mode="section", runner=runner)
            names = [it["file"] for it in res["items"]]
            self.assertEqual(names, ["01_导学与目录.mp4", "02_1.1 媒体基础.mp4", "03_1.2 数据压缩.mp4"])
            # 1页（01、03）直接拷贝；多页（02）走 concat -c copy
            self.assertEqual(len(runner.calls), 1)
            self.assertIn("concat", runner.calls[0])
            self.assertEqual(runner.calls[0][runner.calls[0].index("-c") + 1], "copy")
            self.assertEqual((out / "01_导学与目录.mp4").read_bytes(), b"clip-1")
            self.assertEqual((out / "03_1.2 数据压缩.mp4").read_bytes(), b"clip-4")
            # 第2组第3页的字幕应加上第2页时长 10.0s
            srt2 = (out / "字幕" / "02_1.1 媒体基础.srt").read_text(encoding="utf-8")
            self.assertIn("第二页第一句。", srt2)
            self.assertIn("00:00:10,500 --> 00:00:13,500", srt2)
            self.assertEqual(Path(res["manifest"]).name, "学习通上传清单.md")
            self.assertIn("学习通分段视频", Path(res["manifest"]).read_text(encoding="utf-8"))

    def test_export_by_point_skips_empty_and_sanitizes_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            course = self._prepare_course(root)
            out = root / "export_pt"
            runner = _FakeRunner()
            res = video.export_grouped_videos(course, out, mode="point", runner=runner)
            self.assertEqual(len(res["items"]), 2)
            self.assertEqual(res["items"][0]["file"], "01_媒体分类.mp4")
            self.assertEqual(res["items"][1]["file"], "02_无损_有损_压缩.mp4")

    def test_export_by_point_requires_points_with_pages(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            course = self._prepare_course(root, with_points=False)
            with self.assertRaises(ValueError):
                video.export_grouped_videos(course, root / "out", mode="point", runner=_FakeRunner())

    def test_falls_back_to_cutting_chapter_video_when_clips_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            course = self._prepare_course(root, with_clips=False)
            (course / "video.mp4").write_bytes(b"whole-video")
            out = root / "export_cut"
            runner = _FakeRunner()
            res = video.export_grouped_videos(course, out, mode="point", runner=runner)
            self.assertEqual(len(res["items"]), 2)
            cut_cmds = [c for c in runner.calls if "-ss" in c]
            self.assertEqual(len(cut_cmds), 3)  # 第 2、3、4 页分别切片段
            self.assertEqual(len([c for c in runner.calls if "concat" in c]), 1)

    def test_missing_video_sources_raises_lookup(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            course = self._prepare_course(root, with_clips=False)
            with self.assertRaises(LookupError):
                video.export_grouped_videos(course, root / "out", mode="section", runner=_FakeRunner())


class TestFailFastAndAsyncPipeline(unittest.TestCase):
    def test_encode_all_aborts_after_consecutive_failures(self):
        from unittest import mock

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out = root / "out"
            pages = make_pages(root, 12)
            called = 0

            def always_fail(_cmd):
                nonlocal called
                called += 1
                return 1, "", "ffmpeg encoder crashed"

            with mock.patch.object(video, "find_ffmpeg", return_value="ffmpeg"):
                report = video.render_video(
                    pages, out, runner=always_fail, workers=1, verbose=False, merge_full=False,
                )
            self.assertEqual(called, video.FAST_FAIL_CONSECUTIVE)
            self.assertEqual(len(report.failed_pages), 12)
            self.assertEqual(sum("已提前停止" in c.error for c in report.clips), 12 - video.FAST_FAIL_CONSECUTIVE)

    def test_async_clip_pipeline_preencodes_and_render_video_hits_100_pct_cache(self):
        from unittest import mock
        from lectio import subtitle as ta_subtitle
        from lectio import tts as ta_tts

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out = root / "out"
            images: dict[int, str] = {}
            pages_audio = []
            for i in range(1, 5):
                img = root / f"Slide{i:03d}.png"
                img.write_bytes(f"png-{i}".encode())
                aud = out / "audio" / f"page_{i:03d}.mp3"
                aud.parent.mkdir(parents=True, exist_ok=True)
                aud.write_bytes(f"mp3-{i}".encode())
                images[i] = str(img)
                pages_audio.append(ta_tts.PageAudio(
                    page=i, path=str(aud), seconds=10.5,
                    cues=[{"start": 0.0, "end": 5.0, "text": f"第 {i} 页第一句。"},
                          {"start": 5.2, "end": 10.0, "text": f"第 {i} 页第二句。"}],
                ))

            bg_runner = _FakeRunner()
            with mock.patch.object(video, "find_ffmpeg", return_value="ffmpeg"):
                pipe = video.AsyncClipPipeline(
                    out, images, subtitle_mode=video.SUBTITLE_BURN, workers=2, runner=bg_runner,
                )
                for pa in pages_audio:
                    pipe.submit(pa)
                pre_encoded = pipe.finish()
            self.assertEqual(pre_encoded, 4)

            subs = ta_subtitle.write_subtitles(pages_audio, out)
            fg_runner = _FakeRunner()
            rows = [{"page": p.page, "image": images[p.page], "audio": p.path, "seconds": p.seconds}
                    for p in pages_audio]
            with mock.patch.object(video, "find_ffmpeg", return_value="ffmpeg"):
                report = video.render_video(
                    rows, out, subtitle_mode=video.SUBTITLE_BURN,
                    subtitle_dir=subs["subtitle_dir"], all_srt=subs["srt"],
                    runner=fg_runner, verbose=False, merge_full=False,
                )
            self.assertEqual(report.cached_clips, 4, "预编码产物应与 write_subtitles + render_video 指纹 100% 命中")
            self.assertEqual(len(fg_runner.calls), 0, "全部命中预编码缓存后不应再触发任何 ffmpeg 重编")


if __name__ == "__main__":
    unittest.main(verbosity=2)
