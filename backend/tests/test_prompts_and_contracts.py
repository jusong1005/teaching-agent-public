"""阶段 2 第一批：提示词文件、占位符契约、版本指纹、输出规则与违规重写、前缀缓存。

不联网、不花钱。

盯的几件事：

1. 提示词改坏了（少占位符、花括号不配对）**加载时就报错**；
2. 每页不同的内容排在提示词**后面**，两页的提示词有足够长的公共前缀（才能命中前缀缓存）；
3. 输出违规 → 带着原因重写一次；重写稿更好才采用；仍违规的记在这一页上；
4. 缓存记得每页是哪版提示词生成的，改了提示词只提示、不自动重做；
5. 命中缓存的 token 数进账本，旧库能自动补列。

运行：
    cd 代码
    python -m unittest backend.tests.test_prompts_and_contracts -v
"""

from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest import mock

_BACKEND = Path(__file__).resolve().parent.parent
for _path in (_BACKEND / "src", _BACKEND, _BACKEND / "tests"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import test_pipeline_integration as tpi  # noqa: E402
from lectio import contracts, paths, prompts, store  # noqa: E402
from lectio.cache import Cache  # noqa: E402
from lectio.config import RunConfig  # noqa: E402
from lectio.llm import BudgetExceeded, _cached_tokens  # noqa: E402
from lectio.pipeline import generate_checked, run_pipeline  # noqa: E402


def common_prefix(a: str, b: str) -> int:
    n = 0
    for x, y in zip(a, b):
        if x != y:
            break
        n += 1
    return n


# ================================================================ 提示词文件

class TestPromptFiles(unittest.TestCase):
    def test_every_spec_has_a_file_and_matches_its_contract(self):
        for const, (name, fields) in prompts._SPECS.items():
            text = getattr(prompts, const)
            self.assertTrue(text.strip(), name)
            self.assertEqual(prompts.placeholders(text), set(fields), name)

    def test_no_stray_files(self):
        on_disk = {p.stem for p in prompts.PROMPT_DIR.glob("*.md")}
        self.assertEqual(on_disk, {name for name, _ in prompts._SPECS.values()})

    def override(self, name: str, text: str) -> str:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        (Path(tmp.name) / f"{name}.md").write_bytes(text.encode("utf-8"))
        patch = mock.patch.dict(os.environ, {prompts.OVERRIDE_ENV: tmp.name})
        patch.start()
        self.addCleanup(patch.stop)
        return tmp.name

    def test_missing_placeholder_fails_at_load(self):
        self.override("topic", "请给一句话主题")          # 忘了 {text}
        with self.assertRaises(prompts.PromptError) as ctx:
            prompts.load("topic", {"text"})
        self.assertIn("text", str(ctx.exception))

    def test_unknown_placeholder_fails_at_load(self):
        self.override("topic", "主题：{text}，风格：{style}")
        with self.assertRaises(prompts.PromptError) as ctx:
            prompts.load("topic", {"text"})
        self.assertIn("style", str(ctx.exception))

    def test_unbalanced_brace_fails_at_load(self):
        self.override("topic", "输出 JSON {\"a\": 1}，内容：{text}")
        with self.assertRaises(prompts.PromptError):
            prompts.load("topic", {"text"})

    def test_override_dir_wins(self):
        self.override("topic", "实验版：{text}")
        self.assertEqual(prompts.load("topic", {"text"}), "实验版：{text}")

    def test_crlf_does_not_change_the_fingerprint(self):
        self.override("topic", "第一行\r\n第二行：{text}")
        self.assertEqual(prompts.load("topic", {"text"}), "第一行\n第二行：{text}")

    def test_fingerprint_changes_with_one_character(self):
        self.assertNotEqual(prompts.fingerprint("甲乙"), prompts.fingerprint("甲丙"))
        self.assertEqual(len(prompts.fingerprint("甲")), 12)
        # 两段文字的边界不能被抹平
        self.assertNotEqual(prompts.fingerprint("ab", "c"), prompts.fingerprint("a", "bc"))

    def test_stage_versions_exist_for_every_generation_stage(self):
        for stage in ("stage1_notes", "stage2_topics", "stage3_coherence", "stage4_scripts"):
            self.assertEqual(len(prompts.stage_version(stage)), 12, stage)
        self.assertEqual(prompts.stage_version("tts"), "")


class TestPrefixCacheLayout(unittest.TestCase):
    """固定规则在前、每页内容在后：两页的提示词要有很长的公共前缀。"""

    def test_script_prompts_share_the_rules(self):
        a = prompts.build_script_prompt("讲义甲" * 50, "原文甲", section="1.1", page=3, char_budget=300)
        b = prompts.build_script_prompt("讲义乙" * 80, "原文乙", section="2.3", page=17, char_budget=820)
        shared = common_prefix(a, b)
        self.assertGreater(shared, 900, "讲稿提示词的规则部分应当整段落在公共前缀里")
        self.assertIn("只输出讲稿正文", a[:shared], "所有规则都要排在每页内容之前")

    def test_coherence_prompts_share_the_rules(self):
        a = prompts.PROMPT_COHERENCE.format(prev_topic="甲", current_note="讲义一", next_topic="乙")
        b = prompts.PROMPT_COHERENCE.format(prev_topic="丙", current_note="讲义二", next_topic="丁")
        self.assertGreater(common_prefix(a, b), 350)

    def test_compress_and_expand_share_the_rules(self):
        a = prompts.build_compress_prompt("稿子一", 300)
        b = prompts.build_compress_prompt("稿子二", 500)
        self.assertIn("只输出压缩后的讲稿正文", a[:common_prefix(a, b)])
        a = prompts.build_expand_prompt("稿子一", "讲义一", "原文一", 300)
        b = prompts.build_expand_prompt("另一份稿子", "讲义二", "原文二", 900)
        self.assertIn("只输出扩写后的讲稿正文", a[:common_prefix(a, b)])

    def test_slide_prompts_share_the_rules(self):
        a, b = prompts.build_slide_prompt("原文一"), prompts.build_slide_prompt("完全不同的原文二")
        self.assertGreater(common_prefix(a, b), 600)


# ================================================================ 输出规则

class TestContracts(unittest.TestCase):
    def test_transition_position_words(self):
        issues = contracts.check_transitions("开头：前一页讲了定义，这一页来看分类\n结尾：无")
        self.assertEqual(len(issues), 1)
        self.assertIn("前一页", issues[0])
        self.assertIn("这一页", issues[0])

    def test_transition_clean_text_passes(self):
        self.assertEqual(contracts.check_transitions("开头：在明确了媒体的定义之后\n结尾：这就引出了压缩的问题。"), [])
        self.assertEqual(contracts.parse_transitions("开头：无\n结尾：无"), ("", ""))

    def test_transition_format_and_length(self):
        self.assertIn("格式", contracts.check_transitions("在明确了媒体的定义之后，数字媒体……")[0])
        self.assertIn("太长", contracts.check_transitions("开头：" + "长" * 80 + "\n结尾：无")[0])
        self.assertIn("一句", contracts.check_transitions("开头：先说定义。再说分类。\n结尾：无")[0])

    def test_body_is_kept_verbatim(self):
        """正文由程序拼回去：模型只写过渡句，不合规的那一句丢掉。"""
        note = "数字媒体以二进制形式记录信息。\n\n- 要点一\n- 要点二"
        head, tail = contracts.usable_transitions("开头：在明确了定义之后\n结尾：下一页讲分类")
        self.assertEqual((head, tail), ("在明确了定义之后", ""))
        out = contracts.compose_transitions(note, head, tail)
        self.assertEqual(out, "在明确了定义之后\n\n" + note)
        self.assertEqual(contracts.compose_transitions(note, *contracts.usable_transitions("乱写一通")), note)

    def test_split_sentences_round_trip(self):
        text = "先给结论。[停顿]再给证据！还有呢？\n最后一句没有标点"
        parts = contracts.split_sentences(text)
        self.assertEqual("".join(parts), text)
        self.assertEqual(len(parts), 4)
        self.assertTrue(parts[0].endswith("[停顿]"))

    def test_parse_script_check(self):
        self.assertEqual(contracts.parse_script_check('{"delete": [{"no": 2, "why": "扯远"}, {"no": 9}]}', 3), {2: "扯远"})
        self.assertEqual(contracts.parse_script_check("没有问题", 3), {})
        self.assertEqual(contracts.parse_script_check('{"delete": [{"no": 1, "why": "瞎编"}]}', 3), {1: "扯远"})

    def test_topic(self):
        self.assertEqual(contracts.check_topic("数字媒体的定义与六大特点"), [])
        self.assertTrue(contracts.check_topic("第一行\n第二行"))
        self.assertTrue(contracts.check_topic("字" * 80))

    def test_script_meta_words_only_when_not_in_source(self):
        text = "讲义指出，数字媒体以二进制记录信息。"
        self.assertTrue(contracts.check_script(text, source="数字媒体以二进制记录信息"))
        # 一门讲多媒体的课，正文本来就在讲 PPT
        self.assertEqual(contracts.check_script("PPT 是常见的演示文稿格式。", source="常见格式：PPT、PDF"), [])

    def test_script_pauses_and_markdown(self):
        self.assertTrue(contracts.check_script("甲。[停顿]乙。[停顿]丙。[停顿]丁。", max_pauses=2))
        self.assertEqual(contracts.check_script("甲。[停顿]乙。[停顿]丙。", max_pauses=2), [])
        self.assertEqual(
            contracts.cap_pauses("甲。[停顿]乙。[停顿]丙。[停顿]丁。[停顿]戊。", max_pauses=2),
            "甲。[停顿]乙。[停顿]丙。丁。戊。",
        )
        self.assertEqual(contracts.cap_pauses("甲。[停顿]乙。", max_pauses=2), "甲。[停顿]乙。")
        self.assertTrue(contracts.check_script("# 标题\n正文"))
        self.assertTrue(contracts.check_script("- 要点一\n- 要点二"))

    def test_script_defensive_and_rephrase_bloat(self):
        # 防御性打补丁与空泛升华套话会被拦下
        bad = "这里有一点要特别说清楚：大模型不是凭空冒出来的。把这一点想明白才能把握全局。"
        issues = contracts.check_script(bad, source="大模型属于连接主义流派。")
        self.assertTrue(any("防御性" in m for m in issues))
        # 单页频繁「说白了/换句话说」同义打补丁会被拦下
        bloat = "说白了就是按位权展开。换句话说就是每一位乘权重再相加。"
        issues2 = contracts.check_script(bloat, source="任意进制数按位权展开。")
        self.assertTrue(any("同义复述" in m for m in issues2))
        # 正面直述的精简讲稿应零告警通过
        clean = "大模型延续的是连接主义的神经网络路线，也是这一流派在认知智能阶段的最新成果。"
        self.assertEqual(contracts.check_script(clean, source="大模型属于连接主义。"), [])

    def test_feedback_goes_after_and_quotes_the_violation(self):
        tail = contracts.feedback(["出现了「前一页」"], "前一页讲了定义。")
        self.assertTrue(tail.startswith("\n\n"))
        self.assertIn("出现了「前一页」", tail)
        self.assertIn("前一页讲了定义。", tail)

    def test_within_budget(self):
        text = "字" * 100
        self.assertTrue(contracts.within_budget(text, 100, 0.85, 1.1))
        self.assertFalse(contracts.within_budget(text, 200, 0.85, 1.1))
        self.assertTrue(contracts.within_budget(text, 0, 0.85, 1.1))


class TestGenerateChecked(unittest.TestCase):
    def check(self, text):
        return ["有坏词"] if "坏" in text else []

    def test_clean_output_is_one_call(self):
        calls = []
        text, issues = generate_checked(lambda p: calls.append(p) or "好稿", "提示词", self.check)
        self.assertEqual((text, issues, len(calls)), ("好稿", [], 1))

    def test_violation_triggers_one_rewrite_with_the_reason(self):
        calls = []

        def call(prompt):
            calls.append(prompt)
            return "坏稿" if len(calls) == 1 else "好稿"

        text, issues = generate_checked(call, "提示词", self.check)
        self.assertEqual((text, issues), ("好稿", []))
        self.assertEqual(len(calls), 2)
        self.assertTrue(calls[1].startswith("提示词"), "违规原因要接在原提示词后面，不破坏前缀")
        self.assertIn("有坏词", calls[1])
        self.assertIn("坏稿", calls[1])

    def test_only_one_rewrite_and_first_draft_kept_if_no_better(self):
        calls = []
        text, issues = generate_checked(lambda p: calls.append(p) or "坏稿", "提示词", self.check)
        self.assertEqual((text, issues, len(calls)), ("坏稿", ["有坏词"], 2))

    def test_rewrite_must_also_pass_accept(self):
        seq = iter(["坏稿", "好稿但太长"])
        text, issues = generate_checked(lambda p: next(seq), "提示词", self.check,
                                        accept=lambda t: len(t) <= 2)
        self.assertEqual((text, issues), ("坏稿", ["有坏词"]))

    def test_retry_can_be_turned_off(self):
        calls = []
        text, issues = generate_checked(lambda p: calls.append(p) or "坏稿", "提示词", self.check,
                                        retry=False)
        self.assertEqual((len(calls), issues), (1, ["有坏词"]))

    def test_rewrite_failure_keeps_the_first_draft(self):
        seq = iter(["坏稿"])

        def call(prompt):
            try:
                return next(seq)
            except StopIteration:
                raise TimeoutError("超时") from None

        self.assertEqual(generate_checked(call, "提示词", self.check), ("坏稿", ["有坏词"]))

    def test_budget_exceeded_is_not_swallowed(self):
        seq = iter(["坏稿"])

        def call(prompt):
            try:
                return next(seq)
            except StopIteration:
                raise BudgetExceeded("到顶") from None

        with self.assertRaises(BudgetExceeded):
            generate_checked(call, "提示词", self.check)


# ================================================================ 接进流水线

class SloppyCoherence(tpi.FakeClient):
    """衔接阶段第一稿总写「前一页」；`stubborn` 时重写了还这么写。"""

    def __init__(self, stubborn: bool = False) -> None:
        super().__init__()
        self.stubborn = stubborn

    def chat_text(self, model, prompt, **kw):
        if "衔接优化" in prompt and "口播讲稿" not in prompt:
            self._record(model, "coherence", prompt)
            if "上一次的输出不合格" in prompt and not self.stubborn:
                return "开头：在明确了基本概念之后，接着看分类。\n结尾：无"
            return "开头：前一页讲了概念，这一页看分类。\n结尾：无"
        return super().chat_text(model, prompt, **kw)


class TestContractsInPipeline(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.work = Path(self._tmp.name)

    def slides(self, n=3):
        return [tpi.Slide(index=i, raw_text="字" * 200) for i in range(1, n + 1)]

    def test_violation_is_rewritten(self):
        client, slides = SloppyCoherence(), self.slides()
        run_pipeline(slides, client, RunConfig(api_key="k", workers=1), None, verbose=False)
        self.assertEqual(tpi.kinds(client).count("coherence"), 6, "每页一稿 + 一次重写")
        for s in slides:
            self.assertNotIn("前一页", s.note_final)
            self.assertEqual(s.contract_issues, {})

    def test_stubborn_violation_is_flagged_not_failed(self):
        client, slides = SloppyCoherence(stubborn=True), self.slides()
        cache = Cache(self.work, title="t")
        run_pipeline(slides, client, RunConfig(api_key="k", workers=1), cache, verbose=False)
        self.assertEqual(tpi.kinds(client).count("coherence"), 6, "只重写一次，不会一直重试")
        for s in slides:
            self.assertIn("前一页", s.contract_issues["stage3_coherence"][0])
            self.assertEqual(s.error, "", "不合输出规则不是失败")
            self.assertTrue(s.script, "后面的阶段照常做")

        # 记在缓存里，下次全部命中缓存时这条线索还在
        cache.save()
        again = Cache(self.work, title="t")
        again.load(None)
        fresh, second = self.slides(), tpi.FakeClient()
        run_pipeline(fresh, second, RunConfig(api_key="k", workers=1), again, verbose=False)
        self.assertEqual(second.calls, [])
        self.assertIn("stage3_coherence", fresh[0].contract_issues)

    def test_retry_off_means_no_extra_calls(self):
        client, slides = SloppyCoherence(), self.slides()
        run_pipeline(slides, client, RunConfig(api_key="k", workers=1, contract_retry=False),
                     None, verbose=False)
        self.assertEqual(tpi.kinds(client).count("coherence"), 3)
        self.assertIn("stage3_coherence", slides[0].contract_issues)


class TestPromptVersionsInCache(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.work = Path(self._tmp.name)

    def current(self):
        return {stage: prompts.stage_version(stage) for stage in prompts.STAGE_PROMPTS}

    def test_pages_remember_which_prompt_made_them(self):
        cache = Cache(self.work, title="t")
        slides = [tpi.Slide(index=i, raw_text="字" * 200) for i in (1, 2)]
        run_pipeline(slides, tpi.FakeClient(), RunConfig(api_key="k", workers=1), cache, verbose=False)
        versions = cache.get_page(1)["prompt_versions"]
        self.assertEqual(versions["stage3_coherence"], prompts.stage_version("stage3_coherence"))
        self.assertEqual(set(versions), {"stage1_notes", "stage2_topics", "stage3_coherence", "stage4_scripts"})
        self.assertEqual(cache.stale_prompt_pages(self.current()), {})

    def test_changed_prompt_is_reported_per_stage(self):
        cache = Cache(self.work, title="t")
        slides = [tpi.Slide(index=i, raw_text="字" * 200) for i in (1, 2, 3)]
        run_pipeline(slides, tpi.FakeClient(), RunConfig(api_key="k", workers=1), cache, verbose=False)
        newer = dict(self.current(), stage3_coherence="ffffffffffff")
        self.assertEqual(cache.stale_prompt_pages(newer), {"stage3_coherence": [1, 2, 3]})

    def test_pages_without_a_record_are_not_called_stale(self):
        cache = Cache(self.work, title="t")
        cache.put_page(tpi.Slide(index=1, note="旧稿"))
        self.assertEqual(cache.stale_prompt_pages(self.current()), {})


# ================================================================ 前缀缓存进账本

class TestCachedTokens(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        patch = mock.patch.object(paths, "STATE_DIR", Path(self._tmp.name) / ".state")
        patch.start()
        self.addCleanup(patch.stop)

    def test_field_names_of_different_providers(self):
        self.assertEqual(_cached_tokens({"prompt_cache_hit_tokens": 640}), 640)
        self.assertEqual(_cached_tokens({"prompt_tokens_details": {"cached_tokens": 512}}), 512)
        self.assertIsNone(_cached_tokens({"prompt_tokens": 100}))
        self.assertEqual(_cached_tokens({"prompt_cache_hit_tokens": 0}), 0)

    def test_ledger_adds_them_up(self):
        for hit in (600, 400, 0):
            store.record_call({"model": "m", "ok": True, "prompt_tokens": 1000,
                               "cached_tokens": hit}, run_id="r", course="课")
        self.assertEqual(store.run_usage("r")["cachedTokens"], 1000)

    def test_old_database_gets_the_new_column(self):
        target = store.db_path()
        target.parent.mkdir(parents=True)
        with closing(sqlite3.connect(target)) as conn, conn:
            conn.executescript(store.SCHEMA.replace(
                "    error             TEXT    NOT NULL DEFAULT ''\n",
                "    error             TEXT    NOT NULL DEFAULT ''\n"))
            conn.execute("INSERT INTO llm_calls(at, run_id, model, ok) VALUES(1, 'old', 'm', 1)")
        store.record_call({"model": "m", "ok": True, "cached_tokens": 7}, run_id="new")
        self.assertEqual(store.run_usage("old")["cachedTokens"], 0)
        self.assertEqual(store.run_usage("new")["cachedTokens"], 7)


if __name__ == "__main__":
    unittest.main(verbosity=2)
