#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""把混合标注直接叠加到原始国标 PDF 上（不重排版、不新建文档）。

设计原则
--------
1. **零重排**：输出 = 原 PDF 的全部页面 + 叠加图形层。用 ``saveIncr()``（增量保存）
   写回，原始页面内容字节不变，只是追加标注绘制指令与新资源。
2. **坐标只做一次换算**：figures 的 bbox 已是目标 PDF 坐标系（直接可用）；
   OCR span 的 bbox 与 ``page_size`` 同尺度，按页面尺寸比例做一次缩放，
   再转成 PyMuPDF 的 ``Rect``。
3. **定位分层**：文字标注优先用 OCR 文本索引（精确 → 锚点模糊），命中则高亮；
   未命中退回 ``blocks.json`` 的 blockId → 页码 → 页边提示条，绝不静默丢弃。
4. **可复用中间产物**：MinerU 的 ``middle.json`` 落盘缓存（输出目录旁的
   ``.middle_cache``），避免每次 30–90 秒的 OCR 往返；``--refresh-ocr`` 强制重跑。

调用示例::

    E:\\Anaconda\\envs\\CFwin11\\python.exe export_annotation_overlay_pdf.py

    # 换标准目录 / 输出路径 / 强制重跑 OCR
    python export_annotation_overlay_pdf.py --file-dir <dir> --output <pdf> --refresh-ocr
"""

from __future__ import annotations

import argparse
import io
import json
import re
import shutil
import statistics
import sys
import time
import traceback
import unicodedata
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

import pymupdf
import requests

# ---------------------------------------------------------------- 常量与配置

PROJECT_ROOT = Path(__file__).resolve().parent

DEFAULT_FILE_DIR = (
    PROJECT_ROOT
    / "mixed_annotation"
    / "backend"
    / "data"
    / "里程碑2备份"
    / "projects"
    / "国标v4.3黄泽川v2"
    / "files"
    / "GB_T 33061.1-2016"
)
DEFAULT_OUTPUT_DIR = (
    PROJECT_ROOT
    / "mixed_annotation"
    / "backend"
    / "data"
    / "里程碑2备份"
    / "标注演示文档"
)
DEFAULT_MINERU_API = "http://127.0.0.1:18000"
CACHE_DIRNAME = ".middle_cache"

# PyMuPDF 内置简体中文 CID 字体：无需嵌入字体文件，文本层可被 get_text() 提取。
CJK_FONT = "china-s"

# 图/表/公式：框线颜色 + 缺省标签前缀（caption 为空时兜底）
KIND_STYLE: Dict[str, Dict[str, Any]] = {
    "figure": {"color": (0x2F / 255, 0x6F / 255, 0xEB / 255), "prefix": "图"},
    "table": {"color": (0x2D / 255, 0xA4 / 255, 0x4E / 255), "prefix": "表"},
    "formula": {"color": (0xD9 / 255, 0x77 / 255, 0x06 / 255), "prefix": "公式"},
}
FALLBACK_STYLE: Dict[str, Any] = {
    "color": (0xCF / 255, 0x22 / 255, 0x2E / 255),
    "prefix": "标注",
}

FRAME_WIDTH = 1.6
FRAME_LABEL_SIZE = 9.0
CAPTION_MAX_WIDTH_RATIO = 0.96  # 标签最大宽度占页宽比例

HIGHLIGHT_FILL = (1.0, 1.0, 0.3)  # 亮黄
HIGHLIGHT_OPACITY = 0.35
HIGHLIGHT_TAG_COLOR = (0.55, 0.36, 0.06)  # 深黄棕
HIGHLIGHT_TAG_SIZE = 8.5

# 不同标签使用不同高亮色：按标签首次出现顺序依次取用（高亮底色, 标签文字色）
HIGHLIGHT_PALETTE = (
    ((1.0, 0.95, 0.55), (0.55, 0.36, 0.06)),   # 黄
    ((0.75, 0.90, 1.0), (0.08, 0.34, 0.58)),   # 蓝
    ((0.78, 0.95, 0.78), (0.08, 0.44, 0.14)),  # 绿
    ((1.0, 0.82, 0.88), (0.62, 0.12, 0.34)),   # 粉
    ((0.88, 0.82, 1.0), (0.36, 0.18, 0.62)),   # 紫
    ((1.0, 0.88, 0.72), (0.56, 0.28, 0.04)),   # 橙
    ((0.78, 0.93, 0.93), (0.06, 0.42, 0.45)),  # 青
    ((1.0, 0.80, 0.75), (0.56, 0.18, 0.10)),   # 珊瑚
)

MARGIN_NOTE_COLOR = (0.78, 0.12, 0.12)
MARGIN_NOTE_SIZE = 7.0

# OCR 文本索引：跳过非正文内容，避免公式 LaTeX 与页眉页脚污染归一化字符串
_SKIP_BLOCK_TYPES = {"image"}
# 公式 span 也纳入索引：标注文本可能把内联公式的 LaTeX（如 $\mathbf{...}$）一并选中，
# 跳过 equation 类型会导致含公式的标注整条匹配失败。
_SKIP_SPAN_TYPES: set = set()
_WATERMARK_PAT = re.compile(r"bzfxw|kqqw\.com|标准下载|库七七", re.IGNORECASE)

# 模糊匹配参数
ANCHOR_LEN = 12
MIN_FUZZY_RATIO = 0.62
MIN_FUZZY_COVERAGE = 0.50
FUZZY_WINDOW_RATIO = 1.20
FUZZY_WINDOW_EXTRA = 40

MINERU_FORM_FIELDS: Dict[str, str] = {
    "lang_list": "ch",
    "backend": "pipeline",
    "parse_method": "ocr",
    "formula_enable": "true",
    "table_enable": "true",
    "return_md": "true",
    "return_middle_json": "true",
    "return_content_list": "true",
    "return_images": "true",
    "return_original_file": "false",
    "response_format_zip": "true",
    "start_page_id": "0",
    "end_page_id": "99999",
}
MINERU_DONE_STATES = {"completed", "success", "succeeded", "done", "finished"}
MINERU_FAILED_STATES = {"failed", "error", "cancelled", "canceled"}

_INVALID_PATH_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_STANDARD_NUMBER_PATTERN = re.compile(
    r"((?:GB|GJB|HB|QJ|JJG|JJF)\s*[\/_\-T]*\s*\d[\d\.]*(?:\s*[\-—–]\s*\d{4})?)",
    re.IGNORECASE,
)


# ---------------------------------------------------------------- 通用工具


def ensure_utf8_console() -> None:
    """控制台默认 GBK 时，避免中文输出抛 UnicodeEncodeError。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except (AttributeError, ValueError, OSError):
            pass


