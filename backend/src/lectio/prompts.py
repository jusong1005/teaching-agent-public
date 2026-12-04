"""提示词资产：正文在 `prompt_files/*.md`，这里负责加载、校验占位符、算版本指纹。

为什么搬出代码
--------------
提示词以前是这个文件里的十几个大字符串。改一个措辞要改 Python、看 diff 时提示词和
逻辑混在一起，而且**没法知道缓存里的某一页是用哪一版提示词生成的**。
现在一条提示词一个文件，每条有一个内容指纹（`VERSIONS`），生成时记进逐页缓存。

格式刻意简单：纯文本 + `{占位符}`（`str.format` 语法，字面花括号写成 `{{` `}}`）。
没有用 YAML——标准库里没有，为了一层包装引入依赖不值。

占位符是**契约**：`_SPECS` 里写明每条提示词必须有哪些占位符，加载时逐条核对。
少一个（改提示词时误删）或多一个（手滑写了新的），**启动时就报错**，
而不是等跑到那一页才 KeyError。

来源说明
--------
P1 / P2 / P3 / P5 沿用原网页版系统（参赛文档 4.2 节、论文 5.1 节），本项目的改动：

* 阶段① 原提示词写「请忽略PPT页眉与页脚的文字与图片」。实测这 6 份课件没有用页眉页脚
  占位符：视觉上的「页脚」是没有文字的装饰条，「页眉」是每页自己的文本框，里面是章节标题
  （如「3.1.1点位图与矢量图」），是有用信息。所以改成忽略装饰色带、保留左上角章节标题。
* 阶段① 追加文字层原文（`source_text_block`）：原系统只喂图片，视觉模型读小字容易出错，
  给它一份程序提取的原文对账。
* 阶段④（P8~P10）是新增的口播讲稿，设计借自开源项目 speaker：先给论点、每个可见元素
  都要讲到、按语速预算控时。
* P7 质量自检的措辞**极其敏感**，别再加「判定口径」之类的补充：实测加「拿不准不要报」
  → 一条都不报；改成「一条都不能漏」→ 几十条噪音。只约束格式最稳。

排布约定（为了命中服务商的前缀缓存）
------------------------------------
每条提示词**固定不变的规则写在前面，每页不同的内容放在最后**。
DeepSeek、通义等服务商会缓存请求的公共前缀，命中部分按折扣价计费；
把每页都变的内容（讲义、字数目标）写在开头，整条提示词就一个字也缓存不上。
"""

from __future__ import annotations

import hashlib
import os
import string
from pathlib import Path

from .pacing import PAUSE_MARK

PROMPT_DIR = Path(__file__).resolve().parent / "prompt_files"

#: 环境变量：指向一个目录，里面的同名 `.md` 会盖过内置提示词（做提示词实验时用）
OVERRIDE_ENV = "LECTIO_PROMPTS"


class PromptError(RuntimeError):
    """提示词文件缺失，或占位符与约定不符。"""


