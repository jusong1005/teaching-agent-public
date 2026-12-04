"""知识图谱英文/长标题识别、按知识点控时、微课无损切分与习题清洗挂接单元测试。"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from dataclasses import dataclass
from pathlib import Path

_BACKEND = Path(__file__).resolve().parent.parent
for _p in (_BACKEND / "src", _BACKEND, Path(__file__).resolve().parent):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from lectio import exercises as ex  # noqa: E402
from lectio import knowledge  # noqa: E402
from lectio import pacing  # noqa: E402
from lectio import prompts  # noqa: E402
from lectio import video  # noqa: E402
from lectio.models import Slide  # noqa: E402

_REPO_ROOT = _BACKEND.parent
_STRUCTURE_RAW = _REPO_ROOT / "data" / "勘察产物" / "structure_raw.json"


@dataclass
class _NotePage:
    index: int
    text: str


class _FakeFfmpegRunner:
    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def __call__(self, cmd: list[str]) -> tuple[int, str, str]:
        self.calls.append(cmd)
        target = Path(cmd[-1])
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"mp4-concat-data")
        return 0, "", ""


class TestHeadingAndSectionRecognition(unittest.TestCase):
    """修复英文软件名开头漏识与超 12 字竖排/换行标题被清空问题。"""

    def test_english_leading_subsections_recognized_in_both_modules(self):
        cases = [
            ("3.4.1Photoshop工作界面", "3.4.1", "Photoshop工作界面"),
            ("4.2.1HTML文件结构", "4.2.1", "HTML文件结构"),
            ("4.2.2HTML5基础", "4.2.2", "HTML5基础"),
            ("4.3.1Animate简介", "4.3.1", "Animate简介"),
            ("5.3.1 Premiere简介", "5.3.1", "Premiere简介"),
            ("5.4.1After Effects 简介", "5.4.1", "After Effects 简介"),
            ("6.3.2 Unity编辑器", "6.3.2", "Unity编辑器"),
            ("6.3.3  VR设备与应用开发技术", "6.3.3", "VR设备与应用开发技术"),
            ("3.2.1 B+树索引", "3.2.1", "B+树索引"),
            ("6.3.3 C#脚本开发", "6.3.3", "C#脚本开发"),
        ]
        for raw, expected_num, expected_title in cases:
            with self.subTest(raw=raw):
                self.assertEqual(knowledge.headings(raw), [(expected_num, expected_title)])
                self.assertEqual(pacing.detect_section(raw, 3), expected_num)
                self.assertEqual(pacing.detect_section(raw, 2), ".".join(expected_num.split(".")[:2]))

    def test_measurements_and_units_excluded_in_both_modules(self):
        non_headings = [
            "2.26MB",
            "44.1kHz",
            "2.4GHz",
            "2.4 GHz无线频段",
            "3.5mm",
            "3.5 mm耳机接口",
            "5.1声道",
            "5.1声道环绕立体声",
            "1.4Mbps",
            "12.8kbps",
            "19.9fps",
            "16.5px",
            "10.5pt",
            "3.2dB",
            "16.0bit",
            "8.0byte",
            "1.5s",
            "20.0ms",
            "5.0V",
            "10.0W",
            "5.0mAh",
            "1.5倍",
            "2.0版",
            "2.0版本",
            "8.5折",
            "3.5万",
            "1.2亿",
            "9.9元",
            "1.5秒",
            "2.5分",
            "2.5分钟",
        ]
        for raw in non_headings:
            with self.subTest(raw=raw):
                self.assertEqual(knowledge.headings(raw), [])
                self.assertEqual(pacing.detect_section(raw, 3), "")

    def test_valid_titles_starting_with_unit_homographs_still_kept(self):
        valid_cases = [
            ("5.1 数字视频技术基础", "5.1", "数字视频技术基础"),
            ("4.4.1元件", "4.4.1", "元件"),
            ("6.1.2元宇宙", "6.1.2", "元宇宙"),
            ("3.1.2分辨率", "3.1.2", "分辨率"),
            ("2.3.2分频器", "2.3.2", "分频器"),
            ("1.2.1版本控制", "1.2.1", "版本控制"),
        ]
        for raw, expected_num, expected_title in valid_cases:
            with self.subTest(raw=raw):
                self.assertEqual(knowledge.headings(raw), [(expected_num, expected_title)])
                self.assertEqual(pacing.detect_section(raw, 3), expected_num)

    def test_stacked_long_and_mixed_english_titles_preserved(self):
        self.assertEqual(
            knowledge.headings("2.4\n音频处理软件Audition\n  Adobe Audition 是集音频的录制、混合于一体的软件。"),
            [("2.4", "音频处理软件Audition")],
        )
        self.assertEqual(
            knowledge.headings("5.3\n视频处理软件Premiere\n\nPremiere是Adobe公司开发的非线性视频处理软件。"),
            [("5.3", "视频处理软件Premiere")],
        )
        self.assertEqual(
            knowledge.headings("5.4\n视频特效软件\nAfter Effects\n  After Effects是Adobe公司推出的一款图形视频处理软件，功能强大。"),
            [("5.4", "视频特效软件After Effects")],
        )
        self.assertEqual(
            knowledge.headings("6.3\n 虚拟现实开发软件Unity\n   Unity是由Unity Technologies公司开发的一款跨平台3D开发环境，效率高。"),
            [("6.3", "虚拟现实开发软件Unity")],
        )
        self.assertEqual(
            knowledge.headings("5.4\nAdobe\nAfter Effects\n  图形视频处理软件，用于影视后期特效。"),
            [("5.4", "Adobe After Effects")],
        )

    @unittest.skipUnless(_STRUCTURE_RAW.is_file(), "缺少勘察产物 structure_raw.json")
    def test_all_six_real_chapters_structure_raw(self):
        data = json.loads(_STRUCTURE_RAW.read_text(encoding="utf-8"))
        self.assertEqual(len(data), 6)

        by_chapter = {}
        for name, item in data.items():
            pages = [(int(s["idx"]), str(s["text"] or "")) for s in item["slides"]]
            by_chapter[name] = knowledge.outline(pages)

        ch2 = {s["number"]: s for s in by_chapter["第2章 数字音频处理技术.pptx"]}
        self.assertEqual(ch2["2.4"]["title"], "音频处理软件Audition")

        ch3 = {s["number"]: s for s in by_chapter["第3章 数字图像技术与应用.pptx"]}
        self.assertEqual(ch3["3.4"]["title"], "图像处理软件Photoshop")
        ch3_subs = {b["number"]: b["title"] for b in ch3["3.4"]["subs"]}
        self.assertEqual(ch3_subs["3.4.1"], "Photoshop工作界面")

        ch4 = {s["number"]: s for s in by_chapter["第4章 数字动画技术与应用.pptx"]}
        self.assertEqual(ch4["4.2"]["title"], "HTML5基础")
        self.assertEqual(ch4["4.3"]["title"], "动画制作软件Animate")
        self.assertEqual(ch4["4.4"]["title"], "Animate动画制作")
        ch4_subs = {b["number"]: b["title"] for s in ch4.values() for b in s["subs"]}
        self.assertEqual(ch4_subs["4.2.1"], "HTML文件结构")
        self.assertEqual(ch4_subs["4.2.2"], "HTML5基础")
        self.assertEqual(ch4_subs["4.3.1"], "Animate简介")

        ch5 = {s["number"]: s for s in by_chapter["第5章 数字视频技术与应用.pptx"]}
        self.assertEqual(ch5["5.3"]["title"], "视频处理软件Premiere")
        self.assertEqual(ch5["5.4"]["title"], "视频特效软件After Effects")
        ch5_subs = {b["number"]: b["title"] for s in ch5.values() for b in s["subs"]}
        self.assertEqual(ch5_subs["5.3.1"], "Premiere简介")
        self.assertEqual(ch5_subs["5.4.1"], "After Effects 简介")

        ch6 = {s["number"]: s for s in by_chapter["第6章 虚拟现实技术与应用.pptx"]}
        self.assertEqual(ch6["6.3"]["title"], "虚拟现实开发软件Unity")
        ch6_subs = {b["number"]: b["title"] for s in ch6.values() for b in s["subs"]}
        self.assertEqual(ch6_subs["6.3.2"], "Unity编辑器")


class TestKnowledgePacing(unittest.TestCase):
    """按知识点分组与控时预算（`SECTION_LEVEL_KP = 4`）。"""

    def _make_slides(self) -> list[Slide]:
        return [
            Slide(index=1, raw_text="第五章：数字视频技术与应用", note="封面导学" * 10),
            Slide(index=2, raw_text="5.1 数字视频\n5.2 视频采集", note="目录说明" * 10),
            Slide(index=3, raw_text="5.1.1 视频概述", note="讲" * 200),
            Slide(index=4, raw_text="视频帧与扫描", note="讲" * 300),
            Slide(index=5, raw_text="5.1.2 数字视频参数", note="讲" * 600),
            Slide(index=6, raw_text="5.2.1 屏幕录制", note="讲" * 200),
            Slide(index=7, raw_text="第五章：数字视频技术与应用", note="本章总结" * 8),
        ]

    def test_section_level_kp_constant(self):
        self.assertEqual(pacing.SECTION_LEVEL_KP, 4)

    def test_assign_knowledge_groups_dict_format_and_dedup_pages(self):
        slides = self._make_slides()
        kdata = {
            "sections": [
                {
                    "number": "5.1",
                    "title": "数字视频技术基础",
                    "pages": [3, 4, 5],
                    "points": [
                        {"title": "空知识点", "pages": []},
                        {"title": "视频概述与扫描", "pages": [3, 4]},
                        {"title": "视频参数", "pages": [4, 5]},  # 第 4 页重叠，应只归首个知识点
                    ],
                },
                {
                    "number": "5.2",
                    "title": "采集",
                    "pages": [6],
                    "points": [
                        {"title": "屏幕录制", "pages": [6]},
                    ],
                },
            ],
            "loose": [1, 2, 7],
        }
        groups = pacing.assign_knowledge_groups(slides, kdata)
        group_map = {k: [s.index for s in members] for k, members in groups}
        self.assertEqual(group_map[pacing.UNLABELED_SECTION], [1, 2, 7])
        self.assertEqual(group_map["5.1 视频概述与扫描"], [3, 4])
        self.assertEqual(group_map["5.1 视频参数"], [5])
        self.assertEqual(group_map["5.2 屏幕录制"], [6])
        # 每张 slide 恰出现一次，且 slide.section 已写回
        flat_pages = [s.index for _, members in groups for s in members]
        self.assertEqual(sorted(flat_pages), [1, 2, 3, 4, 5, 6, 7])
        self.assertEqual(len(flat_pages), 7)
        self.assertEqual(slides[2].section, "5.1 视频概述与扫描")
        self.assertEqual(slides[4].section, "5.1 视频参数")

    def test_assign_knowledge_groups_flat_list_and_duplicate_titles(self):
        slides = [Slide(index=i, raw_text=f"1.1.{i} 内容", note="字" * 200) for i in range(1, 5)]
        flat = [
            {"section": "本章", "title": "核心概念", "pages": [1, 2]},
            {"section": "本章", "title": "核心概念", "pages": [3]},
            {"section": "1.2 小节名", "title": "进阶应用", "pages": [4]},
        ]
        groups = pacing.assign_knowledge_groups(slides, flat)
        self.assertEqual(
            [(k, [s.index for s in m]) for k, m in groups],
            [("核心概念", [1, 2]), ("核心概念（2）", [3]), ("1.2 进阶应用", [4])],
        )

    def test_assign_knowledge_groups_falls_back_when_empty(self):
        slides = [
            Slide(index=1, raw_text="5.1.1 视频概述"),
            Slide(index=2, raw_text="5.1.2 视频参数"),
        ]
        groups = pacing.assign_knowledge_groups(
            slides,
            {"sections": [{"number": "5.1", "title": "基础", "points": [{"title": "空", "pages": []}]}]},
        )
        self.assertEqual([k for k, _ in groups], ["5.1.1", "5.1.2"])

    def test_audit_with_kp_level_applies_water_filling_and_content_cap(self):
        slides = self._make_slides()
        kdata = [
            {"section": "5.1", "title": "视频概述与扫描", "pages": [3, 4]},
            {"section": "5.1", "title": "视频参数", "pages": [5]},
            {"section": "5.2", "title": "屏幕录制", "pages": [6]},
        ]
        report = pacing.audit(
            slides,
            section_minutes=4.0,
            chars_per_min=244.0,
            level=pacing.SECTION_LEVEL_KP,
            chapter_minutes=20.0,
            knowledge_points=kdata,
        )
        self.assertEqual(report.section_level, pacing.SECTION_LEVEL_KP)
        by_sec = {s.section: s for s in report.sections}
        self.assertLessEqual(by_sec[pacing.UNLABELED_SECTION].target_minutes, pacing.UNLABELED_MINUTES)
        for name in ("5.1 视频概述与扫描", "5.1 视频参数", "5.2 屏幕录制"):
            self.assertLessEqual(by_sec[name].target_minutes, 4.0 + 1e-6)
        # 第 6 页讲义 200 字，按 CONTENT_RATIO 封顶
        page_budgets = {p.page: p.budget for p in report.pages}
        self.assertEqual(page_budgets[6], int(round(200 * pacing.CONTENT_RATIO)))
        self.assertTrue(all(s.char_budget > 0 for s in slides))
        md = pacing.render_markdown(report, "第5章")
        self.assertIn("按知识点分组", md)

    def test_kp_level_ignores_the_chapter_target(self):
        """按知识点分段时整章时长不参与限制（2026-11-19）：老师只要知识点短视频，不出整章视频。

        整章给 3 分钟也不压知识点：每个知识点拿 min(单知识点上限 2 分钟, 内容需要)。按节分段时照旧受整章时长限制。
        """
        kdata = [
            {"section": "5.1", "title": "视频概述与扫描", "pages": [3, 4]},
            {"section": "5.1", "title": "视频参数", "pages": [5]},
            {"section": "5.2", "title": "屏幕录制", "pages": [6]},
        ]

        def run(chapter_minutes: float, level: int = pacing.SECTION_LEVEL_KP):
            return pacing.audit(self._make_slides(), section_minutes=2.0, chars_per_min=244.0, level=level,
                                chapter_minutes=chapter_minutes, knowledge_points=kdata)

        tight, roomy = run(3.0), run(600.0)
        self.assertFalse(tight.chapter_limited)
        self.assertEqual([p.budget for p in tight.pages], [p.budget for p in roomy.pages])
        by_sec = {s.section: s for s in tight.sections}
        self.assertAlmostEqual(by_sec["5.1 视频参数"].target_minutes, 2.0)          # 600 字讲义：卡在单知识点上限
        self.assertLess(by_sec["5.2 屏幕录制"].target_minutes, 2.0)                 # 200 字讲义：只拿内容需要的
        self.assertGreater(tight.plan_minutes, 3.0)
        self.assertEqual(tight.chapter_minutes, 3.0)                                # 数照样记着，切回按节分段还用
        self.assertFalse(tight.chapter_over or tight.content_limited or tight.chapter_short
                         or tight.section_limit_is_binding)
        self.assertIs(tight.to_dict()["chapter_limited"], False)
        self.assertIn("不限整章时长", pacing.summary_line(tight))
        md = pacing.render_markdown(tight, "第5章")
        self.assertIn("不限整章时长", md)
        self.assertNotIn("两条上限", md)
        self.assertNotIn("实际生效的单节上限", md)

        by_section = run(3.0, level=2)
        self.assertTrue(by_section.chapter_limited)
        self.assertLessEqual(by_section.plan_minutes, 3.0 + 1e-6)
        self.assertIn("两条上限", pacing.render_markdown(by_section, "第5章"))


class TestRenderKnowledgeVideos(unittest.TestCase):
    """按知识点无损切分微课短视频与指纹缓存复用。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.out_dir = Path(self._tmp.name)
        clips = self.out_dir / "clips"
        audio = self.out_dir / "audio"
        clips.mkdir(parents=True)
        audio.mkdir(parents=True)

        for p in (1, 2, 3, 4):
            (clips / f"clip_{p:03d}.mp4").write_bytes(f"clip-bytes-{p}".encode("utf-8"))
        (clips / "index.json").write_text(
            json.dumps({
                "items": {
                    "1": {"hash": "h1", "seconds": 10.0, "file": "clip_001.mp4"},
                    "2": {"hash": "h2", "seconds": 15.25, "file": "clip_002.mp4"},
                    "3": {"hash": "h3", "seconds": 20.5, "file": "clip_003.mp4"},
                }
            }),
            encoding="utf-8",
        )
        (audio / "manifest.json").write_text(
            json.dumps({"items": {"4": {"seconds": 8.4}}}),
            encoding="utf-8",
        )

    def test_render_reuse_and_stale_cleanup(self):
        stale = self.out_dir / "videos" / "kp_99_旧微课.mp4"
        stale.parent.mkdir(parents=True, exist_ok=True)
        stale.write_bytes(b"stale")

        kdata = {
            "sections": [
                {
                    "number": "5.1",
                    "title": "视频基础",
                    "points": [
                        {"title": "空知识点", "pages": []},
                        {"title": '视频/帧率:与"扫描"?*<>|测试超长标题截断' + "甲" * 30, "pages": [3, 2, 2, 99]},
                        {"title": "单页知识点", "pages": [4]},
                    ],
                }
            ]
        }
        runner = _FakeFfmpegRunner()
        items = video.render_knowledge_videos(self.out_dir, kdata, runner=runner)

        self.assertEqual(len(items), 2)
        self.assertFalse(stale.exists(), "不属于当前清单的旧 kp_*.mp4 应被清理")

        first, second = items
        self.assertEqual(first["index"], 1)
        self.assertEqual(first["section"], "5.1")
        self.assertEqual(first["pages"], [2, 3])
        self.assertEqual(first["seconds"], 35.75)
        self.assertGreater(first["sizeBytes"], 0)
        self.assertTrue(first["file"].startswith("kp_01_视频帧率与扫描测试超长标题截断"))
        self.assertLessEqual(len(Path(first["file"]).stem) - len("kp_01_"), 40)
        self.assertTrue(first["hash"])

        # 多页知识点走 concat -c copy，临时列表已清理
        self.assertEqual(len(runner.calls), 1)
        self.assertIn("concat", runner.calls[0])
        self.assertEqual(runner.calls[0][runner.calls[0].index("-c") + 1], "copy")
        self.assertEqual(list((self.out_dir / "videos").glob(".concat_*.txt")), [])

        # 单页知识点无损复制且从 audio/manifest.json 兜底读到时长
        self.assertEqual(second["index"], 2)
        self.assertEqual(second["pages"], [4])
        self.assertEqual(second["seconds"], 8.4)
        self.assertEqual((self.out_dir / "videos" / second["file"]).read_bytes(), b"clip-bytes-4")

        manifest = json.loads((self.out_dir / "videos" / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["items"], items)

        # 二次运行哈希未变：直接复用，0 次 ffmpeg 调用
        runner2 = _FakeFfmpegRunner()
        items2 = video.render_knowledge_videos(self.out_dir, kdata, runner=runner2)
        self.assertEqual(runner2.calls, [])
        self.assertEqual(items2, items)

        # 修改 clip_002 内容后哈希变化：自动重拼该知识点
        (self.out_dir / "clips" / "clip_002.mp4").write_bytes(b"clip-bytes-2-updated")
        runner3 = _FakeFfmpegRunner()
        items3 = video.render_knowledge_videos(self.out_dir, kdata, runner=runner3)
        self.assertEqual(len(runner3.calls), 1)
        self.assertNotEqual(items3[0]["hash"], items[0]["hash"])
        self.assertEqual(items3[1]["hash"], items[1]["hash"])


class TestExerciseRefinements(unittest.TestCase):
    """修复习题「讲义N指出」泄露、封面/目录废题与同页多知识点乱挂。"""

    def test_exercise_prompt_forbids_internal_references(self):
        self.assertIn("讲义X指出", prompts.PROMPT_EXERCISE_SYSTEM)
        self.assertIn("根据讲义", prompts.PROMPT_EXERCISE_SYSTEM)

    def test_clean_explanation_in_normalize_and_load_save(self):
        dirty_cases = [
            ("讲义2指出，位图由像素点阵组成。", "位图由像素点阵组成。"),
            ("根据讲义第 12 页提到：矢量图缩放不会失真。", "矢量图缩放不会失真。"),
            ("如课件 5 所述，媒体可分为五种类型。", "媒体可分为五种类型。"),
            ("第 4 页讲义指出，媒质是存储信息的实体。", "媒质是存储信息的实体。"),
            ("第3页提到，采样频率不低于最高频率两倍。", "采样频率不低于最高频率两倍。"),
            ("选项B错误，因为讲义3说明，无损压缩是可逆的。", "选项B错误，因为无损压缩是可逆的。"),
            ("根据讲义，RGB采用加色法。", "RGB采用加色法。"),
        ]
        for raw_exp, expected in dirty_cases:
            with self.subTest(raw_exp=raw_exp):
                q, reason = ex.normalize_question(
                    {
                        "question": "下列关于图像的说法正确的是？",
                        "options": {"a": "像素", "b": "矢量", "c": "曲线", "d": "路径"},
                        "answer": "a",
                        "explanation": raw_exp,
                        "page_number": 2,
                    },
                    "single",
                    {2},
                )
                self.assertEqual(reason, "")
                self.assertEqual(q["explanation"], expected)

        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            ex.save(d, {"questions": [{"id": "q1", "explanation": "讲义8指出：H.264是视频编码标准。"}], "summary": ""})
            loaded = ex.load(d)
            self.assertEqual(loaded["questions"][0]["explanation"], "H.264是视频编码标准。")

    def test_skips_cover_and_toc_pages_when_sufficient_body_pages_exist(self):
        pages = [
            _NotePage(1, "数字媒体应用技术是高等学校计算机类特色教材，同时是考试参考教材。"),
            _NotePage(2, "第一章数字媒体技术基础。第二章数字音频处理技术。第三章数字图像技术与应用。第四章数字动画技术。"),
            _NotePage(3, "目录\n1.1 概述\n1.2 系统\n1.3 创作"),
            _NotePage(4, "过渡短页"),
            _NotePage(5, "媒质是指存储信息的实体，如磁盘、光盘；媒介是指承载信息的载体，如文本、声音与图像。"),
            _NotePage(6, "声音的数字化过程包含采样、量化与编码三个核心步骤，奈奎斯特理论指出采样频率应不低于两倍最高频率。"),
        ]
        ctx = ex.build_context(pages)
        self.assertNotIn("【讲义 1】", ctx)
        self.assertNotIn("【讲义 2】", ctx)
        self.assertNotIn("【讲义 3】", ctx)
        self.assertNotIn("【讲义 4】", ctx)
        self.assertIn("【讲义 5】", ctx)
        self.assertIn("【讲义 6】", ctx)

        # 单测只传 1~2 页模拟短讲义时原样保留不过滤
        short_pages = [_NotePage(1, "短讲义一"), _NotePage(2, "短讲义二")]
        short_ctx = ex.build_context(short_pages)
        self.assertIn("【讲义 1】", short_ctx)
        self.assertIn("【讲义 2】", short_ctx)

    def test_same_page_multiple_knowledge_points_precise_linking(self):
        kdata = {
            "source": "model",
            "sections": [
                {
                    "number": "2.1",
                    "title": "数字音频技术",
                    "pages": [10],
                    "points": [
                        {"title": "采样频率与奈奎斯特定理", "pages": [10]},
                        {"title": "量化位数与精度", "pages": [10]},
                        {"title": "声道数与立体声", "pages": [10]},
                    ],
                },
                {
                    "number": "2.2",
                    "title": "音频格式",
                    "pages": [14],
                    "points": [
                        {"title": "WAV与MIDI格式", "pages": [14]},
                    ],
                },
            ],
        }
        catalog = ex.point_catalog(kdata)

        # 1. 同页 3 个知识点，题目讲量化位数：只命中「量化位数与精度」，不塞入另外两个无关知识点
        q_quant = {
            "id": "q1",
            "page": 10,
            "question": "16位音频可将声音幅度划分为65536个等级，这体现了哪个指标？",
            "options": {"a": "量化位数", "b": "帧速率", "c": "分辨率", "d": "像素深度"},
            "explanation": "量化等级越多，声音精度越细腻。",
            "knowledge_points": ["音频指标"],
        }
        self.assertEqual(ex.link_by_pages(10, catalog, question=q_quant), ["量化位数与精度"])
        mapped = ex.with_graph_points([q_quant], catalog)[0]["graph_points"]
        self.assertEqual([p["title"] for p in mapped], ["量化位数与精度"])

        # 2. 同页 3 个知识点，完全无词面重合：只挂排第一的主知识点，绝不硬塞 3 个
        q_unmatched = {
            "id": "q2",
            "page": 10,
            "question": "在模拟信号转为二进制代码的过程中，第一步称为什么？",
            "options": {"a": "离散取值", "b": "压缩", "c": "滤波", "d": "混响"},
            "explanation": "按固定时间间隔读取波形幅度。",
            "knowledge_points": ["数字化步骤"],
        }
        self.assertEqual(ex.link_by_pages(10, catalog, question=q_unmatched), ["采样频率与奈奎斯特定理"])
        mapped_unmatched = ex.with_graph_points([q_unmatched], catalog)[0]["graph_points"]
        self.assertEqual([p["title"] for p in mapped_unmatched], ["采样频率与奈奎斯特定理"])

        # 3. 该页只有 1 个知识点且无词面重合：直接兜底挂上该唯一知识点
        q_single_kp = {
            "id": "q3",
            "page": 14,
            "question": "哪种文件只记录乐器指令而不记录真实波形？",
            "options": {"a": "电子乐谱接口", "b": "MP3", "c": "CDA", "d": "WMA"},
            "explanation": "只存储音色、节拍与力度指令。",
            "knowledge_points": ["乐器数字接口"],
        }
        mapped_single = ex.with_graph_points([q_single_kp], catalog)[0]["graph_points"]
        self.assertEqual([p["title"] for p in mapped_single], ["WAV与MIDI格式"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
