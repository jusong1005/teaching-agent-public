"""语速预算模型的单元测试。

纯计算，不联网、不调模型。重点验证四件事：
  1. 口播字数怎么数（标点不算、标记不算、西文串算 1 个）
  2. 预算公式（目标时长 → 扣掉转场和余量 → 折算字数）
  3. 节号识别（1.1.1 认得出，2.26MB / 44.1kHz 不能被误认）
  4. 审计（超预算的页要标出来，节超时也要标出来）

运行：
    cd 代码
    python -m unittest backend.tests.test_pacing -v
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parent.parent / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from lectio import pacing                                          # noqa: E402
from lectio.models import Slide                                    # noqa: E402


# ================================================================ 文本度量

class TestCountSpokenChars(unittest.TestCase):
    def test_cjk_counted_one_by_one(self):
        self.assertEqual(pacing.count_spoken_chars("数字媒体"), 4)

    def test_punctuation_not_counted(self):
        self.assertEqual(pacing.count_spoken_chars("数字媒体，技术。"), 6)

    def test_whitespace_not_counted(self):
        self.assertEqual(pacing.count_spoken_chars("数字 媒体\n技术"), 6)

    def test_latin_run_counts_once(self):
        # RGB 念作一个术语，不该按 3 个字算
        self.assertEqual(pacing.count_spoken_chars("颜色模型 RGB"), 5)

    def test_numbers_count_once(self):
        self.assertEqual(pacing.count_spoken_chars("分辨率 1024"), 4)

    def test_pause_marks_not_counted(self):
        self.assertEqual(pacing.count_spoken_chars("[停顿]数字媒体[停顿]"), 4)

    def test_other_brackets_not_counted(self):
        self.assertEqual(pacing.count_spoken_chars("[重点]数字媒体"), 4)

    def test_empty(self):
        self.assertEqual(pacing.count_spoken_chars(""), 0)
        self.assertEqual(pacing.count_spoken_chars(None), 0)


class TestPauses(unittest.TestCase):
    def test_counts_chinese_mark(self):
        self.assertEqual(pacing.count_pauses("一。[停顿]二。[停顿]"), 2)

    def test_counts_english_mark(self):
        self.assertEqual(pacing.count_pauses("a [PAUSE] b"), 1)

    def test_strip_removes_marks(self):
        self.assertEqual(pacing.strip_pause_marks("数字[停顿]媒体"), "数字媒体")

    def test_strip_collapses_leftover_blank_lines(self):
        self.assertEqual(pacing.strip_pause_marks("第一段\n[停顿]\n\n\n第二段"),
                         "第一段\n\n第二段")

    def test_strip_without_marks_is_identity(self):
        self.assertEqual(pacing.strip_pause_marks("没有标记"), "没有标记")


class TestEstimateSeconds(unittest.TestCase):
    def test_rate(self):
        # 显式传语速，别依赖默认值 —— 默认值是实测校准出来的，会变
        self.assertAlmostEqual(pacing.estimate_seconds("字" * 165, 165.0), 60.0, places=3)

    def test_pause_adds_time(self):
        self.assertAlmostEqual(
            pacing.estimate_seconds("字" * 165 + "[停顿]", 165.0),
            60.0 + pacing.PAUSE_SECONDS, places=3)

    def test_custom_rate(self):
        self.assertAlmostEqual(pacing.estimate_seconds("字" * 180, 180.0), 60.0, places=3)

    def test_zero_rate_does_not_crash(self):
        self.assertEqual(pacing.estimate_seconds("字", 0), 0.0)

    def test_format_time(self):
        self.assertEqual(pacing.format_time(0), "0:00")
        self.assertEqual(pacing.format_time(45), "0:45")
        self.assertEqual(pacing.format_time(754), "12:34")


class TestVideoCalibration(unittest.TestCase):
    """默认参数必须是「成片口径」—— 视频时长就等于音频时长。

    这几条锁住的是踩过的坑：用 speaker 的现场演讲口径（165 字/分钟 + 12% 余量
    + 1.5 秒/停顿）算出来的「90 分钟」讲稿，实际只念 54 分钟。
    """

    def test_default_rate_is_measured_not_borrowed(self):
        """语速是量出来的，不是拍的：两次独立测量都在 243~245 之间。

        13,181 字 / 3251 秒 → 243.3
        20,613 字 / 5064 秒 → 244.2 原始、244.9 扣停顿（2026-11-08）
        取 244，并**必须与 `speech_rate.STANDARD_CHARS_PER_MIN` 一致**——
        曾经前端写 244、后端写 243，界面上算的时长和后端跑出来的对不上账。
        """
        from lectio import speech_rate

        self.assertEqual(pacing.CHARS_PER_MIN, speech_rate.STANDARD_CHARS_PER_MIN)
        self.assertGreaterEqual(pacing.CHARS_PER_MIN, 240.0)
        self.assertLessEqual(pacing.CHARS_PER_MIN, 250.0)

    def test_no_buffer_for_video(self):
        """成片口径没有「观众反应」要留，余量必须是 0。"""
        self.assertEqual(pacing.BUFFER_RATIO, 0.0)

    def test_pause_seconds_matches_edge_tts(self):
        """实测 edge-tts 停顿上限约 0.5 秒，不是 1.5 秒。"""
        self.assertAlmostEqual(pacing.PAUSE_SECONDS, 0.5, places=2)

    def test_budget_equals_target_times_rate(self):
        """一节 10 分钟、10 页、243 字/分钟 → 预算 ≈ 10 分钟的字数（扣掉换页余量）。"""
        budget = pacing.char_budget_for_section(10, 10.0, pacing.CHARS_PER_MIN)
        expected = (600 - pacing.TRANSITION_SECONDS * 10) / 60 * pacing.CHARS_PER_MIN
        self.assertAlmostEqual(budget, expected, delta=2)

    def test_chapter_budget_is_ninety_minutes_of_speech(self):
        """整章 90 分钟、28 页 → 预算该在 2 万字上下（不是 1.3 万）。"""
        total = sum(pacing.char_budget_for_section(n, 10.0, pacing.CHARS_PER_MIN)
                    for n in (1, 4, 1, 2, 8, 1, 2, 1, 6))       # 第1章 9 个小节的页数
        self.assertGreater(total, 20000)
        self.assertLess(total, 24000)


# ================================================================ 预算

class TestCharBudget(unittest.TestCase):
    def test_formula(self):
        # 10 页 / 10 分钟 / 165 字每分钟：
        #   600 - 3×10(换页余量) - 0(成片口径没有全局余量) = 570 秒
        #   570 / 60 × 165 = 1567.5
        self.assertEqual(pacing.char_budget_for_section(10, 10.0, 165.0), 1567)

    def test_no_pages_no_budget(self):
        self.assertEqual(pacing.char_budget_for_section(0), 0)

    def test_more_pages_means_less_budget(self):
        few = pacing.char_budget_for_section(2, 10.0, 165.0)
        many = pacing.char_budget_for_section(20, 10.0, 165.0)
        self.assertGreater(few, many)

    def test_zero_target_gives_zero(self):
        self.assertEqual(pacing.char_budget_for_section(5, 0.0, 165.0), 0)


class TestAllocateBudgets(unittest.TestCase):
    def test_sums_to_total(self):
        out = pacing.allocate_page_budgets([100, 200, 300], 900)
        self.assertEqual(sum(out), 900)

    def test_heavier_page_gets_more(self):
        out = pacing.allocate_page_budgets([60, 400], 1000)
        self.assertGreater(out[1], out[0])

    def test_respects_minimum_per_page(self):
        out = pacing.allocate_page_budgets([1, 1, 1, 1, 1], 1000)
        self.assertTrue(all(b >= pacing.MIN_PAGE_BUDGET for b in out))

    def test_never_exceeds_total_even_with_minimums(self):
        # 100 页 × 最少 30 字 = 3000 > 500，这时只能如实超着，但不能崩
        out = pacing.allocate_page_budgets([1] * 100, 500)
        self.assertEqual(len(out), 100)
        self.assertTrue(all(b >= pacing.MIN_PAGE_BUDGET for b in out))

    def test_weights_are_clamped(self):
        # 权重被夹在 60~400，所以 10 万字的一页不会把预算吃光
        out = pacing.allocate_page_budgets([100000, 100], 1000)
        self.assertLess(out[0], 1000)

    def test_single_page_section_gets_whole_budget(self):
        """只有 1 页的小节，这一页要能拿到整节的预算。

        踩过的坑：单页上限写死 600，导致第1章那几个只有 1 页的小节
        永远只能讲 3:44，整章怎么都到不了 90 分钟。
        """
        slides = [Slide(index=1, raw_text="1.1.1标题" + "字" * 100)]
        report = pacing.audit(slides, 10.0, 165.0, 3, chapter_minutes=90.0)
        total = pacing.char_budget_for_section(1, 10.0, 165.0)
        self.assertGreater(total, pacing.MAX_PAGE_BUDGET)
        self.assertEqual(slides[0].char_budget, total)
        self.assertAlmostEqual(report.pages[0].budget, total)

    def test_multi_page_section_still_capped_by_weight(self):
        """页数多的小节，单页预算仍按权重分，不会被某一页吃光。"""
        slides = make_section_slides(8)
        report = pacing.audit(slides, 10.0, 165.0, 2, chapter_minutes=90.0)
        total = pacing.char_budget_for_section(8, 10.0, 165.0)
        self.assertLessEqual(sum(p.budget for p in report.pages), total)
        self.assertLess(max(p.budget for p in report.pages), total)

    def test_empty(self):
        self.assertEqual(pacing.allocate_page_budgets([], 100), [])

    def test_zero_total(self):
        self.assertEqual(pacing.allocate_page_budgets([100, 200], 0),
                         [pacing.MIN_PAGE_BUDGET] * 2)


# ================================================================ 节识别

class TestDetectSection(unittest.TestCase):
    def test_real_slide_label(self):
        self.assertEqual(pacing.detect_section("媒体\n1.1.1数字媒体的概念"), "1.1")

    def test_level_3_keeps_subsection(self):
        self.assertEqual(pacing.detect_section("媒体\n1.1.1数字媒体的概念", 3), "1.1.1")

    def test_level_1_gives_chapter(self):
        self.assertEqual(pacing.detect_section("1.1.1数字媒体的概念", 1), "1")

    def test_label_alone_on_a_line(self):
        self.assertEqual(pacing.detect_section("本章内容\n1.1\n数字媒体技术\n概述"), "1.1")

    def test_most_specific_label_wins(self):
        self.assertEqual(pacing.detect_section("1.1 概述\n1.1.3数字媒体技术的发展", 3),
                         "1.1.3")

    def test_decimal_measurement_is_not_a_section(self):
        # 真实数据：第1章 p11 的文字层里有 "2.26MB" 单独成行
        self.assertEqual(pacing.detect_section("2.26MB　"), "")

    def test_sampling_rate_is_not_a_section(self):
        self.assertEqual(pacing.detect_section("44.1kHz"), "")

    def test_formula_is_not_a_section(self):
        self.assertEqual(pacing.detect_section("1024×768*24/8=2.26MB"), "")

    def test_sentence_starting_with_number_is_not_a_section(self):
        self.assertEqual(pacing.detect_section("3分钟立体声音乐，采样频率44.1kHz"), "")

    def test_big_components_rejected(self):
        self.assertEqual(pacing.detect_section("34.8GB"), "")

    def test_empty(self):
        self.assertEqual(pacing.detect_section(""), "")
        self.assertEqual(pacing.detect_section(None), "")

    def test_separators_and_leading_bullets_recognized(self):
        """放行 `2.1、...`、`2.1：...`、`• 2.1、...` 等中文课件常见节标题写法，同时屏蔽小数与单位。"""
        self.assertEqual(pacing.detect_section("2.1、程序设计语言发展历史"), "2.1")
        self.assertEqual(pacing.detect_section("• 2.1、程序设计语言发展历史"), "2.1")
        self.assertEqual(pacing.detect_section("▪ 2.2：编译与解释"), "2.2")
        self.assertEqual(pacing.detect_section("2.3 - 结构化程序设计"), "2.3")
        self.assertEqual(pacing.detect_section("2.4. Python 基础"), "2.4")
        self.assertEqual(pacing.detect_section("-1.2 负数"), "")
        self.assertEqual(pacing.detect_section("5.1声道环绕声"), "")
        self.assertEqual(pacing.detect_section("• 1.1"), "")
        self.assertEqual(pacing.detect_section("- 1.1"), "")
        self.assertEqual(pacing.detect_section("本章内容\n1.1\n数字媒体技术\n概述"), "1.1")

    def test_classify_slide_four_kinds(self):
        self.assertEqual(pacing.classify_slide(1, 20, "第2章 程序设计基础\n主讲教师：张老师"), "cover")
        self.assertEqual(pacing.classify_slide(2, 20, "目录\n• 2.1、语言发展\n• 2.2、编译原理"), "toc")
        self.assertEqual(pacing.classify_slide(3, 20, "2.1、程序设计语言发展历史"), "toc")
        self.assertEqual(pacing.classify_slide(4, 20, "2.1.1 机器语言\n机器语言由二进制 0 和 1 构成，计算机可直接执行，无需编译转换，但编写困难且不可移植。"), "content")
        self.assertEqual(pacing.classify_slide(20, 20, "谢谢观看！"), "ending")
        self.assertEqual(pacing.summarize_kinds_label(["cover", "toc"]), "封面与目录")
        self.assertEqual(pacing.summarize_kinds_label(["toc"]), "目录/过渡页")

    def test_parse_cn_ordinal_and_detect_cn_section(self):
        self.assertEqual(pacing.parse_cn_ordinal("一"), 1)
        self.assertEqual(pacing.parse_cn_ordinal("十二"), 12)
        self.assertEqual(pacing.parse_cn_ordinal("二十"), 20)
        self.assertIsNone(pacing.parse_cn_ordinal("二十一"))
        self.assertIsNone(pacing.parse_cn_ordinal("十十"))
        self.assertEqual(pacing.parse_cn_ordinal("第一节"), 1)
        self.assertEqual(pacing.parse_cn_ordinal("第2部分"), 2)
        self.assertEqual(pacing.detect_cn_section("一、绿色转型意义重大\n1. 核心标志"), "一")
        # 同一页包含多个大节标题（目录页）返回空串
        self.assertEqual(pacing.detect_cn_section("一、绿色转型意义重大\n二、绿色中国成绩亮眼"), "")


class TestAssignSections(unittest.TestCase):
    def test_carries_forward_when_page_has_no_label(self):
        slides = [
            Slide(index=1, raw_text="1.1.1数字媒体的概念"),
            Slide(index=2, raw_text="媒体是承载信息的载体"),      # 续页不带节号
            Slide(index=3, raw_text="1.1.2数字媒体与多媒体"),
        ]
        groups = pacing.assign_sections(slides, 2)
        self.assertEqual([k for k, _ in groups], ["1.1"])
        self.assertEqual([s.section for s in slides], ["1.1"] * 3)

    def test_splits_by_section(self):
        slides = [
            Slide(index=1, raw_text="1.1.1数字媒体的概念"),
            Slide(index=2, raw_text="1.2.1媒体类型"),
            Slide(index=3, raw_text="1.2.2媒体的分类"),
        ]
        groups = pacing.assign_sections(slides, 2)
        self.assertEqual([k for k, _ in groups], ["1.1", "1.2"])
        self.assertEqual([len(v) for _, v in groups], [1, 2])

    def test_non_contiguous_same_section_is_merged(self):
        slides = [
            Slide(index=1, raw_text="1.1.1数字媒体的概念"),
            Slide(index=2, raw_text="1.2.1媒体类型"),
            Slide(index=3, raw_text="1.1.2数字媒体与多媒体"),
        ]
        groups = pacing.assign_sections(slides, 2)
        self.assertEqual([k for k, _ in groups], ["1.1", "1.2"])
        self.assertEqual([len(v) for _, v in groups], [2, 1])

    def test_pages_before_first_label_go_to_fallback_group(self):
        slides = [
            Slide(index=1, raw_text="数字媒体应用技术"),          # 封面
            Slide(index=2, raw_text="第一章：数字媒体技术基础"),   # 目录
            Slide(index=3, raw_text="1.1.1数字媒体的概念"),
        ]
        groups = pacing.assign_sections(slides, 2)
        self.assertEqual([k for k, _ in groups], [pacing.UNLABELED_SECTION, "1.1"])
        self.assertEqual([s.section for s in slides],
                         [pacing.UNLABELED_SECTION, pacing.UNLABELED_SECTION, "1.1"])

    def test_block_fallback_when_no_labels_at_all(self):
        """整章都认不出节号时按每 10 页一组，别把整章当成一节。"""
        slides = [Slide(index=i, raw_text="纯图页，没有节号") for i in range(1, 26)]
        groups = pacing.assign_sections(slides, 2)
        self.assertEqual([k for k, _ in groups], ["第1–10页", "第11–20页", "第21–25页"])
        self.assertEqual([len(v) for _, v in groups], [10, 10, 5])
        self.assertEqual(slides[0].section, "第1–10页")
        self.assertEqual(slides[-1].section, "第21–25页")

    def test_chinese_section_fallback_and_arabic_precedence(self):
        cn_slides = [
            Slide(index=1, raw_text="第四讲"),
            Slide(index=2, raw_text="一、绿色转型意义重大\n关键环节"),
            Slide(index=3, raw_text="延续页正文"),
            Slide(index=4, raw_text="二、绿色中国成绩亮眼\n能源转型"),
        ]
        groups = pacing.assign_sections(cn_slides, 2)
        self.assertEqual([k for k, _ in groups], [pacing.UNLABELED_SECTION, "一", "二"])
        self.assertEqual([s.section for s in cn_slides], [pacing.UNLABELED_SECTION, "一", "一", "二"])

        # 一旦存在 1.1 数字编号，不回退中文序数
        mixed_slides = [
            Slide(index=1, raw_text="1.1 概述"),
            Slide(index=2, raw_text="一、补充说明"),
        ]
        mixed = pacing.assign_sections(mixed_slides, 2)
        self.assertEqual([k for k, _ in mixed], ["1.1"])

    def test_empty_slides(self):
        self.assertEqual(pacing.assign_sections([], 2), [])


# ================================================================ 审计

def make_section_slides(n: int = 4, section: str = "1.1") -> list[Slide]:
    return [Slide(index=i + 1, raw_text=f"{section}.{i + 1}小节的标题" + "字" * 100)
            for i in range(n)]


class TestAudit(unittest.TestCase):
    def test_writes_budget_back_to_slides(self):
        slides = make_section_slides(4)
        report = pacing.audit(slides, 10.0, 165.0, 2)
        self.assertTrue(all(s.char_budget > 0 for s in slides))
        self.assertTrue(all(s.section == "1.1" for s in slides))
        self.assertEqual(len(report.pages), 4)
        self.assertEqual([s.section for s in report.sections], ["1.1"])

    def test_section_budget_not_exceeded(self):
        slides = make_section_slides(4)
        report = pacing.audit(slides, 10.0, 165.0, 2)
        total = pacing.char_budget_for_section(4, 10.0, 165.0)
        self.assertLessEqual(sum(p.budget for p in report.pages), total)

    def test_over_budget_page_is_flagged(self):
        slides = make_section_slides(2)
        pacing.audit(slides, 10.0, 165.0, 2)          # 先分预算
        for s in slides:
            s.script = "字" * (s.char_budget + 100)
        report = pacing.audit(slides, 10.0, 165.0, 2)
        self.assertEqual(len(report.over_pages), 2)
        self.assertEqual(len(report.severe_pages), 2)

    def test_within_budget_not_flagged(self):
        slides = make_section_slides(2)
        pacing.audit(slides, 10.0, 165.0, 2)
        for s in slides:
            s.script = "字" * (s.char_budget - 10)
        report = pacing.audit(slides, 10.0, 165.0, 2)
        self.assertEqual(report.over_pages, [])

    def test_small_overrun_is_not_severe(self):
        """超一点点不值得再烧一次调用。"""
        slides = make_section_slides(2)
        pacing.audit(slides, 10.0, 165.0, 2)
        for s in slides:
            s.script = "字" * (s.char_budget + 2)
        report = pacing.audit(slides, 10.0, 165.0, 2)
        self.assertEqual(len(report.over_pages), 2)
        self.assertEqual(report.severe_pages, [])

    def test_section_over_time_is_flagged(self):
        """每页都在预算内，但节合计仍可能超时 —— 也要标出来。"""
        slides = make_section_slides(10)
        for s in slides:
            s.script = "字" * 400          # 10 页 × 400 字 ≈ 24 分钟
        report = pacing.audit(slides, 10.0, 165.0, 2)
        self.assertEqual(len(report.over_sections), 1)
        self.assertTrue(report.sections[0].over)

    def test_measures_script_not_note(self):
        slides = make_section_slides(1)
        pacing.audit(slides, 10.0, 165.0, 2)
        slides[0].note_final = "讲义" * 500
        slides[0].script = "讲稿" * 10
        report = pacing.audit(slides, 10.0, 165.0, 2)
        self.assertEqual(report.pages[0].chars, 20)

    def test_falls_back_to_note_when_no_script(self):
        slides = [Slide(index=1, raw_text="1.1.1标题", note_final="讲义正文")]
        report = pacing.audit(slides, 10.0, 165.0, 2)
        self.assertEqual(report.pages[0].chars, 4)

    def test_to_dict_shape(self):
        slides = make_section_slides(2)
        for s in slides:
            s.script = "字" * 50 + "[停顿]"
        data = pacing.audit(slides, 10.0, 165.0, 2).to_dict()
        self.assertEqual(data["target_minutes_per_section"], 10.0)
        self.assertEqual(data["chars_per_min"], 165.0)
        self.assertEqual(len(data["pages"]), 2)
        self.assertEqual(data["pages"][0]["pauses"], 1)
        self.assertIn("time", data["pages"][0])
        self.assertIn("over", data["sections"][0])

    def test_summary_line_mentions_overrun(self):
        slides = make_section_slides(1)
        slides[0].script = "字" * 2000
        line = pacing.summary_line(pacing.audit(slides, 10.0, 165.0, 2))
        self.assertIn("节超预算", line)
        self.assertIn("比计划短", line)      # 单页 12 分钟，没有讲义算不出内容时长，按 90 分钟整章上限比

    def test_summary_line_when_chapter_target_met(self):
        """整章落在目标区间（85%~100%）时应该报「达到」。"""
        slides = make_section_slides(2)
        for s in slides:
            s.script = "字" * 7000          # 2 页共 14000 字 ≈ 84.8 分钟，在区间内
        line = pacing.summary_line(pacing.audit(slides, 10.0, 165.0, 2,
                                                chapter_minutes=90.0))
        self.assertIn("在整章上限", line)

    def test_summary_line_when_chapter_too_short(self):
        slides = make_section_slides(2)
        for s in slides:
            s.script = "字" * 100
        line = pacing.summary_line(pacing.audit(slides, 10.0, 165.0, 2,
                                                chapter_minutes=90.0))
        self.assertIn("比计划短", line)

    def test_unlabeled_group_gets_shorter_target(self):
        """封面/目录页不给满 10 分钟，否则模型会把封面写成长篇。"""
        slides = [
            Slide(index=1, raw_text="数字媒体应用技术"),
            Slide(index=2, raw_text="第一章：数字媒体技术基础"),
            Slide(index=3, raw_text="1.1.1数字媒体的概念"),
        ]
        report = pacing.audit(slides, 10.0, 165.0, 2)
        by_key = {s.section: s for s in report.sections}
        self.assertEqual(by_key[pacing.UNLABELED_SECTION].target_minutes,
                         pacing.UNLABELED_MINUTES)
        self.assertEqual(by_key["1.1"].target_minutes, 10.0)
        self.assertLess(by_key[pacing.UNLABELED_SECTION].budget, by_key["1.1"].budget)


class TestChapterBudget(unittest.TestCase):
    """两条时长约束：单节上限（10 分钟）与整章目标（90 分钟）。

    教师口径：「一节」= `1.1.1` 这一级；「一个 PPT 讲一个半小时」。
    小节一多这两条就打架（实测第5章 18 个小节 × 10 分钟 = 180 分钟，
    是整章目标的两倍），所以要让整章目标压住单节上限。
    """

    @staticmethod
    def _slides(labels: list[str], pages_each: int = 2) -> list[Slide]:
        out: list[Slide] = []
        i = 1
        for label in labels:
            for _ in range(pages_each):
                out.append(Slide(index=i, raw_text=f"{label}标题" + "字" * 100))
                i += 1
        return out

    def test_section_limit_used_when_few_sections(self):
        """9 个小节 × 10 分钟 = 90 分钟，正好装得下，单节上限生效。"""
        slides = self._slides([f"1.1.{i}" for i in range(1, 10)])
        report = pacing.audit(slides, 10.0, 165.0, 3, chapter_minutes=90.0)
        self.assertAlmostEqual(report.effective_section_minutes, 10.0, places=3)
        self.assertFalse(report.section_limit_is_binding)

    def test_chapter_limit_squeezes_section_budget(self):
        """18 个小节 × 10 分钟 = 180 分钟，超了整章目标 → 压到 5 分钟。"""
        slides = self._slides([f"5.3.{i}" for i in range(1, 19)])
        report = pacing.audit(slides, 10.0, 165.0, 3, chapter_minutes=90.0)
        self.assertAlmostEqual(report.effective_section_minutes, 5.0, places=3)
        self.assertTrue(report.section_limit_is_binding)
        for sec in report.sections:
            self.assertAlmostEqual(sec.target_minutes, 5.0, places=3)

    def test_chapter_limit_never_raises_section_budget(self):
        """整章目标宽松时，不能把单节上限顶上去。"""
        slides = self._slides(["1.1.1", "1.1.2"])
        report = pacing.audit(slides, 10.0, 165.0, 3, chapter_minutes=600.0)
        self.assertAlmostEqual(report.effective_section_minutes, 10.0, places=3)

    def test_unlabeled_group_not_counted_as_section(self):
        """封面/目录不算小节数，否则会把单节预算算松。"""
        slides = ([Slide(index=1, raw_text="数字媒体应用技术")]          # 封面
                  + self._slides([f"1.1.{i}" for i in range(1, 10)]))
        for k, s in enumerate(slides, start=1):
            s.index = k
        report = pacing.audit(slides, 10.0, 165.0, 3, chapter_minutes=90.0)
        # 9 个真小节，封面不参与摊分；封面的 2 分钟也算在整章上限里：(90 - 2) ÷ 9
        self.assertAlmostEqual(report.effective_section_minutes, 88.0 / 9, places=3)
        unlabeled = [s for s in report.sections if s.section == pacing.UNLABELED_SECTION]
        self.assertEqual(len(unlabeled), 1)
        self.assertLessEqual(unlabeled[0].target_minutes, pacing.UNLABELED_MINUTES)

    def test_chapter_over_flagged(self):
        slides = self._slides(["1.1.1"])
        for s in slides:
            s.script = "字" * 10000          # 2 页 × 10000 字 ≈ 121 分钟，远超 90
        report = pacing.audit(slides, 10.0, 165.0, 3, chapter_minutes=90.0)
        self.assertTrue(report.chapter_over)
        self.assertIn("超过整章上限", pacing.summary_line(report))

    def test_chapter_within_target(self):
        slides = self._slides(["1.1.1"])
        for s in slides:
            s.script = "字" * 100
        report = pacing.audit(slides, 10.0, 165.0, 3, chapter_minutes=90.0)
        self.assertFalse(report.chapter_over)
        self.assertIn("计划", pacing.summary_line(report))

    def test_to_dict_exposes_both_targets(self):
        slides = self._slides([f"5.3.{i}" for i in range(1, 19)])
        data = pacing.audit(slides, 10.0, 165.0, 3, chapter_minutes=90.0).to_dict()
        self.assertEqual(data["chapter_minutes"], 90.0)
        self.assertEqual(data["target_minutes_per_section"], 10.0)
        self.assertEqual(data["effective_section_minutes"], 5.0)
        self.assertTrue(data["section_limit_binding"])
        self.assertIn("chapter_over", data)

    def test_markdown_states_which_limit_is_binding(self):
        slides = self._slides([f"5.3.{i}" for i in range(1, 19)])
        md = pacing.render_markdown(pacing.audit(slides, 10.0, 165.0, 3, chapter_minutes=90.0))
        self.assertIn("整章不超过 90 分钟", md)
        self.assertIn("整章时长在压单节", md)


class TestFillFloor(unittest.TestCase):
    """下限：教师按整章 90 分钟排课，讲不够和讲超一样是没完成任务。"""

    @staticmethod
    def _slides(labels: list[str], pages_each: int = 2) -> list[Slide]:
        out: list[Slide] = []
        i = 1
        for label in labels:
            for _ in range(pages_each):
                out.append(Slide(index=i, raw_text=f"{label}标题" + "字" * 100))
                i += 1
        return out

    def test_page_under_flagged(self):
        slides = self._slides(["1.1.1"])
        pacing.audit(slides, 10.0, 165.0, 3)              # 先分预算
        for s in slides:
            s.script = "字" * (s.char_budget // 2)        # 只写了一半
        report = pacing.audit(slides, 10.0, 165.0, 3)
        self.assertEqual(len(report.under_pages), 2)
        self.assertTrue(report.under_pages[0].under)

    def test_page_just_below_floor_flagged(self):
        slides = self._slides(["1.1.1"])
        pacing.audit(slides, 10.0, 165.0, 3)
        for s in slides:
            s.script = "字" * int(s.char_budget * (pacing.MIN_FILL_RATIO - 0.02))
        report = pacing.audit(slides, 10.0, 165.0, 3)
        self.assertEqual(len(report.under_pages), 2)

    def test_page_at_floor_not_flagged(self):
        slides = self._slides(["1.1.1"])
        pacing.audit(slides, 10.0, 165.0, 3)
        for s in slides:
            # 正好踩在下限上（用 ceil，别让 int() 截断掉一两个字数）
            s.script = "字" * int(-(-s.char_budget * pacing.MIN_FILL_RATIO // 1))
        report = pacing.audit(slides, 10.0, 165.0, 3)
        self.assertEqual(report.under_pages, [])

    def test_section_under_flagged(self):
        slides = self._slides(["1.1.1"])
        pacing.audit(slides, 10.0, 165.0, 3)
        for s in slides:
            s.script = "字" * 50
        report = pacing.audit(slides, 10.0, 165.0, 3)
        self.assertTrue(report.sections[0].under)
        self.assertEqual(len(report.under_sections), 1)

    def test_chapter_short_and_shortfall(self):
        slides = self._slides(["1.1.1"])
        pacing.audit(slides, 10.0, 165.0, 3)
        for s in slides:
            s.script = "字" * 1000                        # 共 2000 字 ≈ 12 分钟
        report = pacing.audit(slides, 10.0, 165.0, 3, chapter_minutes=90.0)
        self.assertTrue(report.chapter_short)
        self.assertFalse(report.chapter_over)
        # 还差 90 分钟 - 12.1 分钟
        self.assertAlmostEqual(report.shortfall_seconds, 5400 - report.total_seconds, places=1)
        self.assertGreater(report.shortfall_seconds, 4000)

    def test_chapter_not_short_when_target_met(self):
        slides = self._slides(["1.1.1"])
        pacing.audit(slides, 10.0, 165.0, 3)
        for s in slides:
            s.script = "字" * 7000                        # 共 14000 字 ≈ 84.8 分钟
        report = pacing.audit(slides, 10.0, 165.0, 3, chapter_minutes=90.0)
        self.assertFalse(report.chapter_short)
        # 落在容忍区间内（85%~100%），但还差一点点 —— 缺口要如实报出来
        self.assertLess(report.shortfall_seconds, 5400 * (1 - pacing.MIN_FILL_RATIO))
        self.assertGreater(report.shortfall_seconds, 0)

    def test_to_dict_exposes_shortfall(self):
        slides = self._slides(["1.1.1"])
        for s in slides:
            s.script = "字" * 100
        data = pacing.audit(slides, 10.0, 165.0, 3, chapter_minutes=90.0).to_dict()
        self.assertTrue(data["chapter_short"])
        self.assertIn("shortfall_time", data)
        self.assertIn("under_page_count", data)
        self.assertIn("under", data["pages"][0])

    def test_markdown_mentions_shortfall(self):
        slides = self._slides(["1.1.1"])
        for s in slides:
            s.script = "字" * 100
        md = pacing.render_markdown(pacing.audit(slides, 10.0, 165.0, 3,
                                                 chapter_minutes=90.0))
        self.assertIn("比计划短", md)
        self.assertIn("偏短", md)


class TestFormatPages(unittest.TestCase):
    def test_contiguous_range(self):
        self.assertEqual(pacing.format_pages([7, 8, 9, 10]), "7–10")

    def test_single_page(self):
        self.assertEqual(pacing.format_pages([5]), "5")

    def test_non_contiguous_lists_every_page(self):
        """不连续就照实列 —— 用「首–末」会写出互相重叠的假区间。"""
        self.assertEqual(pacing.format_pages([7, 8, 11, 12]), "7、8、11、12")

    def test_unsorted_input_is_sorted(self):
        self.assertEqual(pacing.format_pages([12, 7, 11, 8]), "7、8、11、12")

    def test_long_list_is_truncated(self):
        out = pacing.format_pages(list(range(1, 40, 2)))      # 20 个奇数页
        self.assertIn("等 20 页", out)

    def test_empty(self):
        self.assertEqual(pacing.format_pages([]), "")


class TestRenderMarkdown(unittest.TestCase):
    def test_contains_tables_and_total_row(self):
        slides = make_section_slides(3)
        for s in slides:
            s.script = "字" * 100
        md = pacing.render_markdown(pacing.audit(slides, 10.0, 165.0, 2), "第1章")

        self.assertIn("# 第1章 讲稿时长表", md)
        self.assertIn("按节汇总", md)
        self.assertIn("逐页明细", md)
        self.assertIn("| **合计** |", md)
        self.assertIn("165 字/分钟", md)

    def test_mentions_over_sections(self):
        slides = make_section_slides(2)
        for s in slides:
            s.script = "字" * 2000
        md = pacing.render_markdown(pacing.audit(slides, 10.0, 165.0, 2))
        self.assertIn("超出目标时长", md)

    def test_warns_when_section_is_thin(self):
        """一节里页数太多、目标时长短 → 要提醒教师拆节或调时长。"""
        slides = make_section_slides(30)
        for s in slides:
            s.script = "字" * 20
        md = pacing.render_markdown(pacing.audit(slides, 10.0, 165.0, 2))
        self.assertIn("平均每页只有不到", md)


if __name__ == "__main__":
    unittest.main(verbosity=2)
