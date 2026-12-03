"""区域截图的小型 OCR（RapidOCR / ONNXRuntime）。

定位：
- 只做「文字检测 + 识别」，不跑版面分析，专门用于图表截图里找「图 3 XXXX」这类标题；
- 模型随 ``rapidocr-onnxruntime`` 包内置，离线可用，不依赖 MinerU / Paddle；
- 与主转换流程互不影响：主转换用 MinerU，本模块只服务截图弹窗的标题预填。
"""

from __future__ import annotations

import math
import re
import threading
from io import BytesIO
from typing import Any, Iterable, Iterator

_engine: Any | None = None
_engine_lock = threading.Lock()
# CPU 推理串行执行：同一时刻只跑一个小图，避免并发占满核心。
_infer_lock = threading.Lock()

# 小图放大倍数上限：截图里的标题往往只有 12–16px，
# 放大到 2 倍能明显提升「图/表」这类低矮文字的可检出率，同时耗时仍只有几十毫秒。
_MAX_UPSCALE = 2.0
_MAX_PREPARED_EDGE = 1800
_UPSCALE_BELOW_EDGE = 1000

# —— 自动方向识别 ——
# RapidOCR 的识别模型只吃「水平」文字：截图被旋转 90°/180° 后，标题会整段识别失败，
# 只剩零散字母。use_cls=False 时检测框也不会自动纠正方向，所以这里按候选角度逐次重跑，
# 用「文字质量分」挑最像正立的那一次结果。
# 尝试顺序：0°（绝大多数图，命中即返回）→ 90°/270°（竖排/侧扫）→ 180°（倒置）。
_ROTATION_ORDER: tuple[int, ...] = (0, 90, 270, 180)

# 图表标题：图/表 + 编号，编号支持 3、3-1、1.1、A.2。
_CAPTION_PATTERN = re.compile(
    r"(?:图|表)\s*(?:[A-Za-z][.\-]?)?\d+(?:[-.\u2010-\u2015/]\d+)*"
)

# 低于该置信度的行视为噪声，不参与打分（与 caption_service 的过滤口径一致）。
_MIN_LINE_SCORE = 0.5
# 命中标题行的额外奖励分：标题是我们要找的目标，权重高于「字多」。
_CAPTION_BONUS = 60.0
# 非 0° 方向提前收工的阈值：既有标题、又有一定文字量，就没必要再试其它角度。
_EARLY_CAPTION_SCORE = _CAPTION_BONUS + 10.0

# 判定「正立」的经验阈值（见 _looks_upright）。
_UPRIGHT_MIN_CHINESE = 6
_UPRIGHT_MIN_SCORE = 35.0
_UPRIGHT_MIN_LINES = 3
_UPRIGHT_MIN_AVG_CONF = 0.8
_UPRIGHT_MIN_CHARS = 20

# —— 框几何（方向判定的硬信号）——
# PP-OCR 的识别模型对「竖排中文」也有一定能力，所以旋转 90°/270° 的图有时仍能读出一堆
# 字，甚至凑出像「表14」这样的假标题（实测 70 行里有 61 个竖向框）。单看字符数和分数
# 会被骗，必须看检测框形状：真·水平文字框是「宽扁」的，竖排/侧扫的框则「高瘦」。
# 竖向框判定：h > w * 1.2。
_VERTICAL_ASPECT = 1.2
# 行数够多（≥4）且竖向框占比超过 40%，就判定这组结果的方向是错的。
_VERTICAL_VETO_MIN_LINES = 4
_VERTICAL_VETO_RATIO = 0.4
# 择优时按竖向比例打折：比值 0.9 时乘 0.28，正确方向（≈0.09）仍有 0.93。
_SCORE_VERTICAL_PENALTY = 0.8
_SCORE_VERTICAL_PENALTY_CAP = 0.9

_CHINESE_PATTERN = re.compile(r"[\u4e00-\u9fff]")


def _prepare_image(image_bytes: bytes) -> Any:
    """解码 + 白色留白 + 适度放大。

    - 标题常贴着框选边缘，四周留出少量白边能避免检测框被裁掉；
    - 小图（最长边 < 1000）放大 2 倍，提升小字号文字的识别率；
    - 用 PIL 解码，避免 OpenCV imread 读不了中文路径。
    """

    from PIL import Image

    image = Image.open(BytesIO(image_bytes)).convert("RGB")
    width, height = image.size
    pad = max(8, round(min(width, height) * 0.06))

    prepared = Image.new("RGB", (width + pad * 2, height + pad * 2), (255, 255, 255))
    prepared.paste(image, (pad, pad))

    longest = max(prepared.size)
    if longest < _UPSCALE_BELOW_EDGE:
        scale = min(_MAX_UPSCALE, _MAX_PREPARED_EDGE / longest)
        if scale > 1.05:
            prepared = prepared.resize(
                (round(prepared.width * scale), round(prepared.height * scale)),
                Image.LANCZOS,
            )
    return prepared


