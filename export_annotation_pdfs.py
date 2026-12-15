#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""把混合标注项目的每个文件导出为一张独立的 A4 PDF（批量打印用）。

扫描 mixed_annotation 的 projects 目录，对每个有标注内容的文件目录生成一张
A4 纵向 PDF，内容包含：

1. 标题区：项目名称、文件名称、源 PDF 文件名；
2. 统计行：知识条数 / 图 / 表 / 公式数量 / 标注更新时间；
3. 知识部分：按字符偏移 start 升序排列的标注片段（彩色标签 + 原文，自动换行跨页）；
4. 图表部分：按 PDF 页码升序排列的 figure / table / formula，图片先经 Pillow
   缩放并转 JPEG 再嵌入，避免把 2 GB 原始 PNG 直接塞进 PDF；
5. 页眉页脚：项目名 · 文件名 · 第 x 页 / 共 y 页。

设计要点（为什么这样写）：
- 分层：数据采集（collect_tasks）→ 单文件渲染（render_task）→ 批量调度（main），
  渲染层只接收不可变的任务字典，不读目录、不写状态，便于单测与并发化改造；
- 只读源数据：脚本只读取 projects 目录，所有写入都落在 --output-dir；
- 失败隔离：单个文件异常只记入「失败清单.txt」，不中断整批；
- 体积控制：图片统一 thumbnail + JPEG(quality) 后以字节流嵌入，reportlab 会直接
  写 DCT 数据流，单张 PDF 一般 < 3 MB；
- 页码总数：用 NumberedCanvas 在 save() 阶段回填「共 y 页」，避免两遍渲染。

用法（Windows，控制台建议 set PYTHONIOENCODING=utf-8）：
    cd /d H:\\Git\\1CF_win11\\数据标注与分类工具
    E:\\Anaconda\\envs\\CFwin11\\python.exe export_annotation_pdfs.py --limit 3
    E:\\Anaconda\\envs\\CFwin11\\python.exe export_annotation_pdfs.py ^
        --projects-dir "...\\里程碑2备份\\projects" --output-dir .\\export_annotation_pdfs