def load_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError) as exc:
        print(f"[警告] 读取失败 {path}：{exc}")
        return None


def human_size(num_bytes: float) -> str:
    size = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024.0 or unit == "GB":
            return f"{size:.1f} {unit}" if unit != "B" else f"{int(size)} B"
        size /= 1024.0
    return f"{size:.1f} GB"


def safe_filename(name: str, fallback: str = "未命名") -> str:
    cleaned = _INVALID_PATH_CHARS.sub("_", (name or "").strip()).strip(" .")
    return cleaned[:120] or fallback


def extract_standard_number(name: str) -> str:
    """从文件名提取标准号（如 ``GB_T 33061.1-2016``）。

    与 ``export_annotation_pdfs.extract_standard_number`` 保持同一套规则
    （此处复制实现，避免为一次格式化引入 reportlab/pypdf 依赖链）。
    """
    if not name:
        return ""
    normalized = (
        name.replace("∕", "/").replace("－", "-").replace("—", "-").replace("–", "-")
    )
    match = _STANDARD_NUMBER_PATTERN.search(normalized)
    if not match:
        return ""
    return re.sub(r"\s+", " ", match.group(1).strip())


def normalize_text(text: str) -> str:
    """NFKC + 去空白，逐字符归一化，长度可与原文不同。

    OCR 与标注文本的差异主要是空白、全角/半角标点、℃ 等兼容字符，
    逐字符 NFKC 后仍能把每个输出字符映射回来源 bbox（可能一对多）。
    """
    out: List[str] = []
    for ch in text or "":
        if ch.isspace():
            continue
        for piece in unicodedata.normalize("NFKC", ch):
            # 公式定界符 $ 与 middle.json 的公式 span 内容不一致，归一化时去掉，
            # 让含内联公式的标注文本能连续匹配。
            if piece.isspace() or piece == "$":
                continue
            out.append(piece)
    return "".join(out)


def collapse_ws(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip())


def _as_bbox(value: Any) -> Optional[Tuple[float, float, float, float]]:
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        return None
    try:
        x0, y0, x1, y1 = (float(v) for v in value)
    except (TypeError, ValueError):
        return None
    if x1 <= x0 or y1 <= y0:
        return None
    return (x0, y0, x1, y1)


def text_width(text: str, size: float, fontname: str = CJK_FONT) -> float:
    try:
        return float(pymupdf.get_text_length(text, fontname=fontname, fontsize=size))
    except Exception:  # pragma: no cover - 字体异常时按 CJK 半宽估算
        return size * sum(0.52 if ord(c) < 0x2E80 else 1.0 for c in text)


def fit_text(text: str, size: float, max_width: float, fontname: str = CJK_FONT) -> str:
    """按可用宽度截断并加省略号。"""
    if max_width <= 0 or not text:
        return text
    if text_width(text, size, fontname) <= max_width:
        return text
    ellipsis = "…"
    body = text
    while body and text_width(body + ellipsis, size, fontname) > max_width:
        body = body[:-1]
    return (body + ellipsis) if body else ""


# ---------------------------------------------------------------- OCR 文本索引


def _iter_block_spans(block: Dict[str, Any]) -> Any:
    """递归遍历中间块：兼容 para_blocks 的嵌套 blocks 结构，避免漏标题/正文。"""
    if (block.get("type") or "") in _SKIP_BLOCK_TYPES:
        return
    for line in block.get("lines") or []:
        for span in line.get("spans") or []:
            yield span
    for child in block.get("blocks") or []:
        if isinstance(child, dict):
            yield from _iter_block_spans(child)


@dataclass(frozen=True)
class CharRef:
    """归一化文本中单个字符的来源：页码（1-based）+ OCR bbox。"""

    page: int
    bbox: Tuple[float, float, float, float]


@dataclass
class TextIndex:
    """全文归一化字符串 + 逐字符来源，用于把标注文本映射回页面坐标。"""

    text: str
    refs: List[CharRef]
    page_sizes: Dict[int, Tuple[float, float]] = field(default_factory=dict)

    @classmethod
    def from_middle_json(cls, middle: Dict[str, Any]) -> "TextIndex":
        chars: List[str] = []
        refs: List[CharRef] = []
        sizes: Dict[int, Tuple[float, float]] = {}

        pages = sorted(
            middle.get("pdf_info") or [],
            key=lambda p: int(p.get("page_idx", 0) or 0),
        )
        for page_info in pages:
            page_no = int(page_info.get("page_idx", 0) or 0) + 1
            page_height = 842.0
            size = page_info.get("page_size") or []
            if isinstance(size, (list, tuple)) and len(size) == 2:
                try:
                    sizes[page_no] = (float(size[0]), float(size[1]))
                    page_height = float(size[1])
                except (TypeError, ValueError):
                    pass

            # 跨页块纠正：MinerU 会把下一页顶部的续接行并入上一页页底的段落块
            # （块 bbox 在上一页底部，行的 bbox 却是下一页的顶部坐标）。
            # 只在「页底块内出现顶部行」时把后续行归到下一页；当页内块 bbox
            # 不在页底（普通块、双栏右栏、双页扫描的右半页）时不动页码，
            # 避免把「左页→右页」的 y 回跳误判为翻页。
            state = {"page": page_no}

            def visit(block: Dict[str, Any]) -> None:
                if (block.get("type") or "") in _SKIP_BLOCK_TYPES:
                    return
                block_bbox = _as_bbox(block.get("bbox"))
                block_is_bottom = (
                    block_bbox is not None and block_bbox[1] >= page_height * 0.55
                )
                for line in block.get("lines") or []:
                    line_bbox = _as_bbox(line.get("bbox"))
                    if (
                        state["page"] == page_no
                        and block_is_bottom
                        and line_bbox is not None
                        and line_bbox[1] < page_height * 0.4
                        and line_bbox[1] < block_bbox[1] - page_height * 0.2
                    ):
                        state["page"] += 1
                    for span in line.get("spans") or []:
                        if (span.get("type") or "") in _SKIP_SPAN_TYPES:
                            continue
                        content = span.get("content") or ""
                        if not content.strip() or _WATERMARK_PAT.search(content):
                            continue
                        bbox = _as_bbox(span.get("bbox")) or line_bbox
                        if bbox is None:
                            continue
                        actual_page = state["page"]
                        for ch in normalize_text(content):
                            chars.append(ch)
                            refs.append(CharRef(actual_page, bbox))
                for child in block.get("blocks") or []:
                    if isinstance(child, dict):
                        visit(child)

            for block in page_info.get("para_blocks") or page_info.get("preproc_blocks") or []:
                if isinstance(block, dict):
                    visit(block)

        return cls("".join(chars), refs, sizes)