def _get_engine() -> Any:
    global _engine
    with _engine_lock:
        if _engine is None:
            try:
                from rapidocr_onnxruntime import RapidOCR
            except Exception as exc:  # ImportError 也可能是 onnxruntime 动态库问题
                raise RuntimeError(
                    "无法导入 rapidocr-onnxruntime，请安装 OCR 小图识别依赖"
                ) from exc
            # 针对“宽而扁”的截图区域做速度优化：
            # - det_limit_type=max：不再把短边放大到 736（宽表格会因此放大近 9 倍，单次 1s+）；
            # - use_cls=False：图表标题都是水平文字，省掉方向分类模型；
            # - 限制线程数，避免和 MinerU / 后端抢满 CPU。
            _engine = RapidOCR(
                use_cls=False,
                det_limit_side_len=960,
                det_limit_type="max",
                intra_op_num_threads=4,
                inter_op_num_threads=1,
            )
        return _engine


def pipeline_loaded() -> bool:
    """小图 OCR 引擎是否已加载，供 Worker ``/health`` 观察（原接口保留）。"""

    return _engine is not None


def _run(engine: Any, image: Any) -> list[dict[str, Any]]:
    """对一张（已预处理、已摆正的）PIL 图跑一次 OCR，返回统一的行结构。

    推理需要串行（模型不是线程安全的，也避免抢满 CPU），所以锁在函数内部拿；
    返回的行对外是 ``text/score/top/left``，内部额外带私有字段 ``_w``/``_h``
    （检测框的宽/高，由 4 点框的两条边算出），只供方向判定使用，
    由 ``recognize`` 出口的 ``_strip_geometry`` 统一剥掉。
    """

    with _infer_lock:
        result, _elapse = engine(image)

    lines: list[dict[str, Any]] = []
    for item in result or []:
        try:
            box, text, score = item
        except (TypeError, ValueError):
            continue
        normalized = str(text or "").strip()
        if not normalized:
            continue
        try:
            points = [(float(point[0]), float(point[1])) for point in box]
        except (TypeError, ValueError, IndexError):
            continue
        if not points:
            continue
        top = sum(point[1] for point in points) / len(points)
        left = min(point[0] for point in points)
        right = max(point[0] for point in points)
        bottom = max(point[1] for point in points)
        # 4 点框顺序：p0→p1 是「宽」方向，p1→p2 是「高」方向。
        width, height = 0.0, 0.0
        if len(points) >= 3:
            width = math.hypot(points[1][0] - points[0][0], points[1][1] - points[0][1])
            height = math.hypot(points[2][0] - points[1][0], points[2][1] - points[1][1])
        lines.append(
            {
                "text": normalized,
                "score": round(float(score), 4),
                "top": round(top, 1),
                "left": round(left, 1),
                "_right": round(right, 1),
                "_bottom": round(bottom, 1),
                "_w": round(width, 1),
                "_h": round(height, 1),
            }
        )

    lines.sort(key=lambda line: (line["top"], line["left"]))
    return lines


def _strip_geometry(lines: Iterable[Any]) -> list[dict[str, Any]]:
    """剥掉内部几何字段，恢复成对外契约的 ``text/score/top/left``。

    ``in_table`` 仅在实际命中表格时出现，旧调用方/测试无需感知该字段。
    """

    result: list[dict[str, Any]] = []
    for line in lines or []:
        if not isinstance(line, dict) or "text" not in line:
            continue
        item = {
            "text": line["text"],
            "score": line["score"],
            "top": line["top"],
            "left": line["left"],
        }
        if line.get("_in_table"):
            item["in_table"] = True
        result.append(item)
    return result


