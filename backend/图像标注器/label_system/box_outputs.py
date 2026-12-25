"""按项目生成 Pascal VOC 标注文件和带标签的图片预览。"""
from __future__ import annotations

import logging
import math
from collections import Counter
from functools import lru_cache
from pathlib import Path
from tempfile import NamedTemporaryFile
from xml.etree import ElementTree as ET

from PIL import Image, ImageDraw, ImageFont, ImageOps

logger = logging.getLogger(__name__)

# 单张图片打开/解码/输出阶段可预期的数据或 IO 异常；编程错误（如 TypeError、AttributeError、RuntimeError）继续上抛。
_IMAGE_ERRORS = (OSError, ValueError, KeyError, OverflowError, SyntaxError, EOFError, Image.DecompressionBombError)

# LabelImg 1.8.1 只区分“灰度/非灰度”：单通道灰度模式写 depth=1，其余（含 RGBA、调色板）写 3。
_GRAYSCALE_MODES = frozenset({"1", "L", "I", "F", "I;16", "I;16B", "I;16L", "I;16N", "I;16S"})


@lru_cache(maxsize=16)
def _label_font(size: int) -> ImageFont.FreeTypeFont:
    for name in ("msyh.ttc", "simhei.ttf", "NotoSansCJK-Regular.ttc", "PingFang.ttc", "DejaVuSans.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    raise OSError("请安装微软雅黑或 Noto Sans CJK 字体以生成带标签的图片")


def _write_preview(image: Image.Image, destination: Path, objects: list, fmt: str) -> None:
    canvas = image.convert("RGB")
    draw = ImageDraw.Draw(canvas)
    size = max(12, min(48, round(min(canvas.size) / 32)))
    font = _label_font(size)
    line = max(2, size // 7)
    for label, coords in objects:
        left, top, right, bottom = coords
        draw.rectangle((left, top, right, bottom), outline="#e04e23", width=line)
        bounds = draw.textbbox((0, 0), label, font=font)
        width = bounds[2] - bounds[0] + 6
        height = bounds[3] - bounds[1] + 6
        x = max(0, min(left, canvas.width - width))
        y = max(0, min(top - height if top >= height else top, canvas.height - height))
        draw.rectangle((x, y, x + width, y + height), fill="#942e12")
        draw.text((x + 3 - bounds[0], y + 3 - bounds[1]), label, fill="white", font=font)

    destination.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=destination.parent, delete=False) as tmp:
        temporary = Path(tmp.name)
    try:
        canvas.save(temporary, format=fmt)
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)


def _image_depth(image: Image.Image) -> int:
    """与 LabelImg 的 ``1 if isGrayscale else 3`` 对齐，而非按通道数（RGBA 也是 3）。"""
    mode = image.mode
    if mode in _GRAYSCALE_MODES or mode.startswith("I;16"):
        return 1
    return 3


def _pascal_voc_coords(image: Image.Image, box: dict) -> tuple[int, int, int, int]:
    """按 LabelImg 1.8.1 语义生成最终整数框。

    先对原始 x1/x2、y1/y2 分别取 min/max，再向零截断（int()，不是 round()）。
    下限 1、上限图像宽高以及 max/min 的相互约束属于边界防护，用来保证
    异常输入也输出合法的 VOC 坐标；正常 UI 坐标不受影响。
    """
    width, height = image.size
    left = int(min(box["x1"], box["x2"]))
    top = int(min(box["y1"], box["y2"]))
    right = int(max(box["x1"], box["x2"]))
    bottom = int(max(box["y1"], box["y2"]))
    left = max(1, min(left, width))
    top = max(1, min(top, height))
    right = max(left, min(right, width))
    bottom = max(top, min(bottom, height))
    return left, top, right, bottom


def _valid_boxes(boxes: object) -> list[dict]:
    """过滤历史 JSONL 中结构不合法的框，避免单条脏数据阻断整次输出。"""
    if not isinstance(boxes, list):
        return []
    valid = []
    for box in boxes:
        if not isinstance(box, dict) or not isinstance(box.get("label"), str):
            continue
        try:
            values = [box[key] for key in ("x1", "y1", "x2", "y2")]
        except KeyError:
            continue
        if any(isinstance(value, bool) or not isinstance(value, (int, float)) for value in values):
            continue
        try:
            if not all(math.isfinite(float(value)) for value in values):
                continue
        except (OverflowError, TypeError, ValueError):
            continue
        valid.append(box)
    return valid