# ---------------------------------------------------------------- 标注定位


@dataclass
class SpanMatch:
    """单条标注 span 的定位结果。"""

    method: str  # exact | fuzzy | none
    ratio: float
    coverage: float
    char_map: Dict[int, int]  # 查询字符下标 -> 全文下标（仅命中部分）

    @property
    def hit(self) -> bool:
        return bool(self.char_map)


class SpanLocator:
    """把标注文本定位到 OCR 文本索引上：先精确子串，再锚点 + 序列比对。"""

    def __init__(self, index: TextIndex) -> None:
        self.index = index

    def locate(self, query: str) -> SpanMatch:
        query = normalize_text(query)
        if not query:
            return SpanMatch("none", 0.0, 0.0, {})

        exact = self._locate_exact(query)
        if exact is not None:
            return SpanMatch("exact", 1.0, 1.0, exact)

        fuzzy = self._locate_fuzzy(query)
        if fuzzy is not None:
            return fuzzy
        return SpanMatch("none", 0.0, 0.0, {})

    # -- 精确 ---------------------------------------------------------
    def _locate_exact(self, query: str) -> Optional[Dict[int, int]]:
        pos = self.index.text.find(query)
        if pos < 0:
            return None
        return {i: pos + i for i in range(len(query))}

    # -- 模糊 ---------------------------------------------------------
    def _locate_fuzzy(self, query: str) -> Optional[SpanMatch]:
        text = self.index.text
        n = len(query)
        if n < 8 or not text:
            return None

        starts = self._candidate_starts(query, text)
        best: Optional[Tuple[float, int]] = None
        for start in starts:
            end = start + int(n * FUZZY_WINDOW_RATIO) + FUZZY_WINDOW_EXTRA
            window = text[max(0, start):end]
            if not window:
                continue
            ratio = difflib_ratio(query, window)
            if best is None or ratio > best[0]:
                best = (ratio, max(0, start))
            if ratio >= 0.98:
                break

        if best is None or best[0] < MIN_FUZZY_RATIO:
            return None

        ratio, start = best
        window = text[start:start + int(n * FUZZY_WINDOW_RATIO) + FUZZY_WINDOW_EXTRA]
        char_map = _align(query, window, offset=start)
        if not char_map:
            return None
        coverage = len(char_map) / n
        if coverage < MIN_FUZZY_COVERAGE:
            return None
        return SpanMatch("fuzzy", ratio, coverage, char_map)

    @staticmethod
    def _candidate_starts(query: str, text: str) -> List[int]:
        """用多处锚点估算对齐起点，覆盖 OCR 的漏字/错字造成的偏移。"""
        n = len(query)
        offsets: List[int] = []
        for frac in (0.0, 0.2, 0.4, 0.6, 0.8):
            offsets.append(min(int(n * frac), max(0, n - ANCHOR_LEN)))
        offsets.append(max(0, n - ANCHOR_LEN))

        starts: List[int] = []
        for off in offsets:
            anchor = query[off:off + ANCHOR_LEN]
            if len(anchor) < 6:
                continue
            cursor = 0
            hits = 0
            while hits < 3:
                pos = text.find(anchor, cursor)
                if pos < 0:
                    break
                start = pos - off
                if start >= 0 and start not in starts:
                    starts.append(start)
                cursor = pos + 1
                hits += 1
        # 起点候选过多时按出现顺序截断，保证耗时有界
        return starts[:12]


def difflib_ratio(a: str, b: str) -> float:
    from difflib import SequenceMatcher

    return SequenceMatcher(None, a, b, autojunk=False).ratio()


def _align(query: str, window: str, offset: int) -> Dict[int, int]:
    """返回 query 下标 -> 全文下标 的映射（只保留比对上的字符）。"""
    from difflib import SequenceMatcher

    matcher = SequenceMatcher(None, query, window, autojunk=False)
    mapping: Dict[int, int] = {}
    for block in matcher.get_matching_blocks():
        for i in range(block.size):
            mapping[block.a + i] = offset + block.b + i
    return mapping


# ---------------------------------------------------------------- 矩形归并


def _scale_rect(
    bbox: Tuple[float, float, float, float],
    page_rect: pymupdf.Rect,
    page_size: Optional[Tuple[float, float]],
) -> pymupdf.Rect:
    """OCR 坐标系（page_size）→ 目标 PDF 页面坐标系。"""
    x0, y0, x1, y1 = bbox
    sx = sy = 1.0
    if page_size and page_size[0] > 0 and page_size[1] > 0:
        sx = page_rect.width / page_size[0]
        sy = page_rect.height / page_size[1]
    return pymupdf.Rect(x0 * sx, y0 * sy, x1 * sx, y1 * sy)


def merge_hit_rects(
    refs: Sequence[CharRef],
    char_map: Dict[int, int],
    page_rects: Dict[int, pymupdf.Rect],
    page_sizes: Dict[int, Tuple[float, float]],
) -> Dict[int, List[pymupdf.Rect]]:
    """把命中字符按页聚成「段落级」矩形：行内按 x 断块，行间按垂直间距合并。"""
    per_page: Dict[int, List[pymupdf.Rect]] = {}
    for gi in sorted(char_map.values()):
        ref = refs[gi]
        if ref.page not in page_rects:
            continue
        rect = _scale_rect(ref.bbox, page_rects[ref.page], page_sizes.get(ref.page))
        per_page.setdefault(ref.page, []).append(rect)

    result: Dict[int, List[pymupdf.Rect]] = {}
    for page_no, boxes in per_page.items():
        merged = _merge_boxes(boxes)
        if merged:
            result[page_no] = merged
    return result


