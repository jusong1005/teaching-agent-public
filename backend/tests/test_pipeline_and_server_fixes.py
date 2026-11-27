"""流水线去注水、知识点微课切分、任务计费与后端接口补齐的专项单元测试。"""

from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
import zipfile
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

_BACKEND = Path(__file__).resolve().parent.parent
for _path in (_BACKEND / "src", _BACKEND):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import catalog  # noqa: E402
import cli as backend_cli  # noqa: E402
import jobs  # noqa: E402
import server  # noqa: E402
from lectio import exercises as ex  # noqa: E402
from lectio import io as ta_io  # noqa: E402
from lectio import knowledge  # noqa: E402
from lectio import pacing  # noqa: E402
from lectio import pipeline  # noqa: E402
from lectio import prompts  # noqa: E402
from lectio import ppt as server_ppt  # noqa: E402
from lectio import store  # noqa: E402
from lectio import tts  # noqa: E402
from lectio import video as ta_video  # noqa: E402
from lectio.cache import Cache  # noqa: E402
from lectio.config import RunConfig  # noqa: E402
from lectio.models import Slide  # noqa: E402


class RecordingFakeLLM:
    """记录全部提示词的测试桩；默认不触发自动抽知识点，避免干扰固定队列测试。"""

    def __init__(self, allow_auto_knowledge: bool = False) -> None:
        self.stage = ""
        self.text_prompts: list[str] = []
        self.chat_messages: list[list[dict]] = []
        self.calls: list[dict] = []
        self.spent_cny = 0.0
        self.cached_tokens = 0
        self._allow_auto_knowledge = allow_auto_knowledge

    def chat_text(self, model: str, prompt: str, temperature: float = 0.3, max_tokens: int = 2048) -> str:
        self.text_prompts.append(prompt)
        if self.stage == "stage2_topics":
            return "本页核心主题"
        if self.stage == "stage3_coherence":
            return "开头：无\n结尾：无"
        if self.stage == "stage4_scripts":
            return "下面结合课件梳理核心定义与关键结论。"
        return "- 核心概念：按课件原文归纳要点与参数。"

    def chat(self, model: str, messages: list[dict], temperature: float = 0.2, max_tokens: int = 2048) -> str:
        self.chat_messages.append(messages)
        return json.dumps(
            {
                "sections": [
                    {
                        "number": "1.1",
                        "points": [
                            {"title": "位图与矢量图", "pages": [1, 2], "brief": "比较两类图形表示方式"},
                            {"title": "色彩空间模型", "pages": [3], "brief": "RGB 与 CMYK 的适用场景"},
                        ],
                    }
                ]
            },
            ensure_ascii=False,
        )


class TestStage1DePaddingAndPrompts(unittest.TestCase):
    """验证阶段①纯文本不重复拼原文，且三条核心提示词已收紧去注水规则。"""

    def test_stage1_text_only_includes_raw_text_once_and_adapts_vision_wording(self):
        marker = "采样定理指出采样频率必须大于等于信号最高频率的两倍，即 44.1kHz 对应人耳上限。"
        slide = Slide(index=1, raw_text=marker + " 量化位数决定动态范围，16bit 约 96dB。")
        client = RecordingFakeLLM()
        cfg = RunConfig(workers=1, contract_retry=False, skip_vision=True)

        pipeline.stage1_notes([slide], client, cfg, cache=None, verbose=False)

        self.assertEqual(len(client.text_prompts), 1)
        prompt = client.text_prompts[0]
        self.assertIn("【本页文字层原文】", prompt)
        self.assertEqual(prompt.count(marker), 1, "纯文本分支不应把 raw_text 重复拼入两次")
        self.assertNotIn("现提供课程PPT图片", prompt)
        self.assertIn("依据课件文字提取要点", prompt)

    def test_prompts_tightened_against_padding_and_fabrication(self):
        self.assertIn("严禁脱离课件编造故事", prompts.PROMPT_SLIDE_TO_NOTE)
        self.assertIn("1～3句", prompts.PROMPT_SLIDE_TO_NOTE)

        self.assertIn("只在上下页确有逻辑递进或切换时", prompts.PROMPT_COHERENCE)
        self.assertIn("八股过渡句", prompts.PROMPT_COHERENCE)

        self.assertNotIn("为什么重要", prompts.PROMPT_NOTE_TO_SCRIPT)
        self.assertIn("严格忠于本页讲义与课件事实", prompts.PROMPT_NOTE_TO_SCRIPT)
        self.assertIn("宁短勿水，讲完即止", prompts.PROMPT_NOTE_TO_SCRIPT)