#: 常量名 → (文件名, 必须出现的占位符)
_SPECS: dict[str, tuple[str, frozenset[str]]] = {
    "PROMPT_SLIDE_TO_NOTE": ("slide_note", frozenset({"source_text_block"})),
    "SOURCE_TEXT_BLOCK": ("source_text_block", frozenset({"raw_text"})),
    "NO_SOURCE_TEXT_BLOCK": ("no_source_text_block", frozenset()),
    # 阶段① 6 类页面（+ 小结/致谢页）专属策略块，拼在公共规则后、动态原文前以兼顾精准与前缀缓存
    "SLIDE_COVER_BLOCK": ("slide_cover", frozenset()),
    "SLIDE_OUTLINE_BLOCK": ("slide_outline", frozenset()),
    "SLIDE_TOC_BLOCK": ("slide_toc", frozenset()),
    "SLIDE_BODY_TEXT_BLOCK": ("slide_body_text", frozenset()),
    "SLIDE_BODY_IMAGE_BLOCK": ("slide_body_image", frozenset()),
    # 正文文字+图片页（图文混排：字够多、页上有内容图）读图时拼入
    "FIGURE_BLOCK": ("figure_block", frozenset()),
    "SLIDE_ENDING_BLOCK": ("slide_ending", frozenset()),
    "PROMPT_TOPIC": ("topic", frozenset({"text"})),
    "PROMPT_COHERENCE": ("coherence", frozenset({"prev_topic", "current_note", "next_topic"})),
    "PROMPT_NOTE_TO_SCRIPT": ("script", frozenset({
        "section", "page", "page_in_section", "section_pages", "prev_tail", "note", "raw_text",
        "char_budget"})),
    # 阶段④ 6 类页面（+ 小结/致谢页）口播讲稿专项策略块
    "SCRIPT_COVER_BLOCK": ("script_cover", frozenset()),
    "SCRIPT_OUTLINE_BLOCK": ("script_outline", frozenset()),
    "SCRIPT_TOC_BLOCK": ("script_toc", frozenset()),
    "SCRIPT_BODY_TEXT_BLOCK": ("script_body_text", frozenset()),
    "SCRIPT_BODY_IMAGE_BLOCK": ("script_body_image", frozenset()),
    "SCRIPT_BODY_MIXED_BLOCK": ("script_body_mixed", frozenset()),
    "SCRIPT_ENDING_BLOCK": ("script_ending", frozenset()),
    "PROMPT_SCRIPT_COMPRESS": ("script_compress", frozenset({"script", "char_budget"})),
    "PROMPT_SCRIPT_EXPAND": ("script_expand", frozenset({
        "script", "note", "raw_text", "char_budget", "current_chars"})),
    "PROMPT_TERM_NORMALIZE": ("term_normalize", frozenset({"script"})),
    "PROMPT_QUALITY_CHECK": ("quality_check", frozenset({"note", "raw_text"})),
    # 图文混排页质检时接在后面，图随消息附上（quality.checks_with_image）
    "QUALITY_FIGURE_BLOCK": ("quality_figure_block", frozenset()),
    "PROMPT_SCRIPT_CHECK": ("script_check", frozenset({"note", "raw_text", "sentences"})),
    "PROMPT_EVAL_JUDGE": ("eval_judge", frozenset({"raw_text", "note", "script"})),
    "PROMPT_EXERCISE_SYSTEM": ("exercise_system", frozenset()),
    # {knowledge} 是 EXERCISE_KNOWLEDGE_BLOCK 填好后的一段（末尾带换行），这一章没有知识点时为空串
    "PROMPT_EXERCISE_USER": ("exercise_user", frozenset({"blocks", "knowledge", "notes"})),
    "EXERCISE_KNOWLEDGE_BLOCK": ("exercise_knowledge", frozenset({"points"})),
    "PROMPT_EXERCISE_EXPLANATION_SYSTEM": ("exercise_explanation_system", frozenset()),
    "PROMPT_EXERCISE_EXPLANATION_USER": ("exercise_explanation_user", frozenset({"questions", "notes"})),
    "PROMPT_EXERCISE_LINK_SYSTEM": ("exercise_link_system", frozenset()),
    "PROMPT_EXERCISE_LINK_USER": ("exercise_link_user", frozenset({"points", "questions"})),
    "PROMPT_KNOWLEDGE_SYSTEM": ("knowledge_system", frozenset()),
    "PROMPT_KNOWLEDGE_USER": ("knowledge_user", frozenset({"outline", "notes"})),
    "PROMPT_KNOWLEDGE_ENRICH_SYSTEM": ("knowledge_enrich_system", frozenset()),
    "PROMPT_KNOWLEDGE_ENRICH_USER": ("knowledge_enrich_user", frozenset({"points", "notes"})),
    "PROMPT_COMPANION_TOPICS_SYSTEM": ("companion_topics_system", frozenset()),
    "PROMPT_COMPANION_TOPICS_USER": ("companion_topics_user", frozenset({"title", "count", "points", "notes"})),
    "PROMPT_COMPANION_GUIDE_SYSTEM": ("companion_guide_system", frozenset()),
    "PROMPT_COMPANION_GUIDE_USER": ("companion_guide_user", frozenset({"title", "points", "notes"})),
    # 「重新识别本页 → 读图模型识别」：把一页渲染图上的文字转写出来（source_text.py）。不属于任何生成阶段
    "PROMPT_SOURCE_RECOGNIZE": ("source_recognize", frozenset()),
}

#: 每个生成阶段用到哪几条提示词（阶段的版本指纹由它们一起决定）
STAGE_PROMPTS: dict[str, tuple[str, ...]] = {
    "stage1_notes": (
        "slide_note", "source_text_block", "no_source_text_block",
        "slide_cover", "slide_outline", "slide_toc",
        "slide_body_text", "slide_body_image", "figure_block", "slide_ending",
    ),
    "stage2_topics": ("topic",),
    "stage3_coherence": ("coherence",),
    "stage4_scripts": (
        "script",
        "script_cover", "script_outline", "script_toc",
        "script_body_text", "script_body_image", "script_body_mixed", "script_ending",
        "script_compress", "script_expand", "script_check",
    ),
    "stage5_speech": ("term_normalize",),
    "quality_check": ("quality_check", "quality_figure_block"),
}