def _merge_boxes(boxes: List[pymupdf.Rect]) -> List[pymupdf.Rect]:
    if not boxes:
        return []

    # 1) 行聚类：与最近两行做 y 中心比较（阅读顺序下换行是局部事件）
    lines: List[List[pymupdf.Rect]] = []
    for box in boxes:
        placed = False
        for line in lines[-2:]:
            ref = line[0]
            ref_cy = (ref.y0 + ref.y1) / 2
            tolerance = max(2.0, ref.height) * 0.6
            if abs((box.y0 + box.y1) / 2 - ref_cy) <= tolerance:
                line.append(box)
                placed = True
                break
        if not placed:
            lines.append([box])

    # 2) 行内按 x 间距断成 run（避免跨表格空列生成长横条）
    runs: List[pymupdf.Rect] = []
    for line in lines:
        ordered = sorted(line, key=lambda r: (r.x0, r.x1))
        height = max(2.0, statistics.median(r.height for r in ordered))
        current = pymupdf.Rect(ordered[0])
        for box in ordered[1:]:
            if box.x0 - current.x1 > max(8.0, height * 2.2):
                runs.append(current)
                current = pymupdf.Rect(box)
            else:
                current |= box
        runs.append(current)

    # 3) 逐行输出：每行一个（或行内多个）矩形，不再跨行合并。
    #    跨行合并会把行间空白与相邻行一起覆盖（造成"额外覆盖"）；而且
    #    PyMuPDF 的 Rect |= 返回新对象、不会写回 blocks[-1]，一旦合并即
    #    静默丢掉该行（曾出现 20 行只剩 9 个高亮矩形的问题）。
    return runs


# ---------------------------------------------------------------- MinerU 客户端


class MinerUClient:
    """MinerU HTTP 客户端：提交 → 轮询 → 下载 ZIP → 取 middle.json。"""

    def __init__(
        self,
        base_url: str,
        poll_interval: float = 3.0,
        max_wait: float = 1800.0,
        timeout: float = 120.0,
    ) -> None:
        self.base = base_url.rstrip("/")
        self.poll_interval = max(1.0, poll_interval)
        self.max_wait = max_wait
        self.timeout = timeout

    def health(self) -> bool:
        try:
            resp = requests.get(f"{self.base}/health", timeout=10)
            return resp.ok
        except requests.RequestException:
            return False

    def parse_pdf(self, pdf_path: Path) -> Dict[str, Any]:
        task_id = self._submit(pdf_path)
        self._wait(task_id)
        return self._download_middle(task_id)

    # -- 内部 ---------------------------------------------------------
    def _submit(self, pdf_path: Path) -> str:
        payload = dict(MINERU_FORM_FIELDS)
        with pdf_path.open("rb") as fh:
            files = {"files": (pdf_path.name, fh.read(), "application/pdf")}
        resp = requests.post(
            f"{self.base}/tasks", data=payload, files=files, timeout=self.timeout
        )
        if not resp.ok:
            raise RuntimeError(
                f"MinerU 提交失败 HTTP {resp.status_code}: {resp.text[:200]}"
            )
        data = _json_or_empty(resp)
        task_id = _pick_task_id(data)
        if not task_id:
            raise RuntimeError(f"MinerU 未返回 task_id：{str(data)[:300]}")
        return task_id

    def _wait(self, task_id: str) -> None:
        deadline = time.time() + self.max_wait
        last_status = ""
        while time.time() < deadline:
            resp = requests.get(f"{self.base}/tasks/{task_id}", timeout=30)
            if resp.ok:
                data = _json_or_empty(resp)
                status = str(
                    data.get("status")
                    or (data.get("data") or {}).get("status")
                    or ""
                ).lower()
                if status != last_status:
                    print(f"[OCR] 任务 {task_id} 状态：{status or '未知'}")
                    last_status = status
                if status in MINERU_DONE_STATES:
                    return
                if status in MINERU_FAILED_STATES:
                    detail = data.get("error") or data.get("message") or ""
                    raise RuntimeError(f"MinerU 任务失败：{status} {detail}")
            time.sleep(self.poll_interval)
        raise RuntimeError(f"MinerU 任务超时（>{self.max_wait:.0f}s）：{task_id}")

    def _download_middle(self, task_id: str) -> Dict[str, Any]:
        resp = requests.get(
            f"{self.base}/tasks/{task_id}/result", timeout=self.timeout
        )
        if not resp.ok:
            raise RuntimeError(
                f"MinerU 结果下载失败 HTTP {resp.status_code}: {resp.text[:200]}"
            )
        with zipfile.ZipFile(io.BytesIO(resp.content)) as zf:
            names = [
                n for n in zf.namelist() if n.lower().endswith("middle.json")
            ]
            if not names:
                raise RuntimeError(
                    "ZIP 中未找到 middle.json，成员：" + ", ".join(zf.namelist()[:10])
                )
            preferred = next((n for n in names if "ocr" in n.lower()), names[0])
            with zf.open(preferred) as fh:
                return json.loads(fh.read().decode("utf-8"))


def _json_or_empty(resp: requests.Response) -> Dict[str, Any]:
    try:
        data = resp.json()
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _pick_task_id(data: Dict[str, Any]) -> str:
    for key in ("task_id", "taskId", "id", "batch_id"):
        value = data.get(key)
        if isinstance(value, str) and value:
            return value
    nested = data.get("data")
    if isinstance(nested, dict):
        for key in ("task_id", "taskId", "id"):
            value = nested.get(key)
            if isinstance(value, str) and value:
                return value
    return ""


# ---------------------------------------------------------------- OCR 缓存


def cache_path_for(cache_dir: Path, standard: str) -> Path:
    return cache_dir / f"{safe_filename(standard)}_middle.json"


