#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""把单个混合标注文件的**全部标注内容**渲染成一本「标注演示 PDF」。

与 `export_annotation_pdfs.py`（批量明细导出）的区别：那份脚本只排版标注
结果（知识片段 + 图表截图），本脚本面向“演示/评审”，把**正文**也完整渲染，
并叠加标注可视化：

    封面  →  Markdown 正文（含文字标注高亮 / 图片 / 公式）  →  图表公式截图  →  知识清单

分层设计（为什么这么切）：
1. 数据层  load_source()        —— 只读文件目录，产出不可变的数据字典；
2. 解析层  parse_markdown()     —— Markdown → 结构化 block 列表，与排版解耦；
3. 视觉层  SpanHighlighter / FormulaRenderer / 样式工厂 —— 只负责“把内容变成
           platypus flowable”，不读目录、不写状态，便于单独测试与替换；
4. 组装层  build_story()        —— 纯函数式拼装 story，输入输出都是内存对象；
5. 渲染层  render_pdf() + CLI   —— 唯一的 I/O 出口。

复用约定：字体注册、图片压缩、FitImage（自适应版心高度）、页眉页脚回调、
页码回填 canvas 全部 `from export_annotation_pdfs import ...`，保证两份 PDF
的规范一致；本文件只做**增量样式**，不修改那份脚本。

容错策略（演示场景不能因为一处数据问题就整本失败）：
- 正文图片缺失 / 损坏 → 红色占位段，继续渲染；
- 公式 mathtext 兼容不了 → 逐级“清洗候选式”重试，仍失败则输出等宽原文段；
- Markdown 内嵌 HTML 表格（本样本有 7 处）→ 退化为纯文本表格快照；
- 单个 block 渲染异常 → 记入统计并跳过该 block。

用法（Windows，建议先 set PYTHONIOENCODING=utf-8）：
    cd /d H:\\Git\\1CF_win11\\数据标注与分类工具
    E:\\Anaconda\\envs\\CFwin11\\python.exe export_annotation_demo_pdf.py
    E:\\Anaconda\\envs\\CFwin11\\python.exe export_annotation_demo_pdf.py ^
        --file-dir "...\\files\\GB_T 33061.1-2016" ^
        --output "...\\标注演示文档\\GB_T 33061.1-2016_标注演示.pdf"