def placeholders(template: str) -> set[str]:
    """模板里用到的占位符名（`{{`、`}}` 这种字面花括号不算）。"""
    return {name.split(".")[0].split("[")[0]
            for _, name, _, _ in string.Formatter().parse(template) if name}


def load(name: str, required: frozenset[str] | set[str]) -> str:
    """读一条提示词并核对占位符。"""
    override = os.environ.get(OVERRIDE_ENV)
    path = PROMPT_DIR / f"{name}.md"
    if override and (Path(override) / f"{name}.md").is_file():
        path = Path(override) / f"{name}.md"
    try:
        # 换行统一成 \n：Windows 上 git 可能把文件检出成 CRLF，那样同一条提示词会算出两个指纹
        text = path.read_text(encoding="utf-8").replace("\r\n", "\n")
    except OSError as e:
        raise PromptError(f"读不到提示词 {path}：{e}") from e
    try:
        found = placeholders(text)
    except ValueError as e:
        raise PromptError(f"提示词 {path.name} 的花括号不配对（字面花括号要写成 {{{{ 和 }}}}）：{e}") from e
    missing, extra = set(required) - found, found - set(required)
    if missing or extra:
        detail = "；".join(filter(None, [
            f"缺少 {sorted(missing)}" if missing else "",
            f"多出 {sorted(extra)}" if extra else ""]))
        raise PromptError(f"提示词 {path.name} 的占位符与约定不符：{detail}")
    return text


def fingerprint(*texts: str) -> str:
    """内容指纹（12 位十六进制）。提示词改一个字它就变。"""
    digest = hashlib.sha256()
    for text in texts:
        digest.update(text.encode("utf-8"))
        digest.update(b"\x00")
    return digest.hexdigest()[:12]


_TEXTS: dict[str, str] = {}
for _const, (_name, _fields) in _SPECS.items():
    _TEXTS[_name] = load(_name, _fields)
    globals()[_const] = _TEXTS[_name]

#: 文件名 → 指纹
VERSIONS: dict[str, str] = {name: fingerprint(text) for name, text in _TEXTS.items()}


def stage_version(stage: str) -> str:
    """一个生成阶段的提示词版本：它用到的几条提示词合起来的指纹。未知阶段返回空串。"""
    names = STAGE_PROMPTS.get(stage)
    return fingerprint(*(_TEXTS[n] for n in names)) if names else ""


# 给类型检查器和读代码的人看：下面这些名字由上面的循环注入
PROMPT_SLIDE_TO_NOTE: str
SOURCE_TEXT_BLOCK: str
NO_SOURCE_TEXT_BLOCK: str
SLIDE_COVER_BLOCK: str
SLIDE_OUTLINE_BLOCK: str
SLIDE_TOC_BLOCK: str
SLIDE_BODY_TEXT_BLOCK: str
SLIDE_BODY_IMAGE_BLOCK: str
FIGURE_BLOCK: str
SLIDE_ENDING_BLOCK: str
QUALITY_FIGURE_BLOCK: str
PROMPT_TOPIC: str
PROMPT_COHERENCE: str
PROMPT_NOTE_TO_SCRIPT: str
SCRIPT_COVER_BLOCK: str
SCRIPT_OUTLINE_BLOCK: str
SCRIPT_TOC_BLOCK: str
SCRIPT_BODY_TEXT_BLOCK: str
SCRIPT_BODY_IMAGE_BLOCK: str
SCRIPT_BODY_MIXED_BLOCK: str
SCRIPT_ENDING_BLOCK: str
PROMPT_SCRIPT_COMPRESS: str
PROMPT_SCRIPT_EXPAND: str
PROMPT_TERM_NORMALIZE: str
PROMPT_QUALITY_CHECK: str
PROMPT_SCRIPT_CHECK: str
PROMPT_EVAL_JUDGE: str
PROMPT_EXERCISE_SYSTEM: str
PROMPT_EXERCISE_USER: str
EXERCISE_KNOWLEDGE_BLOCK: str
PROMPT_EXERCISE_EXPLANATION_SYSTEM: str
PROMPT_EXERCISE_EXPLANATION_USER: str
PROMPT_EXERCISE_LINK_SYSTEM: str
PROMPT_EXERCISE_LINK_USER: str
PROMPT_KNOWLEDGE_SYSTEM: str
PROMPT_KNOWLEDGE_USER: str
PROMPT_KNOWLEDGE_ENRICH_SYSTEM: str
PROMPT_KNOWLEDGE_ENRICH_USER: str
PROMPT_COMPANION_TOPICS_SYSTEM: str
PROMPT_COMPANION_TOPICS_USER: str
PROMPT_COMPANION_GUIDE_SYSTEM: str
PROMPT_COMPANION_GUIDE_USER: str
PROMPT_SOURCE_RECOGNIZE: str

