"""语速校准的单元测试（`speech_rate.py`）。

不联网、不真合成：用**假 mp3 文件 + 桩掉的时长读取**构造已知答案，
验证"实测语速"这套算法的三件事：

1. 分母要减掉停顿（`[停顿]` 合成成静音，不算念字时间）；
2. 字要用 `count_spoken_chars` 数（标点、标记不算）——与预算同一口径；
3. 声明值与实测值不一致时要给出**方向明确**的判定（偏慢 / 偏快），
   因为这两种偏差对应的修法完全相反。

运行：
    cd 代码
    python -m unittest backend.tests.test_speech_rate -v
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_SRC = Path(__file__).resolve().parent.parent / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from lectio import pacing, speech_rate  # noqa: E402


def build_course(root: Path, *, pages: int = 3, chars_per_page: int = 244, seconds_per_page: float = 60.0) -> Path:
    """造一门假的课：每页 `chars_per_page` 个字、音频正好 `seconds_per_page` 秒。"""
    course = root / "测试课"
    (course / "audio").mkdir(parents=True)
    (course / "讲稿").mkdir(parents=True)

    text = "测试" * (chars_per_page // 2)  # 每个汉字都算 1 个可讲字
    for index in range(1, pages + 1):
        (course / "讲稿" / f"page_{index:03d}.md").write_text(text, encoding="utf-8")
        (course / "audio" / f"page_{index:03d}.mp3").write_bytes(b"ID3fake")

    (course / "pacing.json").write_text(
        json.dumps({"chars_per_min": pacing.CHARS_PER_MIN, "pages": []}, ensure_ascii=False),
        encoding="utf-8",
    )
    return course


class TestCalibration(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def calibrate(self, course: Path, seconds: float):
        with mock.patch.object(speech_rate, "_read_mp3_seconds", return_value=(seconds, "stub")):
            return speech_rate.calibrate(course)

    def test_measures_rate_from_audio_seconds(self):
        """244 个字、念了 60 秒 → 244 字/分钟（没有停顿，原始与有效一致）。"""
        course = build_course(self.root, pages=3, chars_per_page=244, seconds_per_page=60.0)
        report = self.calibrate(course, 60.0)
        self.assertEqual(report.pages, 3)
        self.assertEqual(report.total_chars, 732)
        self.assertAlmostEqual(report.raw_rate, 244.0, places=1)
        self.assertAlmostEqual(report.effective_rate, 244.0, places=1)
        self.assertEqual(report.verdict, "consistent")

    def test_pause_seconds_removed_from_denominator(self):
        """带 `[停顿]` 的讲稿：音频里那段时间不算念字，有效语速应当更高。"""
        course = build_course(self.root, pages=1, chars_per_page=244, seconds_per_page=62.0)
        text = "测试" * 122 + " [停顿] "
        (course / "讲稿" / "page_001.md").write_text(text, encoding="utf-8")

        report = self.calibrate(course, 62.0)
        # 扣掉 0.5 秒停顿 → 244 字 / 61.5 秒 = 238.0 字/分钟
        self.assertAlmostEqual(report.raw_rate, 244 * 60 / 62, places=1)
        self.assertAlmostEqual(report.effective_rate, 244 * 60 / 61.5, places=1)
        self.assertGreater(report.effective_rate, report.raw_rate)
        self.assertAlmostEqual(report.total_pause_seconds, pacing.PAUSE_SECONDS, places=2)

    def test_declared_too_slow_is_flagged_with_direction(self):
        """声明 165（老口径）而实测 244 → 必须报"声明偏慢"，因为这会写成超长讲稿。"""
        course = build_course(self.root, pages=2, chars_per_page=244, seconds_per_page=60.0)
        (course / "pacing.json").write_text(json.dumps({"chars_per_min": 165.0}), encoding="utf-8")

        report = self.calibrate(course, 60.0)
        self.assertEqual(report.verdict, "declared-too-slow")
        self.assertFalse(report.as_dict()["declaredMatchesMeasured"])
        self.assertFalse(report.as_dict()["declaredIsStandard"])
        self.assertTrue(any("成片超时" in note for note in report.notes))

    def test_declared_too_fast_is_flagged_with_direction(self):
        course = build_course(self.root, pages=2, chars_per_page=200, seconds_per_page=60.0)
        (course / "pacing.json").write_text(json.dumps({"chars_per_min": 300.0}), encoding="utf-8")

        report = self.calibrate(course, 60.0)
        self.assertEqual(report.verdict, "declared-too-fast")
        self.assertTrue(any("装不满" in note for note in report.notes))

    def test_standard_is_single_source_of_truth(self):
        """现行标准值必须和 pacing 的默认值一致，否则界面与后端会各算一套。"""
        self.assertEqual(speech_rate.STANDARD_CHARS_PER_MIN, pacing.CHARS_PER_MIN)

    def test_no_audio_reports_honestly_instead_of_guessing(self):
        """只有讲稿没音频：如实说量不了，但仍要指出声明值是不是旧口径。"""
        course = self.root / "只有讲稿"
        (course / "讲稿").mkdir(parents=True)
        (course / "讲稿" / "page_001.md").write_text("测试" * 100, encoding="utf-8")
        (course / "pacing.json").write_text(json.dumps({"chars_per_min": 165.0}), encoding="utf-8")

        report = speech_rate.calibrate(course)
        self.assertEqual(report.verdict, "no-audio")
        self.assertEqual(report.pages, 0)
        self.assertEqual(report.effective_rate, 0.0)
        self.assertTrue(any("旧口径" in note for note in report.notes))
        # 不能瞎猜一个实测值出来
        self.assertIsNone(report.as_dict()["declaredMatchesMeasured"])

    def test_unreadable_audio_does_not_crash(self):
        course = build_course(self.root, pages=2)
        with mock.patch.object(speech_rate, "_read_mp3_seconds", return_value=(None, "unreadable")):
            report = speech_rate.calibrate(course)
        self.assertEqual(report.pages, 0)
        self.assertEqual(report.verdict, "no-audio")

    def test_empty_course_dir(self):
        empty = self.root / "空目录"
        empty.mkdir()
        report = speech_rate.calibrate(empty)
        self.assertEqual(report.verdict, "no-audio")
        self.assertIn("无从校准", report.notes[0])

    def test_calibrate_all_skips_non_courses(self):
        build_course(self.root, pages=1, chars_per_page=244, seconds_per_page=60.0)
        (self.root / "不是课").mkdir()
        with mock.patch.object(speech_rate, "_read_mp3_seconds", return_value=(60.0, "stub")):
            reports = speech_rate.calibrate_all(self.root)
        self.assertEqual(len(reports), 2)
        self.assertEqual({r.course for r in reports}, {"测试课", "不是课"})

    def test_report_is_json_serialisable(self):
        course = build_course(self.root, pages=1, chars_per_page=244, seconds_per_page=60.0)
        report = self.calibrate(course, 60.0)
        payload = json.dumps(report.as_dict(), ensure_ascii=False)
        self.assertIn('"effectiveRate"', payload)


if __name__ == "__main__":
    unittest.main(verbosity=2)
