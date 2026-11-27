"""字幕的单元测试。

**不联网**：逐句时间是造出来的，测的是切短、时间轴拼接、格式输出这些纯逻辑。

运行：
    cd 代码
    python -m unittest backend.tests.test_subtitle -v
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parent.parent / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from lectio import subtitle as sub                                 # noqa: E402
from lectio import tts                                             # noqa: E402


# ================================================================ 切短

class TestSplitText(unittest.TestCase):
    def test_short_text_untouched(self):
        self.assertEqual(sub.split_text("短句。", 24), ["短句。"])

    def test_splits_at_punctuation(self):
        text = "感觉媒体诉诸感官，表示媒体负责编码构造，显示媒体完成信息的获取，存储媒体存放载体。"
        parts = sub.split_text(text, 24)
        self.assertGreater(len(parts), 1)
        for p in parts:
            self.assertLessEqual(len(p), 24, f"切完还超长：{p}")
        self.assertEqual("".join(parts), text, "切短不能丢字")

    def test_hard_split_when_no_punctuation(self):
        text = "字" * 60
        parts = sub.split_text(text, 24)
        self.assertEqual(len(parts), 3)
        self.assertTrue(all(len(p) <= 24 for p in parts))

    def test_prefers_later_punctuation_over_midword_cut(self):
        """宁可让一条字幕占两行，也不要在没有标点的地方把词劈开。

        实测踩过：`……完整链` | `条来概括。` 把「链条」劈成了两半。
        """
        text = "这门课的知识架构，可以用一条从基础到应用的完整链条来概括。"
        parts = sub.split_text(text, 24)
        self.assertEqual("".join(parts), text)
        self.assertTrue(parts[0].endswith(("，", "。")),
                        f"第一段该在标点处收尾：{parts}")

    def test_takes_earliest_punctuation_when_extending(self):
        """延长找标点时要取**最早**的，否则字幕会一路撑到上限。

        实测踩过：从后往前找，把一条字幕撑成 48 字 / 10.6 秒。
        """
        text = "数字媒体技术是计算机技术与通信技术融合的多学科交叉技术；再给出时间坐标，起步于二十世纪八十年代；"
        parts = sub.split_text(text, 24)
        self.assertTrue(parts[0].endswith("；"), f"该切在第一个分号：{parts}")
        self.assertLessEqual(len(parts[0]), 30, f"第一段不该被撑太长：{parts}")

    def test_cue_length_is_bounded_by_hard_cap(self):
        """保证：一条字幕最多 `max_chars × 2` 字（两行），不会无限长。

        整句都没有停顿点时才可能顶到这个上限（比如
        「紧接着，一九八五年，美国Commodore公司推出世界上第一台多媒体计算机系统Amiga。」
        45 字，内部逗号都在前半段，切哪儿都是劈词）—— 整句显示比劈开更合理。
        """
        text = "甲" * 10 + "；" + "乙" * 30 + "；" + "丙" * 30 + "。"
        parts = sub.split_text(text, 24)
        self.assertTrue(all(len(p) <= 48 for p in parts),
                        f"有超长段：{[len(p) for p in parts]}")
        self.assertEqual("".join(parts), text)

    def test_no_punctuation_at_all_falls_back_to_hard_cut(self):
        parts = sub.split_text("字" * 100, 24)
        self.assertTrue(all(len(p) <= 24 for p in parts))

    def test_punctuation_stays_with_previous_part(self):
        parts = sub.split_text("第一句话到这里结束，第二句话也到这里结束。", 12)
        self.assertTrue(parts[0].endswith("，") or parts[0].endswith("。"),
                        f"标点该跟在前一段：{parts}")

    def test_empty(self):
        self.assertEqual(sub.split_text("", 24), [])
        self.assertEqual(sub.split_text(None, 24), [])

    def test_multiline_toc_collapsed_to_single_line_cues_without_splitting_numbers(self):
        """目录/条目类无标点多行文本：不能把换行带进 SRT 竖着叠很多行，也不能把 03 劈成 0 与 3。"""
        text = "目录\n01\n雷锋简介\n02\n雷锋的生平事迹\n03\n雷锋精神的内涵\n04\n雷锋的经典语录"
        parts = sub.split_text(text, 24)
        self.assertGreater(len(parts), 1)
        for p in parts:
            self.assertNotIn("\n", p)
            self.assertNotIn("\r", p)
            self.assertLessEqual(len(p), 24)
        joined = " ".join(parts)
        for token in ("01", "02", "03", "04", "雷锋的生平事迹", "雷锋精神的内涵"):
            self.assertIn(token, joined)
        self.assertTrue(all(not p.endswith(" 0") for p in parts), f"编号被劈断：{parts}")

    def test_short_multiline_cue_flattened(self):
        cues = sub.split_cue(2, 0.0, 5.0, "目录\n01\n雷锋简介", max_chars=24)
        self.assertEqual(len(cues), 1)
        self.assertEqual(cues[0].text, "目录 01 雷锋简介")
        srt = sub.render_srt(cues)
        self.assertIn("目录 01 雷锋简介\n", srt)
        self.assertNotIn("目录\n01", srt)


class TestSplitCue(unittest.TestCase):
    def test_short_cue_kept_as_is(self):
        cues = sub.split_cue(3, 10.0, 12.0, "短句。")
        self.assertEqual(len(cues), 1)
        self.assertEqual(cues[0].start, 10.0)
        self.assertEqual(cues[0].end, 12.0)
        self.assertFalse(cues[0].split)

    def test_long_cue_split_and_duration_preserved(self):
        text = "感觉媒体诉诸感官，表示媒体负责编码构造，显示媒体完成信息的获取。"
        cues = sub.split_cue(5, 100.0, 112.0, text, max_chars=16)
        self.assertGreater(len(cues), 1)
        self.assertAlmostEqual(cues[0].start, 100.0, places=3)
        self.assertAlmostEqual(cues[-1].end, 112.0, places=3)
        self.assertTrue(all(c.split for c in cues))
        # 首尾相接，不留缝也不重叠
        for a, b in zip(cues, cues[1:]):
            self.assertAlmostEqual(a.end, b.start, places=3)

    def test_split_duration_is_proportional_to_chars(self):
        """长的段落该分到更多时间。"""
        text = "短句。" + "这是一段很长很长的话，" * 3
        cues = sub.split_cue(1, 0.0, 100.0, text, max_chars=14)
        spans = [c.seconds for c in cues]
        self.assertGreater(len(spans), 2)
        self.assertAlmostEqual(sum(spans), 100.0, places=1)


# ================================================================ 时间轴

def page(n: int, seconds: float, cues: list[tuple[float, float, str]]) -> dict:
    return {"page": n, "seconds": seconds,
            "cues": [{"start": a, "end": b, "text": t} for a, b, t in cues]}


class TestBuildCues(unittest.TestCase):
    def test_page_offsets_are_cumulative(self):
        pages = [page(1, 10.0, [(0.0, 4.0, "第一页第一句。")]),
                 page(2, 20.0, [(0.0, 5.0, "第二页第一句。")])]
        cues = sub.build_cues(pages)
        self.assertEqual(len(cues), 2)
        self.assertAlmostEqual(cues[0].start, 0.0, places=3)
        self.assertAlmostEqual(cues[1].start, 10.0, places=3, msg="第二页要加上第一页的 10 秒")
        self.assertEqual(cues[1].page, 2)

    def test_timeline_has_no_gaps_or_overlaps(self):
        pages = [page(i, 5.0, [(0.0, 2.0, "甲。"), (2.0, 5.0, "乙。")]) for i in (1, 2, 3)]
        cues = sub.build_cues(pages)
        for a, b in zip(cues, cues[1:]):
            self.assertGreaterEqual(b.start, a.end - 1e-6,
                                    f"{a.text}→{b.text} 重叠了")

    def test_overlapping_boundaries_are_flattened(self):
        """实测 edge-tts 相邻边界会重叠约 0.05 秒，必须压平。"""
        pages = [page(1, 10.0, [(0.0, 4.9, "前一句。"), (4.85, 9.0, "后一句。")])]
        cues = sub.build_cues(pages)
        self.assertGreaterEqual(cues[1].start, cues[0].end - 1e-6)

    def test_too_short_cue_is_padded(self):
        pages = [page(1, 10.0, [(0.0, 0.2, "嗯。")])]
        cues = sub.build_cues(pages)
        self.assertGreaterEqual(cues[0].seconds, sub.MIN_CUE_SECONDS)

    def test_long_sentence_gets_split(self):
        pages = [page(1, 20.0, [(0.0, 20.0, "这一句话特别长，" * 5)])]
        cues = sub.build_cues(pages)
        self.assertGreater(len(cues), 1)
        self.assertTrue(all(len(c.text) <= sub.MAX_CUE_CHARS for c in cues))

    def test_empty_cues_skipped(self):
        pages = [page(1, 10.0, []), page(2, 10.0, [(0.0, 3.0, "有内容。")])]
        cues = sub.build_cues(pages)
        self.assertEqual(len(cues), 1)
        self.assertEqual(cues[0].page, 2)
        self.assertAlmostEqual(cues[0].start, 10.0, places=3, msg="空页也要占时间轴")

    def test_missing_page_duration_does_not_crash(self):
        cues = sub.build_cues([{"page": 1, "cues": [{"start": 0, "end": 2, "text": "甲。"}]}])
        self.assertEqual(len(cues), 1)


# ================================================================ 格式

class TestFormats(unittest.TestCase):
    def test_srt_time_format(self):
        self.assertEqual(sub._srt_time(0), "00:00:00,000")
        self.assertEqual(sub._srt_time(3661.5), "01:01:01,500")

    def test_vtt_time_uses_dot(self):
        self.assertEqual(sub._vtt_time(1.25), "00:00:01.250")

    def test_render_srt_structure(self):
        cues = [sub.Cue(page=1, start=0.0, end=2.5, text="第一句。"),
                sub.Cue(page=1, start=2.5, end=5.0, text="第二句。")]
        out = sub.render_srt(cues)
        self.assertIn("1\n00:00:00,000 --> 00:00:02,500\n第一句。", out)
        self.assertIn("2\n00:00:02,500 --> 00:00:05,000\n第二句。", out)

    def test_render_srt_offset(self):
        """单页字幕要减掉该页在成片里的起始时间。"""
        cues = [sub.Cue(page=2, start=100.0, end=103.0, text="甲。")]
        out = sub.render_srt(cues, offset=100.0)
        self.assertIn("00:00:00,000 --> 00:00:03,000", out)

    def test_offset_never_goes_negative(self):
        cues = [sub.Cue(page=1, start=1.0, end=2.0, text="甲。")]
        out = sub.render_srt(cues, offset=5.0)
        self.assertIn("00:00:00,000", out)

    def test_render_vtt_header(self):
        out = sub.render_vtt([sub.Cue(page=1, start=0, end=1, text="甲。")])
        self.assertTrue(out.startswith("WEBVTT"))
        self.assertIn("00:00:00.000 --> 00:00:01.000", out)


class TestWriteSubtitles(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.out = Path(self._tmp.name)
        self.pages = [
            page(1, 10.0, [(0.0, 4.0, "第一页的话。")]),
            page(2, 20.0, [(0.0, 6.0, "第二页的话。")]),
        ]

    def tearDown(self):
        self._tmp.cleanup()

    def test_writes_all_formats(self):
        result = sub.write_subtitles(self.pages, self.out)
        for key in ("srt", "vtt", "cues_json"):
            self.assertTrue(Path(result[key]).exists(), f"{key} 没写出来")
        self.assertTrue((self.out / "subtitle" / "page_001.srt").exists())
        self.assertTrue((self.out / "subtitle" / "page_001.json").exists())
        self.assertEqual(result["count"], 2)

    def test_page_srt_is_relative_to_page(self):
        """单页字幕是页内相对时间 —— 它是给单页片段烧字幕用的。"""
        sub.write_subtitles(self.pages, self.out)
        text = (self.out / "subtitle" / "page_002.srt").read_text(encoding="utf-8")
        self.assertIn("00:00:00,000 --> 00:00:06,000", text)

    def test_all_srt_is_absolute(self):
        sub.write_subtitles(self.pages, self.out)
        text = (self.out / "subtitle" / "all.srt").read_text(encoding="utf-8")
        # 第二页从第 10 秒开始
        self.assertIn("00:00:10,000", text)

    def test_cues_json_shape(self):
        sub.write_subtitles(self.pages, self.out)
        data = json.loads((self.out / "subtitle" / "cues.json").read_text(encoding="utf-8"))
        self.assertEqual(data["count"], 2)
        self.assertEqual(data["items"][1]["page"], 2)
        self.assertIn("text", data["items"][0])

    def test_page_json_is_relative(self):
        sub.write_subtitles(self.pages, self.out)
        items = json.loads((self.out / "subtitle" / "page_002.json").read_text(encoding="utf-8"))
        self.assertAlmostEqual(items[0]["start"], 0.0, places=3)

    def test_markdown_mentions_both_time_bases(self):
        result = sub.write_subtitles(self.pages, self.out)
        md = sub.render_markdown(result, "第1章", self.pages)
        self.assertIn("字幕清单", md)
        self.assertIn("成片绝对时间", md)
        self.assertIn("页内相对时间", md)

    def test_no_cues_still_writes_files(self):
        """没有逐句时间时也要能跑（只是文件是空的）。"""
        result = sub.write_subtitles([page(1, 5.0, [])], self.out)
        self.assertEqual(result["count"], 0)
        self.assertTrue((self.out / "subtitle" / "all.srt").exists())


class TestCueFromFakeSynth(unittest.TestCase):
    """和 tts 的接口对齐：PageAudio 的 cues 要能直接喂进 build_cues。"""

    def test_page_audio_is_accepted(self):
        p = tts.PageAudio(page=1, seconds=4.0,
                          cues=[{"start": 0.0, "end": 2.0, "text": "甲。"},
                                {"start": 2.0, "end": 4.0, "text": "乙。"}])
        cues = sub.build_cues([p])
        self.assertEqual(len(cues), 2)
        self.assertEqual(cues[0].page, 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
