"""数据模型。

只用 dataclass，不引入 pydantic —— 后端当前阶段不需要校验框架，
少一个依赖就少一份打包负担。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class Slide:
    """一页幻灯片在整条链路中的全部状态。"""

    index: int = 0                  # 1 起的页码
    raw_text: str = ""              # 从 PPT 文字层抽取的原文（关键：作为模型的对账依据）
    image_path: str = ""            # 渲染出的图片路径
    #: 页上有内容图（设备照片、结构图、流程图、截图、图表…），见 `ppt.detect_figures`。
    #: 每次从课件里重新认，不进缓存。文字再多，有图也走读图
    has_figure: bool = False
    #: 6 类细粒度页面分类（外加兼容 ending）：
    #: `cover` 封面页 / `outline` 大纲页 / `toc` 目录页 /
    #: `body_text` 正文纯文字页 / `body_image` 正文纯图片页 / `body_mixed` 正文文字+图片页 / `ending` 小结/致谢页。
    #: 空串表示尚未分类；用于分流对应分类的专属提示词与模型策略。
    page_type: str = ""

    note: str = ""                  # 阶段① 初稿
    topic: str = ""                 # 阶段② 主题
    note_final: str = ""            # 阶段③ 终稿（讲义）

    # ---- 阶段④ 口播讲稿（按节控时，借自 speaker 的语速预算模型）
    script: str = ""                # 口播讲稿，含 [停顿] 标记（排练用）
    script_clean: str = ""          # 剥掉标记的干净稿（送 TTS）
    #: 朗读稿：只有讲稿里带算式、符号的页才有（见 pipeline.stage5_speech）。
    #: 语音合成优先念它；`script_tts_src` 是它对应的那一版讲稿的指纹，讲稿一改就作废。
    script_tts: str = ""
    script_tts_src: str = ""
    section: str = ""               # 所属节号，如 "1.1.1"（由文字层识别）
    char_budget: int = 0            # 本页口播字数目标
    compressed: bool = False        # 是否因为超预算被压缩过
    expanded: bool = False          # 是否因为讲不够被补足过

    used_vision: bool = False       # 这一页是否真的调用了视觉模型
    #: 读图模型转写出的原文：老师在「课件原文」页签点「重新识别本页」得到的（见 source_text.py）。
    #: 空 = 没识别过。每次生成前由 `source_text.apply` 按 `原文识别.json` 填，不进逐页缓存
    recognized_text: str = ""
    error: str = ""
    #: 重写一次之后仍不合输出规则的条目：阶段名 → 违规说明（见 contracts.py）。
    #: 不是失败（内容照用），是给人复核的线索。
    contract_issues: dict[str, list[str]] = field(default_factory=dict)
    seconds: float = 0.0

    @property
    def text_len(self) -> int:
        return len((self.raw_text or "").strip())

    @property
    def text_scarce(self) -> bool:
        """字少到语义基本都在图里（`VISION_REQUIRED_CHARS`）。质检据此放过读图页的「编造」"""
        from .config import VISION_REQUIRED_CHARS
        return self.text_len < VISION_REQUIRED_CHARS

    @property
    def source_text(self) -> str:
        """课件原文：给模型对账、给老师看的那一份。读图识别过用识别结果，否则是文字层。

        一页走不走读图**不看它**，仍只看文字层（`text_len` / `text_scarce`）：
        图片页识别出字以后照样要看图。
        """
        return self.recognized_text or self.raw_text

    @property
    def body(self) -> str:
        """最终该输出哪一版讲义（逐级兜底，保证不空）。"""
        return self.note_final or self.note or self.source_text

    @property
    def script_body(self) -> str:
        """最终该输出哪一版讲稿（逐级兜底，保证不空）。"""
        return self.script or self.script_clean or self.body

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["text_len"] = self.text_len
        return d


@dataclass
class CallRecord:
    """一次模型调用记录，用于成本统计与排错。"""

    model: str = ""
    ok: bool = False
    seconds: float = 0.0
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    #: 推理模型（deepseek-flash / v4-pro 这类）的思考 token。
    #: 它们**也算钱**，而且经常比正文还多，所以必须单独记一笔。
    reasoning_tokens: int | None = None
    error: str = ""


@dataclass
class RunReport:
    """一次运行的汇总报告，落成 report.json。"""

    title: str = ""
    slides: int = 0
    used_vision: int = 0
    total_seconds: float = 0.0
    stage_seconds: dict[str, float] = field(default_factory=dict)
    calls: list[dict[str, Any]] = field(default_factory=list)
    pages: list[dict[str, Any]] = field(default_factory=list)

    #: 本次复用了多少页缓存（断点续跑省下的工作量）
    cached_pages: int = 0
    #: 质量自检结果摘要（未开启时为 None）
    quality: dict[str, Any] | None = None
    #: 讲稿时长审计（未生成讲稿时为 None）
    pacing: dict[str, Any] | None = None

    @property
    def prompt_tokens(self) -> int:
        return sum(c.get("prompt_tokens") or 0 for c in self.calls)

    @property
    def completion_tokens(self) -> int:
        return sum(c.get("completion_tokens") or 0 for c in self.calls)

    @property
    def reasoning_tokens(self) -> int:
        """其中有多少是「思考」花掉的（推理模型专用，已含在 completion 里）。"""
        return sum(c.get("reasoning_tokens") or 0 for c in self.calls)

    @property
    def seconds_per_slide(self) -> float:
        return round(self.total_seconds / self.slides, 2) if self.slides else 0.0

    @property
    def failed(self) -> list[dict[str, Any]]:
        return [{"page": p["index"], "error": p["error"]}
                for p in self.pages if p.get("error")]

    def to_dict(self) -> dict[str, Any]:
        d = {
            "title": self.title,
            "slides": self.slides,
            "used_vision": self.used_vision,
            "total_seconds": round(self.total_seconds, 1),
            "seconds_per_slide": self.seconds_per_slide,
            "stage_seconds": {k: round(v, 1) for k, v in self.stage_seconds.items()},
            "cached_pages": self.cached_pages,
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "reasoning_tokens": self.reasoning_tokens,
            "failed": self.failed,
            "calls": self.calls,
            "pages": self.pages,
        }
        if self.quality is not None:
            d["quality"] = self.quality
        if self.pacing is not None:
            d["pacing"] = self.pacing
        return d