def resolve_middle_json(
    pdf_path: Path,
    cache_path: Path,
    api_base: str,
    refresh: bool,
    offline: bool,
    expected_pages: int,
) -> Tuple[Dict[str, Any], str]:
    """返回 (middle.json, 来源)。缓存优先，缺失/过期时调用 MinerU。"""
    if cache_path.is_file() and not refresh:
        cached = load_json(cache_path)
        if isinstance(cached, dict) and cached.get("pdf_info"):
            pages = len(cached.get("pdf_info") or [])
            if pages == expected_pages:
                print(f"[缓存] 复用 {cache_path}（{pages} 页）")
                return cached, "cache"
            print(
                f"[警告] 缓存页数 {pages} 与 PDF 页数 {expected_pages} 不一致，重新 OCR"
            )
        else:
            print(f"[警告] 缓存文件不可用，重新 OCR：{cache_path}")

    if offline:
        raise RuntimeError(
            f"离线模式下列表中没有可用的 middle.json：{cache_path}"
        )

    client = MinerUClient(api_base)
    if not client.health():
        raise RuntimeError(
            f"MinerU API 不可达（{api_base}/health）。请先启动服务，"
            f"或用 --cache-dir 指向已有 middle.json 缓存。"
        )
    print(f"[OCR] 提交 MinerU 任务：{pdf_path.name}")
    middle = client.parse_pdf(pdf_path)
    if not middle.get("pdf_info"):
        raise RuntimeError("MinerU 返回的 middle.json 没有 pdf_info")

    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_text(
        json.dumps(middle, ensure_ascii=False), encoding="utf-8"
    )
    print(f"[OCR] 已缓存 middle.json：{cache_path}")
    return middle, "api"


# ---------------------------------------------------------------- 绘制原语


def build_page_obstacles(
    middle: Dict[str, Any],
    page_rects: Dict[int, pymupdf.Rect],
) -> Dict[int, List[pymupdf.Rect]]:
    """收集每页所有文字 bbox（含页眉页脚），作为标签避让的障碍物。

    标签不能盖住已排好的正文与页眉，否则叠加层会「吃掉」原文信息。
    """
    obstacles: Dict[int, List[pymupdf.Rect]] = {}
    for page_info in middle.get("pdf_info") or []:
        page_no = int(page_info.get("page_idx", 0) or 0) + 1
        page_rect = page_rects.get(page_no)
        if page_rect is None:
            continue
        size = page_info.get("page_size") or []
        page_size: Optional[Tuple[float, float]] = None
        if isinstance(size, (list, tuple)) and len(size) == 2:
            try:
                page_size = (float(size[0]), float(size[1]))
            except (TypeError, ValueError):
                page_size = None

        boxes: List[pymupdf.Rect] = []
        for block in (page_info.get("para_blocks") or []) + (
            page_info.get("discarded_blocks") or []
        ):
            if (block.get("type") or "") in {"image"}:
                continue
            for line in block.get("lines") or []:
                for span in line.get("spans") or []:
                    content = span.get("content") or ""
                    if not content.strip() or _WATERMARK_PAT.search(content):
                        continue
                    bbox = _as_bbox(span.get("bbox"))
                    if bbox is None:
                        continue
                    boxes.append(_scale_rect(bbox, page_rect, page_size))
        obstacles[page_no] = boxes
    return obstacles


def _overlap_area(box: pymupdf.Rect, obstacles: Iterable[pymupdf.Rect]) -> float:
    total = 0.0
    for obstacle in obstacles:
        inter = box & obstacle
        if not inter.is_empty:
            total += inter.width * inter.height
    return total


class _PageDrawer:
    """按「显示坐标」（旋转后）在页面上绘制。

    MinerU 的 bbox 与标注数据都基于页面显示方向；PyMuPDF 的绘制 API 使用
    未旋转坐标。带 ``/Rotate`` 的扫描件（如 90°）需要先把矩形、点乘以
    ``derotation_matrix``，文字还要反向补偿旋转角，否则高亮与标签会整体
    旋转 90° 落到错误位置。
    """

    def __init__(self, page: pymupdf.Page) -> None:
        self.page = page
        self.rotation = int(page.rotation or 0)
        self.rect = page.rect
        self._derotation = page.derotation_matrix

    def _map_rect(self, rect: pymupdf.Rect) -> pymupdf.Rect:
        mapped = pymupdf.Rect(rect)
        if not self.rotation:
            return mapped
        return (mapped * self._derotation).normalize()

    def _map_point(self, point: Tuple[float, float]) -> pymupdf.Point:
        mapped = pymupdf.Point(point)
        if not self.rotation:
            return mapped
        return mapped * self._derotation

    def draw_rect(self, rect: pymupdf.Rect, **kwargs: Any) -> Any:
        return self.page.draw_rect(self._map_rect(rect), **kwargs)

    def insert_text(
        self, point: Tuple[float, float], text: str, rotate: int = 0, **kwargs: Any
    ) -> Any:
        # 视觉方向角 = 写入角 - 页面旋转角，因此写入角需要加上页面旋转角补偿。
        actual_rotate = (int(rotate) + self.rotation) % 360
        return self.page.insert_text(
            self._map_point(point), text, rotate=actual_rotate, **kwargs
        )


def place_tag(
    page: "_PageDrawer",
    anchor: pymupdf.Rect,
    text: str,
    size: float,
    color: Tuple[float, float, float],
    obstacles: List[pymupdf.Rect],
    *,
    mode: str = "frame",
    padding: Tuple[float, float] = (2.5, 1.2),
    opacity: float = 0.86,
) -> pymupdf.Rect:
    """在锚点周围挑一个不压文字的位置画标签。

    mode="frame"   ：框标签，候选依次为 框上方 / 上方右对齐 / 框内左上 / 框下方
    mode="highlight"：高亮标签，候选依次为 段上方 / 段左侧 / 段右侧 / 段下方
    取与正文障碍物重叠面积最小者，重叠为 0 时立即采用。
    """
    measured = text_width(text, size)
    width = measured + padding[0] * 2
    height = size * 1.45
    page_rect = page.rect

    if mode == "highlight":
        mid_y = (anchor.y0 + anchor.y1) / 2 - height / 2
        candidates = [
            (anchor.x0, anchor.y0 - height - 1.0),
            (anchor.x0 - width - 2.0, mid_y),
            (anchor.x1 + 2.0, mid_y),
            (anchor.x0, anchor.y1 + 1.0),
        ]
    else:
        candidates = [
            (anchor.x0, anchor.y0 - height - 1.5),
            (anchor.x1 - width, anchor.y0 - height - 1.5),
            (anchor.x0 + 1.5, anchor.y0 + 1.5),
            (anchor.x0, anchor.y1 + 2.0),
        ]

    best: Optional[Tuple[float, pymupdf.Rect]] = None
    for x, y in candidates:
        x = min(max(x, 2.0), max(2.0, page_rect.width - width - 2.0))
        y = min(max(y, 2.0), max(2.0, page_rect.height - height - 2.0))
        box = pymupdf.Rect(x, y, x + width, y + height)
        score = _overlap_area(box, obstacles)
        if best is None or score < best[0] - 1e-6:
            best = (score, box)
        if score <= 0.5:
            break

    box = best[1] if best else pymupdf.Rect(2.0, 2.0, 2.0 + width, 2.0 + height)
    page.draw_rect(box, color=None, fill=(1, 1, 1), width=0, fill_opacity=opacity)
    page.insert_text(
        (box.x0 + padding[0], box.y0 + size * 1.08),
        text,
        fontname=CJK_FONT,
        fontsize=size,
        color=color,
    )
    return box


