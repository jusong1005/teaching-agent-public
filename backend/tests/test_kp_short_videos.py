"""知识点短视频化（>=60s 同节智能合并、sections 兜底）、免合整章视频与微课 ZIP 导出单元测试。"""

from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
import zipfile
from argparse import Namespace
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

_BACKEND = Path(__file__).resolve().parent.parent
for _p in (_BACKEND / "src", _BACKEND):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import cli as backend_cli  # noqa: E402
import jobs  # noqa: E402
import server  # noqa: E402
from lectio import knowledge, video  # noqa: E402
from lectio.config import RunConfig  # noqa: E402
from lectio.models import Slide  # noqa: E402


class _FakeRunner:
    """假 ffmpeg：记录调用并按需产出 clip / 拼接成片。"""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def __call__(self, cmd: list[str]) -> tuple[int, str, str]:
        self.calls.append(cmd)
        target = Path(cmd[-1])
        target.parent.mkdir(parents=True, exist_ok=True)
        if "-f" in cmd:
            target.write_bytes(b"concat-mp4-data")
        else:
            target.write_bytes(b"clip-mp4-data")
        return 0, "", ""


def _prepare_clips(out_dir: Path, durations: dict[int, float]) -> None:
    clips_dir = out_dir / "clips"
    audio_dir = out_dir / "audio"
    clips_dir.mkdir(parents=True, exist_ok=True)
    audio_dir.mkdir(parents=True, exist_ok=True)
    index_items = {}
    audio_items = {}
    for p, sec in durations.items():
        (clips_dir / f"clip_{p:03d}.mp4").write_bytes(f"clip-{p}".encode("utf-8"))
        index_items[str(p)] = {"hash": f"h{p}", "seconds": sec, "file": f"clip_{p:03d}.mp4"}
        audio_items[str(p)] = {"seconds": sec, "file": f"page_{p:03d}.mp3"}
    (clips_dir / "index.json").write_text(json.dumps({"items": index_items}), encoding="utf-8")
    (audio_dir / "manifest.json").write_text(json.dumps({"items": audio_items}), encoding="utf-8")