class TestAutoKnowledgeAndCliMicroVideos(unittest.TestCase):
    """验证流水线自动抽知识点、`section_level=4` 按知识点控时、CLI 默认 `burn` 及微课切分。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.out_dir = self.root / "output" / "第1章"
        self.work_dir = self.root / ".work" / "ch1"

    def tearDown(self):
        self._tmp.cleanup()

    def _slides(self) -> list[Slide]:
        return [
            Slide(index=1, raw_text="1.1 图像基础\n位图由像素矩阵构成，缩放易失真，常见格式有 BMP、PNG、JPEG 等无损与有损表示。"),
            Slide(index=2, raw_text="矢量图使用数学几何方程描述轮廓，任意放大不失真，适合标志设计与字体排版场景。"),
            Slide(index=3, raw_text="RGB 三原色采用加色混色模型用于发光显示设备；CMYK 四色减色模型用于印刷出版输出。"),
        ]

    def test_fake_client_does_not_consume_extra_knowledge_call(self):
        slides = self._slides()
        fake = RecordingFakeLLM(allow_auto_knowledge=False)
        cfg = RunConfig(workers=1, contract_retry=False, speech_normalize=False, out_dir=self.out_dir)

        pipeline.run_pipeline(slides, fake, cfg, cache=Cache(self.work_dir, title="第1章"), verbose=False)

        self.assertEqual(len(fake.chat_messages), 0)
        self.assertFalse((self.out_dir / knowledge.FILE_NAME).exists())

    def test_auto_knowledge_generation_and_section_level_4_pacing(self):
        slides = self._slides()
        client = RecordingFakeLLM(allow_auto_knowledge=True)
        cfg = RunConfig(
            workers=1,
            contract_retry=False,
            speech_normalize=False,
            section_level=4,
            out_dir=self.out_dir,
        )

        pipeline.run_pipeline(slides, client, cfg, cache=Cache(self.work_dir, title="第1章"), verbose=False)

        self.assertEqual(len(client.chat_messages), 1)
        saved = knowledge.load(self.out_dir)
        self.assertEqual(saved["source"], "model")
        self.assertIn("位图与矢量图", slides[0].section)
        self.assertIn("位图与矢量图", slides[1].section)
        self.assertIn("色彩空间模型", slides[2].section)

        # 老师手工编辑过的知识点在 --no-resume（force_regen=True）下绝不被覆盖
        knowledge.save(
            self.out_dir,
            [{"number": "1.1", "title": "图像基础", "points": [{"title": "老师手改知识点", "pages": [1, 2, 3]}]}],
        )
        again = pipeline.ensure_knowledge_points(
            slides, client, cfg, self.out_dir, force_regen=True, verbose=False
        )
        self.assertEqual(again["source"], "edited")
        self.assertEqual(len(client.chat_messages), 1)

    def test_cli_defaults_and_auto_knowledge_video_slicing(self):
        parser = backend_cli.build_parser()
        parsed = parser.parse_args(["--ppt", "demo.pptx", "--section-level", "4"])
        self.assertEqual(parsed.section_level, 4)
        self.assertEqual(parsed.subtitle_mode, ta_video.SUBTITLE_BURN)

        # 准备带页码知识点的目录，验证合成完自动触发 render_knowledge_videos
        self.out_dir.mkdir(parents=True, exist_ok=True)
        ta_io.write_text_only(self._slides(), "第1章", self.out_dir)
        knowledge.save(
            self.out_dir,
            [
                {
                    "number": "1.1",
                    "title": "图像基础",
                    "points": [
                        {"title": "位图与矢量图", "pages": [1, 2]},
                        {"title": "色彩空间模型", "pages": [3]},
                    ],
                }
            ],
        )

        fake_items = [
            {"index": 1, "file": "kp_001.mp4", "pages": [1, 2]},
            {"index": 2, "file": "kp_002.mp4", "pages": [3]},
        ]
        buf = io.StringIO()
        with mock.patch.object(ta_video, "render_knowledge_videos", create=True, return_value=fake_items) as render_kp:
            with redirect_stdout(buf):
                got = backend_cli._maybe_render_knowledge_videos(self.out_dir, verbose=True)

        self.assertEqual(len(got), 2)
        render_kp.assert_called_once()
        self.assertIn("✅ 知识点微课：已切分 2 段", buf.getvalue())


class TestJobsFixes(unittest.TestCase):
    """验证 jobs.py 的 sectionLevel=4、TTS/单页账本计费、regenPages 与单页 --then-video 守卫。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / "output" / "测试课").mkdir(parents=True)
        (self.root / ".work").mkdir(parents=True)
        self._patches = [
            mock.patch.object(jobs.paths, "REPO_ROOT", self.root),
            mock.patch.object(jobs.paths, "DEFAULT_OUT_DIR", self.root / "output"),
            mock.patch.object(jobs.paths, "DEFAULT_WORK_DIR", self.root / ".work"),
            mock.patch.object(jobs.paths, "STATE_DIR", self.root / ".state"),
            mock.patch.object(jobs, "SOURCES_FILE", self.root / ".work" / "job-sources.json"),
            mock.patch.object(jobs, "JOBS_DIR", self.root / ".work" / "jobs"),
        ]
        for p in self._patches:
            p.start()
            self.addCleanup(p.stop)

    def tearDown(self):
        self._tmp.cleanup()

    def test_section_level_4_and_regen_pages_and_quality_check(self):
        argv, _ = jobs.build_argv(
            "notes",
            {"ppt": "demo.pptx", "sectionLevel": 4, "regenPages": "2, 5-7"},
        )
        self.assertEqual(argv[argv.index("--section-level") + 1], "4")
        self.assertEqual(argv[argv.index("--regen-pages") + 1], "2,5-7")
        self.assertNotIn("--quality-check", argv)

        argv_with_qc, _ = jobs.build_argv("full", {"ppt": "demo.pptx", "qualityCheck": True, "regenPages": "3"})
        self.assertIn("--quality-check", argv_with_qc)
        self.assertEqual(argv_with_qc[argv_with_qc.index("--regen-pages") + 1], "3")

        for bad_level in (1, 5, True):
            with self.assertRaisesRegex(ValueError, "2、3 或 4"):
                jobs.build_argv("notes", {"ppt": "demo.pptx", "sectionLevel": bad_level})
        with self.assertRaises(ValueError):
            jobs.build_argv("notes", {"ppt": "demo.pptx", "regenPages": "1;rm"})

    def test_page_job_adds_then_video_only_when_video_exists_on_real_course(self):
        course = self.root / "output" / "无成片课"
        (course / "讲稿").mkdir(parents=True)
        (course / "讲稿" / "page_001.md").write_text("第一页讲稿", encoding="utf-8")

        argv_no_vid, _ = jobs.build_argv("page", {"courseId": "无成片课", "pages": "1"})
        self.assertNotIn("--then-video", argv_no_vid)

        (course / "video.mp4").write_bytes(b"mp4")
        argv_with_vid, _ = jobs.build_argv("page", {"courseId": "无成片课", "pages": "1"})
        self.assertIn("--then-video", argv_with_vid)

    def test_tts_and_page_jobs_are_paid_and_update_cost_cny_in_monitor(self):
        self.assertTrue(jobs.KINDS["tts"]["paid"])
        self.assertTrue(jobs.KINDS["page"]["paid"])

        jobs.JOBS_DIR.mkdir(parents=True, exist_ok=True)
        for kind, expected_cost in (("tts", 0.168), ("page", 0.042)):
            job_id = f"run-{kind}"
            log_path = jobs.JOBS_DIR / f"{job_id}.log"
            log_path.write_text("[TTS] 合成中\n    进度 1/1\n", encoding="utf-8")
            proc = mock.Mock()
            proc.poll.return_value = 0
            job = jobs.Job(id=job_id, kind=kind, course_id="测试课", argv=["cli"], log_path=log_path)
            job._process = proc
            store.record_call(
                {"model": "qwen3-tts-flash", "ok": True, "prompt_tokens": 0, "completion_tokens": 0, "cost_cny": expected_cost},
                run_id=job_id,
                course="测试课",
            )
            jr = jobs.JobRunner()
            jr._jobs[job_id] = job
            jr._monitor(job)
            self.assertEqual(job.status, "done")
            self.assertAlmostEqual(job.cost_cny, expected_cost, places=4)