#: 页面分类 → 阶段① 专属提示词块
SLIDE_CATEGORY_BLOCKS: dict[str, str] = {
    "cover": SLIDE_COVER_BLOCK,
    "outline": SLIDE_OUTLINE_BLOCK,
    "toc": SLIDE_TOC_BLOCK,
    "body_text": SLIDE_BODY_TEXT_BLOCK,
    "body_image": SLIDE_BODY_IMAGE_BLOCK,
    "body_mixed": FIGURE_BLOCK,
    "ending": SLIDE_ENDING_BLOCK,
}

#: 页面分类 → 阶段④ 口播讲稿专属提示词块
SCRIPT_CATEGORY_BLOCKS: dict[str, str] = {
    "cover": SCRIPT_COVER_BLOCK,
    "outline": SCRIPT_OUTLINE_BLOCK,
    "toc": SCRIPT_TOC_BLOCK,
    "body_text": SCRIPT_BODY_TEXT_BLOCK,
    "body_image": SCRIPT_BODY_IMAGE_BLOCK,
    "body_mixed": SCRIPT_BODY_MIXED_BLOCK,
    "ending": SCRIPT_ENDING_BLOCK,
}


# ---------------------------------------------------------------- 组装辅助

def adapt_text_only_slide_prompt(prompt: str) -> str:
    """无渲染图（纯文本模式）时，将提示语中的「看图说明」自然适配为基于课件文字提取要点。"""
    text = prompt.replace(
        "现提供课程PPT图片，请严格依据PPT图片内容撰写一段完整的授课文案",
        "现提供课程课件的文字内容，请严格依据课件文字提取要点并撰写一段完整的授课文案",
    )
    text = text.replace(
        "页面上的每一个可见元素都要讲到（按重要性排序）：文字要点、表格（说清行列含义与关键对比）、\n"
        "  图表（标题、坐标轴、系列、图上能看到的数值）、示意图（节点、箭头、先后顺序）、截图（界面状态与关键标签）。\n"
        "  图上没有的数字、单位和结论一律不许编。",
        "课件文字中的每一个实质要点都要讲到（按重要性排序）：核心论点、分级标题、表格对比（行列含义与关键对比）与真实数值。\n"
        "  只依据课件文字提取要点，课件文字里没有的数字、单位和结论一律不许编。",
    )
    text = text.replace(
        "注意：上面的原文仅是从课件文本框直接提取出的文字（图片里的公式、算法框、推导步骤和截图文字不会出现在原文中）。如果图片中与原文对应的同一处文字有差异，以原文为准；\n"
        "如果原文为空或明显不完整（例如只有简短标题），必须完整依据图片内容讲解图中的公式、算法、图表与推导，绝不可只念上面的简短标题。不要凭空补充原文和图片中都没有的知识点。",
        "注意：上面的原文是课件中真实存在的文字。请完全依据上面的课件文字提取要点撰写，不要凭空补充课件文字中没有的知识点。",
    )
    text = text.replace(
        "本页未能从课件中提取到文字，请完全依据图片内容撰写。",
        "本页未能从课件中提取到文字，请简短说明本页无文字要点，不要凭空编造内容。",
    )
    return text


def slide_category_block(page_type: str, *, use_vision: bool = True) -> str:
    """按页面分类与是否附带渲染图，返回阶段①对应的专属提示词块。"""
    kind = str(page_type or "").strip()
    if not kind:
        return ""
    if not use_vision:
        if kind == "body_image":
            return (
                "【当前页面类型：正文纯图片页（当前未附图片，仅依据文字层）】\n"
                "当前未提供页面图像，请严格依据下方课件文字如实简明概括可见要点；"
                "若文字为空，简短说明本页缺少文字要点，绝不凭空编造画面内容。"
            )
        if kind == "body_mixed":
            return SLIDE_BODY_TEXT_BLOCK.strip()
    block = SLIDE_CATEGORY_BLOCKS.get(kind, "")
    return block.strip()