class TestRenderKnowledgeVideosMinSeconds(unittest.TestCase):
    """验证 min_seconds=60.0 下的独立成片、同节合并、尾桶并入、不跨节、共用页去重与 sections 兜底。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.out_dir = Path(self._tmp.name)

    def test_smart_merge_within_section_and_no_cross_section(self):
        # 1.1: P1(65s 独立), P2(25s)+P3(35s -> 60s 合并), P4(20s 节尾 <60s 并入前桶 P2+P3 -> 80s)
        # 1.2: P5(20s)+P6(25s)=45s <60s -> 整节不足60s保留1桶，绝不与 1.1 合并
        _prepare_clips(self.out_dir, {1: 65.0, 2: 25.0, 3: 35.0, 4: 20.0, 5: 20.0, 6: 25.0})
        kdata = {
            "sections": [
                {
                    "number": "1.1",
                    "title": "音频基础",
                    "pages": [1, 2, 3, 4],
                    "points": [
                        {"title": "采样定理", "pages": [1]},
                        {"title": "量化位数", "pages": [2]},
                        {"title": "声道数量", "pages": [3]},
                        {"title": "编码速率", "pages": [4]},
                    ],
                },
                {
                    "number": "1.2",
                    "title": "音频格式",
                    "pages": [5, 6],
                    "points": [
                        {"title": "WAV格式", "pages": [5]},
                        {"title": "MP3压缩", "pages": [6]},
                    ],
                },
            ]
        }
        runner = _FakeRunner()
        items = video.render_knowledge_videos(self.out_dir, kdata, runner=runner, min_seconds=60.0)

        self.assertEqual(len(items), 3)

        # 第 1 段：独立成片 >= 60s
        self.assertEqual(items[0]["section"], "1.1")
        self.assertEqual(items[0]["title"], "采样定理")
        self.assertEqual(items[0]["points"], ["采样定理"])
        self.assertEqual(items[0]["pages"], [1])
        self.assertEqual(items[0]["seconds"], 65.0)
        self.assertTrue(items[0]["file"].startswith("kp_01_"))

        # 第 2 段：量化位数 + 声道数量 + 节尾编码速率
        self.assertEqual(items[1]["section"], "1.1")
        self.assertEqual(items[1]["points"], ["量化位数", "声道数量", "编码速率"])
        self.assertEqual(items[1]["title"], "量化位数 · 声道数量 · 编码速率")
        self.assertEqual(items[1]["pages"], [2, 3, 4])
        self.assertEqual(items[1]["seconds"], 80.0)

        # 第 3 段：1.2 节独立成片，不跨节合并
        self.assertEqual(items[2]["section"], "1.2")
        self.assertEqual(items[2]["points"], ["WAV格式", "MP3压缩"])
        self.assertEqual(items[2]["title"], "WAV格式 · MP3压缩")
        self.assertEqual(items[2]["pages"], [5, 6])
        self.assertEqual(items[2]["seconds"], 45.0)

    def test_shared_pages_not_double_counted(self):
        # P1=[1, 2] (30+15=45s), P2=[2, 3] (去重并集 {1,2,3} = 30+15+10=55s < 60s),
        # P3=[4] (去重并集 {1,2,3,4} = 65s >= 60s)
        _prepare_clips(self.out_dir, {1: 30.0, 2: 15.0, 3: 10.0, 4: 10.0})
        kdata = {
            "sections": [
                {
                    "number": "2.1",
                    "title": "图像编码",
                    "points": [
                        {"title": "位图基础", "pages": [1, 2]},
                        {"title": "颜色深度", "pages": [2, 3]},
                        {"title": "调色板", "pages": [4]},
                    ],
                }
            ]
        }
        items = video.render_knowledge_videos(self.out_dir, kdata, runner=_FakeRunner(), min_seconds=60.0)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["pages"], [1, 2, 3, 4])
        self.assertEqual(items[0]["seconds"], 65.0)
        self.assertEqual(items[0]["points"], ["位图基础", "颜色深度", "调色板"])

    def test_fallback_to_sections_when_no_valid_paged_points(self):
        _prepare_clips(self.out_dir, {1: 30.0, 2: 40.0, 3: 25.0})
        kdata = {
            "sections": [
                {"number": "3.1", "title": "矢量绘图", "pages": [1, 2], "points": [{"title": "空点", "pages": []}]},
                {"number": "", "title": "", "pages": [3], "points": []},
            ]
        }
        items = video.render_knowledge_videos(self.out_dir, kdata, runner=_FakeRunner(), min_seconds=60.0)
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0]["section"], "3.1")
        self.assertEqual(items[0]["title"], "3.1 矢量绘图")
        self.assertEqual(items[0]["points"], ["3.1 矢量绘图"])
        self.assertEqual(items[0]["pages"], [1, 2])
        self.assertEqual(items[0]["seconds"], 70.0)

        self.assertEqual(items[1]["section"], "")
        self.assertEqual(items[1]["title"], "未命名")
        self.assertEqual(items[1]["points"], ["未命名"])
        self.assertEqual(items[1]["pages"], [3])
        self.assertEqual(items[1]["seconds"], 25.0)


class TestSkipChapterVideoAndCli(unittest.TestCase):
    """验证 render_video(merge_full=False) 与 CLI --no-chapter-video / --min-kp-seconds / --then-video。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.out_dir = self.root / "output" / "第1章"
        self.out_dir.mkdir(parents=True)

    def test_render_video_merge_full_false_skips_concat(self):
        pages = []
        for p in (1, 2):
            img = self.root / f"Slide{p:03d}.png"
            aud = self.root / f"page_{p:03d}.mp3"
            img.write_bytes(b"png")
            aud.write_bytes(b"mp3")
            pages.append({"page": p, "image": str(img), "audio": str(aud), "seconds": 35.0})

        runner = _FakeRunner()
        report = video.render_video(pages, self.out_dir, runner=runner, verbose=False, merge_full=False)

        self.assertEqual(len(report.clips), 2)
        self.assertEqual(report.output, "")
        self.assertEqual(report.size_bytes, 0)
        self.assertFalse((self.out_dir / "video.mp4").exists())
        self.assertFalse((self.out_dir / "clips" / video.CONCAT_LIST).exists())
        self.assertTrue((self.out_dir / "clips" / "index.json").exists())
        # 只编码 2 个 clip，无 concat、无 mux
        self.assertEqual(len(runner.calls), 2)
        self.assertTrue(all("-f" not in c for c in runner.calls))

    def test_cli_no_chapter_video_removes_stale_video_and_renders_kp(self):
        parser = backend_cli.build_parser()
        parsed = parser.parse_args(["--video-only", str(self.out_dir), "--no-chapter-video"])
        self.assertTrue(parsed.no_chapter_video)
        self.assertEqual(parsed.min_kp_seconds, 60.0)

        # 准备输入产物 + 残留旧 video.mp4
        (self.out_dir / "audio").mkdir(parents=True)
        (self.out_dir / "audio" / "manifest.json").write_text(
            json.dumps({"items": {"1": {"seconds": 30.0, "file": "page_001.mp3"}, "2": {"seconds": 35.0, "file": "page_002.mp3"}}}),
            encoding="utf-8",
        )
        for p in (1, 2):
            (self.out_dir / "audio" / f"page_{p:03d}.mp3").write_bytes(b"mp3")
            (self.root / f"Slide{p:03d}.png").write_bytes(b"png")
        (self.out_dir / "report.json").write_text(
            json.dumps({"pages": [
                {"index": 1, "image_path": str(self.root / "Slide001.png")},
                {"index": 2, "image_path": str(self.root / "Slide002.png")},
            ]}),
            encoding="utf-8",
        )
        knowledge.save(self.out_dir, [{"number": "1.1", "title": "基础", "points": [
            {"title": "概念A", "pages": [1]},
            {"title": "概念B", "pages": [2]},
        ]}])
        stale_video = self.out_dir / "video.mp4"
        stale_video.write_bytes(b"old-chapter-video")

        fake_ffmpeg = _FakeRunner()
        buf = io.StringIO()
        with mock.patch.object(video, "find_ffmpeg", return_value="ffmpeg-fake"), \
                mock.patch.object(video, "subprocess_runner", side_effect=fake_ffmpeg), \
                mock.patch.object(backend_cli.paths, "DEFAULT_OUT_DIR", self.root / "output"):
            with redirect_stdout(buf):
                code = backend_cli._run_video_only(parsed, verbose=True)

        self.assertEqual(code, 0)
        self.assertFalse(stale_video.exists(), "启用 --no-chapter-video 时应清理旧 video.mp4")
        out_text = buf.getvalue()
        self.assertNotIn("✅ 视频完成：", out_text)
        self.assertIn("已跳过整章合并", out_text)
        self.assertIn("✅ 知识点微课：已切分 1 段", out_text)
        kp_files = list((self.out_dir / "videos").glob("kp_*.mp4"))
        self.assertEqual(len(kp_files), 1)
        manifest = json.loads((self.out_dir / "videos" / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["items"][0]["points"], ["概念A", "概念B"])

    def test_cli_generate_passes_merge_full_and_min_kp_seconds(self):
        slides = [Slide(index=1, raw_text="1.1 测试", note_final="讲义", script="讲稿", image_path="s1.png")]
        cfg = RunConfig(api_key="k", script=False, quality_check=False, out_dir=self.out_dir)
        args = Namespace(
            tts=True, video=True, voice="zh-CN-XiaoxiaoNeural", tts_rate="+0%",
            tts_concurrency=1, pronounce=False, speech_rate=244.0, run_id="r1",
            no_subtitles=True, subtitle_mode=video.SUBTITLE_BURN, subtitle_style=video.DEFAULT_SUBTITLE_STYLE,
            fps=5, crf=23, video_encoder="libx264", quality_pages=None,
            no_chapter_video=True, min_kp_seconds=45.0,
        )
        audio_report = SimpleNamespace(
            pages=[SimpleNamespace(page=1, path=str(self.out_dir / "audio" / "page_001.mp3"), seconds=50.0, error="")],
            total_seconds=50.0, cached_pages=0, seconds=0.1, failed_pages=[], spoken_chars=200,
            voice="zh-CN-XiaoxiaoNeural",
        )
        video_report = video.VideoReport(
            output="",
            clips=[video.PageClip(page=1, path=str(self.out_dir / "clips" / "clip_001.mp4"), seconds=50.0)],
            seconds=0.2, size_bytes=0,
        )
        stale_video = self.out_dir / "video.mp4"
        stale_video.write_bytes(b"old-chapter-video")

        class FakeClient:
            calls: list[dict] = []
            cached_tokens = 0
            spent_cny = 0.0

        buf = io.StringIO()
        with mock.patch.object(backend_cli, "run_pipeline", return_value={}), \
                mock.patch.object(backend_cli, "_tts_synth", return_value=(None, "")), \
                mock.patch.object(backend_cli.ta_tts, "run_tts", return_value=audio_report), \
                mock.patch.object(backend_cli.ta_io, "write_audio", return_value={"audio_dir": self.out_dir / "audio", "audio_md": self.out_dir / "音频清单.md"}), \
                mock.patch.object(backend_cli.ta_video, "render_video", return_value=video_report) as rv, \
                mock.patch.object(backend_cli, "_maybe_render_knowledge_videos", return_value=[{"index": 1}]) as mkp:
            with redirect_stdout(buf):
                rc = backend_cli._generate(args, cfg, FakeClient(), slides, "第1章", None, self.root / "output", True, 0.0)

        self.assertEqual(rc, 0)
        self.assertFalse(rv.call_args.kwargs["merge_full"])
        self.assertFalse(stale_video.exists())
        mkp.assert_called_once_with(self.out_dir, True, min_seconds=45.0)
        self.assertIn("已跳过整章合并", buf.getvalue())

    def test_tts_only_then_video_triggers_on_kp_manifest_without_chapter_video(self):
        (self.out_dir / "讲稿").mkdir(parents=True)
        (self.out_dir / "讲稿" / "page_001.md").write_text("第一页讲稿", encoding="utf-8")
        (self.out_dir / "videos").mkdir(parents=True)
        (self.out_dir / "videos" / "manifest.json").write_text('{"items": []}', encoding="utf-8")

        args = Namespace(
            tts_only=str(self.out_dir), pages=None, voice="zh-CN-XiaoxiaoNeural", tts_rate="+0%",
            tts_concurrency=1, pronounce=False, speech_rate=None, run_id="r1",
            budget_cny=None, no_subtitles=True, then_video=True, no_chapter_video=False,
            chapter_minutes=None, section_minutes=None, section_level=None,
        )
        audio_report = SimpleNamespace(
            pages=[SimpleNamespace(page=1, path="a.mp3", seconds=10.0, error="")],
            total_seconds=10.0, cached_pages=0, seconds=0.1, failed_pages=[], spoken_chars=50,
            voice="zh-CN-XiaoxiaoNeural",
        )
        with mock.patch.object(backend_cli.paths, "DEFAULT_OUT_DIR", self.root / "output"), \
                mock.patch.object(backend_cli, "_tts_synth", return_value=(None, "")), \
                mock.patch.object(backend_cli.ta_tts, "run_tts", return_value=audio_report), \
                mock.patch.object(backend_cli.ta_io, "write_audio", return_value={"audio_dir": self.out_dir / "audio", "audio_md": self.out_dir / "音频清单.md"}), \
                mock.patch.object(backend_cli, "_run_video_only", return_value=0) as rvo:
            rc = backend_cli._run_tts_only(args, verbose=False)

        self.assertEqual(rc, 0)
        rvo.assert_called_once()
        self.assertTrue(args.no_chapter_video)

    def test_maybe_render_knowledge_videos_supports_legacy_signature(self):
        (self.out_dir / "report.json").write_text(
            json.dumps({"pages": [{"index": 1, "raw_text": "1.1 基础"}]}),
            encoding="utf-8",
        )
        knowledge.save(self.out_dir, [{"number": "1.1", "title": "基础", "pages": [1], "points": []}])
        called_with = []

        def legacy_fn(out_dir, kp_data):
            called_with.append((out_dir, kp_data))
            return [{"index": 1, "file": "kp_01_x.mp4"}]

        with mock.patch.object(video, "render_knowledge_videos", legacy_fn):
            got = backend_cli._maybe_render_knowledge_videos(self.out_dir, verbose=False, min_seconds=60.0)
        self.assertEqual(len(got), 1)
        self.assertEqual(len(called_with), 1)


class TestJobsNoChapterVideo(unittest.TestCase):
    """验证 jobs.build_argv 对 full/video/page 的 --no-chapter-video 与 --then-video 规则。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        (self.root / "output" / "测试课").mkdir(parents=True)
        (self.root / ".work").mkdir(parents=True)
        for p in (
            mock.patch.object(jobs.paths, "REPO_ROOT", self.root),
            mock.patch.object(jobs.paths, "DEFAULT_OUT_DIR", self.root / "output"),
            mock.patch.object(jobs.paths, "DEFAULT_WORK_DIR", self.root / ".work"),
            mock.patch.object(jobs.paths, "STATE_DIR", self.root / ".state"),
        ):
            p.start()
            self.addCleanup(p.stop)

    def test_full_and_video_default_no_chapter_video_and_opt_in_merge(self):
        argv_full, _ = jobs.build_argv("full", {"ppt": "demo.pptx"})
        self.assertIn("--no-chapter-video", argv_full)

        argv_full_merge, _ = jobs.build_argv("full", {"ppt": "demo.pptx", "mergeChapterVideo": True})
        self.assertNotIn("--no-chapter-video", argv_full_merge)

        argv_full_flag_false, _ = jobs.build_argv("full", {"ppt": "demo.pptx", "noChapterVideo": False})
        self.assertNotIn("--no-chapter-video", argv_full_flag_false)

        course = self.root / "output" / "测试课"
        (course / "audio").mkdir(parents=True)
        (course / "audio" / "manifest.json").write_text('{"items": {}}', encoding="utf-8")

        argv_video, _ = jobs.build_argv("video", {"courseId": "测试课"})
        self.assertIn("--no-chapter-video", argv_video)

        argv_video_merge, _ = jobs.build_argv("video", {"courseId": "测试课", "mergeChapterVideo": True})
        self.assertNotIn("--no-chapter-video", argv_video_merge)

    def test_page_job_kp_manifest_and_chapter_video_combinations(self):
        course = self.root / "output" / "微课测试"
        (course / "讲稿").mkdir(parents=True)
        (course / "讲稿" / "page_001.md").write_text("讲稿", encoding="utf-8")

        # 仅有 videos/manifest.json（无 video.mp4）→ --then-video --no-chapter-video
        (course / "videos").mkdir(parents=True)
        (course / "videos" / "manifest.json").write_text('{"items": []}', encoding="utf-8")
        argv_kp, _ = jobs.build_argv("page", {"courseId": "微课测试", "pages": "1"})
        self.assertIn("--then-video", argv_kp)
        self.assertIn("--no-chapter-video", argv_kp)

        # 显式 mergeChapterVideo=True 时不加 --no-chapter-video
        argv_kp_merge, _ = jobs.build_argv("page", {"courseId": "微课测试", "pages": "1", "mergeChapterVideo": True})
        self.assertIn("--then-video", argv_kp_merge)
        self.assertNotIn("--no-chapter-video", argv_kp_merge)

        # 同时存在 video.mp4 时默认不加 --no-chapter-video，除非显式 noChapterVideo=True
        (course / "video.mp4").write_bytes(b"mp4")
        argv_both, _ = jobs.build_argv("page", {"courseId": "微课测试", "pages": "1"})
        self.assertIn("--then-video", argv_both)
        self.assertNotIn("--no-chapter-video", argv_both)

        argv_explicit_no, _ = jobs.build_argv("page", {"courseId": "微课测试", "pages": "1", "noChapterVideo": True})
        self.assertIn("--then-video", argv_explicit_no)
        self.assertIn("--no-chapter-video", argv_explicit_no)


class TestServerKnowledgeVideoArtifactsAndZip(unittest.TestCase):
    """验证 server.py 的 knowledgeVideos 摘要字段、points 透传与 /export/videos.zip 打包下载。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.out_root = self.root / "output"
        self.course = self.out_root / "第1章 测试课"
        (self.course / "videos").mkdir(parents=True)
        (self.course / "report.json").write_text(json.dumps({"title": "第1章 测试课", "slides": 2, "pages": []}), encoding="utf-8")

        for p in (
            mock.patch.object(server.paths, "REPO_ROOT", self.root),
            mock.patch.object(server.paths, "DEFAULT_OUT_DIR", self.out_root),
            mock.patch.object(server.paths, "DEFAULT_WORK_DIR", self.root / ".work"),
            mock.patch.object(server.paths, "DATA_DIR", self.root / "data"),
            mock.patch.object(server.paths, "STATE_DIR", self.root / ".state"),
        ):
            p.start()
            self.addCleanup(p.stop)

        server.app.config.update(TESTING=True)
        self.client = server.app.test_client()

    def test_artifacts_and_export_videos_zip(self):
        # 未生成微课视频时返回 409
        r_empty = self.client.get("/api/courses/第1章 测试课/export/videos.zip")
        self.assertEqual(r_empty.status_code, 409)
        self.assertIn("尚未生成知识点微课视频", r_empty.get_json()["message"])

        # 写入 2 个 kp_*.mp4 与 manifest.json（含 points）
        v1 = self.course / "videos" / "kp_01_概念A_·_概念B.mp4"
        v2 = self.course / "videos" / "kp_02_概念C.mp4"
        v1.write_bytes(b"video-1-bytes" * 1024)
        v2.write_bytes(b"video-2-bytes" * 1024)
        manifest = {
            "items": [
                {
                    "index": 1,
                    "section": "1.1",
                    "title": "概念A · 概念B",
                    "points": ["概念A", "概念B"],
                    "pages": [1, 2],
                    "seconds": 75.0,
                    "sizeBytes": 1024 * 1024,
                    "file": v1.name,
                },
                {
                    "index": 2,
                    "section": "",
                    "title": "概念/C:测试",
                    "points": ["概念/C:测试"],
                    "pages": [3],
                    "seconds": 62.0,
                    "sizeBytes": 2 * 1024 * 1024,
                    "file": v2.name,
                },
            ]
        }
        (self.course / "videos" / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False), encoding="utf-8"
        )

        detail = self.client.get("/api/courses/第1章 测试课").get_json()
        self.assertEqual(detail["artifacts"]["knowledgeVideos"], 2)
        self.assertEqual(detail["artifacts"]["knowledgeVideosMb"], round((v1.stat().st_size + v2.stat().st_size) / 1024 / 1024, 1))
        self.assertEqual(detail["knowledgeVideos"][0]["points"], ["概念A", "概念B"])

        for route in (
            "/api/courses/第1章 测试课/export/videos.zip",
            "/courses/第1章 测试课/export/videos.zip",
        ):
            res = self.client.get(route)
            self.assertEqual(res.status_code, 200)
            self.assertEqual(res.mimetype, "application/zip")
            disp = res.headers["Content-Disposition"]
            self.assertIn('filename="knowledge-videos.zip"', disp)
            self.assertIn("filename*=UTF-8''", disp)
            with zipfile.ZipFile(io.BytesIO(res.get_data())) as zf:
                names = zf.namelist()
                self.assertEqual(names, ["01_1.1_概念A · 概念B.mp4", "02_概念_C_测试.mp4"])
                self.assertEqual(zf.getinfo("01_1.1_概念A · 概念B.mp4").compress_type, zipfile.ZIP_STORED)
                self.assertEqual(zf.read("01_1.1_概念A · 概念B.mp4"), v1.read_bytes())
                self.assertEqual(zf.read("02_概念_C_测试.mp4"), v2.read_bytes())
            res.close()

    def test_min_kp_minutes_validation_and_forwarding(self):
        # run-settings 保存与校验 minKpMinutes（含 0 表示不合并）
        res = self.client.post(
            "/api/courses/第1章 测试课/run-settings",
            json={"sectionLevel": 4, "sectionMinutes": 3, "minKpMinutes": 1.5},
        )
        self.assertEqual(res.status_code, 200)
        self.assertEqual(self.client.get("/api/courses/第1章 测试课/run-settings").get_json()["minKpMinutes"], 1.5)

        res_zero = self.client.post(
            "/api/courses/第1章 测试课/run-settings",
            json={"sectionLevel": 4, "sectionMinutes": 3, "minKpMinutes": 0},
        )
        self.assertEqual(res_zero.status_code, 200)
        self.assertEqual(self.client.get("/api/courses/第1章 测试课/run-settings").get_json()["minKpMinutes"], 0.0)

        # 下限大于上限或越界时返回 400
        self.assertEqual(
            self.client.post(
                "/api/courses/第1章 测试课/run-settings",
                json={"sectionMinutes": 2, "minKpMinutes": 3},
            ).status_code,
            400,
        )
        self.assertEqual(
            self.client.post(
                "/api/courses/第1章 测试课/run-settings",
                json={"minKpMinutes": -0.5},
            ).status_code,
            400,
        )

        # jobs.build_argv 透传 --min-kp-seconds
        (self.course / "audio").mkdir(parents=True, exist_ok=True)
        (self.course / "audio" / "manifest.json").write_text(json.dumps({"items": {}}), encoding="utf-8")
        ppt = self.root / "demo.pptx"
        ppt.write_bytes(b"pptx")

        argv_full, _ = jobs.build_argv(
            "full",
            {"ppt": str(ppt), "sectionLevel": 4, "sectionMinutes": 3, "minKpMinutes": 1.5},
        )
        self.assertIn("--min-kp-seconds", argv_full)
        self.assertEqual(argv_full[argv_full.index("--min-kp-seconds") + 1], "90")

        argv_video, _ = jobs.build_argv("video", {"courseId": "第1章 测试课", "minKpMinutes": 0})
        self.assertIn("--min-kp-seconds", argv_video)
        self.assertEqual(argv_video[argv_video.index("--min-kp-seconds") + 1], "0")

        with self.assertRaises(ValueError):
            jobs.build_argv("full", {"ppt": str(ppt), "sectionMinutes": 1, "minKpMinutes": 2})

        # manifest 中的 minSeconds 会透传到课程摘要的 minKpMinutes
        (self.course / "videos" / "manifest.json").write_text(
            json.dumps({"count": 0, "totalSeconds": 0, "minSeconds": 90.0, "items": []}),
            encoding="utf-8",
        )
        detail = self.client.get("/api/courses/第1章 测试课").get_json()
        self.assertEqual(detail["minKpMinutes"], 1.5)


if __name__ == "__main__":
    unittest.main(verbosity=2)