def _voc_data(source: Path, image: Image.Image, boxes: list) -> tuple[bytes, list]:
    root = ET.Element("annotation")
    ET.SubElement(root, "folder").text = source.parent.name
    ET.SubElement(root, "filename").text = source.name
    ET.SubElement(root, "path").text = str(source.resolve())
    ET.SubElement(ET.SubElement(root, "source"), "database").text = "Unknown"
    size = ET.SubElement(root, "size")
    for key, value in zip(("width", "height", "depth"), (*image.size, _image_depth(image))):
        ET.SubElement(size, key).text = str(value)
    ET.SubElement(root, "segmented").text = "0"

    width, height = image.size
    objects = []
    for box in boxes:
        coords = _pascal_voc_coords(image, box)
        left, top, right, bottom = coords
        # LabelImg 判定：框贴到图像任一边界（含 xmin/ymin=1）即记为 truncated。
        truncated = "1" if left <= 1 or top <= 1 or right >= width or bottom >= height else "0"
        label = box["label"]
        objects.append((label, coords))
        obj = ET.SubElement(root, "object")
        for key, value in (("name", label), ("pose", "Unspecified"), ("truncated", truncated), ("difficult", "0")):
            ET.SubElement(obj, key).text = value
        bbox = ET.SubElement(obj, "bndbox")
        for key, value in zip(("xmin", "ymin", "xmax", "ymax"), coords):
            ET.SubElement(bbox, key).text = str(value)
    ET.indent(root, space="\t")
    return ET.tostring(root, encoding="utf-8") + b"\n", objects


def sync_box_outputs(project_dir: Path, image_dir: Path, images: list[str], records: list[dict],
                     only_image: str | None = None, errors: list[str] | None = None) -> list[Path]:
    """仅使用扫描到的输入文件，保留子目录，并区分同目录内同名不同后缀的图片。

    单张图片打开/解码/输出失败时记录警告并跳过，不影响其余图片；传入 errors 可收集警告。
    """
    by_image = {}
    for record in records:
        if not isinstance(record, dict):
            continue
        image_name = record.get("image")
        if not isinstance(image_name, str) or not image_name:
            continue
        by_image[Path(image_name.replace("\\", "/"))] = _valid_boxes(record.get("boxes"))
    names = [Path(name) for name in images]
    counts = Counter(name.with_suffix("") for name in names)
    selected = Path(only_image.replace("\\", "/")) if only_image is not None else None
    outputs = []
    for name in names:
        if selected is not None and name != selected:
            continue
        source = image_dir / name
        xml_name = name.with_suffix(".xml")
        if counts[name.with_suffix("")] > 1:
            xml_name = name.with_name(name.name + ".xml")
        xml_path = project_dir / "output" / xml_name
        preview = project_dir / "images_out" / name
        image_outputs = []
        try:
            with Image.open(source) as raw_image:
                # 先捕获原始格式供预览写回使用，再按 EXIF Orientation 转正用于尺寸/坐标/像素。
                fmt = raw_image.format
                with ImageOps.exif_transpose(raw_image) as image:
                    content, objects = _voc_data(source, image, by_image.get(name, []))
                    changed = not xml_path.exists() or xml_path.read_bytes() != content
                    if objects:
                        if changed or not preview.exists() or preview.stat().st_mtime_ns < source.stat().st_mtime_ns:
                            _write_preview(image, preview, objects, fmt)
                        image_outputs.append(preview)
                    else:
                        preview.unlink(missing_ok=True)
                    if changed:
                        xml_path.parent.mkdir(parents=True, exist_ok=True)
                        with NamedTemporaryFile(dir=xml_path.parent, delete=False) as tmp:
                            temporary = Path(tmp.name)
                            tmp.write(content)
                        try:
                            temporary.replace(xml_path)
                        finally:
                            temporary.unlink(missing_ok=True)
                    image_outputs.append(xml_path)
        except _IMAGE_ERRORS as exc:
            message = f"图片 {name} 输出失败，已跳过：{exc}"
            logger.warning(message)
            if errors is not None:
                errors.append(message)
            continue
        outputs.extend(image_outputs)
    return outputs
