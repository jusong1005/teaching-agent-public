"""全局配置与默认值。

所有默认值都是「开箱可用」的：填一个 API Key 就能跑完整链路。
想换服务商就改 `--base-url` / `--vision-model` / `--text-model`，
任何 OpenAI 兼容端点都可以。
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .pacing import CHAPTER_TARGET_MINUTES, CHARS_PER_MIN, DEFAULT_SECTION_LEVEL, SECTION_TARGET_MINUTES

# ---------------------------------------------------------------- 模型服务

DEFAULT_BASE_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1"
DEFAULT_VISION_MODEL = "qwen3-vl-plus"
DEFAULT_TEXT_MODEL = "qwen3-next-80b-a3b-instruct"

#: 读 API Key 的环境变量名（可换）
API_KEY_ENV = "DASHSCOPE_API_KEY"

# ---------------------------------------------------------------- 渲染

#: 导出 PNG 的尺寸。源课件是 4:3（720x540 pt），1920x1440 是实测的最佳平衡点。
RENDER_WIDTH = 1920
RENDER_HEIGHT = 1440

# ---------------------------------------------------------------- 图片压缩

#: 送模型前把 PNG 压成 JPEG。
#: 实测 1920x1440 PNG 平均 430 KB → 1600 宽 JPEG(q85) 约 122 KB，降 72%。
JPEG_MAX_WIDTH = 1600
JPEG_QUALITY = 85

# ---------------------------------------------------------------- 分流阈值

#: 页面文字量低于这个阈值，就认为「必须看图」，调用视觉模型。
#: 依据：实测 6 份课件 296 页中，19% 的页面文字量 < 60 字，语义基本全在图里。
VISION_REQUIRED_CHARS = 60


def needs_vision(text_len: int, has_figure: bool = False) -> bool:
    """这一页该不该看图：字少（语义在图里），或者字多但页上有内容图（`ppt.detect_figures`）。"""
    return text_len < VISION_REQUIRED_CHARS or bool(has_figure)

# ---------------------------------------------------------------- 网络

DEFAULT_TIMEOUT = 180
DEFAULT_MAX_RETRIES = 3
DEFAULT_WORKERS = 4


@dataclass
class RunConfig:
    """一次运行的全部参数。"""

    api_key: str = ""
    base_url: str = DEFAULT_BASE_URL
    vision_model: str = DEFAULT_VISION_MODEL
    text_model: str = DEFAULT_TEXT_MODEL

    workers: int = DEFAULT_WORKERS
    timeout: int = DEFAULT_TIMEOUT
    max_retries: int = DEFAULT_MAX_RETRIES

    # 推理模型（deepseek-flash / v4-pro 这类）专用：
    # 它们会先花一大笔 token 思考，给少了正文就变成空字符串。
    max_tokens_floor: int = 0       # 所有请求的 max_tokens 至少给这么多（0=按各阶段默认）
    reasoning_effort: str = ""      # 思考档位 low / high / max（空=用服务端默认）
    thinking: str = "auto"          # 思考开关 auto / on / off（off 才是真的不思考，见 llm.THINKING_MODES）

    # 阶段开关（用于做效果对比实验）
    force_vision: bool = False      # 所有页都调视觉模型
    skip_vision: bool = False       # 完全不调视觉模型，只用文字层
    run_coherence: bool = True      # 是否执行阶段③ 衔接优化

    # 质量自检（提示词 P7）
    quality_check: bool = False     # 是否在生成后做质量自检

    # 阶段④ 口播讲稿（借自 speaker 的语速预算模型）
    script: bool = True             # 是否把讲义改写成按节控时的口播讲稿
    section_minutes: float = SECTION_TARGET_MINUTES   # 单个小节的目标上限
    chapter_minutes: float = CHAPTER_TARGET_MINUTES   # 整章目标（一个 PPT 一堂课）
    section_level: int = DEFAULT_SECTION_LEVEL   # 按几级节号分组：1=章 2=节（4.1） 3=小节（4.1.1） 4=知识点
    speech_rate: float = CHARS_PER_MIN                # 口播语速（字/分钟）
    #: 讲得比预算短 15% 以上的页让模型补写一次。默认关：时长是上限，补出来的多半是
    #: 课件里没有的背景和重复（老师说讲稿扯远、凑字数）。命令行 --fill-to-budget 打开
    fill_to_budget: bool = False

    # 断点续跑
    resume: bool = True             # 是否复用已有缓存
    retry_failed: bool = False      # 是否重试「跑过但失败」的页

    #: 输出不合规则时带着原因重写一次（见 contracts.py）。关掉就只检查、不重写
    contract_retry: bool = True
    #: 讲稿里有算式、符号的页，再过一遍模型改成朗读稿（阶段⑤）
    speech_normalize: bool = True

    #: 只生成这些页（--pages）。None = 全部。
    #: 没选中的页**不从章里拿掉**：它们沿用缓存里的结果，时长预算与合并稿仍按整章算。
    only_pages: set[int] | None = None
    #: 产物目录（可选）：真实流水线运行时用于在阶段③后自动生成/读取 `知识点.json`
    out_dir: Path | None = None
    #: 按知识点控时（`section_level == 4`）时传给 `pacing.audit` 的知识点结构
    knowledge_points: dict[str, Any] | None = None

    @classmethod
    def from_env(cls, **overrides) -> "RunConfig":
        """从环境变量构造，再叠加显式参数。"""
        cfg = cls(api_key=os.environ.get(API_KEY_ENV, ""))
        for k, v in overrides.items():
            if v is not None and hasattr(cfg, k):
                setattr(cfg, k, v)
        return cfg

    def vision_decision(self, raw_text: str, has_figure: bool = False) -> bool:
        """这一页要不要看图？字少，或者有内容图（见 `needs_vision`）。"""
        if self.skip_vision:
            return False
        if self.force_vision:
            return True
        return needs_vision(len((raw_text or "").strip()), has_figure)