依赖：reportlab、Pillow、matplotlib、pypdf（可选，仅用于回读页数）。
"""

from __future__ import annotations

import argparse
import io
import logging
import re
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple
from xml.sax.saxutils import escape

PROJECT_ROOT = Path(__file__).resolve().parent
# 复用同目录的导出脚本：作为库 import，必须保证项目根在 sys.path 首位
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from export_annotation_pdfs import (  # noqa: E402  - 必须在 sys.path 调整之后导入
    CONTENT_W,
    HEADER_COLOR,
    HEADER_TITLE_RIGHT,
    MARGIN_BOTTOM,
    MARGIN_LR,
    MARGIN_TOP,
    PX_PER_PT,
    SPAN_LABEL_COLOR,
    NumberedCanvas,
    as_int,
    build_styles,
    clean_text,
    compress_image,
    escape_paragraph,
    extract_standard_number,
    find_asset_path,
    format_updated_at,
    kind_badge_html,
    load_json,
    make_header_callback,
    register_chinese_font,
)
from export_annotation_pdfs import FitImage  # noqa: E402  - 显式列出，便于 IDE 跳转

from reportlab.lib import colors  # noqa: E402
from reportlab.lib.enums import TA_CENTER, TA_LEFT  # noqa: E402
from reportlab.lib.pagesizes import A4  # noqa: E402
from reportlab.lib.styles import ParagraphStyle  # noqa: E402
from reportlab.lib.units import mm  # noqa: E402
from reportlab.platypus import (  # noqa: E402
    BaseDocTemplate,
    Frame,
    NextPageTemplate,
    PageBreak,
    PageTemplate,
    Paragraph,
    Spacer,
)
from reportlab.platypus.flowables import HRFlowable  # noqa: E402


# ---------------------------------------------------------------- 常量与配置

_EXAMPLE_TAIL = (
    "mixed_annotation",
    "backend",
    "data",
    "里程碑2备份",
    "projects",
    "国标v4.3黄泽川v2",
    "files",
    "GB_T 33061.1-2016",
)
DEFAULT_FILE_DIR = PROJECT_ROOT.joinpath(*_EXAMPLE_TAIL)
DEFAULT_OUTPUT_DIR = (
    PROJECT_ROOT / "mixed_annotation" / "backend" / "data" / "里程碑2备份" / "标注演示文档"
)
DEFAULT_HEADER_TITLE = HEADER_TITLE_RIGHT
DEFAULT_FONT_PATH = Path(r"C:\Windows\Fonts\simhei.ttf")
DEFAULT_MAX_IMAGE_WIDTH = 1200
DEFAULT_JPEG_QUALITY = 85

HIGHLIGHT_BG = "#FFF3A0"          # 文字标注高亮底色（需求指定）
FORMULA_BG = "#F6F8FA"            # 公式兜底/表格回退的浅灰底
BODY_TEXT_COLOR = "#1F2328"
HEADING_COLOR = "#0D1117"
MUTED_COLOR = HEADER_COLOR

FORMULA_DPI = 200                 # 公式位图分辨率：1 pt ≈ 2.78 px，打印清晰且体积可控
FORMULA_FONT_SIZE = 13.0
FORMULA_MAX_HEIGHT = 170.0        # 单条公式最大显示高度（pt）
BODY_IMAGE_MAX_HEIGHT = 380.0     # 正文插图最大显示高度（pt），避免“一图一页”
# 图表章节：一页要能放下“标题 + 2 张图”，否则整章一半是空白
FIGURE_IMAGE_MAX_HEIGHT = 330.0

MIN_CONTAIN_LEN = 8               # 整段被标注包含时的最短归一化长度，抑制短句误命中
MAX_OCCURRENCES = 3               # 同一标注在单段内最多高亮几次，避免刷屏
LABEL_INLINE_MIN_LEN = 12         # 只有足够长的高亮片段才追加行内 label，减少噪声

IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif"}

# 标准号展示形式：extract_standard_number 会保留目录名里的下划线写法
# （GB_T 33061.1-2016），但标准本身的规范写法是 GB/T ...，封面上按规范显示。
_STANDARD_PREFIX_RE = re.compile(
    r"^(GB|GJB|HB|QJ|JJG|JJF)[\s_\-]*([TZ])?(?=\s|\d)", re.IGNORECASE
)


def standard_display_number(value: str) -> str:
    """把 `GB_T 33061.1-2016` 规范化为 `GB/T 33061.1-2016`；无法识别时原样返回。"""

    def _replace(match: re.Match) -> str:
        family = (match.group(1) or "").upper()
        suffix = (match.group(2) or "").upper()
        return "%s/%s" % (family, suffix) if suffix else family

    text = clean_text(value)
    return _STANDARD_PREFIX_RE.sub(_replace, text) if text else ""

# Markdown block 类型常量：用字符串而不是 Enum，方便调试时直接打印
BLOCK_HEADING = "heading"
BLOCK_PARAGRAPH = "paragraph"
BLOCK_IMAGE = "image"
BLOCK_FORMULA = "formula"
BLOCK_TABLE = "table"

logger = logging.getLogger("annotation_demo")


# ---------------------------------------------------------------- 数据层


def read_text(path: Path) -> str:
    """读取 UTF-8 文本；文件缺失/编码异常时返回空串（由调用方降级）。"""
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        logger.warning("读取失败 %s：%s", path, exc)
        return ""


def count_body_images(images_dir: Path) -> int:
    """统计 markdown/images 下的正文图片数量（目录可能不存在）。"""
    if not images_dir.is_dir():
        return 0
    return sum(
        1
        for item in images_dir.iterdir()
        if item.is_file() and item.suffix.lower() in IMAGE_SUFFIXES
    )


def load_source(file_dir: Path) -> Dict[str, Any]:
    """读取一个标注文件目录，返回渲染所需的全部数据（只读，不写回）。"""
    meta = load_json(file_dir / "meta.json")
    annotations = load_json(file_dir / "annotations.json")
    meta = meta if isinstance(meta, dict) else {}
    annotations = annotations if isinstance(annotations, dict) else {}

    markdown_dir = file_dir / "markdown"
    markdown_text = read_text(markdown_dir / "result.md")
    blocks = parse_markdown(markdown_text)

    spans = [s for s in (annotations.get("spans") or []) if isinstance(s, dict)]
    spans.sort(key=lambda s: (as_int(s.get("start"), 0), as_int(s.get("id"), 0)))
    figures = [f for f in (annotations.get("figures") or []) if isinstance(f, dict)]
    figures.sort(key=lambda f: (as_int(f.get("page"), 0), clean_text(f.get("id"))))

    raw_name = clean_text(meta.get("name")) or file_dir.name
    file_basename = raw_name[:-4] if raw_name.lower().endswith(".pdf") else raw_name
    standard_number = extract_standard_number(file_basename) or file_basename
    standard_display = standard_display_number(standard_number) or standard_number

    counts = {"figure": 0, "table": 0, "formula": 0}
    for figure in figures:
        kind = clean_text(figure.get("kind")) or "figure"
        counts[kind] = counts.get(kind, 0) + 1

    return {
        "file_dir": file_dir,
        "meta": meta,
        "annotations": annotations,
        "spans": spans,
        "figures": figures,
        "kind_counts": counts,
        "markdown_dir": markdown_dir,
        "markdown_text": markdown_text,
        "blocks": blocks,
        "body_image_count": count_body_images(markdown_dir / "images"),
        "body_image_refs": sum(1 for b in blocks if b["type"] == BLOCK_IMAGE),
        "file_basename": file_basename,
        "standard_number": standard_number,
        "standard_display": standard_display,
    }


def pick_subject_title(blocks: Sequence[Dict[str, Any]]) -> str:
    """从正文一级标题里挑一个有信息量的中文题名，用于封面副标题。

    样本首个 h1 是「中华人民共和国国家标准」，属于版式套话，跳过更合适。
    """
    candidates = [
        b["text"]
        for b in blocks
        if b["type"] == BLOCK_HEADING
        and as_int(b.get("level"), 1) == 1
        and b["text"]
        and not re.search(r"国家标准|标准\s*$", b["text"])
        and re.search(r"[\u4e00-\u9fff]", b["text"])
        and len(b["text"]) >= 4
    ]
    return candidates[0] if candidates else ""


# ---------------------------------------------------------------- 解析层

_IMAGE_LINE_RE = re.compile(r"^\s*!\[[^\]]*\]\(\s*([^)\s]+)(?:\s+\"[^\"]*\")?\s*\)\s*$")
_HEADING_RE = re.compile(r"^\s{0,3}(#{1,6})\s+(.*?)\s*$")
_TABLE_OPEN_RE = re.compile(r"<table\b", re.IGNORECASE)
_TABLE_CLOSE_RE = re.compile(r"</table\s*>", re.IGNORECASE)
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_INLINE_MATH_RE = re.compile(r"\$([^$]*)\$")
_CELL_JOIN = " ｜ "


# -- 行内公式降噪：把 PDF 识别出来的 LaTeX 片段摊平成可读文本 ---------------
#
# 为什么需要：源 Markdown 的行内公式是 XeTeX 风格的原始 LaTeX
# （如 `M ^ { \prime }`），直接印在正文里既难读、也会让“去空白归一化”与
# annotations.json 里的真实文本（M′）对不上。这里只做**单向展示降噪**：
# 不追求可逆，也不影响任何源数据。

_LATEX_SYMBOLS = {
    "alpha": "α", "beta": "β", "gamma": "γ", "delta": "δ", "epsilon": "ε",
    "varepsilon": "ε", "zeta": "ζ", "eta": "η", "theta": "θ", "vartheta": "ϑ",
    "iota": "ι", "kappa": "κ", "varkappa": "κ", "lambda": "λ", "mu": "μ",
    "nu": "ν", "xi": "ξ", "pi": "π", "rho": "ρ", "sigma": "σ", "tau": "τ",
    "upsilon": "υ", "phi": "φ", "varphi": "φ", "chi": "χ", "psi": "ψ",
    "omega": "ω", "Gamma": "Γ", "Delta": "Δ", "Theta": "Θ", "Lambda": "Λ",
    "Xi": "Ξ", "Pi": "Π", "Sigma": "Σ", "Phi": "Φ", "Psi": "Ψ", "Omega": "Ω",
    # 注意：下面这些符号刻意用 SimHei 覆盖得到的写法（∗→*、∼→~ 等），
    # 否则会印成方框；见 _GLYPH_FALLBACK 的说明。
    "prime": "′", "bullet": "·", "times": "×", "cdot": "·", "pm": "±",
    "mp": "±", "leq": "≤", "le": "≤", "geq": "≥", "ge": "≥", "neq": "≠",
    "ne": "≠", "approx": "≈", "equiv": "≡", "infty": "∞", "partial": "d",
    "nabla": "Δ", "sum": "∑", "prod": "∏", "int": "∫", "circ": "°",
    "deg": "°", "angle": "∠", "perp": "⊥", "parallel": "∥", "to": "→",
    "rightarrow": "→", "leftarrow": "←", "Rightarrow": "=>", "in": "∈",
    "notin": "不属于", "subset": "包含于", "cup": "∪", "cap": "∩",
    "forall": "任意", "exists": "存在", "propto": "∝", "sim": "~",
    "simeq": "≈", "cong": "≈", "ast": "*", "star": "*", "oplus": "⊕",
    "otimes": "×", "hbar": "h", "ell": "l", "vert": "|", "Vert": "‖",
    "lbrace": "{", "rbrace": "}", "langle": "<", "rangle": ">",
    "cdots": "…", "ldots": "…", "dots": "…", "therefore": "∴",
    "because": "∵",
}
_LATEX_FUNCS = {
    "tan": "tan", "sin": "sin", "cos": "cos", "cot": "cot", "sec": "sec",
    "csc": "csc", "exp": "exp", "ln": "ln", "log": "log", "lg": "lg",
    "max": "max", "min": "min", "lim": "lim", "arg": "arg", "sup": "sup",
    "inf": "inf", "det": "det", "mod": "mod", "sinh": "sinh", "cosh": "cosh",
    "tanh": "tanh", "arcsin": "arcsin", "arccos": "arccos", "arctan": "arctan",
}
_LATEX_STYLE_CMDS = {
    "mathrm", "text", "textrm", "textit", "textbf", "textsf", "texttt",
    "pmb", "boldsymbol", "bm", "mathbf", "mathit", "mathcal", "mathbb",
    "operatorname", "mbox", "hbox", "textnormal",
}
_LATEX_ACCENT_CMDS = {
    "overline", "underline", "bar", "hat", "vec", "tilde", "widehat",
    "widetilde", "dot", "ddot", "overrightarrow",
}
_LATEX_DROP_CMDS = {
    "left", "right", "big", "Big", "bigg", "Bigg", "bigl", "bigr", "biggl",
    "biggr", "displaystyle", "textstyle", "scriptstyle", "limits", "nolimits",
    "nonumber", "notag", "tag", "label", "not", "quad", "qquad", "thinspace",
    "medspace", "thickspace", "enspace", "hfill", "space", "hspace", "vspace",
}
_LATEX_CONTROL = {" ": " ", ",": "", ";": "", ":": "", "!": "", "\\": " ",
                  "{": "{", "}": "}", "%": "%", "&": "&", "#": "#"}

# SimHei（GB2312/GBK 覆盖）缺少不少数学/排版字符，缺字会被印成方框。
# 这里给出“能读就行”的等效写法；顺序在 _clean_inline 最后统一兜底。
_GLYPH_FALLBACK = {
    "−": "-", "‑": "-", "⋅": "·", "¶": "", "†": "", "•": "·", "∓": "±",
    "∂": "d", "∇": "Δ", "⇒": "=>", "∉": "不属于", "⊂": "包含于", "∀": "任意",
    "∃": "存在", "∼": "~", "≃": "≈", "≅": "≈", "∗": "*", "⋆": "*",
    "⊗": "×", "ℏ": "h", "ℓ": "l", "⟨": "<", "⟩": ">", "⋯": "…", "≢": "≠",
    "⁰": "0", "¹": "1", "²": "^2", "³": "^3", "⁴": "4", "⁵": "5", "⁶": "6",
    "⁷": "7", "⁸": "8", "⁹": "9", "⁺": "+", "⁻": "-", "⁼": "=", "⁽": "(",
    "⁾": ")", "ⁿ": "n", "\u00a0": " ", "\u200b": "",
}


def _sanitize_display(text: str) -> str:
    """按 SimHei 的实际字形覆盖做兜底替换，避免正文出现“方框字”。"""
    if not text:
        return text
    return "".join(_GLYPH_FALLBACK.get(char, char) for char in text)


def _read_group(text: str, start: int) -> Tuple[str, int]:
    """从 text[start] == '{' 读取配对花括号内容，返回 (内容, 结束下标)。"""
    depth = 0
    for index in range(start, len(text)):
        char = text[index]
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return text[start + 1:index], index + 1
    return text[start + 1:], len(text)


def _wrap_operand(value: str) -> str:
    """给含运算符的操作数补括号，避免 `a+b/c` 之类的优先级歧义。"""
    text = value.strip()
    if not text:
        return "?"
    if re.fullmatch(r"[\w′″\.]+", text):
        return text
    return "(%s)" % text


def _decorate_script(text: str, marker: str) -> str:
    """把上下标降为行内记法：数字/短字母用 `^2`、`_A`，单位符号直接并列。

    为什么不使用 Unicode 上标：SimHei 没有上标字形（¹²³ 全部缺字），
    印出来是方框；`^` 记法在中文技术文档里同样通用且不会丢字。
    """
    value = text.strip()
    if not value:
        return ""
    if value in {"′", "″", "‴", "*", "°", "-", "+", "="}:
        return value
    compact = re.sub(r"\s+", "", value)
    if re.fullmatch(r"[-+]?[\d.]+", compact) or re.fullmatch(r"[A-Za-z]{1,3}", compact):
        return marker + compact
    return value


def _render_math_command(cmd: str, args: Sequence[str]) -> str:
    arg0 = _flatten_math(args[0]) if args else ""
    if cmd == "frac" and len(args) >= 2:
        return "%s/%s" % (
            _wrap_operand(_flatten_math(args[0])),
            _wrap_operand(_flatten_math(args[1])),
        )
    if cmd == "sqrt":
        return "√" + _wrap_operand(arg0)
    if cmd in _LATEX_STYLE_CMDS or cmd in _LATEX_ACCENT_CMDS:
        return arg0
    if cmd in _LATEX_DROP_CMDS:
        return " " if cmd in {"quad", "qquad", "enspace", "space"} else ""
    if cmd in _LATEX_FUNCS:
        return _LATEX_FUNCS[cmd]
    if cmd in _LATEX_SYMBOLS:
        return _LATEX_SYMBOLS[cmd]
    return ""  # 未知宏整体丢弃，不能让反斜杠漏到正文里


def _flatten_math(latex: str) -> str:
    """把一段 LaTeX 摊平成可读文本（结构命令递归展开，上下标降为同行）。"""
    out: List[str] = []
    index = 0
    length = len(latex)
    while index < length:
        char = latex[index]
        if char == "\\":
            match = re.match(r"\\([A-Za-z]+)", latex[index:])
            if not match:                       # 控制符：\  \, \; ...
                control = latex[index + 1:index + 2]
                out.append(_LATEX_CONTROL.get(control, control))
                index += 2
                continue
            cmd = match.group(1)
            index += match.end()
            args: List[str] = []
            while True:                          # 收集紧跟的参数组
                probe = index
                while probe < length and latex[probe] == " ":
                    probe += 1
                if probe < length and latex[probe] == "{":
                    inner, index = _read_group(latex, probe)
                    args.append(inner)
                else:
                    break
            out.append(_render_math_command(cmd, args))
            continue

        if char == "{":                          # 裸分组直接展开
            inner, index = _read_group(latex, index)
            out.append(_flatten_math(inner))
            continue

        if char in "^_":                         # 上下标降为同行
            index += 1
            while index < length and latex[index] == " ":
                index += 1
            if index < length and latex[index] == "{":
                inner, index = _read_group(latex, index)
            elif index < length:
                inner, index = latex[index], index + 1
            else:
                inner = ""
            flattened = _flatten_math(inner)
            out.append(
                _decorate_script(flattened, "^" if char == "^" else "_")
            )
            continue

        if char == "~":                          # LaTeX 不换行空格
            out.append(" ")
            index += 1
            continue

        out.append(char)
        index += 1

    text = "".join(out)
    text = re.sub(r"[ \t]{2,}", " ", text)
    # 连续撇号合并成 ″ / ‴（源数据里 ^{\prime \prime} 常带空格）
    text = re.sub(r"′\s*′\s*′", "‴", text)
    text = re.sub(r"′\s*′", "″", text)
    text = text.replace("′′", "″").replace("′′′", "‴")
    return text


def _clean_inline(text: str) -> str:
    """正文行内清洗：公式降噪 + 还原转义 + 字形兜底。

    只作用于**展示文本**：源文件与 annotations.json 的字符偏移都不受影响。
    """
    text = _INLINE_MATH_RE.sub(lambda match: _flatten_math(match.group(1)), text)
    text = text.replace("$", "")                 # 未配对的定界符直接丢掉
    text = re.sub(r"\\([\\`*_{}\[\]()#+\-.!])", r"\1", text)
    text = _sanitize_display(text)
    text = re.sub(r"[ \t]+(?=[_^])", "", text)
    text = re.sub(r"[ \t]+(?=[、，。；：！？）】」』,.;:])", "", text)
    text = re.sub(r"[ \t]{2,}", " ", text)
    return text


def html_table_to_text(raw: str) -> str:
    """把 Markdown 里的内嵌 HTML 表格降级为纯文本行（单元格用“｜”分隔）。

    为什么降级而不是真渲染表格：源数据的 rowspan/colspan 组合极不规则，
    重建网格极易错位；演示 PDF 只需保住“有这张表、内容可读”。
    """
    text = re.sub(r"<img\b[^>]*>", "〔图片〕", raw, flags=re.IGNORECASE)
    text = re.sub(r"</t[dh]\s*>\s*<t[dh]\b[^>]*>", _CELL_JOIN, text, flags=re.IGNORECASE)
    text = _HTML_TAG_RE.sub("", text)
    text = text.replace("<", "").replace(">", "")
    lines: List[str] = []
    for line in text.splitlines():
        line = _clean_inline(line).strip()
        line = re.sub(r"[ \t]{2,}", " ", line)
        if line:
            lines.append(line)
    return "\n".join(lines)


def parse_markdown(markdown_text: str) -> List[Dict[str, Any]]:
    """把 Markdown 拆成块列表：heading / paragraph / image / formula / table。

    行级状态机比正则整篇替换更可控：它保留“空行分段、块内换行”的语义，
    也让后续高亮可以按“块”为单位做归一化匹配。
    """
    blocks: List[Dict[str, Any]] = []
    buffer: List[str] = []
    lines = markdown_text.replace("\r\n", "\n").replace("\r", "\n").split("\n")

    def flush_paragraph() -> None:
        if not buffer:
            return
        raw = "\n".join(buffer).strip()
        buffer.clear()
        if not raw:
            return
        blocks.append({"type": BLOCK_PARAGRAPH, "text": _clean_inline(raw), "raw": raw})

    index = 0
    while index < len(lines):
        line = lines[index]
        stripped = line.strip()

        if not stripped:                     # 空行 = 段落分隔
            flush_paragraph()
            index += 1
            continue

        if stripped == "$$":                 # 独占一行的公式块
            flush_paragraph()
            index += 1
            body: List[str] = []
            while index < len(lines) and lines[index].strip() != "$$":
                body.append(lines[index].strip())
                index += 1
            index += 1                       # 跳过收尾的 $$
            latex = "\n".join(part for part in body if part).strip()
            if latex:
                blocks.append({"type": BLOCK_FORMULA, "latex": latex})
            continue

        if _TABLE_OPEN_RE.search(line):      # 内嵌 HTML 表格（可能跨行）
            flush_paragraph()
            chunk: List[str] = [line]
            while index < len(lines) and not _TABLE_CLOSE_RE.search(chunk[-1]):
                index += 1
                if index >= len(lines):
                    break
                chunk.append(lines[index])
            raw_table = "\n".join(chunk)
            text = html_table_to_text(raw_table)
            if text:
                blocks.append({"type": BLOCK_TABLE, "text": text, "raw": raw_table})
            index += 1
            continue

        image_match = _IMAGE_LINE_RE.match(line)
        if image_match:                      # 独占一行的图片
            flush_paragraph()
            blocks.append({"type": BLOCK_IMAGE, "path": image_match.group(1)})
            index += 1
            continue

        heading_match = _HEADING_RE.match(line)
        if heading_match:
            flush_paragraph()
            level = len(heading_match.group(1))
            text = _clean_inline(heading_match.group(2)).strip()
            if text:
                blocks.append({"type": BLOCK_HEADING, "level": level, "text": text})
            index += 1
            continue

        buffer.append(line)
        index += 1

    flush_paragraph()
    return blocks


# ---------------------------------------------------------------- 视觉层：标注高亮


def _normalize(text: str) -> Tuple[str, List[int]]:
    """去空白归一化，并返回“归一化字符 → 原文下标”映射。

    归一化口径与 annotations.json 的 text 对齐：源 PDF 抽出的标注文本带换行
    与零散空格，去掉它们才能和 Markdown 正文对上；`$` 也一并去掉，因为
    Markdown 给公式加了定界符，而标注文本里没有。
    """
    chars: List[str] = []
    mapping: List[int] = []
    for position, char in enumerate(text):
        if char.isspace() or char == "$":
            continue
        chars.append(char)
        mapping.append(position)
    return "".join(chars), mapping


class SpanHighlighter:
    """把 annotations.spans 的文本匹配到 Markdown 段落上。

    两种匹配同时使用：
    1. 标注文本整体出现在某段内 → 精确截取该片段高亮（短标注常见）；
    2. 整段被标注文本包含（且长度达标）→ 整段高亮（长标注跨越多个标题/段落时，
       正文里本来就是“一段一个块”，逐段包含判断比硬拼字符串更贴合版面）。

    跨块（标注从某段中间延伸到下一段）的情况不强行拼合：那需要在多个 flowable
    之间共享高亮状态，收益低且极易错位；完整原文在最后的知识清单里给。
    """

    def __init__(self, spans: Sequence[Dict[str, Any]]) -> None:
        self._entries: List[Tuple[str, str]] = []
        for span in spans:
            label = clean_text(span.get("label")) or "未标注"
            body = clean_text(span.get("text"))
            normalized, _ = _normalize(body)
            if normalized:
                self._entries.append((normalized, label))
        self.hit_span_labels: Dict[str, int] = {}

    def find(self, text: str) -> List[Tuple[int, int, str]]:
        """返回 [(start, end, label)]，坐标基于传入的显示文本。"""
        if not text or not self._entries:
            return []
        norm, mapping = _normalize(text)
        if not norm:
            return []

        hits: List[Tuple[int, int, str]] = []
        for needle, label in self._entries:
            found = norm.find(needle)
            occurrences = 0
            while found >= 0 and occurrences < MAX_OCCURRENCES:
                start = mapping[found]
                end = mapping[found + len(needle) - 1] + 1
                hits.append((start, end, label))
                occurrences += 1
                found = norm.find(needle, found + len(needle))
            if occurrences:
                continue
            if len(norm) >= MIN_CONTAIN_LEN and norm in needle:
                hits.append((0, len(text), label))

        for _start, _end, label in hits:
            self.hit_span_labels[label] = self.hit_span_labels.get(label, 0) + 1
        return _merge_intervals(hits)

    def matched_label_count(self) -> int:
        return len(self.hit_span_labels)


def _merge_intervals(
    hits: Sequence[Tuple[int, int, str]]
) -> List[Tuple[int, int, str]]:
    """合并重叠/相邻区间，保留首个命中段的 label（先到先得，避免标签抖动）。"""
    merged: List[Tuple[int, int, str]] = []
    for start, end, label in sorted(hits, key=lambda item: (item[0], item[1])):
        if end <= start:
            continue
        if merged and start <= merged[-1][1]:
            prev_start, prev_end, prev_label = merged[-1]
            merged[-1] = (prev_start, max(prev_end, end), prev_label)
        else:
            merged.append((start, end, label))
    return merged


def render_highlighted(
    text: str, intervals: Sequence[Tuple[int, int, str]]
) -> str:
    """把纯文本 + 高亮区间渲染成 reportlab Paragraph 标记。

    逐字符“游程”拼接而不是字符串 replace：同一段里可能有多处命中、同处命中
    又可能相互重叠，replace 会重复包裹标签导致 XML 非法。
    """
    if not text:
        return ""
    if not intervals:
        return escape(text).replace("\n", "<br/>")

    pieces: List[str] = []
    cursor = 0
    seen_labels: set = set()
    for start, end, label in intervals:
        start = max(0, min(start, len(text)))
        end = max(start, min(end, len(text)))
        if start > cursor:
            pieces.append(escape(text[cursor:start]))
        segment = escape(text[start:end])
        pieces.append('<font backColor="%s">%s</font>' % (HIGHLIGHT_BG, segment))
        # 行内 label：仅在片段较长且本段首次出现时追加，兼顾“可读标签”和“不刷屏”
        if label and label not in seen_labels and (end - start) >= LABEL_INLINE_MIN_LEN:
            pieces.append(
                '<font size="7.5" color="%s">〔%s〕</font>'
                % (SPAN_LABEL_COLOR, escape(label))
            )
            seen_labels.add(label)
        cursor = max(cursor, end)
    if cursor < len(text):
        pieces.append(escape(text[cursor:]))
    return "".join(pieces).replace("\n", "<br/>")


# ---------------------------------------------------------------- 视觉层：公式渲染


def _unknown_symbol(exc: BaseException) -> str:
    """从 matplotlib 的 ParseFatalException 文本里提取不被支持的宏。"""
    message = str(exc)
    match = re.search(r"Unknown symbol:\s*(\\[A-Za-z]+)", message)
    if match:
        return match.group(1)
    match = re.search(r"Unknown symbol '([^']+)'", message)
    if match:
        return match.group(1)
    return ""


def _remove_macro(expression: str, token: str) -> str:
    """删除一个不被 mathtext 支持的宏；优先连同它的参数组一起删。"""
    pattern = re.escape(token) + r"\s*\{[^{}]*\}"
    stripped = re.sub(pattern, "", expression)
    if stripped != expression:
        return stripped
    return expression.replace(token, "")


def _trim_white(data: bytes) -> Tuple[bytes, int, int]:
    """裁掉 PNG 四周白边，返回 (字节, 宽, 高)；失败时原样返回。"""
    try:
        from PIL import Image as PILImage

        with PILImage.open(io.BytesIO(data)) as image:
            gray = image.convert("L")
            bbox = gray.point(lambda value: 0 if value > 245 else 255).getbbox()
            cropped = image.crop(bbox) if bbox else image
            buffer = io.BytesIO()
            cropped.convert("RGB").save(buffer, format="PNG", optimize=True)
            return buffer.getvalue(), cropped.width, cropped.height
    except Exception:  # pragma: no cover - 兜底不应影响主流程
        try:
            from PIL import Image as PILImage

            with PILImage.open(io.BytesIO(data)) as image:
                return data, image.width, image.height
        except Exception:
            return data, 0, 0


class FormulaRenderer:
    """用 matplotlib mathtext 把 `$$...$$` 渲染成白底 PNG。

    mathtext 只覆盖 LaTeX 的一个子集，而本样本的公式来自 PDF 版面识别
    （XeTeX 风格），常见不兼容：`\\tag{…}`、`\\pmb`、`\\ `、`\\varkappa`、
    双重大括号等。策略是“候选式逐级清洗 + 按报错自适应删宏”，任何一步失败
    都不抛给上层，最终返回 None 由调用方降级为等宽原文。
    """

    def __init__(
        self, dpi: int = FORMULA_DPI, font_size: float = FORMULA_FONT_SIZE
    ) -> None:
        self.dpi = dpi
        self.font_size = font_size
        self._pyplot: Any = None
        self._cache: Dict[str, Optional[Tuple[bytes, int, int]]] = {}
        self.rendered = 0
        self.failed = 0

    # -- 内部工具 --------------------------------------------------

    def _load_pyplot(self) -> Any:
        if self._pyplot is not None:
            return self._pyplot
        import matplotlib

        matplotlib.use("Agg")
        logging.getLogger("matplotlib").setLevel(logging.ERROR)
        import matplotlib.pyplot as plt

        plt.rcParams["mathtext.fontset"] = "dejavusans"
        self._pyplot = plt
        return plt

    @staticmethod
    def _candidates(latex: str) -> List[str]:
        """生成清洗候选式：先原文，再逐步去掉 mathtext 不认的宏/空白。"""
        variants: List[str] = [latex]
        cleaned = latex
        cleaned = re.sub(r"\\tag\s*\{[^{}]*\}", "", cleaned)
        cleaned = re.sub(r"\\(?:pmb|boldsymbol|bm)\b", "", cleaned)
        cleaned = re.sub(
            r"\\(?:tiny|scriptsize|small|normalsize|large|Large|huge|Huge)\b", "", cleaned
        )
        cleaned = re.sub(r"\\not\s*", "", cleaned)
        cleaned = re.sub(r"\\(?:qquad|quad|,|;|:|!| )", " ", cleaned)
        cleaned = re.sub(r"\\[hv]space\s*\{[^{}]*\}", "", cleaned)
        cleaned = cleaned.replace("\\varkappa", "\\kappa")
        while "{{" in cleaned:
            cleaned = cleaned.replace("{{", "{")
        while "}}" in cleaned:
            cleaned = cleaned.replace("}}", "}")
        cleaned = re.sub(r"[ \t]{2,}", " ", cleaned).strip()
        if cleaned and cleaned != latex:
            variants.append(cleaned)
        return variants

    def _try_render(
        self, plt: Any, expression: str, allow_symbol_removal: bool = False
    ) -> Optional[Tuple[bytes, int, int]]:
        """尝试渲染一条表达式；allow_symbol_removal 打开时按报错逐个删宏重试。

        两段式策略的意义：先让“清洗后的候选式”有机会完整渲染（保留语义），
        只有全部候选都失败时才走“删宏”兜底——否则 `\\tag{…( 1}` 会被删成
        `{…( 1}` 这种残渣，反而印出多余的花括号和文字。
        """
        current = expression
        attempts = 8 if allow_symbol_removal else 1
        for _ in range(attempts):
            figure = None
            try:
                figure = plt.figure(figsize=(0.05, 0.05), dpi=self.dpi)
                figure.text(
                    0.0, 0.0, "$%s$" % current, fontsize=self.font_size, color="black"
                )
                buffer = io.BytesIO()
                figure.savefig(
                    buffer,
                    format="png",
                    dpi=self.dpi,
                    bbox_inches="tight",
                    pad_inches=0.06,
                    facecolor="white",
                )
                plt.close(figure)
            except Exception as exc:  # noqa: BLE001 - 需要吃掉解析失败继续尝试
                if figure is not None:
                    try:
                        plt.close(figure)
                    except Exception:
                        pass
                if not allow_symbol_removal:
                    return None
                token = _unknown_symbol(exc)
                if not token or token not in current:
                    return None
                current = _remove_macro(current, token)
                continue

            data, width, height = _trim_white(buffer.getvalue())
            if width <= 0 or height <= 0:
                return None
            return data, width, height
        return None

    # -- 对外接口 --------------------------------------------------

    def render(self, latex: str) -> Optional[Tuple[bytes, int, int]]:
        """返回 (PNG 字节, 像素宽, 像素高)；无法渲染返回 None。"""
        if latex in self._cache:
            return self._cache[latex]
        result: Optional[Tuple[bytes, int, int]] = None
        try:
            plt = self._load_pyplot()
        except Exception as exc:  # matplotlib 缺失时整体降级
            logger.warning("matplotlib 不可用，公式将全部回退为文本：%s", exc)
            self._cache[latex] = None
            self.failed += 1
            return None

        candidates = self._candidates(latex)
        for candidate in candidates:            # 第一轮：整式渲染（语义最完整）
            result = self._try_render(plt, candidate)
            if result is not None:
                break
        if result is None:                      # 第二轮：从最干净候选式开始删宏
            for candidate in reversed(candidates):
                result = self._try_render(plt, candidate, allow_symbol_removal=True)
                if result is not None:
                    break

        self._cache[latex] = result
        if result is None:
            self.failed += 1
        else:
            self.rendered += 1
        return result


def formula_display_size(px_w: int, px_h: int) -> Tuple[float, float]:
    """像素尺寸 → 版心内的显示尺寸（pt），同时受宽度与高度上限约束。"""
    pt_per_px = 72.0 / float(FORMULA_DPI)
    width = px_w * pt_per_px
    height = px_h * pt_per_px
    max_width = CONTENT_W * 0.96
    if width > max_width:
        scale = max_width / width
        width, height = max_width, height * scale
    if height > FORMULA_MAX_HEIGHT:
        scale = FORMULA_MAX_HEIGHT / height
        width, height = width * scale, FORMULA_MAX_HEIGHT
    return width, height


# ---------------------------------------------------------------- 视觉层：样式


def build_demo_styles(font_name: str) -> Dict[str, ParagraphStyle]:
    """在复用脚本的样式表基础上，追加“正文排版”所需的增量样式。

    这样页眉页脚、图表卡片的字号/颜色与批量明细 PDF 完全一致，评审时不会
    出现两套视觉标准；新增样式集中在这里，避免 story 里散落魔法数字。
    """
    styles: Dict[str, ParagraphStyle] = dict(build_styles(font_name))

    def style(name: str, **kwargs: Any) -> None:
        kwargs.setdefault("fontName", font_name)
        styles[name] = ParagraphStyle(name, **kwargs)

    # -- 正文标题（Markdown # / ## / ###）
    style(
        "h1",
        fontSize=15,
        leading=21,
        spaceBefore=10,
        spaceAfter=5,
        keepWithNext=True,
        textColor=colors.HexColor(HEADING_COLOR),
    )
    style(
        "h2",
        fontSize=12,
        leading=17.5,
        spaceBefore=9,
        spaceAfter=3,
        keepWithNext=True,
        textColor=colors.HexColor(BODY_TEXT_COLOR),
    )
    style(
        "h3",
        fontSize=10.5,
        leading=15,
        spaceBefore=6,
        spaceAfter=2,
        keepWithNext=True,
        textColor=colors.HexColor(BODY_TEXT_COLOR),
    )
    style(
        "body",
        fontSize=9.5,
        leading=15.2,
        spaceAfter=3.2,
        alignment=TA_LEFT,
        wordWrap="CJK",
        textColor=colors.HexColor(BODY_TEXT_COLOR),
    )
    style(
        "body_note",
        fontSize=7.6,
        leading=10.5,
        spaceBefore=1,
        spaceAfter=4,
        textColor=colors.HexColor(MUTED_COLOR),
    )
    # -- 公式兜底：等宽字体（ASCII 用 Courier，含中文时退回中文字体）
    style(
        "formula_fallback",
        fontName="Courier",
        fontSize=8,
        leading=11.6,
        leftIndent=10,
        rightIndent=6,
        spaceBefore=3,
        spaceAfter=6,
        backColor=colors.HexColor(FORMULA_BG),
        textColor=colors.HexColor("#24292F"),
    )
    style(
        "formula_fallback_cjk",
        fontSize=8,
        leading=11.6,
        leftIndent=10,
        rightIndent=6,
        spaceBefore=3,
        spaceAfter=6,
        backColor=colors.HexColor(FORMULA_BG),
        textColor=colors.HexColor("#24292F"),
        wordWrap="CJK",
    )
    # -- HTML 表格回退
    style(
        "table_fallback",
        fontSize=7.8,
        leading=11.2,
        leftIndent=8,
        spaceBefore=2,
        spaceAfter=4,
        backColor=colors.HexColor("#FAFBFC"),
        textColor=colors.HexColor("#24292F"),
        wordWrap="CJK",
    )
    # -- 封面
    style(
        "cover_kicker",
        fontSize=10,
        leading=16,
        alignment=TA_CENTER,
        spaceAfter=4,
        textColor=colors.HexColor(MUTED_COLOR),
    )
    style(
        "cover_title",
        fontSize=27,
        leading=36,
        alignment=TA_CENTER,
        spaceBefore=4,
        spaceAfter=6,
        textColor=colors.HexColor(HEADING_COLOR),
    )
    style(
        "cover_filename",
        fontSize=13.5,
        leading=20,
        alignment=TA_CENTER,
        spaceBefore=2,
        spaceAfter=2,
        textColor=colors.HexColor(BODY_TEXT_COLOR),
    )
    style(
        "cover_subject",
        fontSize=11.5,
        leading=18,
        alignment=TA_CENTER,
        spaceBefore=2,
        spaceAfter=6,
        textColor=colors.HexColor("#30363D"),
    )
    style(
        "cover_stat",
        fontSize=10.5,
        leading=17,
        alignment=TA_CENTER,
        spaceBefore=6,
        spaceAfter=4,
        textColor=colors.HexColor(BODY_TEXT_COLOR),
    )
    style(
        "cover_meta",
        fontSize=8.8,
        leading=14,
        alignment=TA_CENTER,
        textColor=colors.HexColor(MUTED_COLOR),
    )
    return styles


# ---------------------------------------------------------------- 组装层


def _hr(color: str = "#D0D7DE", thickness: float = 0.7, space: float = 4.0) -> Any:
    return HRFlowable(
        width="100%",
        thickness=thickness,
        color=colors.HexColor(color),
        spaceBefore=space,
        spaceAfter=space,
    )


def build_cover(source: Dict[str, Any], styles: Dict[str, ParagraphStyle]) -> List[Any]:
    """封面：标准号 / 文件全名 / 统计行 / 生成与更新时间。"""
    kind_counts = source["kind_counts"]
    stat_line = "知识 %d 条 | 图 %d | 表 %d | 公式 %d | 正文图片 %d 张" % (
        len(source["spans"]),
        kind_counts.get("figure", 0),
        kind_counts.get("table", 0),
        kind_counts.get("formula", 0),
        source["body_image_count"],
    )
    updated_at = format_updated_at(
        source["annotations"].get("updated_at")
        or source["meta"].get("updated_at")
    )
    subject = pick_subject_title(source["blocks"])

    story: List[Any] = [
        Spacer(1, 62 * mm),
        Paragraph(escape("标 注 演 示 文 档"), styles["cover_kicker"]),
        Paragraph(escape(source["standard_display"]), styles["cover_title"]),
        _hr("#C9D1D9", 0.9, 2),
        Paragraph(escape("文件：%s" % source["file_basename"]), styles["cover_filename"]),
    ]
    if subject:
        story.append(Paragraph(escape(subject), styles["cover_subject"]))
    story.extend(
        [
            Spacer(1, 72 * mm),
            Paragraph(escape(stat_line), styles["cover_stat"]),
            Spacer(1, 6 * mm),
            Paragraph(
                escape("生成时间：%s" % time.strftime("%Y-%m-%d %H:%M")),
                styles["cover_meta"],
            ),
            Paragraph(escape("标注更新时间：%s" % updated_at), styles["cover_meta"]),
        ]
    )
    return story


def _image_flowable(
    path: Path,
    styles: Dict[str, ParagraphStyle],
    max_image_width: int,
    jpeg_quality: int,
    max_height: float,
) -> Any:
    """压缩 → 等比缩放 → FitImage；失败时返回占位段而不是抛异常。"""
    try:
        data, px_w, px_h = compress_image(path, max_image_width, jpeg_quality)
    except (OSError, ValueError) as exc:
        return Paragraph(
            escape("[图片不可用：%s（%s）]" % (path.name, exc)), styles["placeholder"]
        )
    if px_w <= 0 or px_h <= 0:
        return Paragraph(escape("[图片尺寸异常：%s]" % path.name), styles["placeholder"])

    display_w = min(CONTENT_W * 0.96, px_w / PX_PER_PT)
    display_h = display_w * px_h / px_w
    if display_h > max_height:
        scale = max_height / display_h
        display_w *= scale
        display_h *= scale
    return FitImage(data, display_w, display_h)


def build_body_story(
    source: Dict[str, Any],
    styles: Dict[str, ParagraphStyle],
    highlighter: SpanHighlighter,
    formula_renderer: FormulaRenderer,
    max_image_width: int,
    jpeg_quality: int,
    stats: Dict[str, int],
) -> List[Any]:
    """把 Markdown block 列表渲染成正文 flowable 序列。"""
    story: List[Any] = []
    markdown_dir = source["markdown_dir"]

    for block in source["blocks"]:
        block_type = block["type"]
        try:
            if block_type == BLOCK_HEADING:
                level = max(1, min(3, as_int(block.get("level"), 2)))
                style = styles["h%d" % level]
                text = block["text"]
                marker = '<font color="#1F6FEB">▍</font>' if level == 2 else ""
                story.append(Paragraph(marker + escape(text), style))
                stats["headings"] += 1

            elif block_type == BLOCK_PARAGRAPH:
                text = block["text"]
                if not text.strip():
                    continue
                intervals = highlighter.find(text)
                stats["highlight_intervals"] += len(intervals)
                story.append(
                    Paragraph(
                        render_highlighted(text, intervals), styles["body"]
                    )
                )
                stats["paragraphs"] += 1

            elif block_type == BLOCK_IMAGE:
                rel = block["path"].replace("\\", "/")
                image_path = markdown_dir / rel
                if image_path.is_file():
                    story.append(Spacer(1, 3))
                    story.append(
                        _image_flowable(
                            image_path,
                            styles,
                            max_image_width,
                            jpeg_quality,
                            BODY_IMAGE_MAX_HEIGHT,
                        )
                    )
                    story.append(Spacer(1, 5))
                    stats["body_images"] += 1
                else:
                    story.append(
                        Paragraph(
                            escape("[正文图片缺失：%s]" % rel), styles["placeholder"]
                        )
                    )
                    stats["missing_images"] += 1

            elif block_type == BLOCK_FORMULA:
                latex = block["latex"]
                rendered = formula_renderer.render(latex)
                if rendered is not None:
                    data, px_w, px_h = rendered
                    width, height = formula_display_size(px_w, px_h)
                    story.append(Spacer(1, 3))
                    story.append(FitImage(data, width, height))
                    story.append(Spacer(1, 7))
                    stats["formula_rendered"] += 1
                else:
                    mono = "formula_fallback" if latex.isascii() else "formula_fallback_cjk"
                    story.append(
                        Paragraph(
                            escape_paragraph(_sanitize_display(latex)) or "（空公式）",
                            styles[mono],
                        )
                    )
                    stats["formula_fallback"] += 1

            elif block_type == BLOCK_TABLE:
                story.append(
                    Paragraph(
                        escape("原文档此处为内嵌 HTML 表格，此处以纯文本回退呈现（单元格以“｜”分隔）："),
                        styles["body_note"],
                    )
                )
                story.append(
                    Paragraph(
                        escape_paragraph(block["text"]), styles["table_fallback"]
                    )
                )
                stats["html_tables"] += 1

        except Exception as exc:  # noqa: BLE001 - 单块失败不能拖垮整本 PDF
            logger.warning("block 渲染失败（%s）：%s", block_type, exc)
            story.append(
                Paragraph(
                    escape("[内容块渲染失败：%s]" % block_type), styles["placeholder"]
                )
            )
            stats["block_errors"] += 1

    return story


def build_figure_chapters(
    source: Dict[str, Any],
    styles: Dict[str, ParagraphStyle],
    max_image_width: int,
    jpeg_quality: int,
    stats: Dict[str, int],
) -> List[Any]:
    """图表公式章节：按 kind 分三组，组内按 PDF 页码升序。"""
    story: List[Any] = [
        Spacer(1, 6 * mm),
        Paragraph(
            escape("图表与公式截图（按源 PDF 页码排序）"), styles["section"]
        ),
        _hr("#C9D1D9", 0.8, 3),
    ]
    groups = [
        ("figure", "一、图", "图"),
        ("table", "二、表", "表"),
        ("formula", "三、公式", "公式"),
    ]
    for kind, heading, _label in groups:
        items = [f for f in source["figures"] if clean_text(f.get("kind")) == kind]
        items.sort(key=lambda f: (as_int(f.get("page"), 0), clean_text(f.get("id"))))
        story.append(
            Paragraph(
                escape("%s（%d）" % (heading, len(items))),
                styles["section"],
            )
        )
        if not items:
            story.append(Paragraph(escape("该文件没有此类标注。"), styles["stats"]))
            continue

        for order, figure in enumerate(items, start=1):
            page = as_int(figure.get("page"), 0)
            caption = clean_text(figure.get("caption"))
            asset_name = Path(
                clean_text(figure.get("assetPath") or figure.get("id")) or "未命名"
            ).name
            if not caption:
                caption = asset_name
            story.append(
                Paragraph(
                    "%s　第 %d 项 · 第 %s 页 · %s"
                    % (
                        kind_badge_html(kind),
                        order,
                        page if page > 0 else "?",
                        escape(_sanitize_display(caption)),
                    ),
                    styles["figure_head"],
                )
            )
            image = _build_figure_flowable(
                source["file_dir"], figure, styles, max_image_width, jpeg_quality
            )
            if isinstance(image, FitImage):
                stats["figure_images"] += 1
            story.append(image)
            story.append(Spacer(1, 7))
    return story


def _build_figure_flowable(
    file_dir: Path,
    figure: Dict[str, Any],
    styles: Dict[str, ParagraphStyle],
    max_image_width: int,
    jpeg_quality: int,
) -> Any:
    """图表截图：复用批量脚本的资产定位规则，尺寸按本脚本的高度上限重算。

    不用 `build_image_flowable` 直接返回的对象，是因为它按 520pt 封顶，
    演示文档里图多、正文也长，需要更紧的高度上限才能“一页一两张”。
    """
    asset = find_asset_path(file_dir, figure)
    if asset is None:
        placeholder = clean_text(figure.get("assetPath") or figure.get("id")) or "未知资产"
        return Paragraph(escape("[资产缺失: %s]" % placeholder), styles["placeholder"])
    return _image_flowable(
        asset, styles, max_image_width, jpeg_quality, FIGURE_IMAGE_MAX_HEIGHT
    )


def build_knowledge_section(
    source: Dict[str, Any], styles: Dict[str, ParagraphStyle]
) -> List[Any]:
    """知识标注清单：序号 / label / 字符位置 / 全文（保留换行）。"""
    spans = source["spans"]
    origin_text = clean_text(source["annotations"].get("text"))
    story: List[Any] = [
        Spacer(1, 6 * mm),
        Paragraph(escape("知识标注清单（%d 条）" % len(spans)), styles["section"]),
        _hr("#C9D1D9", 0.8, 3),
    ]
    if not spans:
        story.append(Paragraph(escape("该文件没有知识标注。"), styles["stats"]))
        return story

    for index, span in enumerate(spans, start=1):
        label = clean_text(span.get("label")) or "未标注"
        start = as_int(span.get("start"), -1)
        end = as_int(span.get("end"), -1)
        body = clean_text(span.get("text"))
        if not body and origin_text and 0 <= start <= end <= len(origin_text):
            body = origin_text[start:end].strip()
        offset = (
            "字符 %d–%d（共 %d 字）" % (start, end, end - start)
            if start >= 0 and end >= 0
            else "位置未知"
        )
        story.append(
            Paragraph(
                '<font color="%s"><b>【%s】</b></font>　第 %d 条 · %s'
                % (SPAN_LABEL_COLOR, escape(label), index, escape(offset)),
                styles["span_head"],
            )
        )
        story.append(
            Paragraph(
                escape_paragraph(_sanitize_display(body)) or "（空文本）",
                styles["span_body"],
            )
        )
    return story


def build_story(
    source: Dict[str, Any],
    styles: Dict[str, ParagraphStyle],
    highlighter: SpanHighlighter,
    formula_renderer: FormulaRenderer,
    max_image_width: int,
    jpeg_quality: int,
    font_name: str,
    standard_number: str,
) -> Tuple[List[Any], Dict[str, int]]:
    """拼装完整 story：封面 → 正文 → 图表章节 → 知识清单。"""
    stats: Dict[str, int] = {
        "headings": 0,
        "paragraphs": 0,
        "body_images": 0,
        "missing_images": 0,
        "formula_rendered": 0,
        "formula_fallback": 0,
        "html_tables": 0,
        "figure_images": 0,
        "highlight_intervals": 0,
        "block_errors": 0,
    }

    story: List[Any] = build_cover(source, styles)
    story.append(NextPageTemplate("main"))
    story.append(PageBreak())

    story.append(
        Paragraph(
            escape("正文（Markdown 原样渲染，黄色底纹为文字标注命中片段）"),
            styles["section"],
        )
    )
    story.append(_hr("#C9D1D9", 0.8, 2))
    story.extend(
        build_body_story(
            source,
            styles,
            highlighter,
            formula_renderer,
            max_image_width,
            jpeg_quality,
            stats,
        )
    )
    story.extend(
        build_figure_chapters(source, styles, max_image_width, jpeg_quality, stats)
    )
    story.extend(build_knowledge_section(source, styles))
    return story, stats


# ---------------------------------------------------------------- 渲染层


class DemoNumberedCanvas(NumberedCanvas):
    """在批量脚本的页码回填基础上，允许封面跳过页脚绘制。

    为什么不改原类：那份 canvas 被批量导出脚本共用，演示文档只需要“封面
    不画页脚”这一点差异，继承覆盖一个方法比加参数更安全。
    """

    def _draw_footer(self, total: int) -> None:  # noqa: D401 - 覆盖父类
        if getattr(self, "_footer_skip", False):
            return
        super()._draw_footer(total)


def make_cover_callback(font_name: str, standard_number: str) -> Any:
    """封面 onPage：不画页眉页脚，只把 canvas 上的页脚元信息准备好。"""

    def on_page(canv: Any, _doc: Any) -> None:
        canv._footer_skip = True  # type: ignore[attr-defined]
        canv._footer_font = font_name  # type: ignore[attr-defined]
        canv._footer_left = standard_number  # type: ignore[attr-defined]

    return on_page


def make_body_callback(header_callback: Any) -> Any:
    """正文页 onPage：先复位“跳过页脚”标志，再交给批量脚本的页眉回调。

    为什么需要复位：canvas 是同一个对象跨页复用的，封面把 `_footer_skip`
    置 True 后，如果正文页不清掉，页脚会整本都不画。
    """

    def on_page(canv: Any, doc: Any) -> None:
        canv._footer_skip = False  # type: ignore[attr-defined]
        header_callback(canv, doc)

    return on_page


def render_pdf(
    story: Sequence[Any],
    output_path: Path,
    source: Dict[str, Any],
    font_name: str,
    header_title: str,
) -> int:
    """写盘并返回页数（页数优先从 pypdf 回读，取不到则返回 0）。"""
    # 页眉页脚用规范写法（GB/T ...）；文件名仍用目录名里提取的原始写法
    standard_number = source["standard_display"]
    doc = BaseDocTemplate(
        str(output_path),
        pagesize=A4,
        leftMargin=MARGIN_LR,
        rightMargin=MARGIN_LR,
        topMargin=MARGIN_TOP,
        bottomMargin=MARGIN_BOTTOM,
        title="%s 标注演示" % standard_number,
        author="标注演示导出脚本",
        subject="国标文件完整标注演示（正文 / 图表公式 / 知识清单）",
    )
    frame = Frame(
        doc.leftMargin,
        doc.bottomMargin,
        doc.width,
        doc.height,
        id="body",
        leftPadding=0,
        rightPadding=0,
        topPadding=0,
        bottomPadding=0,
    )
    doc.addPageTemplates(
        [
            PageTemplate(
                id="cover",
                frames=[frame],
                onPage=make_cover_callback(font_name, standard_number),
            ),
            PageTemplate(
                id="main",
                frames=[frame],
                onPage=make_body_callback(
                    make_header_callback(
                        font_name, "", standard_number, header_title, standard_number
                    )
                ),
            ),
        ]
    )
    doc.build(list(story), canvasmaker=DemoNumberedCanvas)

    try:
        from pypdf import PdfReader

        return len(PdfReader(str(output_path)).pages)
    except Exception:  # pragma: no cover - 页数仅用于报告
        return 0


# ---------------------------------------------------------------- CLI


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="把单个混合标注文件渲染成一本 A4 标注演示 PDF"
    )
    parser.add_argument(
        "--file-dir",
        default=str(DEFAULT_FILE_DIR),
        help="标注文件目录（含 meta.json / annotations.json / markdown/）",
    )
    parser.add_argument(
        "--output",
        default=None,
        help="输出 PDF 路径；缺省为 <项目根>/.../标注演示文档/<标准号>_标注演示.pdf",
    )
    parser.add_argument(
        "--max-image-width",
        type=int,
        default=DEFAULT_MAX_IMAGE_WIDTH,
        help="图片压缩后的最大像素宽度（默认 %d）" % DEFAULT_MAX_IMAGE_WIDTH,
    )
    parser.add_argument(
        "--jpeg-quality",
        type=int,
        default=DEFAULT_JPEG_QUALITY,
        help="JPEG 压缩质量 1–95（默认 %d）" % DEFAULT_JPEG_QUALITY,
    )
    parser.add_argument(
        "--header-title",
        default=DEFAULT_HEADER_TITLE,
        help="页眉右上角标题（默认沿用导出规范）",
    )
    return parser


def resolve_output_path(raw_output: Optional[str], standard_number: str) -> Path:
    if raw_output:
        return Path(raw_output).expanduser().resolve()
    safe = re.sub(r'[<>:"/\\|?*]', "_", standard_number) or "未命名"
    return DEFAULT_OUTPUT_DIR / ("%s_标注演示.pdf" % safe)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    start_at = time.time()
    file_dir = Path(args.file_dir).expanduser().resolve()
    if not file_dir.is_dir():
        print("[错误] 标注文件目录不存在：%s" % file_dir)
        return 2
    if not (file_dir / "annotations.json").is_file():
        print("[错误] 目录内缺少 annotations.json：%s" % file_dir)
        return 2

    source = load_source(file_dir)
    if not source["blocks"]:
        print("[警告] markdown/result.md 为空或缺失，正文部分将只有图表与知识清单")

    output_path = resolve_output_path(args.output, source["standard_number"])
    output_path.parent.mkdir(parents=True, exist_ok=True)

    try:
        font_name = register_chinese_font(DEFAULT_FONT_PATH)
    except FileNotFoundError as exc:
        print("[错误] %s" % exc)
        return 3

    styles = build_demo_styles(font_name)
    highlighter = SpanHighlighter(source["spans"])
    formula_renderer = FormulaRenderer()

    story, stats = build_story(
        source,
        styles,
        highlighter,
        formula_renderer,
        args.max_image_width,
        args.jpeg_quality,
        font_name,
        source["standard_number"],
    )
    pages = render_pdf(story, output_path, source, font_name, args.header_title)

    size_mb = output_path.stat().st_size / (1024 * 1024)
    elapsed = time.time() - start_at

    print("=" * 68)
    print("标注演示 PDF 生成完成")
    print("  源目录      : %s" % file_dir)
    print("  输出文件    : %s" % output_path)
    print("  页数 / 体积 : %d 页 / %.2f MB" % (pages, size_mb))
    print(
        "  标注统计    : 知识 %d 条 | 图 %d | 表 %d | 公式 %d | 正文图片 %d 张"
        % (
            len(source["spans"]),
            source["kind_counts"].get("figure", 0),
            source["kind_counts"].get("table", 0),
            source["kind_counts"].get("formula", 0),
            source["body_image_count"],
        )
    )
    print(
        "  正文渲染    : 标题 %d / 段落 %d / 图片 %d（缺失 %d）/ HTML 表格回退 %d"
        % (
            stats["headings"],
            stats["paragraphs"],
            stats["body_images"],
            stats["missing_images"],
            stats["html_tables"],
        )
    )
    print(
        "  公式块      : 成功渲染 %d / 文本兜底 %d"
        % (stats["formula_rendered"], stats["formula_fallback"])
    )
    print(
        "  图表资产    : 截图嵌入 %d / 资产缺失 %d"
        % (
            stats["figure_images"],
            sum(1 for f in source["figures"]) - stats["figure_images"],
        )
    )
    print(
        "  标注高亮    : 命中标注 %d 条 / 共 %d 条，高亮片段 %d 处"
        % (
            highlighter.matched_label_count(),
            len(source["spans"]),
            stats["highlight_intervals"],
        )
    )
    if stats["block_errors"]:
        print("  渲染异常块  : %d" % stats["block_errors"])
    print("  耗时        : %.1f 秒" % elapsed)
    print("=" * 68)
    return 0


if __name__ == "__main__":
    sys.exit(main())
