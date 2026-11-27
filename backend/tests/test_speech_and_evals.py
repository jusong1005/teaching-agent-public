"""阶段 2 第二批：朗读稿（阶段⑤）、违规项进待复核、评测记分卡与模型裁判。

全部离线：模型用假客户端，语音合成用假合成器。
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_BACKEND = Path(__file__).resolve().parent.parent
for _path in (_BACKEND / "src", _BACKEND, _BACKEND / "tests"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import test_pipeline_integration as tpi  # noqa: E402
import test_tts  # noqa: E402
from lectio import contracts, evals, io as ta_io, prompts, tts  # noqa: E402
from lectio.cache import Cache  # noqa: E402
from lectio.config import RunConfig  # noqa: E402
from lectio.models import Slide  # noqa: E402
from lectio.pipeline import SPEECH_STAGE, run_pipeline, stage5_speech  # noqa: E402
from lectio.textutil import speech_symbols  # noqa: E402

FORMULA = "数据量=1024*768*24/8"
SPOKEN = "数据量等于一零二四乘以七六八再乘以二十四除以八"
SCRIPT = f"先看一个算式。[停顿]{FORMULA}，结果大约是二点二六兆字节。这就是不压缩的代价。"


class SpeechClient(tpi.FakeClient):
    """讲稿阶段总写出带算式的稿子；朗读稿阶段按 `mode` 返回不同质量的改写。"""

    def __init__(self, mode: str = "good") -> None:
        super().__init__()
        self.mode = mode

    def chat_text(self, model, prompt, **kw):
        if "播音稿编辑" in prompt:
            self._record(model, "speech", prompt)
            if self.mode == "fail":
                raise RuntimeError("模拟超时")
            if self.mode == "short":
                return "先看一个算式。[停顿]结果很大。"
            if self.mode == "stubborn" or (self.mode == "retry" and "上一次的输出不合格" not in prompt):
                return SCRIPT
            return SCRIPT.replace(FORMULA, SPOKEN)
        return super().chat_text(model, prompt, **kw)


def scripted(n: int = 2, script: str = SCRIPT) -> list[Slide]:
    return [Slide(index=i, raw_text="字" * 200, note="讲义", note_final="讲义",
                  script=script, script_clean=script.replace("[停顿]", ""))
            for i in range(1, n + 1)]


def cfg(**kw) -> RunConfig:
    return RunConfig(api_key="k", workers=1, **kw)


class TestSpeechSymbols(unittest.TestCase):
    def test_pause_marks_and_hyphens_are_fine(self):
        self.assertEqual(speech_symbols("先讲 MPEG-1。[停顿]再讲 CD-I，一共 3-5 个。"), [])

    def test_formula_is_caught(self):
        self.assertEqual(set(speech_symbols(FORMULA)), {"=", "*", "/"})

    def test_acronym_slash_is_a_term(self):
        self.assertEqual(speech_symbols("TCP/IP 协议和 I/O 设备"), [])
        self.assertEqual(speech_symbols("速度是 60km/h，码率 8Mb/s"), ["/", "/"])

    def test_fullwidth_brackets_are_fine(self):
        self.assertEqual(speech_symbols("数字媒体（Digital Media）是一种载体。"), [])
        self.assertEqual(set(speech_symbols("数字媒体(Digital Media)")), {"(", ")"})


class TestCheckSpeech(unittest.TestCase):
    def test_good_rewrite_passes(self):
        self.assertEqual(contracts.check_speech(SCRIPT.replace(FORMULA, SPOKEN), SCRIPT), [])

    def test_symbols_left(self):
        self.assertIn("符号", contracts.check_speech(SCRIPT, SCRIPT)[0])

    def test_lost_content(self):
        issues = contracts.check_speech("先看一个算式。[停顿]结果很大。", SCRIPT)
        self.assertTrue(any("字数" in i for i in issues))

    def test_digits_spelled_out_is_not_growth(self):
        """实测踩到的：按口播字数算，把 1024 念成「一零二四」会被判成扩写。"""
        original = "一幅图像的数据量=1024*768*24/8≈2.26MB。一分钟立体声=(44100*16)/8*2*60≈10MB。"
        spoken = ("一幅图像的数据量等于一零二四乘以七六八，再乘以二十四，除以八，约等于二点二六兆字节。"
                  "一分钟立体声等于四万四千一百乘以十六，除以八，乘以二，再乘以六十，约等于十兆字节。")
        self.assertEqual(contracts.check_speech(spoken, original), [])

    def test_pause_marks_can_be_stripped_cleanly(self):
        issues = contracts.check_speech(SCRIPT.replace(FORMULA, SPOKEN).replace("[停顿]", ""), SCRIPT)
        self.assertEqual(issues, [])


class TestStage5(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.work = Path(self._tmp.name)

    def test_clean_scripts_cost_nothing(self):
        client, slides = SpeechClient(), scripted(script="这一段没有任何符号。[停顿]直接念就行。")
        stage5_speech(slides, client, cfg(), None, verbose=False)
        self.assertEqual(client.calls, [])
        self.assertEqual([s.script_tts for s in slides], ["", ""])

    def test_formula_pages_get_speech_text(self):
        client, slides = SpeechClient(), scripted()
        stage5_speech(slides, client, cfg(), None, verbose=False)
        self.assertEqual(tpi.kinds(client), ["speech", "speech"])
        for s in slides:
            self.assertIn(SPOKEN, s.script_tts)
            self.assertEqual(speech_symbols(s.script_tts), [])
            self.assertNotIn("[停顿]", s.script_tts)
            self.assertIn(FORMULA, s.script, "讲稿本身不改，教师看到的还是原样")
            self.assertNotIn(SPEECH_STAGE, s.contract_issues)

    def test_violation_rewritten_once(self):
        client, slides = SpeechClient("retry"), scripted(1)
        stage5_speech(slides, client, cfg(), None, verbose=False)
        self.assertEqual(tpi.kinds(client), ["speech", "speech"])
        self.assertIn(SPOKEN, slides[0].script_tts)

    def test_stubborn_is_flagged(self):
        client, slides = SpeechClient("stubborn"), scripted(1)
        stage5_speech(slides, client, cfg(), None, verbose=False)
        self.assertEqual(len(client.calls), 2)
        self.assertIn("符号", slides[0].contract_issues[SPEECH_STAGE][0])
        self.assertEqual(slides[0].error, "")

    def test_rewrite_that_drops_content_is_not_used(self):
        client, slides = SpeechClient("short"), scripted(1)
        stage5_speech(slides, client, cfg(), None, verbose=False)
        self.assertEqual(slides[0].script_tts, "", "宁可念原稿")
        self.assertIn(SPEECH_STAGE, slides[0].contract_issues)

    def test_failure_keeps_script_and_is_not_retried(self):
        cache = Cache(self.work, title="t")
        client, slides = SpeechClient("fail"), scripted(1)
        stage5_speech(slides, client, cfg(), cache, verbose=False)
        self.assertEqual(slides[0].script_tts, "")
        self.assertIn("模拟超时", slides[0].error)

        again, second = scripted(1), SpeechClient()
        stage5_speech(again, second, cfg(), cache, verbose=False)
        self.assertEqual(second.calls, [], "失败页不自动重试")

    def test_cache_follows_the_script(self):
        cache = Cache(self.work, title="t")
        stage5_speech(scripted(), SpeechClient(), cfg(), cache, verbose=False)

        reload = Cache(self.work, title="t")
        reload.load(None)
        client, slides = SpeechClient(), scripted()
        stage5_speech(slides, client, cfg(), reload, verbose=False)
        self.assertEqual(client.calls, [], "讲稿没变：复用")
        self.assertIn(SPOKEN, slides[0].script_tts)

        changed = scripted()
        changed[0].script = SCRIPT + "再补一句，带一个比值 16/9。"
        client = SpeechClient()
        stage5_speech(changed, client, cfg(), reload, verbose=False)
        self.assertEqual(len(client.calls), 1, "只有改过讲稿的那一页重做")

    def test_only_pages(self):
        client, slides = SpeechClient(), scripted(3)
        stage5_speech(slides, client, cfg(only_pages={2}), None, verbose=False)
        self.assertEqual(len(client.calls), 1)
        self.assertEqual([bool(s.script_tts) for s in slides], [False, True, False])

    def test_switch_off(self):
        client, slides = SpeechClient(), tpi.make_slides(2)
        seconds = run_pipeline(slides, client, cfg(speech_normalize=False), None, verbose=False)
        self.assertNotIn(SPEECH_STAGE, seconds)

    def test_prompt_keeps_rules_before_content(self):
        text = prompts.PROMPT_TERM_NORMALIZE
        self.assertLess(text.index("不许做的事"), text.index("{script}"))
        self.assertIn(SPEECH_STAGE, prompts.STAGE_PROMPTS)


class TestSpeechTextReachesTts(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.out = Path(self._tmp.name)

    def test_tts_reads_speech_text(self):
        slides = scripted(1)
        slides[0].script_tts = SCRIPT.replace(FORMULA, SPOKEN)
        synth = test_tts._FakeSynth()
        tts.run_tts(slides, self.out, synth=synth, verbose=False)
        spoken = "".join(synth.calls)
        self.assertIn(SPOKEN, spoken)
        self.assertNotIn("*", spoken)

    def test_tts_falls_back_to_script(self):
        synth = test_tts._FakeSynth()
        tts.run_tts(scripted(1), self.out, synth=synth, verbose=False)
        self.assertIn("1024", "".join(synth.calls))

    def _write(self, slides):
        from lectio import pacing
        report = pacing.audit(slides, section_minutes=10, chars_per_min=244, level=3,
                              chapter_minutes=90)
        ta_io.write_scripts(slides, "t", self.out, report)

    def test_speech_file_roundtrip_and_staleness(self):
        slides = scripted(2)
        slides[0].script_tts = SCRIPT.replace(FORMULA, SPOKEN)
        slides[0].script_tts_src = prompts.fingerprint(slides[0].script)
        self._write(slides)

        loaded = ta_io.load_speech_texts(self.out)
        self.assertEqual(list(loaded), [1])
        page_file = self.out / "讲稿" / "page_001.md"
        self.assertEqual(loaded[1]["src"], prompts.fingerprint(page_file.read_text(encoding="utf-8")),
                         "指纹要和 --tts-only 读到的逐页讲稿对得上")
        self.assertIn(SPOKEN, (self.out / "讲稿" / "TTS稿.md").read_text(encoding="utf-8"))

        page_file.write_text("教师把这一页改了。", encoding="utf-8")
        self.assertNotEqual(loaded[1]["src"],
                            prompts.fingerprint(page_file.read_text(encoding="utf-8")))

    def test_speech_file_removed_when_nothing_to_store(self):
        slides = scripted(1)
        slides[0].script_tts, slides[0].script_tts_src = "x", "y"
        self._write(slides)
        self.assertTrue((self.out / "讲稿" / ta_io.SPEECH_TEXT_FILE).exists())
        self._write(scripted(1))
        self.assertFalse((self.out / "讲稿" / ta_io.SPEECH_TEXT_FILE).exists())
        self.assertEqual(ta_io.load_speech_texts(self.out), {})


# ---------------------------------------------------------------- 评测

def page(index: int, **kw) -> dict:
    base = {"index": index, "raw_text": "采样频率 44100 赫兹，量化 16 位。",
            "note": "采样频率为 44100 赫兹，量化位数 16 位。", "note_final": "",
            "script": "先说采样。[停顿]每秒采 44100 次。量化用 16 位。",
            "char_budget": 16, "error": "", "contract_issues": {}}
    base.update(kw)
    return base


class TestScore(unittest.TestCase):
    def test_clean_page(self):
        row = evals.page_metrics(page(1))
        self.assertTrue(row["in_budget"])
        self.assertFalse(row["position_script"] or row["meta_script"] or row["greeting"])
        self.assertEqual((row["raw_numbers"], row["kept_numbers"]), (2, 2))
        self.assertEqual(row["unsourced_numbers"], [])

    def test_position_and_meta_words(self):
        row = evals.page_metrics(page(1, script="这一页的讲义告诉我们，每秒采 44100 次。"))
        self.assertTrue(row["position_script"])
        self.assertTrue(row["meta_script"])

    def test_meta_word_from_source_is_content(self):
        row = evals.page_metrics(page(1, raw_text="PPT 是一种演示文稿", note="PPT 是演示文稿",
                                      script="PPT 是一种演示文稿。"))
        self.assertFalse(row["meta_script"])

    def test_unsourced_number(self):
        row = evals.page_metrics(page(1, script="每秒采 48000 次。"))
        self.assertEqual(row["unsourced_numbers"], ["48000"])

    def test_chinese_numerals_count_as_kept(self):
        """实测：同一份课件，模型这次把 1024 写成了「一千零二十四」，数字并没有丢。"""
        cases = {"1024": "一千零二十四", "768": "七百六十八", "2.26": "二点二六", "16": "十六",
                 "31752": "三万一千七百五十二", "2160": "两千一百六十", "3840": "三千八百四十",
                 "10005": "一万零五", "100": "一百", "24": "二十四", "80": "八十", "2020": "二零二零"}
        for digits, words in cases.items():
            self.assertIn(words, evals.cn_readings(digits), digits)
        row = evals.page_metrics(page(1, raw_text="一幅 1024×768、24 位的图像约 2.26MB",
                                      note="一幅一千零二十四乘七百六十八、二十四位的图像约二点二六兆字节",
                                      script="每个像素 24 位。"))
        self.assertEqual((row["raw_numbers"], row["kept_numbers"]), (4, 4))
        self.assertEqual(row["unsourced_numbers"], [])

    def test_section_numbers_are_not_content(self):
        row = evals.page_metrics(page(1, raw_text="1.1.4 数字媒体的关键技术\n1.2 压缩\n共 24 位"))
        self.assertEqual(row["raw_numbers"], 1)

    def test_budget_bands(self):
        self.assertTrue(evals.page_metrics(page(1, char_budget=8))["severe_over"])
        self.assertTrue(evals.page_metrics(page(1, char_budget=60))["under"])

    def test_long_sentences(self):
        row = evals.page_metrics(page(1, script="短句。" + "这是一个很长很长的句子" * 4 + "。"))
        self.assertEqual((row["sentences"], row["long_sentences"]), (2, 1))

    def test_speech_text_wins_over_script(self):
        raw = page(1, script="数据量=1024*768。")
        self.assertTrue(evals.page_metrics(raw)["speech_symbols"])
        self.assertFalse(evals.page_metrics(dict(raw, script_tts="数据量等于一零二四乘以七六八。"))["speech_symbols"])

    def test_scorecard(self):
        report = {
            "title": "课", "pages": [page(1), page(2, script="这一页讲采样。", char_budget=100),
                                     page(3, script="", error="超时")],
            "calls": [{"prompt_tokens": 1000, "completion_tokens": 200, "cached_tokens": 250,
                       "cost_cny": 0.01}],
            "pacing": {"total_seconds": 120},
        }
        card = evals.score(report, {"issue_count": 3, "pages_with_issues": 2})
        m = card["metrics"]
        self.assertEqual((m["pages"], m["script_pages"], m["failed_pages"]), (3, 2, 1))
        self.assertEqual(m["position_script_pages"], 1)
        self.assertEqual(m["budget_hit_rate"], 0.5)
        self.assertEqual(m["cache_hit_rate"], 0.25)
        self.assertEqual((m["quality_issues"], m["total_minutes"]), (3, 2.0))
        self.assertEqual(set(m) - set(evals.METRICS), set(), "每个指标都要登记方向和容差")

    def test_empty_report(self):
        m = evals.score({})["metrics"]
        self.assertEqual(m["pages"], 0)
        self.assertIsNone(m["budget_hit_rate"])


class TestCompare(unittest.TestCase):
    def card(self, **metrics):
        return {"metrics": metrics}

    def verdicts(self, now, before):
        return {r["key"]: r["verdict"] for r in evals.compare(self.card(**now), self.card(**before))}

    def test_directions(self):
        v = self.verdicts({"position_script_pages": 5, "budget_hit_rate": 0.9, "pages": 30},
                          {"position_script_pages": 1, "budget_hit_rate": 0.7, "pages": 28})
        self.assertEqual(v, {"position_script_pages": "worse", "budget_hit_rate": "better",
                             "pages": "info"})

    def test_tolerance_absorbs_noise(self):
        v = self.verdicts({"position_script_pages": 2, "budget_hit_rate": 0.66},
                          {"position_script_pages": 1, "budget_hit_rate": 0.70})
        self.assertEqual(set(v.values()), {"same"})

    def test_missing_side_is_info(self):
        rows = evals.compare(self.card(judge_faithful=4.5), self.card())
        self.assertEqual(rows[0]["verdict"], "info")
        self.assertEqual(evals.regressions(rows), [])


class TestJudge(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(evals.parse_judgement('好的：{"faithful": 4, "spoken": 5, "reason": "x"}'),
                         {"faithful": 4, "spoken": 5})
        for bad in ("", "没有 JSON", '{"faithful": 9, "spoken": 3}', '{"faithful": "高"}', "{坏的}"):
            self.assertIsNone(evals.parse_judgement(bad), bad)

    def test_sampling_is_stable_and_spread(self):
        pages = [page(i) for i in range(1, 29)] + [page(29, script="")]
        first = [p["index"] for p in evals.sample_pages(pages, 4)]
        self.assertEqual(first, [p["index"] for p in evals.sample_pages(pages, 4)])
        self.assertEqual(len(set(first)), 4)
        self.assertGreater(first[-1] - first[0], 14)
        self.assertEqual(len(evals.sample_pages(pages, 99)), 28, "没有讲稿的页不抽")
        self.assertEqual(evals.sample_pages(pages, 0), [])

    def test_median_of_three(self):
        answers = iter(['{"faithful": 5, "spoken": 2}', '{"faithful": 1, "spoken": 4}',
                        '{"faithful": 4, "spoken": 3}'])
        prompts_seen = []

        def ask(prompt):
            prompts_seen.append(prompt)
            return next(answers)

        result = evals.judge([page(7)], ask)
        self.assertEqual((result["faithful"], result["spoken"]), (4, 3))
        self.assertEqual(result["pages"][0]["votes"], 3)
        self.assertNotIn("[停顿]", prompts_seen[0])
        self.assertIn("44100", prompts_seen[0])

    def test_garbage_votes_are_dropped(self):
        answers = iter(["不知道", '{"faithful": 4, "spoken": 4}', "???", "x", "y", "z"])
        result = evals.judge([page(1), page(2)], lambda p: next(answers))
        self.assertEqual(result["pages"][0]["votes"], 1)
        self.assertEqual(result["pages"][1]["votes"], 0)
        self.assertEqual(result["faithful"], 4)

    def test_judge_prompt_rules_come_first(self):
        text = prompts.PROMPT_EVAL_JUDGE
        self.assertLess(text.index("只输出一个 JSON"), text.index("{raw_text}"))


class TestEvalCli(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.course = self.root / "output" / "课"
        self.course.mkdir(parents=True)
        self.cards = self.root / "cards"
        self.write([page(1), page(2)])

    def write(self, pages):
        (self.course / "report.json").write_text(
            json.dumps({"title": "课", "pages": pages}, ensure_ascii=False), encoding="utf-8")

    def run_cli(self, *extra):
        return evals.main([str(self.course), "--out", str(self.cards), "--quiet", *extra])

    def test_baseline_roundtrip(self):
        self.assertEqual(self.run_cli("--save-baseline"), 0)
        self.assertTrue((self.cards / "baseline.json").exists())
        self.assertEqual(self.run_cli("--baseline", "auto"), 0)

    def test_regression_exits_nonzero(self):
        self.run_cli("--save-baseline")
        bad = "这一页先说采样。每秒采 44100 次。"
        self.write([page(1, script=bad), page(2, script=bad), page(3, script=bad)])
        self.assertEqual(self.run_cli("--baseline", "auto"), evals.EXIT_REGRESSION)
        latest = sorted(self.cards.glob("2*.md"))[-1].read_text(encoding="utf-8")
        self.assertIn("**退步**", latest)
        self.assertIn("位置词", latest)

    def test_missing_inputs(self):
        self.assertEqual(self.run_cli("--baseline", "auto"), evals.EXIT_USAGE)
        self.assertEqual(evals.main([str(self.root / "没有"), "--quiet"]), evals.EXIT_USAGE)

    def test_default_dir_is_under_work(self):
        with mock.patch.object(evals.paths, "DEFAULT_WORK_DIR", self.root / ".work"):
            self.assertEqual(evals.eval_dir('第1章: a/b'), self.root / ".work" / "evals" / "第1章_ a_b")


if __name__ == "__main__":
    unittest.main()