def draw_figure_frame(
    page: "_PageDrawer",
    figure: Dict[str, Any],
    stats: "OverlayStats",
    obstacles: List[pymupdf.Rect],
) -> None:
    """画图/表/公式框 + 框外标签。"""
    kind = str(figure.get("kind") or "figure").lower()
    style = KIND_STYLE.get(kind, FALLBACK_STYLE)
    color = style["color"]

    bbox = _as_bbox(figure.get("bbox"))
    if bbox is None:
        stats.frames_skipped += 1
        return
    rect = pymupdf.Rect(*bbox) & page.rect
    if rect.is_empty or rect.width < 4 or rect.height < 4:
        stats.frames_skipped += 1
        return

    page.draw_rect(rect, color=color, width=FRAME_WIDTH)

    caption = collapse_ws(str(figure.get("caption") or ""))
    if not caption:
        caption = f"{style['prefix']}{figure.get('id') or ''}".strip()
    max_width = page.rect.width * CAPTION_MAX_WIDTH_RATIO - 10
    caption = fit_text(caption, FRAME_LABEL_SIZE, max_width)
    if not caption:
        stats.frames_drawn += 1
        return

    box = place_tag(
        page,
        rect,
        caption,
        FRAME_LABEL_SIZE,
        color,
        obstacles,
        mode="frame",
        opacity=0.86,
    )
    obstacles.append(box)
    stats.frames_drawn += 1


def draw_margin_note(
    page: "_PageDrawer",
    text: str,
    color: Tuple[float, float, float] = MARGIN_NOTE_COLOR,
) -> None:
    """右侧页边距竖排红色提示条，不遮挡正文。"""
    max_len = page.rect.height - 60
    label = fit_text(text, MARGIN_NOTE_SIZE, max_len)
    if not label:
        return
    width = text_width(label, MARGIN_NOTE_SIZE)
    x = page.rect.width - 10.0
    y = page.rect.height - 18.0
    box = pymupdf.Rect(x - MARGIN_NOTE_SIZE * 1.6, y - width - 4.0, x + 4.0, y + 4.0)
    page.draw_rect(box, color=None, fill=(1, 1, 1), width=0, fill_opacity=0.9)
    page.insert_text(
        (x, y), label, fontname=CJK_FONT, fontsize=MARGIN_NOTE_SIZE, color=color, rotate=90
    )


# ---------------------------------------------------------------- 叠加主流程


@dataclass
class HighlightPlan:
    page_no: int
    rects: List[pymupdf.Rect]
    label: str
    method: str


@dataclass
class OverlayStats:
    spans_total: int = 0
    spans_matched: int = 0
    spans_fallback: int = 0
    spans_dropped: int = 0
    frames_drawn: int = 0
    frames_skipped: int = 0
    highlight_rects: int = 0
    unmatched: List[str] = field(default_factory=list)


def build_block_page_map(blocks_doc: Any) -> Dict[str, int]:
    blocks: Iterable[Any]
    if isinstance(blocks_doc, dict):
        blocks = blocks_doc.get("blocks") or []
    else:
        blocks = blocks_doc or []
    mapping: Dict[str, int] = {}
    for block in blocks:
        if not isinstance(block, dict):
            continue
        block_id = str(block.get("id") or "")
        page = block.get("page")
        if block_id and isinstance(page, int) and page > 0:
            mapping[block_id] = page
    return mapping


def plan_highlights(
    spans: Sequence[Dict[str, Any]],
    locator: SpanLocator,
    page_rects: Dict[int, pymupdf.Rect],
    block_pages: Dict[str, int],
    stats: OverlayStats,
) -> Tuple[List[HighlightPlan], List[Tuple[int, str]]]:
    """逐条定位标注文本，产出高亮计划与页边提示计划。"""
    plans: List[HighlightPlan] = []
    notes: List[Tuple[int, str]] = []

    for span in spans:
        if not isinstance(span, dict):
            continue
        text = str(span.get("text") or "")
        label = collapse_ws(str(span.get("label") or "")) or "标注"
        stats.spans_total += 1

        match = locator.locate(text)
        if match.hit:
            by_page = merge_hit_rects(
                locator.index.refs,
                match.char_map,
                page_rects,
                locator.index.page_sizes,
            )
            if by_page:
                hit_chars = len(match.char_map)
                total_chars = len(normalize_text(text))
                rect_count = sum(len(rects) for rects in by_page.values())
                pages_text = ",".join(str(p) for p in sorted(by_page))
                print(
                    f"  [高亮] {label}：命中 {hit_chars}/{total_chars} 字，"
                    f"{rect_count} 个高亮矩形（第 {pages_text} 页）"
                )
                if match.method == "exact" and hit_chars < total_chars:
                    print(
                        f"  [警告] {label}：有 {total_chars - hit_chars} 个字符未能定位，"
                        "请检查 OCR 文本与标注文本差异"
                    )
                for page_no in sorted(by_page):
                    plans.append(
                        HighlightPlan(
                            page_no=page_no,
                            rects=by_page[page_no],
                            label=label,
                            method=match.method,
                        )
                    )
                stats.spans_matched += 1
                if match.method != "exact":
                    print(
                        f"  [模糊] {label}：语料相似度 {match.ratio:.2f}，"
                        f"字符覆盖 {match.coverage:.0%}，命中 {len(by_page)} 页"
                    )
                continue

        # 未精确命中：退回 blockId → 页码 → 页边提示
        note_page = block_pages.get(str(span.get("blockId") or ""))
        if note_page is None:
            prefix = normalize_text(text[:40])
            if prefix:
                probe = locator.locate(text[:40])
                if probe.hit:
                    first_gi = min(probe.char_map.values())
                    note_page = locator.index.refs[first_gi].page
        if note_page and note_page in page_rects:
            note = f"〔{label}〕{collapse_ws(text)[:30]}…"
            notes.append((note_page, note))
            stats.spans_fallback += 1
            stats.unmatched.append(f"{label} → 第 {note_page} 页页边提示（未精确定位）")
        else:
            stats.spans_dropped += 1
            stats.unmatched.append(f"{label} → 无页码线索，跳过")

    return plans, notes


