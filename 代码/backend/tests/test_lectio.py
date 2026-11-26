"""Lectio 后端的单元测试。

只测**纯逻辑**，不测网络与 COM —— 那些需要真实环境，属于集成测试。

运行：
    cd 代码
    python -m unittest discover -s backend/tests -v
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

# 让测试能直接 import lectio（不依赖 pip install -e）
_SRC = Path(__file__).resolve().parent.parent / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from lectio.cache import (                                        # noqa: E402
    Cache,
    fingerprint_changed,
    source_fingerprint,
)
from lectio.config import RunConfig, VISION_REQUIRED_CHARS        # noqa: E402
from lectio.llm import (                                          # noqa: E402
    MAX_TOKEN_CEILING,
    ApiError,
    LLMClient,
    escalate_budget,
    _reasoning_tokens,
)
from lectio.models import RunReport, Slide                        # noqa: E402
from lectio.ppt import _iter_shapes, _shape_text, com_path         # noqa: E402
from lectio.prompts import build_slide_prompt                     # noqa: E402
from lectio.quality import (                                      # noqa: E402
    SKIP_NO_SOURCE,
    SKIP_NOTE_EQUALS_SOURCE,
    Issue,
    QualityReport,
    is_checkable,
    normalize_kind,
    parse_issues,
    render_markdown,
    skip_reason,
)
from lectio.textutil import (                                     # noqa: E402
    clean_note,
    clean_script,
    needs_speech_normalize,
    normalize_pause_marks,
    parse_page_spec,
    strip_script_labels,
)


# ================================================================ 形状遍历

class _FakeShape:
    """模拟 python-pptx 的形状，够用来测递归与取字。"""

    def __init__(self, text="", shape_type=None, children=None, table=None):
        self._text = text
        self.shape_type = shape_type
        self.shapes = children if children is not None else []
        self.has_text_frame = bool(text)
        self.has_table = table is not None
        if table is not None:
            self.table = _FakeTable(table)

    @property
    def text_frame(self):
        return _FakeTextFrame(self._text)


class _FakeTextFrame:
    def __init__(self, text):
        self.text = text


class _FakeTable:
    def __init__(self, rows):
        self.rows = [_FakeRow(r) for r in rows]


class _FakeRow:
    def __init__(self, cells):
        self.cells = [_FakeCell(c) for c in cells]


class _FakeCell:
    def __init__(self, text):
        self.text = text


GROUP = 6   # MSO_SHAPE_TYPE.GROUP


class TestIterShapes(unittest.TestCase):
    """组合对象必须递归展开。

    实测第1章 28 页有 109 个组合对象，其中 4 页的文字藏在组里（合计 125 字）。
    最严重的 p13：只遍历顶层得 53 字（被判为"图多字少"要调视觉模型），
    递归后得 141 字（文字充足，省掉一次图片上传）。
    """

    def test_flat_shapes_pass_through(self):
        shapes = [_FakeShape("甲"), _FakeShape("乙")]
        self.assertEqual([s.text_frame.text for s in _iter_shapes(shapes)], ["甲", "乙"])

    def test_group_is_expanded(self):
        inner = [_FakeShape("组内一"), _FakeShape("组内二")]
        shapes = [_FakeShape("顶层"), _FakeShape(shape_type=GROUP, children=inner)]
        got = [s.text_frame.text for s in _iter_shapes(shapes)]
        self.assertEqual(got, ["顶层", "组内一", "组内二"])

    def test_nested_groups(self):
        deep = [_FakeShape("最内层")]
        mid = [_FakeShape(shape_type=GROUP, children=deep), _FakeShape("中层")]
        shapes = [_FakeShape(shape_type=GROUP, children=mid)]
        got = [s.text_frame.text for s in _iter_shapes(shapes)]
        self.assertEqual(got, ["最内层", "中层"])

    def test_depth_limit_prevents_infinite_recursion(self):
        """畸形文件可能有自引用，深度上限是保险。"""
        node = _FakeShape(shape_type=GROUP)
        node.shapes = [node]              # 自引用
        list(_iter_shapes([node], max_depth=3))   # 不应挂死

    def test_empty_group(self):
        shapes = [_FakeShape(shape_type=GROUP, children=[])]
        self.assertEqual(list(_iter_shapes(shapes)), [])


class TestShapeText(unittest.TestCase):
    def test_text_frame(self):
        self.assertEqual(_shape_text(_FakeShape("一段文字")), ["一段文字"])

    def test_table_rows_joined(self):
        s = _FakeShape(table=[["a", "b"], ["c", "d"]])
        self.assertEqual(_shape_text(s), ["a | b", "c | d"])

    def test_blank_cells_skipped(self):
        s = _FakeShape(table=[["", ""], ["x", "y"]])
        self.assertEqual(_shape_text(s), ["x | y"])

    def test_shape_without_text(self):
        self.assertEqual(_shape_text(_FakeShape()), [])


class TestComPath(unittest.TestCase):
    """传给 COM 的路径必须绝对且用反斜杠。

    实测：`Slide.Export` 传正斜杠路径会失败，报
    「PowerPoint 无法将 ^0 保存到 ^1」。
    Path.resolve() 在 Windows 上会把正斜杠转成反斜杠，所以够用。
    """

    def test_returns_absolute(self):
        self.assertTrue(Path(com_path("a/b.png")).is_absolute())

    def test_forward_slashes_become_backslashes(self):
        got = com_path("output/sub/a.png")
        self.assertNotIn("/", got)

    def test_already_absolute_unchanged_in_substance(self):
        p = Path.cwd() / "x.png"
        self.assertEqual(Path(com_path(p)), p.resolve())


# ================================================================ 文本清洗

class TestCleanNote(unittest.TestCase):
    def test_strips_markdown_headings(self):
        self.assertEqual(clean_note("## 标题\n正文"), "标题\n正文")

    def test_strips_list_markers(self):
        self.assertEqual(clean_note("- 第一点\n- 第二点"), "第一点\n第二点")

    def test_strips_bold(self):
        self.assertEqual(clean_note("这是**重点**内容"), "这是重点内容")

    def test_strips_code_fence(self):
        self.assertEqual(clean_note("```\n正文\n```"), "正文")

    def test_removes_forbidden_opening(self):
        # 提示词明确要求不能出现「大家好」这类开场白
        self.assertEqual(clean_note("大家好，我们开始上课。\n正文内容"), "正文内容")

    def test_collapses_blank_lines(self):
        self.assertEqual(clean_note("甲\n\n\n\n乙"), "甲\n\n乙")

    def test_keeps_plain_text(self):
        text = "数字媒体技术始于20世纪80年代。"
        self.assertEqual(clean_note(text), text)

    def test_handles_empty(self):
        self.assertEqual(clean_note(""), "")
        self.assertEqual(clean_note(None), "")       # type: ignore[arg-type]


class TestCleanScript(unittest.TestCase):
    """讲稿清洗：统一停顿标记、删掉页码标签、剥标记送 TTS。"""

    def test_unifies_pause_marks(self):
        self.assertEqual(normalize_pause_marks("[PAUSE]先讲结论。"),
                         "[停顿]先讲结论。")
        self.assertEqual(normalize_pause_marks("（停顿）先讲结论。"),
                         "[停顿]先讲结论。")
        self.assertEqual(normalize_pause_marks("【pause】先讲结论。"),
                         "[停顿]先讲结论。")

    def test_collapses_duplicate_pause_marks(self):
        self.assertEqual(normalize_pause_marks("[停顿][停顿]先讲结论。"),
                         "[停顿]先讲结论。")

    def test_drops_label_only_lines(self):
        self.assertEqual(strip_script_labels("[Slide 3 - 媒体的定义]\n正文内容"),
                         "正文内容")
        self.assertEqual(strip_script_labels("第 3 页：\n正文内容"), "正文内容")

    def test_strips_label_prefix(self):
        self.assertEqual(strip_script_labels("第 3 页：正文内容"), "正文内容")

    def test_keeps_sentences_that_merely_start_with_a_number(self):
        """「10 页的内容可以压缩成一张图」是正文，不是页码标签。"""
        text = "10 页的内容可以压缩成一张图。"
        self.assertEqual(strip_script_labels(text), text)

    def test_clean_script_does_everything(self):
        raw = "## [Slide 1 - 开场]\n[PAUSE]数字媒体技术以二进制记录信息。[停顿]\n- 它融合了计算机与通信技术。"
        out = clean_script(raw)
        self.assertNotIn("##", out)
        self.assertNotIn("Slide", out)
        self.assertNotIn("[PAUSE]", out)
        self.assertNotIn("[停顿]", out)
        self.assertIn("数字媒体技术以二进制记录信息。", out)

    def test_clean_script_handles_empty(self):
        self.assertEqual(clean_script(""), "")


class TestLLMClient(unittest.TestCase):
    """推理模型的两个坑：思考 token 挤空正文、空正文被静默当成结果。

    用假的 urlopen，不联网。重点验证「空正文自动加预算重试」这条路。
    """

    def setUp(self):
        self.sent: list[dict] = []

    def _client(self, responses: list[dict], **kw) -> LLMClient:
        """responses 按顺序回给每一次请求。"""
        import contextlib
        import io
        import json as _json
        from unittest import mock

        queue = list(responses)

        class _Resp:
            def __init__(self, payload):
                self._body = _json.dumps(payload).encode("utf-8")

            def read(self):
                return self._body

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def fake_urlopen(req, timeout=None):
            self.sent.append(_json.loads(req.data.decode("utf-8")))
            if not queue:
                raise AssertionError("请求次数超出预期")
            return _Resp(queue.pop(0))

        patcher = mock.patch("lectio.llm.urllib.request.urlopen", fake_urlopen)
        patcher.start()
        self.addCleanup(patcher.stop)
        # 静音「[空正文] …重试」那行提示
        err = contextlib.redirect_stderr(io.StringIO())
        err.__enter__()
        self.addCleanup(err.__exit__, None, None, None)
        return LLMClient("fake-key", "https://example.invalid/v1", **kw)

    @staticmethod
    def _reply(content: str, reasoning: int | None = None) -> dict:
        usage = {"prompt_tokens": 10, "completion_tokens": 5}
        if reasoning is not None:
            usage["completion_tokens_details"] = {"reasoning_tokens": reasoning}
        return {"choices": [{"message": {"content": content, "role": "assistant"}}],
                "usage": usage}

    # ---- 参数组装

    def test_reasoning_effort_is_sent(self):
        client = self._client([self._reply("好")], reasoning_effort="low")
        client.chat_text("m", "p")
        self.assertEqual(self.sent[0]["reasoning_effort"], "low")

    def test_no_reasoning_effort_key_by_default(self):
        client = self._client([self._reply("好")])
        client.chat_text("m", "p")
        self.assertNotIn("reasoning_effort", self.sent[0])

    def test_max_tokens_floor_lifts_small_requests(self):
        """阶段② 只要 200 token，推理模型会被思考吃光 —— 下限要能顶上去。"""
        client = self._client([self._reply("主题")], max_tokens_floor=4000)
        client.chat_text("m", "p", max_tokens=200)
        self.assertEqual(self.sent[0]["max_tokens"], 4000)

    def test_max_tokens_floor_does_not_lower_big_requests(self):
        client = self._client([self._reply("正文")], max_tokens_floor=1000)
        client.chat_text("m", "p", max_tokens=4096)
        self.assertEqual(self.sent[0]["max_tokens"], 4096)

    # ---- 空正文兜底

    def test_empty_content_escalates_budget_and_retries(self):
        client = self._client([self._reply(""), self._reply("这次有正文了")])
        text = client.chat_text("m", "p", max_tokens=200)

        self.assertEqual(text, "这次有正文了")
        self.assertEqual(len(self.sent), 2)
        self.assertEqual(self.sent[0]["max_tokens"], 200)
        self.assertEqual(self.sent[1]["max_tokens"], 400)      # 翻倍

    def test_empty_content_gives_up_and_raises(self):
        """一直空就一直翻倍，翻到头要明确报错，不能静默返回空字符串。"""
        client = self._client([self._reply("")] * 8)
        with self.assertRaises(ApiError) as ctx:
            client.chat_text("m", "p", max_tokens=1000)
        self.assertIn("空正文", str(ctx.exception))
        # 初次 + 2 次翻倍重试
        self.assertEqual(len(self.sent), 3)
        self.assertEqual([s["max_tokens"] for s in self.sent], [1000, 2000, 4000])

    def test_empty_content_does_not_consume_network_retries(self):
        """空正文不算网络失败，别把 max_retries 用掉。"""
        client = self._client([self._reply(""), self._reply("ok")], max_retries=1)
        self.assertEqual(client.chat_text("m", "p"), "ok")

    def test_whitespace_only_content_counts_as_empty(self):
        client = self._client([self._reply("   \n  "), self._reply("正文")])
        self.assertEqual(client.chat_text("m", "p"), "正文")

    # ---- 统计

    def test_reasoning_tokens_recorded(self):
        client = self._client([self._reply("正文", reasoning=759)])
        client.chat_text("m", "p")
        self.assertEqual(client.reasoning_tokens, 759)
        self.assertEqual(client.calls[0]["reasoning_tokens"], 759)

    def test_reasoning_tokens_none_when_absent(self):
        client = self._client([self._reply("正文")])
        client.chat_text("m", "p")
        self.assertIsNone(client.calls[0]["reasoning_tokens"])
        self.assertEqual(client.reasoning_tokens, 0)

    # ---- 不该重试的错误

    def _http_error(self, code: int):
        import urllib.error
        return urllib.error.HTTPError("u", code, "err", {}, None)

    def test_400_is_not_retried(self):
        """模型名写错时服务端回 400，重试只会白等退避时间。"""
        import urllib.error
        from unittest import mock

        calls = {"n": 0}

        def boom(req, timeout=None):
            calls["n"] += 1
            raise self._http_error(400)

        with mock.patch("lectio.llm.urllib.request.urlopen", boom):
            client = LLMClient("k", "https://example.invalid/v1", max_retries=3)
            with self.assertRaises(ApiError):
                client.chat_text("m", "p")
        self.assertEqual(calls["n"], 1, "400 不该重试")
        self.assertEqual(client.calls[0]["ok"], False)

    def test_429_is_retried(self):
        import urllib.error
        from unittest import mock

        calls = {"n": 0}

        def flaky(req, timeout=None):
            calls["n"] += 1
            raise self._http_error(429)

        with mock.patch("lectio.llm.urllib.request.urlopen", flaky):
            with mock.patch("lectio.llm.time.sleep"):
                client = LLMClient("k", "https://example.invalid/v1", max_retries=3)
                with self.assertRaises(ApiError):
                    client.chat_text("m", "p")
        self.assertEqual(calls["n"], 3, "429 是限流，应该退避重试")


class TestReasoningHelpers(unittest.TestCase):
    def test_escalate_doubles(self):
        self.assertEqual(escalate_budget(200), 400)

    def test_escalate_caps(self):
        self.assertEqual(escalate_budget(MAX_TOKEN_CEILING), MAX_TOKEN_CEILING)
        self.assertEqual(escalate_budget(MAX_TOKEN_CEILING - 1), MAX_TOKEN_CEILING)

    def test_reasoning_tokens_from_details(self):
        self.assertEqual(
            _reasoning_tokens({"completion_tokens_details": {"reasoning_tokens": 12}}), 12)

    def test_reasoning_tokens_flat_field(self):
        self.assertEqual(_reasoning_tokens({"reasoning_tokens": 7}), 7)

    def test_reasoning_tokens_absent(self):
        self.assertIsNone(_reasoning_tokens({}))


class TestSpeechNormalize(unittest.TestCase):
    def test_detects_formula(self):
        # 实测第1章第11页的真实内容
        self.assertTrue(needs_speech_normalize("1024×768*24/8=2.26MB"))

    def test_detects_division(self):
        self.assertTrue(needs_speech_normalize("数据量=（44100×l6）÷8×2×60 ≈10 Mb"))

    def test_plain_text_needs_nothing(self):
        self.assertFalse(needs_speech_normalize("数字媒体是承载信息的载体。"))


class TestParsePageSpec(unittest.TestCase):
    def test_single(self):
        self.assertEqual(parse_page_spec("5"), {5})

    def test_range(self):
        self.assertEqual(parse_page_spec("1-4"), {1, 2, 3, 4})

    def test_mixed(self):
        self.assertEqual(parse_page_spec("1-3,7,9-10"), {1, 2, 3, 7, 9, 10})

    def test_empty(self):
        self.assertEqual(parse_page_spec(""), set())

    def test_ignores_spaces(self):
        self.assertEqual(parse_page_spec(" 1 , 3 "), {1, 3})


# ================================================================ 提示词组装

class TestBuildSlidePrompt(unittest.TestCase):
    def test_includes_source_text_when_present(self):
        p = build_slide_prompt("发展历史\n1.1.3数字媒体技术的发展")
        self.assertIn("文字层原文", p)
        self.assertIn("发展历史", p)
        # 必须明确要求以原文为准，这是压制误读的关键
        self.assertIn("以原文为准", p)

    def test_falls_back_when_no_text(self):
        p = build_slide_prompt("")
        self.assertIn("未能从课件中提取到文字", p)
        self.assertNotIn("{raw_text}", p)

    def test_no_unfilled_placeholder(self):
        for raw in ("", "有文字"):
            self.assertNotIn("{source_text_block}", build_slide_prompt(raw))


# ================================================================ 分流决策

class TestVisionDecision(unittest.TestCase):
    def test_short_text_needs_vision(self):
        cfg = RunConfig()
        self.assertTrue(cfg.vision_decision("比较"))          # 第3章 p6 的真实内容

    def test_long_text_skips_vision(self):
        cfg = RunConfig()
        self.assertFalse(cfg.vision_decision("字" * (VISION_REQUIRED_CHARS + 1)))

    def test_boundary(self):
        cfg = RunConfig()
        self.assertTrue(cfg.vision_decision("字" * (VISION_REQUIRED_CHARS - 1)))
        self.assertFalse(cfg.vision_decision("字" * VISION_REQUIRED_CHARS))

    def test_force_vision_overrides(self):
        cfg = RunConfig(force_vision=True)
        self.assertTrue(cfg.vision_decision("字" * 500))

    def test_skip_vision_overrides(self):
        cfg = RunConfig(skip_vision=True)
        self.assertFalse(cfg.vision_decision(""))

    def test_whitespace_only_counts_as_empty(self):
        cfg = RunConfig()
        self.assertTrue(cfg.vision_decision("   \n\t  "))


# ================================================================ 质量自检解析

class TestNormalizeKind(unittest.TestCase):
    def test_exact(self):
        for k in ("编造", "遗漏", "不一致"):
            self.assertEqual(normalize_kind(k), k)

    def test_synonyms(self):
        self.assertEqual(normalize_kind("模型幻觉"), "编造")
        self.assertEqual(normalize_kind("遗漏了关键结论"), "遗漏")
        self.assertEqual(normalize_kind("与原文不符"), "不一致")

    def test_unknown_falls_back(self):
        self.assertEqual(normalize_kind("莫名其妙"), "其他")

    def test_empty(self):
        self.assertEqual(normalize_kind(""), "其他")


class TestParseIssues(unittest.TestCase):
    def test_no_issue_variants(self):
        for text in ("无", "无。", "没有", "None", "未发现问题", ""):
            self.assertEqual(parse_issues(text, 1), [], f"应识别为无问题: {text!r}")

    def test_standard_format(self):
        text = "编造 | 讲义说这是MPEG标准 | PPT原文未提及MPEG"
        issues = parse_issues(text, 7)
        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0].page, 7)
        self.assertEqual(issues[0].kind, "编造")
        self.assertIn("MPEG", issues[0].note_excerpt)
        self.assertIn("未提及", issues[0].source_excerpt)

    def test_multiple_lines_with_list_prefix(self):
        text = ("1. 遗漏 | 讲义漏掉了采样定理 | PPT原文有采样定理\n"
                "- 不一致 | 讲义写 44kHz | PPT原文写 44.1kHz")
        issues = parse_issues(text, 13)
        self.assertEqual(len(issues), 2)
        self.assertEqual([i.kind for i in issues], ["遗漏", "不一致"])

    def test_skips_header_row(self):
        text = "问题类型 | 讲义原文片段 | PPT原文片段\n编造 | a | b"
        issues = parse_issues(text, 1)
        self.assertEqual(len(issues), 1)

    def test_unparseable_line_is_kept(self):
        # 宁可多留一条让人判断，也不要静默丢掉
        issues = parse_issues("这一页讲得太浅了", 3)
        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0].kind, "其他")

    def test_strips_code_fence(self):
        issues = parse_issues("```\n编造 | a | b\n```", 1)
        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0].kind, "编造")

    def test_truncates_long_excerpt(self):
        long = "字" * 1000
        issues = parse_issues(f"编造 | {long} | {long}", 1)
        self.assertLessEqual(len(issues[0].note_excerpt), 200)

    # ---- 分块格式：实测 deepseek-chat 的真实输出（提示词压不住，解析器必须认）

    def test_labeled_block_format(self):
        text = (
            "问题1：问题类型：讲义中出现了 PPT 页面上没有的知识点（模型自行发散）\n"
            "讲义原文片段：页面左上角标有章节标题，背景为蓝色渐变。\n"
            "PPT 原文片段：数字媒体应用技术；高等学校计算机类特色教材\n"
            "\n"
            "问题2：问题类型：讲义遗漏了 PPT 页面上的关键结论\n"
            "讲义原文片段：整页没有提到采样定理。\n"
            "PPT 原文片段：采样定理\n"
        )
        issues = parse_issues(text, 1)
        self.assertEqual(len(issues), 2, f"应解析出 2 条，实际 {[i.kind for i in issues]}")
        self.assertEqual([i.kind for i in issues], ["编造", "遗漏"])
        self.assertIn("蓝色渐变", issues[0].note_excerpt)
        self.assertIn("特色教材", issues[0].source_excerpt)
        self.assertIn("采样定理", issues[1].source_excerpt)

    def test_labeled_block_without_blank_line_between(self):
        """模型不空行、直接连着写时也要能切开。"""
        text = (
            "问题1：问题类型：编造\n"
            "讲义原文片段：甲\n"
            "PPT 原文片段：无\n"
            "问题2：问题类型：不一致\n"
            "讲义原文片段：乙\n"
            "PPT 原文片段：丙\n"
        )
        issues = parse_issues(text, 2)
        self.assertEqual([i.kind for i in issues], ["编造", "不一致"])
        self.assertEqual(issues[1].source_excerpt, "丙")

    def test_labeled_block_single_line_style(self):
        """「问题1：问题类型：X；讲义原文片段：Y；PPT原文片段：Z」一行写完。"""
        text = ("问题1：问题类型：讲义中出现了 PPT 页面上没有的知识点；"
                "讲义原文片段：全书共六章；PPT 原文片段：无")
        issues = parse_issues(text, 5)
        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0].kind, "编造")
        self.assertIn("全书共六章", issues[0].note_excerpt)

    def test_pipe_format_still_works(self):
        """两种格式不能互相打架。"""
        issues = parse_issues("编造 | a | b\n遗漏 | c | d", 1)
        self.assertEqual([i.kind for i in issues], ["编造", "遗漏"])

    def test_labeled_block_without_kind_falls_back_to_other(self):
        text = "问题1：\n讲义原文片段：这句话有点可疑\nPPT 原文片段：无"
        issues = parse_issues(text, 4)
        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0].kind, "其他")
        self.assertIn("可疑", issues[0].note_excerpt)


class TestIsCheckable(unittest.TestCase):
    """质量自检的前置条件。判断错了要么白烧调用，要么漏检。"""

    def test_normal_page_is_checkable(self):
        self.assertTrue(is_checkable(
            Slide(index=1, raw_text="PPT原文", note="生成的讲义")))

    def test_needs_source_text(self):
        self.assertFalse(is_checkable(Slide(index=1, raw_text="", note="讲义")))

    def test_needs_note(self):
        self.assertFalse(is_checkable(Slide(index=1, raw_text="原文", note="")))

    def test_skips_when_note_equals_source(self):
        """阶段① 失败后讲义会退化成原文，此时自检必然报「无问题」，纯浪费。"""
        self.assertFalse(is_checkable(
            Slide(index=1, raw_text="一模一样的文字", note="一模一样的文字")))

    def test_whitespace_differences_still_count_as_equal(self):
        self.assertFalse(is_checkable(
            Slide(index=1, raw_text="  文字  ", note="文字")))

    def test_uses_final_note_when_present(self):
        self.assertTrue(is_checkable(
            Slide(index=1, raw_text="原文", note="原文", note_final="衔接后的终稿")))


class TestSkipReason(unittest.TestCase):
    """跳过原因必须分得清 —— 全都归成「缺文字层」会误导教师。"""

    def test_no_source(self):
        self.assertEqual(skip_reason(Slide(index=1, raw_text="", note="讲义")),
                         SKIP_NO_SOURCE)

    def test_note_equals_source_is_its_own_reason(self):
        r = skip_reason(Slide(index=1, raw_text="原文", note="原文"))
        self.assertEqual(r, SKIP_NOTE_EQUALS_SOURCE)
        self.assertNotEqual(r, SKIP_NO_SOURCE)

    def test_checkable_returns_none(self):
        self.assertIsNone(skip_reason(Slide(index=1, raw_text="原文", note="讲义")))


class TestQualityReport(unittest.TestCase):
    def _report(self) -> QualityReport:
        r = QualityReport(
            checked=10,
            issues=[
                Issue(page=3, kind="编造", note_excerpt="a", source_excerpt="b"),
                Issue(page=3, kind="遗漏", note_excerpt="c", source_excerpt="d"),
                Issue(page=5, kind="不一致", note_excerpt="e", source_excerpt="f"),
            ],
        )
        r.skip(SKIP_NO_SOURCE, 1)
        r.skip(SKIP_NO_SOURCE, 2)
        return r

    def test_pages_with_issues(self):
        self.assertEqual(self._report().pages_with_issues, 2)

    def test_by_kind(self):
        self.assertEqual(self._report().by_kind(),
                         {"编造": 1, "遗漏": 1, "不一致": 1})

    def test_issues_of(self):
        self.assertEqual(len(self._report().issues_of(3)), 2)
        self.assertEqual(len(self._report().issues_of(4)), 0)

    def test_to_dict_shape(self):
        d = self._report().to_dict()
        for key in ("checked", "skipped", "skip_reasons", "pages_with_issues",
                    "issue_count", "by_kind", "issues"):
            self.assertIn(key, d)
        self.assertEqual(d["issue_count"], 3)
        self.assertEqual(d["skipped"], 2)

    def test_skip_counts_by_reason(self):
        r = QualityReport()
        r.skip(SKIP_NO_SOURCE, 1)
        r.skip(SKIP_NO_SOURCE, 2)
        r.skip(SKIP_NOTE_EQUALS_SOURCE, 3)
        self.assertEqual(r.skipped, 3)
        self.assertEqual(r.skip_reasons[SKIP_NO_SOURCE], 2)
        self.assertEqual(r.skipped_pages[SKIP_NOTE_EQUALS_SOURCE], [3])

    def test_markdown_no_issues(self):
        md = render_markdown(QualityReport(checked=5), "第1章")
        self.assertIn("没有发现需要复核的问题", md)
        self.assertIn("检查了 5 页", md)

    def test_markdown_lists_pages(self):
        md = render_markdown(self._report(), "第1章")
        self.assertIn("### 第 3 页", md)
        self.assertIn("### 第 5 页", md)
        self.assertIn("**编造**", md)

    def test_markdown_mentions_failed_pages(self):
        r = self._report()
        r.failed_pages = [9]
        md = render_markdown(r, "第1章")
        self.assertIn("第 9 页", md)


# ================================================================ 缓存

class TestCache(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.work = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_roundtrip(self):
        c = Cache(self.work, title="第1章")
        c.put_page(Slide(index=1, note="讲义一", topic="主题一"))
        c.save()

        c2 = Cache(self.work)
        self.assertTrue(c2.load())
        self.assertEqual(c2.get_page(1)["note"], "讲义一")

    def test_apply_to_slide_respects_fields(self):
        c = Cache(self.work)
        c.put_page(Slide(index=2, note="初稿", topic="主题", note_final="终稿"))

        # 只查 note：命中
        s = Slide(index=2)
        self.assertTrue(c.apply_to_slide(s, ("note",)))
        self.assertEqual(s.note, "初稿")
        self.assertEqual(s.note_final, "")      # 没被顺带填上

        # 查 note_final：命中
        s2 = Slide(index=2)
        self.assertTrue(c.apply_to_slide(s2, ("note_final",)))
        self.assertEqual(s2.note_final, "终稿")

    def test_apply_misses_when_field_empty(self):
        c = Cache(self.work)
        c.put_page(Slide(index=3, note="有初稿"))    # 没有 topic
        s = Slide(index=3)
        self.assertFalse(c.apply_to_slide(s, ("topic",)))

    def test_apply_misses_when_page_absent(self):
        c = Cache(self.work)
        self.assertFalse(c.apply_to_slide(Slide(index=99), ("note",)))

    def test_version_mismatch_invalidates(self):
        c = Cache(self.work)
        c.put_page(Slide(index=1, note="x"))
        c.save()
        raw = json.loads(c.path.read_text(encoding="utf-8"))
        raw["version"] = 999
        c.path.write_text(json.dumps(raw), encoding="utf-8")

        self.assertFalse(Cache(self.work).load())

    def test_fingerprint_change_invalidates(self):
        fp = {"path": "a.ppt", "size": 100, "mtime": 1.0}
        c = Cache(self.work)
        c.data["source"] = fp
        c.put_page(Slide(index=1, note="x"))
        c.save()

        changed = dict(fp, size=200)
        self.assertFalse(Cache(self.work).load(changed))
        # 指纹没变则应命中
        self.assertTrue(Cache(self.work).load(fp))

    def test_corrupt_json_does_not_crash(self):
        (self.work / "state.json").write_text("{ 这不是 json", encoding="utf-8")
        self.assertFalse(Cache(self.work).load())

    def test_clear_pages(self):
        c = Cache(self.work)
        for i in (1, 2, 3):
            c.put_page(Slide(index=i, note=f"n{i}"))
        c.mark_stage("stage1_notes", 1.0)

        self.assertEqual(c.clear_pages({2, 3}), 2)
        self.assertEqual(c.get_page(2), {})
        self.assertEqual(c.get_page(1)["note"], "n1")     # 没被误删
        # 清页后阶段标记要失效，否则会被误判为「已跑完」
        self.assertFalse(c.stage_done("stage1_notes"))

    def test_clear_pages_noop_when_absent(self):
        c = Cache(self.work)
        self.assertEqual(c.clear_pages({42}), 0)

    def test_stage_marking(self):
        c = Cache(self.work)
        self.assertFalse(c.stage_done("stage1_notes"))
        c.mark_stage("stage1_notes", 12.34)
        self.assertTrue(c.stage_done("stage1_notes"))
        self.assertAlmostEqual(c.stage_seconds("stage1_notes"), 12.34, places=2)

    def test_summary(self):
        c = Cache(self.work)
        c.put_page(Slide(index=1, note="a", topic="t", note_final="f"))
        c.put_page(Slide(index=2, note="b"))
        s = c.summary()
        self.assertEqual(s["with_note"], 2)
        self.assertEqual(s["with_topic"], 1)
        self.assertEqual(s["with_final"], 1)

    def test_atomic_write_leaves_no_tmp(self):
        c = Cache(self.work)
        c.put_page(Slide(index=1, note="x"))
        c.save()
        self.assertFalse((self.work / "state.json.tmp").exists())


class TestCacheAttemptTracking(unittest.TestCase):
    """「跑过但失败」必须被记住，否则每次重跑都白烧一轮 API。

    这是实测踩到的坑：用无效 Key 跑一遍，缓存里 note 退化成原文（非空）、
    topic 是空字符串。下次运行看到 topic 为空，就当成没跑过又重试一遍。
    配上 401 这种不会自愈的错误，就是每次重跑都重复失败。
    """

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.work = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_attempt_recorded_on_success(self):
        c = Cache(self.work)
        c.mark_attempted(1, "stage1_notes", ok=True)
        self.assertTrue(c.was_attempted(1, "stage1_notes"))
        self.assertEqual(c.failed_stages(1), [])

    def test_attempt_recorded_on_failure(self):
        c = Cache(self.work)
        c.mark_attempted(1, "stage2_topics", ok=False)
        self.assertTrue(c.was_attempted(1, "stage2_topics"))
        self.assertEqual(c.failed_stages(1), ["stage2_topics"])

    def test_failed_stage_not_duplicated(self):
        c = Cache(self.work)
        for _ in range(3):
            c.mark_attempted(1, "stage2_topics", ok=False)
        self.assertEqual(c.failed_stages(1), ["stage2_topics"])

    def test_multiple_failed_stages(self):
        c = Cache(self.work)
        c.mark_attempted(1, "stage2_topics", ok=False)
        c.mark_attempted(1, "stage3_coherence", ok=False)
        self.assertEqual(sorted(c.failed_stages(1)),
                         ["stage2_topics", "stage3_coherence"])

    def test_attempt_survives_roundtrip(self):
        c = Cache(self.work)
        c.put_page(Slide(index=1, note="原文退化"))
        c.mark_attempted(1, "stage2_topics", ok=False)
        c.save()

        c2 = Cache(self.work)
        c2.load()
        self.assertTrue(c2.was_attempted(1, "stage2_topics"))
        self.assertEqual(c2.failed_stages(1), ["stage2_topics"])

    def test_clear_failures_keeps_successes(self):
        c = Cache(self.work)
        c.put_page(Slide(index=1, note="好的初稿"))
        c.mark_attempted(1, "stage1_notes", ok=True)
        c.put_page(Slide(index=2, note="失败的初稿"))
        c.mark_attempted(2, "stage1_notes", ok=False)

        self.assertEqual(c.clear_failures(), 1)          # 只有第 2 页有失败标记
        # 成功页的产物与标记都不受影响
        self.assertEqual(c.get_page(1)["note"], "好的初稿")
        self.assertTrue(c.was_attempted(1, "stage1_notes"))
        # 失败页可以重试了
        self.assertFalse(c.was_attempted(2, "stage1_notes"))
        self.assertEqual(c.failed_stages(2), [])

    def test_clear_failures_returns_zero_when_nothing_failed(self):
        c = Cache(self.work)
        c.mark_attempted(1, "stage1_notes", ok=True)
        self.assertEqual(c.clear_failures(), 0)

    def test_summary_reports_failed_pages(self):
        c = Cache(self.work)
        c.put_page(Slide(index=3, note="x"))
        c.mark_attempted(3, "stage1_notes", ok=False)
        c.put_page(Slide(index=5, note="y"))
        c.mark_attempted(5, "stage2_topics", ok=False)
        self.assertEqual(c.summary()["failed_pages"], [3, 5])


class TestFingerprint(unittest.TestCase):
    def test_changed_detection(self):
        base = {"path": "p", "size": 1, "mtime": 1.0}
        self.assertTrue(fingerprint_changed(None, base))
        self.assertTrue(fingerprint_changed(base, dict(base, mtime=2.0)))
        self.assertFalse(fingerprint_changed(base, dict(base)))

    def test_source_fingerprint_real_file(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "a.ppt"
            f.write_bytes(b"x" * 10)
            fp = source_fingerprint(f)
            self.assertEqual(fp["size"], 10)
            self.assertIn("path", fp)


# ================================================================ 报告

class TestRunReport(unittest.TestCase):
    def test_token_sums_ignore_none(self):
        r = RunReport(calls=[
            {"prompt_tokens": 10, "completion_tokens": 5},
            {"prompt_tokens": None, "completion_tokens": None},
            {"prompt_tokens": 3, "completion_tokens": 2},
        ])
        self.assertEqual(r.prompt_tokens, 13)
        self.assertEqual(r.completion_tokens, 7)

    def test_failed_lists_only_errored_pages(self):
        r = RunReport(pages=[
            {"index": 1, "error": ""},
            {"index": 2, "error": "HTTP 401"},
        ])
        self.assertEqual(r.failed, [{"page": 2, "error": "HTTP 401"}])

    def test_seconds_per_slide_guards_zero(self):
        self.assertEqual(RunReport(slides=0).seconds_per_slide, 0.0)

    def test_to_dict_includes_quality_only_when_set(self):
        self.assertNotIn("quality", RunReport().to_dict())
        self.assertIn("quality", RunReport(quality={"checked": 1}).to_dict())


class TestSlide(unittest.TestCase):
    def test_body_fallback_chain(self):
        # 终稿 > 初稿 > 原文，保证永远不输出空
        self.assertEqual(Slide(note_final="f", note="n", raw_text="r").body, "f")
        self.assertEqual(Slide(note="n", raw_text="r").body, "n")
        self.assertEqual(Slide(raw_text="r").body, "r")

    def test_text_len_ignores_surrounding_whitespace(self):
        # 只去掉首尾空白，中间的空格与换行算字符
        self.assertEqual(Slide(raw_text="  a b  ").text_len, 3)
        self.assertEqual(Slide(raw_text="\n\na\n\n").text_len, 1)
        self.assertEqual(Slide(raw_text="   ").text_len, 0)
        self.assertEqual(Slide(raw_text="").text_len, 0)

    def test_to_dict_adds_text_len(self):
        self.assertEqual(Slide(raw_text="abc").to_dict()["text_len"], 3)


if __name__ == "__main__":
    unittest.main(verbosity=2)
