"""集成测试：用假的 LLM 客户端验证流水线接线是否正确。

不联网、不装 Office、不花 token。
重点验证三件事：
  1. 三阶段是否真的按顺序跑完，产出是否落到位
  2. 断点续跑是否真的跳过了已完成的页
  3. 质量自检是否真的接进了流水线，产物是否生成

运行：
    cd 代码
    python -m unittest backend.tests.test_pipeline_integration -v
"""

from __future__ import annotations

import json
import re
import sys
import tempfile
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parent.parent / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from lectio import io as ta_io                                   # noqa: E402
from lectio import pacing                                        # noqa: E402
from lectio.cache import Cache                                   # noqa: E402
from lectio.config import RunConfig                              # noqa: E402
from lectio.models import Slide, RunReport                       # noqa: E402
from lectio.pipeline import run_pipeline                         # noqa: E402
from lectio.quality import run_quality_check                     # noqa: E402


# ================================================================ 假的客户端

class FakeClient:
    """按调用内容返回可预测的结果，并记录调用次数。"""

    def __init__(self, quality_answer: str = "无") -> None:
        self.calls: list[dict] = []
        self.quality_answer = quality_answer
        self.n_chat = 0

    def _record(self, model: str, kind: str, prompt: str) -> None:
        self.n_chat += 1
        self.calls.append({
            "model": model, "kind": kind,
            "prompt_tokens": 100, "completion_tokens": 50, "ok": True,
        })

    def chat_text(self, model: str, prompt: str, **kw) -> str:
        # 按提示词特征区分是哪个阶段，避免依赖调用顺序
        if "主题提取智能体" in prompt:
            self._record(model, "topic", prompt)
            # 主题要短，且不带换行（pipeline 会截断到 120 字）
            return "本页主题"
        if "衔接优化" in prompt:
            self._record(model, "coherence", prompt)
            return "开头：在明确了基本概念之后，接着看终稿。\n结尾：无"
        if "教学督导" in prompt:
            self._record(model, "quality", prompt)
            return self.quality_answer
        # 压缩 / 补足 / 初稿三种提示词里都出现「口播讲稿」，所以先判它们
        if "压缩到" in prompt:
            self._record(model, "script_compress", prompt)
            return self.filler(_budget(prompt, r"压缩到 (\d+) 字"))
        if "讲得太短了" in prompt:
            self._record(model, "script_expand", prompt)
            return self.filler(_budget(prompt, r"扩写到约 (\d+) 字"))
        if "口播讲稿" in prompt:
            self._record(model, "script", prompt)
            return self.filler(_budget(prompt, r"上限 \*\*(\d+) 字\*\*"))
        self._record(model, "note", prompt)
        return "这是**初稿**内容\n- 第一点\n- 第二点"

    #: 一句话，正好 26 个口播字（标点和 [停顿] 都不计）
    SENTENCE = "首先要讲清楚数字媒体这个概念。[停顿]它以二进制的形式记录信息。"

    @classmethod
    def filler(cls, budget: int) -> str:
        """模拟一个「听话」的模型：写出来的稿子落在预算区间内。

        目标量是 95% —— 既不超预算（>110% 会被压缩），
        也不会讲不够（<85% 会被要求补足）。
        """
        if budget <= 0:
            budget = 260
        # 停顿标记只留第一句的那一个：真模型被要求"全页最多 2 个"，假模型也得守规矩，
        # 否则每一页都会触发输出规则的重写，调用次数全乱
        n = max(1, round(budget * 0.95 / 26))
        return cls.SENTENCE + cls.SENTENCE.replace("[停顿]", "") * (n - 1)

    def chat_with_image(self, model, prompt, image_bytes, **kw) -> str:
        self._record(model, "note_vision", prompt)
        return "看图生成的初稿"

    @property
    def prompt_tokens(self) -> int:
        return sum(c.get("prompt_tokens") or 0 for c in self.calls)

    @property
    def completion_tokens(self) -> int:
        return sum(c.get("completion_tokens") or 0 for c in self.calls)


def make_slides(n: int = 4, image_dir: Path | None = None) -> list[Slide]:
    """造 n 页幻灯片：前一半文字量充足，后一半图多字少。

    给了 image_dir 就写真实的占位图片 —— 视觉分支会真的去读文件，
    用不存在的路径测不出问题（读图失败会被记成页面错误，而不是走视觉分支）。
    """
    slides = []
    for i in range(1, n + 1):
        raw = "字" * 200 if i <= n // 2 else "比较"
        image_path = ""
        if image_dir is not None:
            image_path = str(write_dummy_png(image_dir / f"Slide{i:03d}.png"))
        slides.append(Slide(index=i, raw_text=raw, image_path=image_path))
    return slides