def build_slide_prompt(
    raw_text: str,
    *,
    page_type: str = "",
    use_vision: bool = True,
) -> str:
    """组装阶段①提示词：公共教学底线前缀 + 页面分类专属策略块 + 本页文字层原文。

    分类策略块排在公共规则之后、每页原文之前：既让不同页共享公共前缀缓存，
    又让同类型页面连同分类规则一并命中前缀缓存。
    """
    raw = (raw_text or "").strip()
    source_block = SOURCE_TEXT_BLOCK.format(raw_text=raw) if raw else NO_SOURCE_TEXT_BLOCK
    cat_block = slide_category_block(page_type, use_vision=use_vision)
    combined = f"\n{cat_block}\n{source_block}" if cat_block else source_block
    rendered = PROMPT_SLIDE_TO_NOTE.format(source_text_block=combined)
    return rendered if use_vision else adapt_text_only_slide_prompt(rendered)


def build_script_prompt(
    note: str,
    raw_text: str,
    section: str = "",
    page: int = 0,
    page_in_section: int = 1,
    section_pages: int = 1,
    prev_tail: str = "",
    char_budget: int = 0,
    max_pauses: int = 2,
    style_hint: str = "",
    page_type: str = "",
) -> str:
    """组装阶段④ 的口播讲稿提示词。

    文字层为空时不留空档，明确告诉模型「这页没有原文可对账」，
    免得它把「原文为空」理解成「可以自由发挥」。
    `style_hint` 与分类策略块放在固定规则末尾、每页动态内容之前，保证整章仍命中前缀缓存。
    """
    raw = (raw_text or "").strip() or "（本页没有可用的文字层，请完全依据讲义来写，不要补充讲义之外的内容）"
    tail = (prev_tail or "").strip() or "（本页是这一节的第一页，没有上一页）"
    rendered = PROMPT_NOTE_TO_SCRIPT.format(
        section=section or "未编号",
        page=page,
        page_in_section=page_in_section,
        section_pages=section_pages,
        prev_tail=tail,
        note=(note or "").strip(),
        raw_text=raw,
        char_budget=char_budget,
    )
    hint = (style_hint or "").strip()
    if hint:
        block = f"【教师统一授课风格要求（在不违背忠于课件事实的前提下优先遵循）】\n{hint}\n\n"
        anchor = "只输出讲稿正文"
        if anchor in rendered:
            rendered = rendered.replace(anchor, block + anchor, 1)
        else:
            rendered = block + rendered
    cat = SCRIPT_CATEGORY_BLOCKS.get(str(page_type or "").strip(), "").strip()
    if cat:
        anchor_dyn = "\n【本节】"
        if anchor_dyn in rendered:
            rendered = rendered.replace(anchor_dyn, f"\n{cat}\n\n【本节】", 1)
        else:
            rendered = f"{cat}\n\n{rendered}"
    return rendered


def build_expand_prompt(
    script: str,
    note: str,
    raw_text: str,
    char_budget: int,
) -> str:
    """组装阶段④ 的「讲不够，补足」提示词。"""
    from .pacing import count_spoken_chars          # 局部导入，避免循环

    return PROMPT_SCRIPT_EXPAND.format(
        script=(script or "").strip(),
        note=(note or "").strip(),
        raw_text=(raw_text or "").strip() or "（本页没有可用的文字层）",
        char_budget=char_budget,
        current_chars=count_spoken_chars(script),
    )


def build_script_check_prompt(sentences: list[str], note: str, raw_text: str) -> str:
    """组装阶段④ 成稿检查的提示词：讲稿按句编号，让模型挑出编造、扯远、凑字数的句子。"""
    numbered = "\n".join(f"{i}. {s}" for i, s in enumerate(sentences, start=1))
    return PROMPT_SCRIPT_CHECK.format(
        note=(note or "").strip(),
        raw_text=(raw_text or "").strip() or "（本页没有可用的文字层）",
        sentences=numbered,
    )


def build_compress_prompt(script: str, char_budget: int) -> str:
    """组装阶段④ 的超预算压缩提示词。"""
    return PROMPT_SCRIPT_COMPRESS.format(
        script=(script or "").strip(),
        char_budget=char_budget,
    )


def build_exercise_user_prompt(
    blocks: str,
    knowledge: str,
    notes: str,
    custom_prompt: str = "",
) -> str:
    """组装出题用户提示词，并在有教师自定义命题要求时将其注入正文规则之前。"""
    rendered = PROMPT_EXERCISE_USER.format(
        blocks=blocks,
        knowledge=knowledge,
        notes=notes,
    )
    req = (custom_prompt or "").strip()
    if not req:
        return rendered
    req_block = (
        "【教师自定义命题要求（请在不破坏 JSON 格式、题干自包含与准确性的前提下优先遵循）】\n"
        f"{req}\n\n"
    )
    anchor = "返回 JSON 对象格式："
    if anchor in rendered:
        return rendered.replace(anchor, req_block + anchor, 1)
    return req_block + rendered