def build_label_colors(
    plans: Sequence[HighlightPlan],
) -> Dict[str, Tuple[Tuple[float, float, float], Tuple[float, float, float]]]:
    """按标签首次出现顺序分配高亮配色：同一标签同色，不同标签不同色。"""
    colors: Dict[
        str, Tuple[Tuple[float, float, float], Tuple[float, float, float]]
    ] = {}
    for plan in plans:
        label = plan.label or "标注"
        if label not in colors:
            colors[label] = HIGHLIGHT_PALETTE[len(colors) % len(HIGHLIGHT_PALETTE)]
    return colors


def apply_overlay(
    doc: pymupdf.Document,
    figures: Sequence[Dict[str, Any]],
    plans: Sequence[HighlightPlan],
    notes: Sequence[Tuple[int, str]],
    stats: OverlayStats,
    obstacles: Dict[int, List[pymupdf.Rect]],
) -> None:
    """三层绘制：高亮底色 → 高亮标签 / 页边提示 → 图表框与说明标签。"""
    label_colors = build_label_colors(plans)

    # 1) 半透明高亮（按标签取色）
    for plan in plans:
        fill, _tag_color = label_colors.get(
            plan.label, (HIGHLIGHT_FILL, HIGHLIGHT_TAG_COLOR)
        )
        drawer = _PageDrawer(doc[plan.page_no - 1])
        for rect in plan.rects:
            padded = pymupdf.Rect(rect.x0 - 1.0, rect.y0 - 1.0, rect.x1 + 1.0, rect.y1 + 1.0)
            padded &= drawer.rect
            if padded.is_empty:
                continue
            drawer.draw_rect(
                padded,
                color=None,
                fill=fill,
                width=0,
                fill_opacity=HIGHLIGHT_OPACITY,
            )
            stats.highlight_rects += 1

    # 2) 高亮文本标签（每页首个高亮段附近，自动避让正文；文字色跟随标签配色）
    for plan in plans:
        if not plan.rects:
            continue
        drawer = _PageDrawer(doc[plan.page_no - 1])
        page_obstacles = obstacles.setdefault(plan.page_no, [])
        head = plan.rects[0]
        tag = f"〔{plan.label}〕"
        _fill, tag_color = label_colors.get(
            plan.label, (HIGHLIGHT_FILL, HIGHLIGHT_TAG_COLOR)
        )
        box = place_tag(
            drawer,
            head,
            tag,
            HIGHLIGHT_TAG_SIZE,
            tag_color,
            page_obstacles,
            mode="highlight",
            opacity=0.82,
        )
        page_obstacles.append(box)

    # 3) 未精确定位的页边提示
    for page_no, text in notes:
        if 1 <= page_no <= doc.page_count:
            draw_margin_note(_PageDrawer(doc[page_no - 1]), text)

    # 4) 图/表/公式框 + 框标签
    for figure in figures:
        try:
            page_no = int(figure.get("page") or 0)
        except (TypeError, ValueError):
            stats.frames_skipped += 1
            continue
        if not (1 <= page_no <= doc.page_count):
            stats.frames_skipped += 1
            continue
        page_obstacles = obstacles.setdefault(page_no, [])
        draw_figure_frame(_PageDrawer(doc[page_no - 1]), figure, stats, page_obstacles)


# ---------------------------------------------------------------- 预览与校验