def _detect_table_boxes(image: Any) -> list[tuple[float, float, float, float]]:
    """用表格黑边检测表格区域，返回 ``(x, y, w, h)``。

    标题通常紧贴表格外侧；表格内部的单元格文字即使被 OCR 识别出来，也不应
    拼进标题。只用形态学长横线 + 长竖线交叉定位，比文本启发式稳定。
    失败（缺少 cv2 / 图像异常）返回空列表，不影响普通 OCR。
    """

    try:
        import cv2
        import numpy as np
    except Exception:
        return []

    try:
        gray = np.array(image.convert("L"))
        height, width = gray.shape[:2]
        if height < 40 or width < 40:
            return []
        # 黑线 -> 白线；表格边框一般比文字更暗、更长。
        _, binary = cv2.threshold(gray, 200, 255, cv2.THRESH_BINARY_INV)
        horizontal_kernel = cv2.getStructuringElement(
            cv2.MORPH_RECT, (max(20, width // 15), 1)
        )
        vertical_kernel = cv2.getStructuringElement(
            cv2.MORPH_RECT, (1, max(20, height // 15))
        )
        horizontal = cv2.morphologyEx(binary, cv2.MORPH_OPEN, horizontal_kernel)
        vertical = cv2.morphologyEx(binary, cv2.MORPH_OPEN, vertical_kernel)
        grid = cv2.bitwise_or(horizontal, vertical)
        contours, _ = cv2.findContours(
            grid, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE
        )
    except Exception:
        return []

    boxes: list[tuple[float, float, float, float]] = []
    for contour in contours:
        x, y, box_width, box_height = cv2.boundingRect(contour)
        if box_width < width * 0.18 or box_height < height * 0.12:
            continue
        if box_width * box_height < width * height * 0.05:
            continue
        boxes.append((float(x), float(y), float(box_width), float(box_height)))
    return boxes


def _mark_table_lines(lines: list[dict[str, Any]], table_boxes: Iterable[tuple]) -> None:
    """把检测框中心落在表格区域内的行标记为 ``_in_table``。"""

    boxes = list(table_boxes)
    if not boxes:
        return
    for line in lines:
        left = float(line.get("left") or 0)
        top = float(line.get("top") or 0)
        right = float(line.get("_right") or left)
        bottom = float(line.get("_bottom") or top)
        center_x = (left + right) / 2
        center_y = (top + bottom) / 2
        for x, y, width, height in boxes:
            if x <= center_x <= x + width and y <= center_y <= y + height:
                line["_in_table"] = True
                break


def _participating_lines(lines: Iterable[Any]) -> list[tuple[str, float, dict[str, Any]]]:
    """筛出参与判定/打分的行：(文本, 置信度, 原始行)。

    空行、低置信度（<0.5）噪声行不参与；置信度缺失按可信处理。
    """

    selected: list[tuple[str, float, dict[str, Any]]] = []
    for line in lines or []:
        if not isinstance(line, dict):
            continue
        text = str(line.get("text", "") or "").strip()
        if not text:
            continue
        try:
            score = float(line.get("score", 0) or 0)
        except (TypeError, ValueError):
            score = 0.0
        if score <= 0:
            # 置信度缺失（旧 Worker / 手工构造的行）按可信处理，避免正常结果被判死。
            score = 1.0
        if score < _MIN_LINE_SCORE:
            continue
        selected.append((text, score, line))
    return selected


def _iter_scored_lines(lines: Iterable[Any]) -> Iterator[tuple[str, float]]:
    """产出参与打分的 (文本, 置信度)。"""

    for text, score, _line in _participating_lines(lines):
        yield text, score


def _vertical_ratio(lines: Iterable[Any]) -> float:
    """竖向框比例 = 「h > w × 1.2」的行数 / 参与判定的行数。

    没有几何信息的行（旧数据/手工构造）按水平计，缺失几何时返回 0，不触发否决。
    """

    items = _participating_lines(lines)
    if not items:
        return 0.0
    vertical = 0
    for _text, _score, line in items:
        try:
            width = float(line.get("_w") or 0)
            height = float(line.get("_h") or 0)
        except (TypeError, ValueError):
            continue
        if width > 0 and height > width * _VERTICAL_ASPECT:
            vertical += 1
    return vertical / len(items)


def _direction_score(lines: Iterable[Any]) -> float:
    """方向择优用的分数：文字质量分按竖向框比例打折。

    正立结果几乎全是宽扁框（打折很少）；侧扫/竖排即使侥幸读出很多字、
    甚至凑出假标题，也会被大幅压低，不会压过真正的正立方向。
    """

    penalty = 1 - min(_vertical_ratio(lines), _SCORE_VERTICAL_PENALTY_CAP) * (
        _SCORE_VERTICAL_PENALTY
    )
    return round(_score_lines(lines) * penalty, 3)


def _has_caption_line(lines: Iterable[Any]) -> bool:
    """是否存在「图/表 + 编号」的行（标题行）。"""

    return any(
        _CAPTION_PATTERN.search(text) for text, _score in _iter_scored_lines(lines)
    )


def _score_lines(lines: Iterable[Any]) -> float:
    """文字质量分：Σ(字符数 × (0.4 + 置信度))，命中标题行再加大额 bonus。

    设计意图是「字多且置信度高」的方向更像正立，而标题行是我们要找的答案，
    权重远高于普通文字，避免一屏零散字母压过一行干净的标题。
    注意：本函数只看文字，不含框几何；方向择优请用 ``_direction_score``。
    """

    items = list(_iter_scored_lines(lines))
    total = sum(len(text) * (0.4 + score) for text, score in items)
    if any(_CAPTION_PATTERN.search(text) for text, _score in items):
        total += _CAPTION_BONUS
    return round(total, 3)


def _looks_upright(lines: Iterable[Any]) -> bool:
    """判断这一组行是否明显来自「方向正确」的图。

    先做**几何否决**：行数 ≥ 4 且竖向框比例 > 0.4 时，直接判定方向错误
    ——旋转图有时能读出一堆字、甚至凑出「表14」这种假标题，
    但它们的检测框是高瘦的，不能据此提前返回。

    否决不成立时，任一条成立即可：
    - 命中标题行（最强信号）；
    - 中文够多且分数够高（正立的中文正文/表头）；
    - 行数 ≥ 3、平均置信度 ≥ 0.8、总字符 ≥ 20（无中文的英文表格）。
    """

    raw = list(lines or [])
    items = list(_iter_scored_lines(raw))
    if not items:
        return False

    if len(items) >= _VERTICAL_VETO_MIN_LINES and _vertical_ratio(raw) > (
        _VERTICAL_VETO_RATIO
    ):
        return False

    if any(_CAPTION_PATTERN.search(text) for text, _score in items):
        return True

    total_chars = sum(len(text) for text, _score in items)
    chinese = sum(len(_CHINESE_PATTERN.findall(text)) for text, _score in items)
    score = _score_lines(raw)
    if chinese >= _UPRIGHT_MIN_CHINESE and score >= _UPRIGHT_MIN_SCORE:
        return True

    if len(items) >= _UPRIGHT_MIN_LINES:
        average_conf = sum(conf for _text, conf in items) / len(items)
        if average_conf >= _UPRIGHT_MIN_AVG_CONF and total_chars >= _UPRIGHT_MIN_CHARS:
            return True

    return False


def _rotate(image: Any, angle: int) -> Any:
    """旋转到候选方向（PIL 的 rotate 逆时针取角；90/270 都在候选里，两个转向都能覆盖）。"""

    if angle % 360 == 0:
        return image
    return image.rotate(angle, expand=True, fillcolor=(255, 255, 255))


def recognize(image_bytes: bytes) -> list[dict[str, Any]]:
    """识别图片文字，返回按阅读顺序（先上后下、先左后右）排序的行。

    入参用字节：OpenCV 的 ``imread`` 读不了中文路径，
    这里用 PIL 从字节解码并做留白/放大预处理，再交给 RapidOCR。

    **自动方向识别**：截图可能是竖排/侧扫/倒置的（旋转 90°/180°/270°），
    RapidOCR 只认水平文字，原方向识别会整段失败。因此按
    ``0 → 90 → 270 → 180`` 依次尝试，用「文字质量分 × 框几何」挑最可信的方向：
    - 0° 已经「正立」（且不是竖向框为主的碎片）就立刻返回，
      常规图只跑 1 次推理，不增加耗时；
    - 其它角度只有「正立 + 命中标题 + 分数够高」才提前收工（通常 2–3 次）；
    - 否则返回方向分最高的那组（平手优先 0°，其次按尝试顺序）。

    返回行只有 ``text/score/top/left``；内部用于判方向的框宽高在出口剥掉。
    """

    if not image_bytes:
        return []

    engine = _get_engine()
    try:
        prepared = _prepare_image(image_bytes)
    except Exception as exc:
        raise RuntimeError("截图解码失败，无法识别文字") from exc

    best_lines: list[dict[str, Any]] | None = None
    best_score = float("-inf")
    for angle in _ROTATION_ORDER:
        rotated = _rotate(prepared, angle)
        lines = _run(engine, rotated)
        _mark_table_lines(lines, _detect_table_boxes(rotated))
        score = _direction_score(lines)

        if angle == 0 and _looks_upright(lines):
            return _strip_geometry(lines)
        if score > best_score:
            best_lines, best_score = lines, score
        # 非 0° 方向既正立、又有像样的标题，就不必再试剩下的角度
        # （竖向框为主的碎片即便凑出「表14」也不算数）。
        if (
            angle != 0
            and _looks_upright(lines)
            and _has_caption_line(lines)
            and score >= _EARLY_CAPTION_SCORE
        ):
            return _strip_geometry(lines)

    return _strip_geometry(best_lines or [])