依赖：reportlab、Pillow、pypdf。
"""

from __future__ import annotations

import argparse
import io
import json
import re
import sys
import time
import traceback
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from xml.sax.saxutils import escape

try:
    from PIL import Image as PILImage
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_LEFT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.pdfgen import canvas as pdfcanvas
    from reportlab.platypus import (
        BaseDocTemplate,
        Flowable,
        Frame,
        Image as RLImage,
        PageTemplate,
        Paragraph,
        Spacer,
    )
    from reportlab.platypus.flowables import HRFlowable
except ImportError as exc:  # pragma: no cover - 环境缺失时给出明确指引
    print("[错误] 缺少依赖：%s" % exc)
    print("       请在 CFwin11 环境安装 reportlab / Pillow / pypdf 后再运行：")
    print("       E:\\Anaconda\\envs\\CFwin11\\python.exe -m pip install reportlab pillow pypdf")
    sys.exit(1)

try:
    from pypdf import PdfReader
except ImportError:  # pragma: no cover - pypdf 缺失时退化为不统计页数
    PdfReader = None  # type: ignore[assignment]


# ---------------------------------------------------------------- 常量与配置

DEFAULT_PROJECTS_DIR = (
    Path(__file__).resolve().parent
    / "mixed_annotation"
    / "backend"
    / "data"
    / "projects"
)
DEFAULT_OUTPUT_DIR = Path(__file__).resolve().parent / "export_annotation_pdfs"
DEFAULT_FONT_PATH = Path(r"C:\Windows\Fonts\simhei.ttf")

PAGE_W, PAGE_H = A4
MARGIN_LR = 15 * mm          # 左右页边距
MARGIN_TOP = 23 * mm         # 上边距（留出页眉）
MARGIN_BOTTOM = 19 * mm      # 下边距（留出页脚）
CONTENT_W = PAGE_W - 2 * MARGIN_LR

# 图表类型 → 中文标签 / 标签底色
KIND_META = {
    "figure": ("图", "#1F6FEB"),
    "table": ("表", "#8250DF"),
    "formula": ("公式", "#BF3989"),
}
SPAN_LABEL_COLOR = "#B54708"     # 知识标签统一用琥珀色，与图表标签区分
HEADER_COLOR = "#57606A"
BODY_COLOR = "#1F2328"

# 图片显示换算：资产图由 PDF 页面按约 144 DPI 栅格化，1 pt ≈ 2 px
PX_PER_PT = 2.0
MAX_IMAGE_DISPLAY_H = 520.0     # 单图最大显示高度（pt），保证与标题同页

INVALID_FILENAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
MAX_BASENAME_LEN = 90


# ---------------------------------------------------------------- 通用工具


def load_json(path: Path) -> Any:
    """读取 UTF-8 JSON；失败返回 None（由调用方跳过该文件）。"""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError):
        return None


def clean_text(value: Any) -> str:
    return str(value).strip() if value is not None else ""


def sanitize_filename(name: str, fallback: str = "未命名") -> str:
    """替换 Windows 非法字符，压缩空白，去掉结尾的点/空格。"""
    text = INVALID_FILENAME_CHARS.sub("_", name or "")
    text = re.sub(r"\s+", " ", text).strip().strip(".")
    return text or fallback


def human_size(num_bytes: float) -> str:
    if num_bytes >= 1024 ** 3:
        return "%.2f GB" % (num_bytes / 1024 ** 3)
    if num_bytes >= 1024 ** 2:
        return "%.2f MB" % (num_bytes / 1024 ** 2)
    if num_bytes >= 1024:
        return "%.1f KB" % (num_bytes / 1024)
    return "%d B" % int(num_bytes)


def human_duration(seconds: float) -> str:
    if seconds < 60:
        return "%.1f 秒" % seconds
    minutes, sec = divmod(seconds, 60)
    return "%d 分 %.1f 秒" % (int(minutes), sec)


def format_updated_at(value: Any) -> str:
    """把 ISO 时间字符串转成本地可读格式，失败则原样返回。"""
    text = clean_text(value)
    if not text:
        return "未知"
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return dt.astimezone().strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return text


def register_chinese_font(font_path: Path) -> str:
    """注册中文字体并绑定粗体族，使 <b> 标签生效。"""
    if not font_path.is_file():
        raise FileNotFoundError("找不到字体文件：%s" % font_path)
    font_name = "AnnotationCJK"
    pdfmetrics.registerFont(TTFont(font_name, str(font_path), subfontIndex=0))
    pdfmetrics.registerFontFamily(
        font_name,
        normal=font_name,
        bold=font_name,
        italic=font_name,
        boldItalic=font_name,
    )
    return font_name


def as_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def escape_paragraph(text: str) -> str:
    """转义 XML 特殊字符并把换行转成 <br/>，保留原有分段。"""
    normalized = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    normalized = re.sub(r"\n{3,}", "\n\n", normalized)
    return escape(normalized).replace("\n", "<br/>")


# ---------------------------------------------------------------- 数据采集


def resolve_project_name(project_dir: Path) -> str:
    meta = load_json(project_dir / "project.json")
    if isinstance(meta, dict):
        name = clean_text(meta.get("name"))
        if name:
            return name
    return project_dir.name


def resolve_file_basename(file_dir: Path, meta: Any) -> str:
    """文件基础名：meta.json 的 name 去掉 .pdf；为空退化为目录名。"""
    raw_name = ""
    if isinstance(meta, dict):
        raw_name = clean_text(meta.get("name"))
    if raw_name.lower().endswith(".pdf"):
        raw_name = raw_name[:-4]
    raw_name = raw_name.strip()
    return raw_name or file_dir.name


_STANDARD_NUMBER_PATTERN = re.compile(
    r"((?:GB|GJB|HB|QJ|JJG|JJF)\s*[\/_\-T]*\s*\d[\d\.]*(?:\s*[\-—–]\s*\d{4})?)",
    re.IGNORECASE,
)


def extract_standard_number(name: str) -> str:
    """从文件名中提取标准号（如 GB/T 1958-2017）；提取失败返回空串。

    兼容 GBT / GB_T / GB-T / GB∕T / GJB2647.31999 等写法，并忽略
    文件名前的序号（如 "10 "、"65."）。提取结果只用于页眉页脚显示。
    """
    if not name:
        return ""
    normalized = (
        name.replace("∕", "/")
        .replace("－", "-")
        .replace("—", "-")
        .replace("–", "-")
    )
    match = _STANDARD_NUMBER_PATTERN.search(normalized)
    if not match:
        return ""
    return re.sub(r"\s+", " ", match.group(1).strip())


def has_content(annotations: Any) -> bool:
    if not isinstance(annotations, dict):
        return False
    spans = annotations.get("spans")
    figures = annotations.get("figures")
    return bool(isinstance(spans, list) and spans) or bool(
        isinstance(figures, list) and figures
    )


def collect_tasks(projects_dir: Path) -> Tuple[List[Dict[str, Any]], int, int]:
    """遍历 projects → files，产出待渲染任务。

    返回 (任务列表, 跳过的空标注文件数, 扫描到的文件总量)。
    任务顺序稳定（项目名、文件目录名排序），保证 --limit 可复现。
    """
    tasks: List[Dict[str, Any]] = []
    skipped_empty = 0
    scanned = 0

    project_dirs = sorted(
        (p for p in projects_dir.iterdir() if p.is_dir()), key=lambda p: p.name
    )
    for project_dir in project_dirs:
        files_dir = project_dir / "files"
        if not files_dir.is_dir():
            continue  # UUID 空壳项目（只有 project.json）直接跳过
        project_name = resolve_project_name(project_dir)

        file_dirs = sorted(
            (f for f in files_dir.iterdir() if f.is_dir()), key=lambda f: f.name
        )
        for file_dir in file_dirs:
            annotation_path = file_dir / "annotations.json"
            if not annotation_path.is_file():
                continue
            annotations = load_json(annotation_path)
            if not has_content(annotations):
                skipped_empty += 1
                continue
            scanned += 1
            meta = load_json(file_dir / "meta.json")
            basename = resolve_file_basename(file_dir, meta)
            tasks.append(
                {
                    "project_name": project_name,
                    "file_dir": file_dir,
                    "annotations": annotations,
                    "meta": meta if isinstance(meta, dict) else {},
                    "file_basename": basename,
                    "standard_number": extract_standard_number(basename),
                }
            )
    return tasks, skipped_empty, scanned


# ---------------------------------------------------------------- 图片处理


def find_asset_path(file_dir: Path, figure: Dict[str, Any]) -> Optional[Path]:
    """定位图表资产：优先 assetPath 文件名，其次 assets/figures/<id>.png。"""
    raw = clean_text(figure.get("assetPath") or figure.get("asset_path"))
    names: List[str] = []
    if raw:
        names.append(raw.replace("\\", "/").rsplit("/", 1)[-1])
    figure_id = clean_text(figure.get("id"))
    if figure_id:
        names.extend([figure_id + ".png", figure_id + ".jpg"])

    figures_dir = file_dir / "assets" / "figures"
    for name in names:
        if not name:
            continue
        candidate = figures_dir / name
        if candidate.is_file():
            return candidate
    return None


def compress_image(
    path: Path, max_width: int, jpeg_quality: int
) -> Tuple[bytes, int, int]:
    """Pillow 打开 → 转 RGB → 缩放 → 存 JPEG 字节流，返回 (字节, 宽, 高)。"""
    with PILImage.open(path) as image:
        converted = image.convert("RGB") if image.mode != "RGB" else image
        if max_width > 0 and converted.width > max_width:
            ratio = max_width / float(converted.width)
            target_h = max(1, int(converted.height * ratio))
            converted = converted.resize((max_width, target_h), PILImage.LANCZOS)
        buffer = io.BytesIO()
        converted.save(buffer, format="JPEG", quality=jpeg_quality, optimize=True)
        return buffer.getvalue(), converted.width, converted.height


class FitImage(Flowable):
    """可自适应版心的 JPEG 图片块。

    为什么要自定义：reportlab 自带的 Image 尺寸固定，遇到「剩余空间不够」时只能
    整体推到下一页，会在每页底部留下大片空白（打印浪费纸张）。本类在 wrap()
    阶段读取当前可用高度，若剩余空间足够容纳原图的
    MIN_SHRINK_RATIO 以上比例，就等比缩小填满当前页；否则保持原尺寸顺延到下一页。
    """

    MIN_SHRINK_RATIO = 0.6

    def __init__(
        self, data: bytes, natural_width: float, natural_height: float
    ) -> None:
        super().__init__()
        self._data = data
        self._natural_width = natural_width
        self._natural_height = natural_height
        self.hAlign = "CENTER"
        self._renderer: Optional[RLImage] = None

    def wrap(self, avail_width: float, avail_height: float) -> Tuple[float, float]:
        width = self._natural_width
        height = self._natural_height

        if (
            avail_height > 0
            and height > avail_height
            and avail_height >= height * self.MIN_SHRINK_RATIO
        ):
            scale = avail_height / height
            width *= scale
            height = avail_height
        if avail_width > 0 and width > avail_width:
            scale = avail_width / width
            width = avail_width
            height *= scale

        self.width = width
        self.height = height
        self._renderer = RLImage(
            io.BytesIO(self._data), width=width, height=height
        )
        return width, height

    def draw(self) -> None:
        if self._renderer is None:
            self.wrap(self.width or 0, self.height or 0)
        assert self._renderer is not None
        self._renderer.drawOn(self.canv, 0, 0)


def build_image_flowable(
    file_dir: Path,
    figure: Dict[str, Any],
    styles: Dict[str, ParagraphStyle],
    max_image_width: int,
    jpeg_quality: int,
) -> Any:
    """返回图片 flowable；资产缺失/损坏时返回红色文字占位。"""
    asset = find_asset_path(file_dir, figure)
    placeholder_text = "[资产缺失: %s]" % (
        clean_text(figure.get("assetPath") or figure.get("asset_path"))
        or (clean_text(figure.get("id")) or "未知资产")
    )
    if asset is None:
        return Paragraph(escape(placeholder_text), styles["placeholder"])

    try:
        data, px_w, px_h = compress_image(asset, max_image_width, jpeg_quality)
    except (OSError, ValueError) as exc:
        return Paragraph(
            escape("%s（读取失败：%s）" % (placeholder_text, exc)),
            styles["placeholder"],
        )

    if px_w <= 0 or px_h <= 0:
        return Paragraph(escape(placeholder_text), styles["placeholder"])

    # 先按「像素 → pt」估算自然尺寸，再受版心宽度与最大高度双重约束
    display_w = min(float(CONTENT_W), px_w / PX_PER_PT)
    display_h = display_w * px_h / px_w
    if display_h > MAX_IMAGE_DISPLAY_H:
        scale = MAX_IMAGE_DISPLAY_H / display_h
        display_w *= scale
        display_h *= scale

    return FitImage(data, display_w, display_h)


# ---------------------------------------------------------------- PDF 渲染


def build_styles(font_name: str) -> Dict[str, ParagraphStyle]:
    """版式样式集中定义，避免在 story 组装时散落魔法数字。"""
    base = dict(fontName=font_name, textColor=colors.HexColor(BODY_COLOR))
    return {
        "title": ParagraphStyle(
            "title",
            fontSize=17,
            leading=23,
            spaceAfter=2,
            alignment=TA_LEFT,
            **base,
        ),
        "subtitle": ParagraphStyle(
            "subtitle",
            fontSize=9.5,
            leading=14,
            textColor=colors.HexColor(HEADER_COLOR),
            **{k: v for k, v in base.items() if k != "textColor"},
        ),
        "stats": ParagraphStyle(
            "stats",
            fontSize=9,
            leading=14,
            textColor=colors.HexColor(HEADER_COLOR),
            **{k: v for k, v in base.items() if k != "textColor"},
        ),
        "section": ParagraphStyle(
            "section",
            fontSize=12.5,
            leading=18,
            spaceBefore=6,
            spaceAfter=4,
            **base,
        ),
        "span_head": ParagraphStyle(
            "span_head",
            fontSize=9.5,
            leading=14,
            spaceBefore=4,
            **base,
        ),
        "span_body": ParagraphStyle(
            "span_body",
            fontSize=10,
            leading=16,
            leftIndent=6,
            spaceAfter=6,
            wordWrap="CJK",
            **base,
        ),
        "figure_head": ParagraphStyle(
            "figure_head",
            fontSize=9.5,
            leading=14,
            spaceBefore=4,
            spaceAfter=3,
            keepWithNext=True,
            **base,
        ),
        "caption": ParagraphStyle(
            "caption",
            fontSize=9,
            leading=13,
            spaceAfter=3,
            textColor=colors.HexColor(HEADER_COLOR),
            **{k: v for k, v in base.items() if k != "textColor"},
        ),
        "caption_keep": ParagraphStyle(
            "caption_keep",
            fontSize=9,
            leading=13,
            spaceAfter=3,
            keepWithNext=True,
            textColor=colors.HexColor(HEADER_COLOR),
            **{k: v for k, v in base.items() if k != "textColor"},
        ),
        "placeholder": ParagraphStyle(
            "placeholder",
            fontSize=9,
            leading=13,
            textColor=colors.HexColor("#B42318"),
            **{k: v for k, v in base.items() if k != "textColor"},
        ),
    }


def kind_badge_html(kind: str) -> str:
    label, color = KIND_META.get(kind, ("图表", HEADER_COLOR))
    return '<font color="%s"><b>【%s】</b></font>' % (color, escape(label))


def build_story(
    task: Dict[str, Any],
    styles: Dict[str, ParagraphStyle],
    max_image_width: int,
    jpeg_quality: int,
) -> List[Any]:
    """把一个文件的所有标注内容组装成 platypus story。"""
    annotations = task["annotations"]
    spans = [s for s in annotations.get("spans") or [] if isinstance(s, dict)]
    figures = [f for f in annotations.get("figures") or [] if isinstance(f, dict)]
    meta = task["meta"]
    project_name = task["project_name"]
    file_basename = task["file_basename"]
    source_name = clean_text(meta.get("name")) or (file_basename + ".pdf")

    # 知识按字符偏移升序；图表按 PDF 页码升序，同页按 id 稳定排序
    spans.sort(key=lambda s: (as_int(s.get("start"), 0), as_int(s.get("id"), 0)))
    figures.sort(key=lambda f: (as_int(f.get("page"), 0), clean_text(f.get("id"))))

    kind_count = {"figure": 0, "table": 0, "formula": 0}
    for figure in figures:
        kind = clean_text(figure.get("kind")) or "figure"
        kind_count[kind] = kind_count.get(kind, 0) + 1

    updated_at = format_updated_at(
        annotations.get("updated_at") or meta.get("updated_at")
    )
    stat_line = (
        "知识 %d 条  |  图 %d  |  表 %d  |  公式 %d  |  标注更新时间 %s"
        % (
            len(spans),
            kind_count.get("figure", 0),
            kind_count.get("table", 0),
            kind_count.get("formula", 0),
            updated_at,
        )
    )

    story: List[Any] = [Spacer(1, 2 * mm)]
    story.append(Paragraph(escape(project_name), styles["title"]))
    story.append(
        Paragraph(
            escape("文件：%s　　源 PDF：%s" % (file_basename, source_name)),
            styles["subtitle"],
        )
    )
    story.append(Spacer(1, 2 * mm))
    story.append(Paragraph(escape(stat_line), styles["stats"]))
    story.append(Spacer(1, 1.5 * mm))
    story.append(
        HRFlowable(
            width="100%",
            thickness=0.8,
            color=colors.HexColor("#D0D7DE"),
            spaceBefore=1,
            spaceAfter=2,
        )
    )

    # ---- 知识部分
    if spans:
        story.append(Paragraph("一、知识标注（%d 条）" % len(spans), styles["section"]))
        origin_text = clean_text(annotations.get("text"))
        for index, span in enumerate(spans, start=1):
            label = clean_text(span.get("label")) or "未标注"
            start = as_int(span.get("start"), -1)
            end = as_int(span.get("end"), -1)
            body = clean_text(span.get("text"))
            if not body and origin_text and 0 <= start <= end <= len(origin_text):
                body = origin_text[start:end].strip()  # 原文兜底，避免空白卡片
            offset = "字符 %d–%d" % (start, end) if start >= 0 and end >= 0 else "位置未知"
            story.append(
                Paragraph(
                    '<font color="%s"><b>【%s】</b></font>　第 %d 条 · %s'
                    % (SPAN_LABEL_COLOR, escape(label), index, escape(offset)),
                    styles["span_head"],
                )
            )
            story.append(
                Paragraph(escape_paragraph(body) or "（空文本）", styles["span_body"])
            )
    else:
        story.append(Paragraph("一、知识标注（0 条）", styles["section"]))
        story.append(Paragraph("该文件没有知识标注。", styles["stats"]))

    # ---- 图表部分
    if figures:
        story.append(Spacer(1, 2 * mm))
        story.append(Paragraph("二、图表（%d 项）" % len(figures), styles["section"]))
        for index, figure in enumerate(figures, start=1):
            kind = clean_text(figure.get("kind")) or "figure"
            page = as_int(figure.get("page"), 0)
            caption = clean_text(figure.get("caption"))
            figure_id = clean_text(figure.get("id")) or "fig_%04d" % index
            if caption:
                title_text = caption
            else:
                title_text = "%s（第 %s 页）" % (
                    figure_id,
                    page if page > 0 else "?",
                )
            head = Paragraph(
                "%s　第 %d 项 · 第 %s 页 · %s"
                % (
                    kind_badge_html(kind),
                    index,
                    page if page > 0 else "?",
                    escape(title_text),
                ),
                styles["figure_head"],
            )
            note = clean_text(figure.get("note"))
            head_parts: List[Any] = [head]
            if note:
                head_parts.append(
                    Paragraph(escape("备注：" + note), styles["caption_keep"])
                )
            image = build_image_flowable(
                task["file_dir"], figure, styles, max_image_width, jpeg_quality
            )
            # 标题带 keepWithNext，尽量与图片同页；图片自身负责贴合剩余高度，
            # 避免 KeepTogether 在页底留下大片空白
            story.extend(head_parts)
            story.append(image)
            story.append(Spacer(1, 6))
    else:
        story.append(Spacer(1, 2 * mm))
        story.append(Paragraph("二、图表（0 项）", styles["section"]))
        story.append(Paragraph("该文件没有图表标注。", styles["stats"]))

    return story


class NumberedCanvas(pdfcanvas.Canvas):
    """延迟绘制页脚，以便在 save() 时回填总页数。"""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self._page_states: List[Dict[str, Any]] = []
        super().__init__(*args, **kwargs)

    def showPage(self) -> None:  # noqa: N802 - reportlab 接口命名
        self._page_states.append(dict(self.__dict__))
        self._startPage()

    def save(self) -> None:
        total = len(self._page_states)
        for state in self._page_states:
            self.__dict__.update(state)
            self._draw_footer(total)
            pdfcanvas.Canvas.showPage(self)
        pdfcanvas.Canvas.save(self)

    def _draw_footer(self, total: int) -> None:
        font_name = getattr(self, "_footer_font", "Helvetica")
        left_text = getattr(self, "_footer_left", "")
        color = colors.HexColor(HEADER_COLOR)
        self.saveState()
        self.setStrokeColor(colors.HexColor("#D0D7DE"))
        self.setLineWidth(0.5)
        self.line(MARGIN_LR, 14 * mm, PAGE_W - MARGIN_LR, 14 * mm)
        self.setFont(font_name, 7.5)
        self.setFillColor(color)
        self.drawString(MARGIN_LR, 10.5 * mm, left_text)
        self.drawRightString(
            PAGE_W - MARGIN_LR,
            10.5 * mm,
            "第 %d 页 / 共 %d 页" % (self._pageNumber, total),
        )
        self.restoreState()


# 页眉右上角固定显示的标题（可用 --header-title 覆盖）
HEADER_TITLE_RIGHT = "航空装备XXX装配工艺模型与系统研发及验证"


def make_header_callback(
    font_name: str,
    project_name: str,
    file_basename: str,
    header_title: str = HEADER_TITLE_RIGHT,
    standard_number: str = "",
) -> Any:
    """生成 onPage 回调：页眉/页脚只显示国标号，右上角显示指定标题。"""

    def on_page(canv: pdfcanvas.Canvas, _doc: Any) -> None:
        canv.saveState()
        canv.setFont(font_name, 7.5)
        canv.setFillColor(colors.HexColor(HEADER_COLOR))
        # 页眉左/页脚左：优先显示从文件名提取的国标号，提取失败才回退完整文件名
        header_left = standard_number or file_basename
        right_width = pdfmetrics.stringWidth(header_title, font_name, 7.5)
        max_width = PAGE_W - 2 * MARGIN_LR - right_width - 10 * mm
        while header_left and pdfmetrics.stringWidth(header_left, font_name, 7.5) > max_width:
            header_left = header_left[:-1]
        canv.drawString(MARGIN_LR, PAGE_H - 12 * mm, header_left)
        canv.drawRightString(PAGE_W - MARGIN_LR, PAGE_H - 12 * mm, header_title)
        canv.setStrokeColor(colors.HexColor("#D0D7DE"))
        canv.setLineWidth(0.5)
        canv.line(MARGIN_LR, PAGE_H - 14 * mm, PAGE_W - MARGIN_LR, PAGE_H - 14 * mm)
        canv.restoreState()
        canv._footer_font = font_name  # type: ignore[attr-defined]
        canv._footer_left = header_left  # type: ignore[attr-defined]

    return on_page


def render_task(
    task: Dict[str, Any],
    output_path: Path,
    font_name: str,
    styles: Dict[str, ParagraphStyle],
    max_image_width: int,
    jpeg_quality: int,
    header_title: str,
) -> int:
    """渲染单个任务，返回 PDF 页数。"""
    story = build_story(task, styles, max_image_width, jpeg_quality)

    doc = BaseDocTemplate(
        str(output_path),
        pagesize=A4,
        leftMargin=MARGIN_LR,
        rightMargin=MARGIN_LR,
        topMargin=MARGIN_TOP,
        bottomMargin=MARGIN_BOTTOM,
        title=task["file_basename"],
        author="标注导出脚本",
        subject="国标文件标注内容（知识 / 图表 / 公式）",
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
                id="main",
                frames=[frame],
                onPage=make_header_callback(
                    font_name,
                    task["project_name"],
                    task["file_basename"],
                    header_title,
                    task.get("standard_number", ""),
                ),
            )
        ]
    )
    doc.build(story, canvasmaker=NumberedCanvas)

    if PdfReader is not None:
        try:
            return len(PdfReader(str(output_path)).pages)
        except Exception:  # pragma: no cover - 损坏时以 0 计，不阻断批量
            return 0
    return 0


# ---------------------------------------------------------------- 批量调度


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="把混合标注项目的每个文件导出为一张独立的 A4 打印 PDF",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument(
        "--projects-dir",
        type=Path,
        default=DEFAULT_PROJECTS_DIR,
        help="混合标注 projects 目录（与 export_annotation_summary.py 默认一致）",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=DEFAULT_OUTPUT_DIR,
        help="PDF 输出目录",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=0,
        help="只处理前 N 个有标注的文件（0 表示不限制）",
    )
    parser.add_argument(
        "--resume",
        action="store_true",
        help="跳过输出目录中已存在的同名 PDF",
    )
    parser.add_argument(
        "--max-image-width",
        type=int,
        default=1200,
        help="资产图片嵌入前的最大像素宽度",
    )
    parser.add_argument(
        "--jpeg-quality",
        type=int,
        default=85,
        help="PNG 转 JPEG 的质量（1-100）",
    )
    parser.add_argument(
        "--font",
        type=Path,
        default=DEFAULT_FONT_PATH,
        help="中文字体文件路径",
    )
    parser.add_argument(
        "--header-title",
        default=HEADER_TITLE_RIGHT,
        help="页眉右上角显示的项目标题",
    )
    args = parser.parse_args(argv)

    projects_dir = args.projects_dir.expanduser().resolve()
    if not projects_dir.is_dir():
        print("[错误] 找不到项目目录：%s" % projects_dir)
        return 2

    output_dir = args.output_dir.expanduser().resolve()
    output_dir.mkdir(parents=True, exist_ok=True)

    if not 1 <= args.jpeg_quality <= 100:
        print("[错误] --jpeg-quality 必须在 1-100 之间，当前：%d" % args.jpeg_quality)
        return 2
    if args.max_image_width < 100:
        print("[错误] --max-image-width 至少 100，当前：%d" % args.max_image_width)
        return 2
    if args.limit < 0:
        print("[错误] --limit 不能为负数")
        return 2

    try:
        font_name = register_chinese_font(args.font)
    except (OSError, ValueError) as exc:
        print("[错误] 中文字体注册失败：%s" % exc)
        return 2
    styles = build_styles(font_name)

    started = time.perf_counter()
    print("=" * 72)
    print("混合标注批量 PDF 导出")
    print("  项目目录：%s" % projects_dir)
    print("  输出目录：%s" % output_dir)
    print("  中文字体：%s" % args.font)
    print(
        "  参数：limit=%s，resume=%s，max-image-width=%dpx，jpeg-quality=%d"
        % (
            args.limit or "全部",
            "是" if args.resume else "否",
            args.max_image_width,
            args.jpeg_quality,
        )
    )

    tasks, skipped_empty, scanned = collect_tasks(projects_dir)
    if args.limit:
        tasks = tasks[: args.limit]

    total = len(tasks)
    print(
        "  扫描：%d 个有标注文件（跳过空标注 %d 个），本次处理 %d 个"
        % (scanned, skipped_empty, total)
    )
    print("=" * 72)

    if total == 0:
        print("[提示] 没有需要处理的文件，退出。")
        return 0

    success = 0
    failed = 0
    skipped_existing = 0
    total_pages = 0
    total_bytes = 0
    failures: List[Tuple[str, str]] = []
    used_names: set = set()

    for index, task in enumerate(tasks, start=1):
        task["target_name"] = build_target_name(task, used_names)
        output_path = output_dir / task["target_name"]

        if args.resume and output_path.is_file():
            skipped_existing += 1
            continue

        file_started = time.perf_counter()
        try:
            pages = render_task(
                task,
                output_path,
                font_name,
                styles,
                args.max_image_width,
                args.jpeg_quality,
                args.header_title,
            )
            size = output_path.stat().st_size if output_path.is_file() else 0
            success += 1
            total_pages += pages
            total_bytes += size
            print(
                "[%d/%d] 成功 %s（%d 页，%s，%.2fs）"
                % (
                    index,
                    total,
                    task["target_name"],
                    pages,
                    human_size(size),
                    time.perf_counter() - file_started,
                )
            )
        except Exception as exc:  # noqa: BLE001 - 批量导出需单点失败隔离
            failed += 1
            error_text = "%s: %s" % (type(exc).__name__, exc)
            failures.append((str(task["file_dir"]), error_text))
            # 删掉可能写了一半的 PDF，避免 --resume 误判为已完成
            try:
                if output_path.is_file():
                    output_path.unlink()
            except OSError:
                pass
            print("[%d/%d] 失败 %s：%s" % (index, total, task["target_name"], error_text))
            if not isinstance(exc, (OSError, ValueError, KeyError, TypeError)):
                traceback.print_exc()

    # 失败清单：每次都重写，避免残留上一轮的陈旧记录
    failure_file = output_dir / "失败清单.txt"
    if failures:
        lines = ["生成时间：%s" % datetime.now().strftime("%Y-%m-%d %H:%M:%S"), ""]
        for path_text, error_text in failures:
            lines.append("文件：%s" % path_text)
            lines.append("错误：%s" % error_text)
            lines.append("")
        failure_file.write_text("\n".join(lines), encoding="utf-8")
    elif failure_file.is_file():
        failure_file.unlink()

    elapsed = time.perf_counter() - started
    print("=" * 72)
    print("导出完成")
    print("  成功 %d 个 / 跳过 %d 个（已存在 %d，空标注 %d）/ 失败 %d 个（本次任务 %d 个）"
          % (
              success,
              skipped_existing + skipped_empty,
              skipped_existing,
              skipped_empty,
              failed,
              total,
          ))
    print("  总页数：%d 页" % total_pages)
    print("  总输出大小：%s" % human_size(total_bytes))
    if success:
        print(
            "  平均每个 PDF：%d 页，%s"
            % (total_pages // success, human_size(total_bytes / success))
        )
        print("  平均耗时：%.2f 秒/个" % (elapsed / success))
    print("  总耗时：%s" % human_duration(elapsed))
    if failures:
        print("  失败明细：%s" % failure_file)
    print("=" * 72)
    return 0 if failed == 0 else 1


def build_target_name(task: Dict[str, Any], used_names: set) -> str:
    """生成 <项目名>__<文件基础名>.pdf，并对本轮重名追加序号。

    只与「本轮已占用」的名字比较：同名任务（跨项目复制）才会被改名，
    普通重跑直接覆盖同名输出，符合 --resume 的语义。
    """
    project = sanitize_filename(task["project_name"], "未命名项目")
    base = sanitize_filename(task["file_basename"], task["file_dir"].name)
    base = base[:MAX_BASENAME_LEN].strip() or task["file_dir"].name[:MAX_BASENAME_LEN]
    stem = "%s__%s" % (project, base)
    candidate = stem
    counter = 1
    while candidate.lower() in used_names:
        counter += 1
        candidate = "%s_%d" % (stem, counter)
    used_names.add(candidate.lower())
    return candidate + ".pdf"


if __name__ == "__main__":
    sys.exit(main())