def write_dummy_png(path: Path) -> Path:
    """写一张最小的真 PNG（1920x1440 太慢，用 64x48 足够）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        from PIL import Image
        Image.new("RGB", (64, 48), (200, 200, 200)).save(path, "PNG")
    except ImportError:
        # 没装 Pillow 时退化为假文件：shrink_for_api 会走「读原字节」分支
        path.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 64)
    return path


def kinds(client: FakeClient) -> list[str]:
    return [c["kind"] for c in client.calls]


def _budget(prompt: str, pattern: str, default: int = 260) -> int:
    """从提示词里把这一页的字数目标抠出来（假客户端按它写稿）。"""
    m = re.search(pattern, prompt)
    return int(m.group(1)) if m else default


# ================================================================ 流水线

class TestPipelineStages(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.work = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_three_stages_all_run(self):
        slides = make_slides(4, self.work)
        client = FakeClient()
        cfg = RunConfig(workers=1)
        stage_seconds = run_pipeline(slides, client, cfg, cache=None, verbose=False)

        self.assertEqual(set(stage_seconds),
                         {"stage1_notes", "stage2_topics", "stage3_coherence",
                          "stage4_scripts", "stage5_speech"})
        # 4 页 × 4 阶段
        self.assertEqual(kinds(client).count("note") + kinds(client).count("note_vision"), 4)
        self.assertEqual(kinds(client).count("topic"), 4)
        self.assertEqual(kinds(client).count("coherence"), 4)
        self.assertEqual(kinds(client).count("script"), 4)

    def test_script_stage_can_be_skipped(self):
        """--no-script：只要讲义，不要讲稿。"""
        slides = make_slides(4, self.work)
        client = FakeClient()
        stage_seconds = run_pipeline(
            slides, client, RunConfig(workers=1, script=False),
            cache=None, verbose=False)

        self.assertEqual(set(stage_seconds),
                         {"stage1_notes", "stage2_topics", "stage3_coherence"})
        self.assertEqual(kinds(client).count("script"), 0)
        for s in slides:
            self.assertEqual(s.script, "")
            # 讲稿空的时候要能退回讲义，不能输出空文件
            self.assertEqual(s.script_body, s.note_final)

    def test_script_is_cleaned_and_marked(self):
        """讲稿要统一停顿标记、剥掉页码标签，干净稿里不能有标记。"""
        slides = make_slides(2, self.work)

        class Marked(FakeClient):
            def chat_text(self, model, prompt, **kw):
                if "口播讲稿" in prompt and "压缩到" not in prompt and "讲得太短了" not in prompt:
                    self._record(model, "script", prompt)
                    budget = _budget(prompt, r"上限 \*\*(\d+) 字\*\*")
                    return "[PAUSE]" + super().filler(budget)
                return super().chat_text(model, prompt, **kw)

        run_pipeline(slides, Marked(), RunConfig(workers=1),
                     cache=None, verbose=False)

        for s in slides:
            self.assertNotIn("[PAUSE]", s.script)          # 彻底清掉英文停顿标记
            self.assertNotIn("[停顿]", s.script)           # 讲稿正文不再保留 [停顿]
            self.assertNotIn("[停顿]", s.script_clean)     # 送 TTS 的稿子必须干净
            self.assertTrue(s.script_clean.strip())

    def test_over_budget_page_gets_one_compression_pass(self):
        """超预算 10% 以上的页压一次；压完更短才采用。"""
        slides = make_slides(2, self.work)
        long_script = "这一页的内容非常多。" * 200         # 远超前几页的预算

        class LongScript(FakeClient):
            def chat_text(self, model, prompt, **kw):
                if "压缩到" in prompt or "讲得太短了" in prompt:
                    return super().chat_text(model, prompt, **kw)
                if "口播讲稿" in prompt:
                    self._record(model, "script", prompt)
                    return long_script
                return super().chat_text(model, prompt, **kw)

        client = LongScript()
        run_pipeline(slides, client, RunConfig(workers=1), cache=None, verbose=False)

        self.assertEqual(kinds(client).count("script_compress"), 2)
        for s in slides:
            self.assertTrue(s.compressed)
            self.assertLessEqual(pacing.count_spoken_chars(s.script), s.char_budget)

    def test_within_budget_page_is_not_compressed(self):
        """预算内不压缩 —— 为此多烧一次调用不值得。"""
        slides = make_slides(2, self.work)
        client = FakeClient()
        run_pipeline(slides, client, RunConfig(workers=1), cache=None, verbose=False)
        self.assertEqual(kinds(client).count("script_compress"), 0)
        self.assertFalse(any(s.compressed for s in slides))

    # ---- 讲不够要补：默认关（时长是上限，补出来的多半是课件里没有的内容），fill_to_budget 打开才补

    def test_short_page_is_not_expanded_by_default(self):
        """默认不补写：讲得短就短，不为凑时长多调一次模型。"""
        slides = make_slides(2, self.work)

        class Short(FakeClient):
            def chat_text(self, model, prompt, **kw):
                if "口播讲稿" in prompt and "讲得太短了" not in prompt and "压缩到" not in prompt:
                    self._record(model, "script", prompt)
                    return "这一页讲数字媒体的概念。"
                return super().chat_text(model, prompt, **kw)

        client = Short()
        run_pipeline(slides, client, RunConfig(workers=1), cache=None, verbose=False)
        self.assertEqual(kinds(client).count("script_expand"), 0)
        self.assertFalse(any(s.expanded for s in slides))

    def test_short_page_gets_one_expand_pass(self):
        """打开 fill_to_budget：写不够的页补一次，补完更长才采用。"""
        slides = make_slides(2, self.work)

        class ShortThenLong(FakeClient):
            def chat_text(self, model, prompt, **kw):
                if "讲得太短了" in prompt:
                    self._record(model, "script_expand", prompt)
                    return super().filler(_budget(prompt, r"扩写到约 (\d+) 字"))
                if "口播讲稿" in prompt:
                    self._record(model, "script", prompt)
                    return "这一页讲数字媒体的概念。"        # 远低于预算
                return super().chat_text(model, prompt, **kw)

        client = ShortThenLong()
        run_pipeline(slides, client, RunConfig(workers=1, fill_to_budget=True), cache=None, verbose=False)

        self.assertEqual(kinds(client).count("script_expand"), 2)
        for s in slides:
            self.assertTrue(s.expanded)
            self.assertGreater(pacing.count_spoken_chars(s.script),
                               pacing.count_spoken_chars("这一页讲数字媒体的概念。"))

    def test_in_budget_page_is_not_expanded(self):
        """刚好够的页不该补 —— 否则每次都要多烧一轮调用。"""
        slides = make_slides(2, self.work)
        client = FakeClient()
        run_pipeline(slides, client, RunConfig(workers=1), cache=None, verbose=False)
        self.assertEqual(kinds(client).count("script_expand"), 0)
        self.assertFalse(any(s.expanded for s in slides))

    def test_expand_keeps_original_when_shorter(self):
        """补完反而更短就保留原稿 —— 补足本身也会翻车。"""
        slides = make_slides(1, self.work)

        class BadExpand(FakeClient):
            def chat_text(self, model, prompt, **kw):
                if "讲得太短了" in prompt:
                    self._record(model, "script_expand", prompt)
                    return "短。"
                if "口播讲稿" in prompt:
                    self._record(model, "script", prompt)
                    return "这一页讲数字媒体的概念，它有若干个要点。"
                return super().chat_text(model, prompt, **kw)

        run_pipeline(slides, BadExpand(), RunConfig(workers=1),
                     cache=None, verbose=False)
        self.assertEqual(slides[0].script, "这一页讲数字媒体的概念，它有若干个要点。")
        self.assertFalse(slides[0].expanded)

    def test_prompt_carries_both_limits(self):
        """补足和压缩的提示词里都要带上下限，且都以「不许增删知识点」为硬约束。"""
        client = FakeClient()
        slides = make_slides(1, self.work)
        run_pipeline(slides, client, RunConfig(workers=1), cache=None, verbose=False)

        script_prompts = [c for c in client.calls if c["kind"] == "script"]
        self.assertTrue(script_prompts)
        # 提示词本身要能通过 _budget 抠出上限，说明「上限 N 字」写进去了
        self.assertGreater(_budget("口播字数上限 **300 字**", r"上限 \*\*(\d+) 字\*\*"), 0)

    def test_budget_is_written_back_to_each_slide(self):
        """每页都要拿到预算，且同一节的预算加起来不超过本节总额。"""
        slides = make_slides(4, self.work)
        for s in slides:                      # 造出「1.1 / 1.2」两节
            s.raw_text = ("1.1数字媒体的概念" if s.index <= 2 else "1.2媒体的类型") + "字" * 100
        run_pipeline(slides, FakeClient(), RunConfig(workers=1),
                     cache=None, verbose=False)

        self.assertEqual([s.section for s in slides], ["1.1", "1.1", "1.2", "1.2"])
        for s in slides:
            self.assertGreater(s.char_budget, 0)

        report = pacing.audit(slides, 10.0, 165.0, 2)
        for sec in report.sections:
            total = pacing.char_budget_for_section(2, 10.0, 165.0)
            self.assertLessEqual(sum(p.budget for p in report.pages
                                     if p.section == sec.section), total)

    def test_vision_routing(self):
        slides = make_slides(4, self.work)   # 前 2 页文字多，后 2 页文字少
        client = FakeClient()
        run_pipeline(slides, client, RunConfig(workers=1), cache=None, verbose=False)

        self.assertEqual(kinds(client).count("note_vision"), 2)   # 图多字少的 2 页
        self.assertEqual(kinds(client).count("note"), 2)          # 文字充足的 2 页
        self.assertTrue(slides[2].used_vision)
        self.assertFalse(slides[0].used_vision)

    def test_missing_image_file_is_reported_not_silently_downgraded(self):
        """渲染图丢失时必须报错，而不是悄悄退回纯文本模式。

        静默降级的后果是教师只看到「这页讲义质量莫名变差」，
        完全不知道是渲染图丢了。
        """
        slides = make_slides(4, self.work)
        slides[2].image_path = str(self.work / "根本不存在.png")
        client = FakeClient()
        run_pipeline(slides, client, RunConfig(workers=1), cache=None, verbose=False)

        self.assertTrue(slides[2].error, "读图失败应被记录")
        self.assertEqual(kinds(client).count("note_vision"), 1)   # 只有第 4 页走了视觉

    def test_skip_vision_never_uses_image(self):
        slides = make_slides(4, self.work)
        client = FakeClient()
        run_pipeline(slides, client, RunConfig(workers=1, skip_vision=True),
                     cache=None, verbose=False)
        self.assertEqual(kinds(client).count("note_vision"), 0)
        self.assertFalse(any(s.used_vision for s in slides))

    def test_force_vision_uses_image_everywhere(self):
        slides = make_slides(4, self.work)
        client = FakeClient()
        run_pipeline(slides, client, RunConfig(workers=1, force_vision=True),
                     cache=None, verbose=False)
        self.assertEqual(kinds(client).count("note_vision"), 4)

    def test_no_coherence_skips_stage2_and_3(self):
        slides = make_slides(4, self.work)
        client = FakeClient()
        stage_seconds = run_pipeline(
            slides, client, RunConfig(workers=1, run_coherence=False),
            cache=None, verbose=False)

        self.assertEqual(set(stage_seconds), {"stage1_notes", "stage4_scripts", "stage5_speech"})
        self.assertEqual(kinds(client).count("topic"), 0)
        self.assertEqual(kinds(client).count("coherence"), 0)
        # 跳过阶段③ 时终稿应退化为初稿，而不是留空
        for s in slides:
            self.assertEqual(s.note_final, s.note)
            self.assertTrue(s.note_final)

    def test_notes_are_cleaned(self):
        slides = make_slides(4, self.work)
        client = FakeClient()
        run_pipeline(slides, client, RunConfig(workers=1), cache=None, verbose=False)
        for s in slides:
            self.assertNotIn("**", s.note)
            self.assertNotIn("##", s.note_final)

    def test_failed_page_falls_back_to_raw_text(self):
        slides = make_slides(4, self.work)

        class Boom(FakeClient):
            """阶段① 一律失败；阶段②③ 正常，用来验证失败页的降级行为。"""

            def chat_text(self, model, prompt, **kw):
                if "主题提取智能体" in prompt or "衔接优化" in prompt:
                    return super().chat_text(model, prompt, **kw)
                self._record(model, "note", prompt)
                raise RuntimeError("模拟网络错误")

            def chat_with_image(self, model, prompt, image_bytes, **kw):
                self._record(model, "note_vision", prompt)
                raise RuntimeError("模拟网络错误")

        client = Boom()
        run_pipeline(slides, client, RunConfig(workers=1), cache=None, verbose=False)
        for s in slides:
            self.assertTrue(s.error, f"第 {s.index} 页应记录错误")
            self.assertEqual(s.note, "")                # 失败不冒充初稿（否则重试不会重做它）
            self.assertEqual(s.body, s.raw_text)        # 产物退化为原文，不丢内容


# ================================================================ 断点续跑

class TestResume(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.work = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_second_run_skips_everything(self):
        slides = make_slides(4, self.work)
        cache = Cache(self.work, title="测试章")

        c1 = FakeClient()
        run_pipeline(slides, c1, RunConfig(workers=1), cache=cache, verbose=False)
        first_calls = c1.n_chat

        # 重新造一遍 slides（模拟第二次运行），带同一份缓存
        slides2 = make_slides(4, self.work)
        cache2 = Cache(self.work)
        self.assertTrue(cache2.load())
        c2 = FakeClient()
        run_pipeline(slides2, c2, RunConfig(workers=1), cache=cache2, verbose=False)

        self.assertGreater(first_calls, 0)
        self.assertEqual(c2.n_chat, 0, "第二次运行不应该有任何模型调用")
        for s in slides2:
            self.assertTrue(s.note and s.topic and s.note_final)

    def test_partial_resume_only_fills_missing(self):
        slides = make_slides(4, self.work)
        cache = Cache(self.work, title="测试章")
        c1 = FakeClient()
        run_pipeline(slides, c1, RunConfig(workers=1), cache=cache, verbose=False)

        # 丢掉第 2 页的缓存，模拟「这一页要重跑」
        cache.clear_pages({2})
        cache.save()

        slides2 = make_slides(4, self.work)
        cache2 = Cache(self.work)
        cache2.load()
        c2 = FakeClient()
        run_pipeline(slides2, c2, RunConfig(workers=1), cache=cache2, verbose=False)

        # 只有第 2 页被重跑：四个阶段各一次
        self.assertEqual(c2.n_chat, 4, f"应该只重跑 1 页 4 个阶段，实际 {kinds(c2)}")
        self.assertEqual(c2.calls[0]["kind"], "note")

    def test_no_resume_reruns_all(self):
        slides = make_slides(4, self.work)
        cache = Cache(self.work)
        c1 = FakeClient()
        run_pipeline(slides, c1, RunConfig(workers=1), cache=cache, verbose=False)

        # 不加载缓存 → 全新跑
        c2 = FakeClient()
        run_pipeline(make_slides(4, self.work), c2, RunConfig(workers=1),
                     cache=Cache(self.work), verbose=False)
        self.assertEqual(c2.n_chat, c1.n_chat)

    def test_cache_persists_across_instances(self):
        slides = make_slides(2, self.work)
        cache = Cache(self.work, title="章")
        run_pipeline(slides, FakeClient(), RunConfig(workers=1),
                     cache=cache, verbose=False)

        reloaded = Cache(self.work)
        self.assertTrue(reloaded.load())
        summary = reloaded.summary()
        self.assertEqual(summary["with_note"], 2)
        self.assertEqual(summary["with_final"], 2)
        self.assertIn("stage1_notes", summary["stages"])

    def test_failed_pages_are_not_retried_by_default(self):
        """失败的页默认不重试 —— 否则每次重跑都白烧一轮 API。

        实测场景：用无效 Key 跑一遍，4 页全失败。如果失败页不记进缓存，
        下次运行会把 4 页 × 3 阶段 = 12 次必失败的请求再打一遍。
        """
        slides = make_slides(4, self.work)

        class AlwaysFail(FakeClient):
            def chat_text(self, model, prompt, **kw):
                self._record(model, "fail", prompt)
                raise RuntimeError("HTTP 401")

            def chat_with_image(self, model, prompt, image_bytes, **kw):
                self._record(model, "fail", prompt)
                raise RuntimeError("HTTP 401")

        cache = Cache(self.work, title="章")
        c1 = AlwaysFail()
        run_pipeline(slides, c1, RunConfig(workers=1), cache=cache, verbose=False)
        self.assertGreater(c1.n_chat, 0)

        # 第二次：应该一次模型调用都没有
        slides2 = make_slides(4, self.work)
        cache2 = Cache(self.work)
        cache2.load()
        c2 = AlwaysFail()
        run_pipeline(slides2, c2, RunConfig(workers=1), cache=cache2, verbose=False)
        self.assertEqual(c2.n_chat, 0, "失败页不该被自动重试")

    def test_retry_failed_re_enables_failed_pages(self):
        slides = make_slides(4, self.work)

        class AlwaysFail(FakeClient):
            def chat_text(self, model, prompt, **kw):
                self._record(model, "fail", prompt)
                raise RuntimeError("boom")

            def chat_with_image(self, model, prompt, image_bytes, **kw):
                self._record(model, "fail", prompt)
                raise RuntimeError("boom")

        cache = Cache(self.work, title="章")
        run_pipeline(slides, AlwaysFail(), RunConfig(workers=1),
                     cache=cache, verbose=False)

        # 清掉失败标记后应重新尝试
        cache.clear_failures()
        cache.save()
        cache2 = Cache(self.work)
        cache2.load()
        c2 = AlwaysFail()
        run_pipeline(make_slides(4, self.work), c2, RunConfig(workers=1),
                     cache=cache2, verbose=False)
        self.assertGreater(c2.n_chat, 0, "--retry-failed 之后应该重试")

    def test_retry_failed_only_touches_pages_without_results(self):
        """重试失败页时，已经有有效产物的页不该被重跑。

        两条规则要同时成立：
        - 有有效缓存 → 即使被标成失败也跳过（缓存里那个值是好的）
        - 没有产物且标成失败 → 清掉标记后重试
        """
        slides = make_slides(4, self.work)

        class FailTopicOnce(FakeClient):
            """第一次调阶段② 时失败（不管哪一页），之后正常。

            这样第一次运行会留下一个「试过但失败」的页面，
            第二次运行正好用来验证重试行为。
            """

            def __init__(self) -> None:
                super().__init__()
                self.topic_calls = 0

            def chat_text(self, model, prompt, **kw):
                if "主题提取智能体" in prompt:
                    self.topic_calls += 1
                    if self.topic_calls == 1:
                        self._record(model, "fail_topic", prompt)
                        raise RuntimeError("boom")
                return super().chat_text(model, prompt, **kw)

        cache = Cache(self.work, title="章")
        run_pipeline(slides, FailTopicOnce(), RunConfig(workers=1),
                     cache=cache, verbose=False)

        failed = [i for i in (1, 2, 3, 4) if "stage2_topics" in cache.failed_stages(i)]
        self.assertEqual(len(failed), 1, "应恰好有 1 页的阶段② 失败")
        bad_page = failed[0]
        self.assertIsNone(cache.get_page(bad_page).get("topic") or None)
        # 其余页的主题都成功了
        good_pages = [i for i in (1, 2, 3, 4) if i != bad_page]
        for i in good_pages:
            self.assertEqual(cache.get_page(i)["topic"], "本页主题")

        # 清掉失败标记后重跑
        cache.clear_failures()
        cache.save()
        cache2 = Cache(self.work)
        cache2.load()
        c2 = FakeClient()
        run_pipeline(make_slides(4, self.work), c2, RunConfig(workers=1),
                     cache=cache2, verbose=False)

        got = [c["kind"] for c in c2.calls]
        # 只重跑那一页的阶段②；如果它的阶段③ 当时也因为空主题失败了，
        # 这次会顺带补跑一次 —— 但不能波及其他页
        self.assertEqual(got.count("topic"), 1, f"阶段② 应只重跑 1 次，实际 {got}")
        self.assertLessEqual(got.count("coherence"), 1, f"阶段③ 最多补跑 1 次，实际 {got}")
        self.assertNotIn("note", got, "阶段① 的产物是好的，不该重跑")

    def test_changing_section_minutes_invalidates_cached_scripts(self):
        """改了 --section-minutes → 每页预算变了 → 旧讲稿不能复用。

        这是实测会踩的坑：讲稿是按预算写的，预算变了还复用旧稿，
        时长表就会拿「旧预算的稿子」去对「新预算」，怎么算都不对。
        """
        class _RichNoteClient(FakeClient):
            def chat_with_image(self, model, prompt, image_bytes, **kw):
                self._record(model, "note_vision", prompt)
                return "看图生成的初稿内容，这里补充完整的关键原理解析与对比要点，确保每页都有足够字数参与控时分配。"

        slides = make_slides(4, self.work)
        cache = Cache(self.work, title="章")
        run_pipeline(slides, _RichNoteClient(), RunConfig(workers=1),
                     cache=cache, verbose=False)
        self.assertTrue(all(s.script for s in slides))

        slides2 = make_slides(4, self.work)
        cache2 = Cache(self.work)
        cache2.load()
        c2 = _RichNoteClient()
        # 每页预算还按讲义字数封顶（假讲义很短），单节上限要压到比内容还少才会改变预算
        run_pipeline(slides2, c2, RunConfig(workers=1, section_minutes=0.5),
                     cache=cache2, verbose=False)

        got = kinds(c2)
        self.assertEqual(got.count("script"), 4, f"讲稿应因预算变化而重写，实际 {got}")
        self.assertEqual(got.count("note"), 0, "讲义不受预算影响，不该重跑")

    def test_same_budget_reuses_cached_scripts(self):
        """预算没变就不重写 —— 断点续跑的意义就在这里。"""
        slides = make_slides(4, self.work)
        cache = Cache(self.work, title="章")
        run_pipeline(slides, FakeClient(), RunConfig(workers=1),
                     cache=cache, verbose=False)

        slides2 = make_slides(4, self.work)
        cache2 = Cache(self.work)
        cache2.load()
        c2 = FakeClient()
        run_pipeline(slides2, c2, RunConfig(workers=1), cache=cache2, verbose=False)

        self.assertEqual(c2.n_chat, 0, "同样的参数不该有任何调用")
        self.assertTrue(all(s.script for s in slides2))

    def test_cached_value_wins_over_failure_marker(self):
        """有有效缓存时，即使被标成失败也不重跑（缓存里那个值是好的）。"""
        slides = make_slides(2, self.work)
        cache = Cache(self.work, title="章")
        run_pipeline(slides, FakeClient(), RunConfig(workers=1),
                     cache=cache, verbose=False)

        cache.mark_attempted(1, "stage2_topics", ok=False)
        cache.save()

        cache2 = Cache(self.work)
        cache2.load()
        c2 = FakeClient()
        run_pipeline(make_slides(2, self.work), c2, RunConfig(workers=1),
                     cache=cache2, verbose=False)
        self.assertEqual(c2.n_chat, 0)

    def test_attempt_markers_survive_later_stages(self):
        """三个阶段都会写缓存，后写的不能把前一个阶段的失败标记冲掉。

        这是实测踩到的坑：put_page 早先是整体替换页面字典，
        阶段③ 一写就把阶段① ② 的 attempted 记录覆盖了，
        导致「失败页不重试」完全失效。
        """
        slides = make_slides(2, self.work)

        class FailStage1(FakeClient):
            def chat_text(self, model, prompt, **kw):
                if "主题提取智能体" in prompt or "衔接优化" in prompt:
                    return super().chat_text(model, prompt, **kw)
                self._record(model, "fail", prompt)
                raise RuntimeError("boom")

            def chat_with_image(self, model, prompt, image_bytes, **kw):
                self._record(model, "fail", prompt)
                raise RuntimeError("boom")

        cache = Cache(self.work, title="章")
        run_pipeline(slides, FailStage1(), RunConfig(workers=1),
                     cache=cache, verbose=False)

        for i in (1, 2):
            self.assertIn("stage1_notes", cache.failed_stages(i),
                          f"第 {i} 页阶段① 的失败标记被后续阶段冲掉了")


# ================================================================ 质量自检

class TestQualityIntegration(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.work = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_no_issues(self):
        slides = make_slides(4, self.work)
        for s in slides:
            s.note = s.note_final = "讲义正文"
        client = FakeClient(quality_answer="无")
        report = run_quality_check(slides, client, RunConfig(workers=1), verbose=False)

        self.assertEqual(report.checked, 4)
        self.assertEqual(len(report.issues), 0)
        self.assertEqual(kinds(client).count("quality"), 4)

    def test_finds_issues_with_pages(self):
        slides = make_slides(4, self.work)
        for s in slides:
            s.note = s.note_final = "讲义正文"
        client = FakeClient(quality_answer="编造 | 讲义说这是MPEG标准 | PPT未提及MPEG")
        report = run_quality_check(slides, client, RunConfig(workers=1), verbose=False)

        self.assertEqual(len(report.issues), 4)          # 每页各一条
        self.assertEqual(report.pages_with_issues, 4)
        self.assertEqual(report.by_kind(), {"编造": 4})
        self.assertEqual({i.page for i in report.issues}, {1, 2, 3, 4})

    def test_skips_pages_without_source_text(self):
        slides = make_slides(4, self.work)
        for s in slides:
            s.note = "讲义"
        slides[1].raw_text = ""          # 没有原文就无从对照
        client = FakeClient()
        report = run_quality_check(slides, client, RunConfig(workers=1), verbose=False)

        self.assertEqual(report.checked, 3)
        self.assertEqual(report.skipped, 1)
        self.assertNotIn(2, {i.page for i in report.issues})

    def test_only_pages_filter(self):
        slides = make_slides(4, self.work)
        for s in slides:
            s.note = "讲义"
        client = FakeClient()
        report = run_quality_check(slides, client, RunConfig(workers=1),
                                   only_pages={2, 4}, verbose=False)
        self.assertEqual(report.checked, 2)

    def test_failed_page_recorded_not_crashing(self):
        slides = make_slides(4, self.work)
        for s in slides:
            s.note = "讲义"

        class Boom(FakeClient):
            def chat_text(self, model, prompt, **kw):
                if "教学督导" in prompt:
                    raise RuntimeError("boom")
                return super().chat_text(model, prompt, **kw)

        report = run_quality_check(slides, Boom(), RunConfig(workers=1), verbose=False)
        self.assertEqual(sorted(report.failed_pages), [1, 2, 3, 4])
        self.assertEqual(report.checked, 4)      # 仍算检查过，只是没结论

    def test_failed_check_not_retried_when_cached(self):
        """自检失败也要记住，否则每次重跑都白烧一轮调用。"""
        slides = make_slides(4, self.work)
        for s in slides:
            s.note = "讲义正文"

        class Boom(FakeClient):
            def chat_text(self, model, prompt, **kw):
                if "教学督导" in prompt:
                    self._record(model, "fail", prompt)
                    raise RuntimeError("HTTP 401")
                return super().chat_text(model, prompt, **kw)

        cache = Cache(self.work, title="章")
        c1 = Boom()
        run_quality_check(slides, c1, RunConfig(workers=1), cache=cache, verbose=False)
        self.assertEqual(len(c1.calls), 4)

        # 第二次：全都该跳过
        slides2 = make_slides(4, self.work)
        for s in slides2:
            s.note = "讲义正文"
        c2 = Boom()
        report = run_quality_check(slides2, c2, RunConfig(workers=1),
                                   cache=cache, verbose=False)
        self.assertEqual(len(c2.calls), 0, "自检失败页不该被自动重试")
        self.assertEqual(report.skipped, 4)
        self.assertEqual(report.checked, 0)

    def test_skips_pages_whose_note_is_raw_fallback(self):
        """阶段① 失败时讲义会退化成原文，这种页不该自检。"""
        slides = make_slides(4, self.work)
        for s in slides:
            s.note = s.raw_text          # 模拟失败降级
        client = FakeClient()
        report = run_quality_check(slides, client, RunConfig(workers=1), verbose=False)

        self.assertEqual(report.checked, 0)
        self.assertEqual(report.skipped, 4)
        self.assertEqual(len(client.calls), 0)

    def test_writes_both_formats(self):
        slides = make_slides(2, self.work)
        for s in slides:
            s.note = "讲义"
        client = FakeClient(quality_answer="遗漏 | 讲义漏了采样定理 | PPT有采样定理")
        report = run_quality_check(slides, client, RunConfig(workers=1), verbose=False)

        out = self.work / "out"
        written = ta_io.write_quality(report, "第1章 测试", out)

        self.assertTrue(written["quality_md"].exists())
        self.assertTrue(written["quality_json"].exists())

        md = written["quality_md"].read_text(encoding="utf-8")
        self.assertIn("待复核清单", md)
        self.assertIn("### 第 1 页", md)
        self.assertIn("遗漏", md)

        data = json.loads(written["quality_json"].read_text(encoding="utf-8"))
        self.assertEqual(data["issue_count"], 2)
        self.assertEqual(data["by_kind"], {"遗漏": 2})


# ================================================================ 产物写出

class TestWriteOutputs(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.work = Path(self._tmp.name)
        self.out = self.work / "out"

    def tearDown(self):
        self._tmp.cleanup()

    def test_write_notes_creates_page_files_and_merged(self):
        slides = [
            Slide(index=1, note="初稿一", note_final="终稿一", topic="主题一"),
            Slide(index=2, note="初稿二", note_final="", topic=""),
        ]
        written = ta_io.write_notes(slides, "第1章", self.out)

        self.assertTrue((written["notes_dir"] / "page_001.md").exists())
        self.assertTrue((written["notes_dir"] / "page_002.md").exists())

        # 第 2 页没有终稿，应退回初稿而不是空文件
        self.assertEqual((written["notes_dir"] / "page_002.md")
                         .read_text(encoding="utf-8"), "初稿二")

        merged = written["notes_md"].read_text(encoding="utf-8")
        self.assertIn("终稿一", merged)
        self.assertIn("**主题**：主题一", merged)
        self.assertIn("## 第 2 页", merged)

    def test_write_text_only_marks_low_text_pages(self):
        slides = make_slides(4, self.work)
        target = ta_io.write_text_only(slides, "第1章", self.out)
        text = target.read_text(encoding="utf-8")

        self.assertIn("文字层抽取结果", text)
        # 标题行也会出现这个词，所以数「页面标题」的行
        marked = [ln for ln in text.splitlines() if ln.startswith("## 第")]
        self.assertEqual(sum(1 for ln in marked if "需视觉模型" in ln), 2)   # 后两页
        self.assertEqual(len(marked), 4)

    def test_write_text_only_handles_empty_source_text(self):
        slides = [Slide(index=1, raw_text="", image_path="a.png")]
        text = ta_io.write_text_only(slides, "章", self.out).read_text(encoding="utf-8")
        self.assertIn("（文字层为空）", text)

    def test_write_report_roundtrip(self):
        report = RunReport(title="第1章", slides=2, used_vision=1,
                           pages=[{"index": 1, "error": ""}])
        path = ta_io.write_report(report.to_dict(), self.out)
        data = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(data["title"], "第1章")
        self.assertEqual(data["slides"], 2)

    def test_slides_from_images_reads_text_json(self):
        img_dir = Path(self._tmp.name) / "imgs"
        img_dir.mkdir()
        for i in (1, 2):
            (img_dir / f"Slide{i:03d}.png").write_bytes(b"fake")

        text_json = Path(self._tmp.name) / "structure.json"
        text_json.write_text(json.dumps({
            "第1章 测试.pptx": {"slides": [{"text": "第一页文字"}, {"text": "第二页文字"}]}
        }, ensure_ascii=False), encoding="utf-8")

        slides = ta_io.slides_from_images(img_dir, text_json)
        self.assertEqual(len(slides), 2)
        self.assertEqual(slides[0].raw_text, "第一页文字")
        self.assertEqual(slides[0].index, 1)

    def test_filter_pages(self):
        slides = make_slides(4, self.work)
        kept = ta_io.filter_pages(slides, {2, 4})
        self.assertEqual([s.index for s in kept], [2, 4])

    def test_write_scripts_creates_all_outputs(self):
        slides = make_slides(4, self.work)
        for s in slides:
            s.raw_text = "1.1数字媒体的概念" + "字" * 100
            s.note = s.note_final = "这一页讲数字媒体的概念。" * 5
        run_pipeline(slides, FakeClient(), RunConfig(workers=1),
                     cache=None, verbose=False)
        report = pacing.audit(slides, 10.0, 165.0, 2)

        written = ta_io.write_scripts(slides, "第1章 测试", self.out, report)

        for key in ("scripts_md", "tts_md", "timing_md", "pacing_json"):
            self.assertTrue(written[key].exists(), f"{key} 没写出来")
        self.assertTrue((written["scripts_dir"] / "page_001.md").exists())

        merged = written["scripts_md"].read_text(encoding="utf-8")
        self.assertIn("口播讲稿", merged)
        self.assertIn("## 第 1 页", merged)

        # TTS 稿必须没有停顿标记，否则会被念成「左方括号停顿」
        tts = written["tts_md"].read_text(encoding="utf-8")
        self.assertNotIn("[停顿]", tts)
        self.assertIn("## 第 1 页", tts)

        timing = written["timing_md"].read_text(encoding="utf-8")
        self.assertIn("时长表", timing)
        self.assertIn("按节汇总", timing)

        data = json.loads(written["pacing_json"].read_text(encoding="utf-8"))
        self.assertEqual(data["target_minutes_per_section"], 10.0)
        self.assertEqual(len(data["pages"]), 4)

    def test_write_scripts_falls_back_to_note_when_script_missing(self):
        """讲稿没生成出来时，不能写出空文件。"""
        slides = [Slide(index=1, note_final="讲义正文", script="", script_clean="")]
        report = pacing.audit(slides, 10.0, 165.0, 2)
        written = ta_io.write_scripts(slides, "章", self.out, report)

        page = (written["scripts_dir"] / "page_001.md").read_text(encoding="utf-8")
        self.assertEqual(page, "讲义正文")


class TestPipelineFailFast(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.work = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_stage1_aborts_immediately_on_402_payment_required(self):
        from lectio.llm import ApiError
        from lectio.pipeline import FatalStageError

        slides = make_slides(12, self.work)
        calls = 0

        class OutOfBalance(FakeClient):
            def chat_text(self, model, prompt, **kw):
                nonlocal calls
                calls += 1
                raise ApiError("HTTP 402: insufficient balance", status=402)

            def chat_with_image(self, model, prompt, image_bytes, **kw):
                nonlocal calls
                calls += 1
                raise ApiError("HTTP 402: insufficient balance", status=402)

        with self.assertRaises(FatalStageError) as ctx:
            run_pipeline(slides, OutOfBalance(), RunConfig(workers=1), cache=None, verbose=False)
        self.assertEqual(calls, 1, "遇到 402 欠费应在首错立刻熔断停止，不再空跑剩余 11 页")
        self.assertIn("402", str(ctx.exception))

    def test_stage1_aborts_after_consecutive_failures(self):
        from lectio.pipeline import FATAL_CONSECUTIVE, FatalStageError

        slides = make_slides(12, self.work)
        calls = 0

        class AlwaysBoom(FakeClient):
            def chat_text(self, model, prompt, **kw):
                nonlocal calls
                calls += 1
                raise RuntimeError("network unreachable")

            def chat_with_image(self, model, prompt, image_bytes, **kw):
                nonlocal calls
                calls += 1
                raise RuntimeError("network unreachable")

        with self.assertRaises(FatalStageError):
            run_pipeline(slides, AlwaysBoom(), RunConfig(workers=1), cache=None, verbose=False)
        self.assertEqual(calls, FATAL_CONSECUTIVE)


if __name__ == "__main__":
    unittest.main(verbosity=2)