class TestServerFixes(unittest.TestCase):
    """验证 server.py 的预检 rawText 回退、阶段键兼容、微课清单、音色试听、按知识点出题与跨章导出。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.out_root = self.root / "output"
        self.course = self.out_root / "第1章"
        for sub in ("notes", "讲稿", "audio", "clips", "subtitle", "videos"):
            (self.course / sub).mkdir(parents=True, exist_ok=True)

        slides = [
            Slide(index=1, raw_text="1.1 图像基础\n位图像素矩阵", note_final="位图讲义内容", script="位图讲稿"),
            Slide(index=2, raw_text="1.1.2 色彩模型\nRGB 与 CMYK", note_final="色彩讲义内容", script="色彩讲稿"),
            Slide(index=3, raw_text="1.2 压缩标准\nJPEG 有损压缩", note_final="压缩讲义内容", script="压缩讲稿"),
        ]
        for s in slides:
            (self.course / "notes" / f"page_{s.index:03d}.md").write_text(s.note_final, encoding="utf-8")
            (self.course / "讲稿" / f"page_{s.index:03d}.md").write_text(s.script, encoding="utf-8")
        (self.course / "notes.md").write_text("# 第1章 讲义\n", encoding="utf-8")
        report = {
            "title": "第1章",
            "slides": 3,
            "stage_seconds": {"stage1_notes": 1.2, "stage5_speech": 0.8},
            "pages": [
                {
                    **s.to_dict(),
                    "contract_issues": {"stage5_speech": ["算式未改写成中文读法"]} if s.index == 1 else {},
                }
                for s in slides
            ],
        }
        (self.course / "report.json").write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")

        self._patches = [
            mock.patch.object(server.paths, "REPO_ROOT", self.root),
            mock.patch.object(server.paths, "DEFAULT_OUT_DIR", self.out_root),
            mock.patch.object(server.paths, "DEFAULT_WORK_DIR", self.root / ".work"),
            mock.patch.object(server.paths, "DATA_DIR", self.root / "data"),
            mock.patch.object(server.paths, "STATE_DIR", self.root / ".state"),
            mock.patch.object(server, "IMPORT_DIR", self.root / "data" / "imported"),
            mock.patch.object(server, "_powerpoint_version", return_value="16.0"),
            mock.patch.object(server, "_soffice_path", return_value=None),
            mock.patch.object(server, "_wps_info", return_value=None),
            mock.patch.object(server_ppt, "has_pywin32", return_value=True),
            mock.patch.object(server, "find_ffmpeg", return_value="ffmpeg-fake"),
        ]
        for p in self._patches:
            p.start()
            self.addCleanup(p.stop)

        server.app.config.update(TESTING=True)
        self.client = server.app.test_client()

    def tearDown(self):
        self._tmp.cleanup()

    def test_preflight_page_detail_falls_back_to_pages_json_and_text_layer(self):
        pre_dir = self.out_root / "预检无图课"
        pre_dir.mkdir(parents=True)
        ta_io.write_text_only(
            [
                Slide(index=1, raw_text="第一页预检原文内容"),
                Slide(index=2, raw_text="第二页来自文字层文件的完整正文"),
            ],
            "预检无图课",
            pre_dir,
        )
        # 在 pages.json 第 1 页带 raw_text，第 2 页不带 raw_text（验证两级回退都生效）
        pages_doc = json.loads((pre_dir / "pages.json").read_text(encoding="utf-8"))
        pages_doc["pages"][0]["raw_text"] = "来自 pages.json 的第一页原文"
        (pre_dir / "pages.json").write_text(json.dumps(pages_doc, ensure_ascii=False), encoding="utf-8")

        p1 = self.client.get("/api/courses/预检无图课/pages/1").get_json()
        p2 = self.client.get("/api/courses/预检无图课/pages/2").get_json()
        self.assertEqual(p1["rawText"], "来自 pages.json 的第一页原文")
        self.assertEqual(p2["rawText"], "第二页来自文字层文件的完整正文")

    def test_stage5_speech_compatibility_and_run_settings_level_4_and_knowledge_videos(self):
        # 写入微课清单：kp_001.mp4 存在，kp_002.mp4 不存在（应只保留实际存在的文件）
        (self.course / "videos" / "kp_001.mp4").write_bytes(b"mp4data")
        manifest = [
            {
                "index": 1,
                "section": "1.1 图像基础",
                "title": "位图与矢量图",
                "pages": [1, 2],
                "seconds": 65.4,
                "sizeBytes": 2 * 1024 * 1024,
                "file": "kp_001.mp4",
            },
            {
                "index": 2,
                "section": "1.2 压缩标准",
                "title": "缺失视频项",
                "pages": [3],
                "seconds": 30.0,
                "sizeBytes": 1024 * 1024,
                "file": "kp_002.mp4",
            },
        ]
        (self.course / "videos" / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False), encoding="utf-8"
        )

        detail = self.client.get("/api/courses/第1章").get_json()
        self.assertEqual(detail["stageSeconds"]["stage5_speech"], 0.8)
        self.assertEqual(detail["stageSeconds"]["tts_normalize"], 0.8)
        self.assertTrue(any("朗读稿：算式未改写成中文读法" in f["detail"] for f in detail["reviewFlags"]))
        self.assertEqual(
            detail["knowledgeVideos"],
            [
                {
                    "index": 1,
                    "section": "1.1 图像基础",
                    "title": "位图与矢量图",
                    "pages": [1, 2],
                    "seconds": 65.4,
                    "sizeMb": 2.0,
                    "videoUrl": "/files/out/第1章/videos/kp_001.mp4",
                }
            ],
        )

        ok_res = self.client.post("/api/courses/第1章/run-settings", json={"sectionLevel": 4})
        self.assertEqual(ok_res.status_code, 200)
        self.assertEqual(ok_res.get_json()["sectionLevel"], 4)
        bad_res = self.client.post("/api/courses/第1章/run-settings", json={"sectionLevel": 5})
        self.assertEqual(bad_res.status_code, 400)

    def test_tts_preview_routes_and_error_codes(self):
        with mock.patch.object(tts, "preview_voice", return_value=b"ID3preview-bytes") as pv:
            res = self.client.post("/tts/preview", json={"voice": "zh-CN-XiaoxiaoNeural", "text": "试听一句"})
            self.assertEqual(res.status_code, 200)
            self.assertEqual(res.mimetype, "audio/mpeg")
            self.assertEqual(res.data, b"ID3preview-bytes")
            pv.assert_called_once_with("zh-CN-XiaoxiaoNeural", "试听一句")

        with mock.patch.object(tts, "preview_voice", side_effect=ValueError("不支持的音色：bad")):
            res_400 = self.client.post("/api/tts/preview", json={"voice": "bad", "text": "你好"})
            self.assertEqual(res_400.status_code, 400)
            self.assertIn("不支持的音色", res_400.get_json()["message"])

        with mock.patch.object(tts, "preview_voice", side_effect=RuntimeError("网关连接断开")):
            res_502 = self.client.post("/tts/preview", json={"voice": "zh-CN-XiaoxiaoNeural", "text": "你好"})
            self.assertEqual(res_502.status_code, 502)
            self.assertIn("网关连接断开", res_502.get_json()["message"])

    def test_exercises_generate_filters_discrete_pages_by_points(self):
        knowledge.save(
            self.course,
            [
                {
                    "number": "1.1",
                    "title": "图像基础",
                    "points": [
                        {"title": "位图像素矩阵", "pages": [1]},
                        {"title": "RGB 与 CMYK", "pages": [2]},
                    ],
                },
                {
                    "number": "1.2",
                    "title": "压缩标准",
                    "points": [{"title": "JPEG 有损压缩", "pages": [3]}],
                },
            ],
        )

        captured_prompts: list[str] = []

        class FakeExerciseClient:
            spent_cny = 0.012

            def chat(self, model, messages, temperature=0.4, max_tokens=4000):
                captured_prompts.append(messages[-1]["content"])
                return json.dumps(
                    {
                        "questions": [
                            {
                                "type": "single",
                                "question": "JPEG 属于哪一类图像压缩标准？",
                                "options": {"a": "有损压缩", "b": "无损压缩", "c": "矢量编码", "d": "游程编码"},
                                "answer": "a",
                                "explanation": "JPEG 是典型的静态图像有损压缩标准。",
                                "knowledge_points": ["JPEG 有损压缩"],
                                "page_number": 3,
                            }
                        ],
                        "summary": "聚焦位图与压缩标准",
                    },
                    ensure_ascii=False,
                )

        fake_resolved = mock.Mock(text_model="test-model")
        with mock.patch.object(server, "_task_client", return_value=(FakeExerciseClient(), fake_resolved)):
            res = self.client.post(
                "/api/courses/第1章/exercises/generate",
                json={"single": 1, "multiple": 0, "judge": 0, "points": ["位图像素矩阵", "JPEG 有损压缩"]},
            )

        self.assertEqual(res.status_code, 200)
        body = res.get_json()
        self.assertEqual(body["added"], 1)
        self.assertEqual(len(captured_prompts), 1)
        sent = captured_prompts[0]
        # 离散页 [1, 3] 被抽入，未选中的第 2 页及「RGB 与 CMYK」不应混入上下文与清单
        self.assertIn("【讲义 1】", sent)
        self.assertIn("【讲义 3】", sent)
        self.assertNotIn("【讲义 2】", sent)
        self.assertIn("位图像素矩阵", sent)
        self.assertIn("JPEG 有损压缩", sent)
        self.assertNotIn("RGB 与 CMYK", sent)

    def test_exercises_cross_chapter_export_xlsx_all_and_by_group(self):
        ch2 = self.out_root / "第2章"
        ch3 = self.out_root / "第3章"
        ch2.mkdir(parents=True)
        ch3.mkdir(parents=True)

        def sample_q(qid: str, stem: str) -> dict:
            return {
                "id": qid,
                "type": "single",
                "question": stem,
                "options": {"a": "选项甲", "b": "选项乙", "c": "选项丙", "d": "选项丁"},
                "answer": "a",
                "explanation": "解析说明",
                "knowledge_points": ["核心概念"],
                "page": 1,
                "reviewed": True,
            }

        ex.save(self.course, {"questions": [sample_q("q1", "第一章专属单选题干")], "summary": ""})
        ex.save(ch2, {"questions": [sample_q("q2", "第二章专属单选题干")], "summary": ""})
        ex.save(ch3, {"questions": [sample_q("q3", "第三章未归类单选题干")], "summary": ""})

        grp = catalog.create("数字媒体技术课", ["第1章", "第2章"])

        def read_sheet_xml(data: bytes) -> str:
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                return zf.read("xl/worksheets/sheet1.xml").decode("utf-8")

        # 1) 导出全部章节（无 group 参数，走 /exercises/export.xlsx）
        res_all = self.client.get("/exercises/export.xlsx")
        self.assertEqual(res_all.status_code, 200)
        xml_all = read_sheet_xml(res_all.data)
        self.assertIn("第一章专属单选题干", xml_all)
        self.assertIn("第二章专属单选题干", xml_all)
        self.assertIn("第三章未归类单选题干", xml_all)

        # 2) 按课程组 id 导出
        res_grp = self.client.get(f"/api/exercises/export.xlsx?group={grp['id']}")
        self.assertEqual(res_grp.status_code, 200)
        xml_grp = read_sheet_xml(res_grp.data)
        self.assertIn("第一章专属单选题干", xml_grp)
        self.assertIn("第二章专属单选题干", xml_grp)
        self.assertNotIn("第三章未归类单选题干", xml_grp)

        # 3) 导出未归类章节
        res_unassigned = self.client.get("/api/exercises/export.xlsx?group=__unassigned")
        self.assertEqual(res_unassigned.status_code, 200)
        xml_unassigned = read_sheet_xml(res_unassigned.data)
        self.assertNotIn("第一章专属单选题干", xml_unassigned)
        self.assertIn("第三章未归类单选题干", xml_unassigned)

        # 4) 不存在的课程组返回 404
        self.assertEqual(self.client.get("/api/exercises/export.xlsx?group=no_such_group").status_code, 404)


if __name__ == "__main__":
    unittest.main(verbosity=2)