def render_previews(
    doc: pymupdf.Document,
    pages: Sequence[int],
    out_dir: Path,
    stem: str,
    dpi: int = 120,
) -> List[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    paths: List[Path] = []
    for page_no in pages:
        if not (1 <= page_no <= doc.page_count):
            print(f"[警告] 预览页码超出范围：{page_no}")
            continue
        pix = doc[page_no - 1].get_pixmap(dpi=dpi)
        path = out_dir / f"{stem}_p{page_no}.png"
        pix.save(str(path))
        paths.append(path)
    return paths


def verify_output(
    out_path: Path, expected_pages: int, expected_size: Tuple[float, float]
) -> None:
    doc = pymupdf.open(out_path)
    try:
        if doc.page_count != expected_pages:
            raise RuntimeError(
                f"页数不一致：输出 {doc.page_count}，原始 {expected_pages}"
            )
        first = doc[0].rect
        if abs(first.width - expected_size[0]) > 0.5 or abs(
            first.height - expected_size[1]
        ) > 0.5:
            raise RuntimeError(
                f"页面尺寸变化：输出 {first.width:.1f}×{first.height:.1f}，"
                f"原始 {expected_size[0]:.1f}×{expected_size[1]:.1f}"
            )
    finally:
        doc.close()


# ---------------------------------------------------------------- 入口


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="把图/表/公式框与文字标签直接叠加到原始国标 PDF 上（保留原版式）",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("--file-dir", default=str(DEFAULT_FILE_DIR), help="示例/目标数据目录")
    parser.add_argument(
        "--output",
        default="",
        help="输出 PDF 路径；省略时写到默认演示目录/<标准号>_标注版.pdf",
    )
    parser.add_argument("--mineru-api", default=DEFAULT_MINERU_API, help="MinerU 服务地址")
    parser.add_argument(
        "--cache-dir", default="", help="middle.json 缓存目录；默认输出目录下 .middle_cache"
    )
    parser.add_argument("--refresh-ocr", action="store_true", help="忽略缓存，强制重跑 OCR")
    parser.add_argument(
        "--offline", action="store_true", help="只用缓存，不访问 MinerU（缓存缺失即失败）"
    )
    parser.add_argument(
        "--preview-pages", default="6,10", help="导出预览 PNG 的页码（1-based，逗号分隔）"
    )
    parser.add_argument(
        "--preview-dir", default="", help="预览 PNG 目录；默认与输出同目录"
    )
    parser.add_argument("--preview-dpi", type=int, default=120, help="预览渲染 DPI")
    parser.add_argument("--no-preview", action="store_true", help="不导出预览 PNG")
    parser.add_argument("--verbose", action="store_true", help="出错时打印堆栈")
    return parser


def _parse_pages(spec: str) -> List[int]:
    pages: List[int] = []
    for chunk in re.split(r"[,\s]+", spec or ""):
        if not chunk:
            continue
        try:
            value = int(chunk)
        except ValueError:
            continue
        if value > 0 and value not in pages:
            pages.append(value)
    return pages


def run(args: argparse.Namespace) -> int:
    file_dir = Path(args.file_dir).resolve()
    if not file_dir.is_dir():
        raise RuntimeError(f"数据目录不存在：{file_dir}")
    source_pdf = file_dir / "source.pdf"
    if not source_pdf.is_file():
        raise RuntimeError(f"找不到原始 PDF：{source_pdf}")

    meta = load_json(file_dir / "meta.json") or {}
    annotations = load_json(file_dir / "annotations.json") or {}
    blocks_doc = load_json(file_dir / "blocks.json") or {}

    meta_name = str(meta.get("name") or file_dir.name)
    standard = extract_standard_number(meta_name) or safe_filename(meta_name)
    output_path = (
        Path(args.output).resolve()
        if args.output
        else (DEFAULT_OUTPUT_DIR / f"{safe_filename(standard)}_标注版.pdf").resolve()
    )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    cache_dir = (
        Path(args.cache_dir).resolve()
        if args.cache_dir
        else output_path.parent / CACHE_DIRNAME
    )

    src_doc = pymupdf.open(source_pdf)
    try:
        page_count = src_doc.page_count
        page_size = (src_doc[0].rect.width, src_doc[0].rect.height)
    finally:
        src_doc.close()

    figures = [
        f for f in (annotations.get("figures") or []) if isinstance(f, dict)
    ]
    spans = [s for s in (annotations.get("spans") or []) if isinstance(s, dict)]

    print("=" * 72)
    print(f"数据目录：{file_dir}")
    print(f"标准号  ：{standard}（来源 meta.name={meta_name}）")
    print(f"原始 PDF：{source_pdf.name}，{page_count} 页，"
          f"{page_size[0]:.1f}×{page_size[1]:.1f} pt")
    print(f"标注数据：{len(spans)} 条文字标注，{len(figures)} 个图/表/公式")
    print(f"输出 PDF：{output_path}")
    print(f"缓存目录：{cache_dir}")
    print("=" * 72)

    t0 = time.time()
    middle, source_kind = resolve_middle_json(
        pdf_path=source_pdf,
        cache_path=cache_path_for(cache_dir, standard),
        api_base=args.mineru_api,
        refresh=args.refresh_ocr,
        offline=args.offline,
        expected_pages=page_count,
    )
    print(f"[OCR] middle.json 来源：{source_kind}，耗时 {time.time() - t0:.1f}s")

    # 复制原始 PDF → 输出路径（后续只做增量叠加）
    shutil.copy2(source_pdf, output_path)
    doc = pymupdf.open(output_path)
    try:
        page_rects = {i + 1: doc[i].rect for i in range(doc.page_count)}
        index = TextIndex.from_middle_json(middle)
        print(f"[索引] OCR 归一化字符数：{len(index.text)}，"
              f"覆盖页数：{len(index.page_sizes)}")
        locator = SpanLocator(index)
        block_pages = build_block_page_map(blocks_doc)
        obstacles = build_page_obstacles(middle, page_rects)

        stats = OverlayStats()
        plans, notes = plan_highlights(spans, locator, page_rects, block_pages, stats)
        apply_overlay(doc, figures, plans, notes, stats, obstacles)

        try:
            doc.saveIncr()
        except Exception as exc:  # 增量保存失败时退回全量保存（版式不变）
            print(f"[警告] 增量保存失败（{exc}），改用全量保存")
            tmp_path = output_path.with_suffix(".tmp.pdf")
            doc.save(tmp_path, garbage=3, deflate=True)
            doc.close()
            tmp_path.replace(output_path)
            doc = pymupdf.open(output_path)
    finally:
        doc.close()

    verify_output(output_path, page_count, page_size)

    previews: List[Path] = []
    if not args.no_preview:
        pages = _parse_pages(args.preview_pages)
        preview_dir = (
            Path(args.preview_dir).resolve() if args.preview_dir else output_path.parent
        )
        with pymupdf.open(output_path) as preview_doc:
            previews = render_previews(
                preview_doc, pages, preview_dir, output_path.stem, args.preview_dpi
            )

    size_bytes = output_path.stat().st_size
    print("-" * 72)
    print("统计：")
    print(
        f"  文字标注：命中 {stats.spans_matched}/{stats.spans_total} 条"
        f"（精确/模糊自动选择），页边兜底 {stats.spans_fallback} 条，"
        f"跳过 {stats.spans_dropped} 条"
    )
    print(f"  高亮矩形：{stats.highlight_rects} 个")
    label_colors = build_label_colors(plans)
    if label_colors:
        color_parts = []
        for label, (fill, _tag_color) in label_colors.items():
            color_parts.append(
                "%s RGB(%d,%d,%d)"
                % (
                    label,
                    int(round(fill[0] * 255)),
                    int(round(fill[1] * 255)),
                    int(round(fill[2] * 255)),
                )
            )
        print("  标签配色：" + "；".join(color_parts))
    print(
        f"  图/表/公式框：绘制 {stats.frames_drawn} 个"
        f"（跳过 {stats.frames_skipped} 个）"
    )
    if stats.unmatched:
        print("  未精确定位：")
        for item in stats.unmatched:
            print(f"    - {item}")
    print(f"  输出：{output_path}（{human_size(size_bytes)}）")
    if previews:
        print("  预览：" + "，".join(str(p) for p in previews))
    print("-" * 72)
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    ensure_utf8_console()
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    try:
        return run(args)
    except KeyboardInterrupt:
        print("\n[中断] 用户取消")
        return 130
    except Exception as exc:
        print(f"[错误] {exc}", file=sys.stderr)
        if args.verbose:
            traceback.print_exc()
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
