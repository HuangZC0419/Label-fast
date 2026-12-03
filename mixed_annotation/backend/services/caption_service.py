"""图表标题自动预填：从截图 OCR 行里提取「图 3 XXXX / 表 2 XXXX」。

设计原则：
- 纯函数、可单测：输入 OCR 文本行，输出建议标题，不依赖网络与文件；
- 只在有明确「图/表 + 编号 + 分隔符」时给建议，避免把正文里的 “图3所示” 当成标题；
- 识别不准确也没关系：前端只把它填进输入框，用户提交前可以改。
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any, Iterable

# 图表编号：支持 3、3-1、1.1，以及附录写法 A.2 / A.2.1 / A-1。
_NUMBER_PATTERN = r"(?:[A-Za-z][.\-]?)?\d+(?:[-\u2010-\u2015./]\d+)*"

# 「图3 液压系统」「表 2：A-A 方向」；编号支持 3-1 / 1.1 / A.2 这类分段号。
_FULL_CAPTION = re.compile(
    rf"^(图|表)\s*({_NUMBER_PATTERN})\s*(?:[:.,、;；]\s*|\s+)(.+)$"
)
# 中文规范里最常见的紧凑写法：「图1单元面积示例」（编号后没有空格/冒号）。
# 只接受紧邻中文/拉丁标题的形态；「图3所示」这类正文引用由 _REFERENCE_PREFIXES 过滤。
_ATTACHED_CAPTION = re.compile(
    rf"^(图|表)\s*({_NUMBER_PATTERN})\s*([\u4e00-\u9fffA-Za-z（(].*)$"
)
# 只有编号没有标题：「图3」「表 2」「表A.2」。
_NUMBER_ONLY_CAPTION = re.compile(
    rf"^(图|表)\s*({_NUMBER_PATTERN})\s*[:.,、;；]?$"
)

# 正文里对图表的引用（“图3 中……”“图3 所示……”）不应该当作标题。
_REFERENCE_PREFIXES = (
    "所示",
    "中",
    "为",
    "是",
    "表示",
    "给出",
    "可见",
    "所列",
    "见",
    "和",
    "与",
    "及",
    "的",
)

_MIN_SCORE = 0.5

# 表格表头/列名，不能当作标题后缀（OCR 有时把「表 1」和表头拆成两行）。
_HEADER_WORDS = (
    "类型",
    "名称",
    "型号",
    "序号",
    "单位",
    "数量",
    "质量",
    "重量",
    "备注",
    "项目",
    "参数",
    "符号",
    "说明",
    "规格",
    "材料",
    "尺寸",
)


def _looks_like_header(text: str) -> bool:
    if len(text) > 8:
        return False
    return any(word in text for word in _HEADER_WORDS)



def _normalize(text: str) -> str:
    # NFKC 把全角数字/标点折叠成半角，OCR 全角输出也能命中。
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", str(text or ""))).strip()


def _clean_title(title: str) -> str:
    cleaned = _normalize(title)
    # OCR 偶尔会在汉字之间插空格，去掉这类空格；中英文之间的空格保留。
    cleaned = re.sub(r"(?<=[\u4e00-\u9fff])\s+(?=[\u4e00-\u9fff])", "", cleaned)
    return cleaned.strip(" .:;、-—–")


def _is_reference(title: str) -> bool:
    return any(title.startswith(prefix) for prefix in _REFERENCE_PREFIXES)


def _coord(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number == number else None  # 排除 NaN


def extract_caption(lines: Iterable[dict[str, Any]]) -> str:
    """从 OCR 行里提取标题建议；没有命中返回空串。

    ``lines`` 需按阅读顺序排列（上→下、左→右）。Worker 返回的 top/left
    用于判断两行是否属于同一条标题（小字号标题可能被拆成“图8”+标题两块）。
    """

    texts: list[dict[str, Any]] = []
    for line in lines:
        if not isinstance(line, dict):
            continue
        text = _normalize(line.get("text", ""))
        if not text:
            continue
        try:
            score = float(line.get("score", 0))
        except (TypeError, ValueError):
            score = 0.0
        texts.append(
            {
                "text": text,
                "score": score,
                "top": _coord(line.get("top")),
                "left": _coord(line.get("left")),
                "in_table": line.get("in_table") is True,
            }
        )

    # 表格内部的单元格文字不参与标题：OCR 会把表头/数据行识别成很多短行，
    # 一旦被当成标题续行，就会出现「表2 n2.5」这类把表格内容拼进标题的结果。
    # 若整张图都被误判为表格（例如没有检测到黑边），退回全量行，避免标题直接丢失。
    outside_table = [item for item in texts if not item["in_table"]]
    if outside_table:
        texts = outside_table

    number_only: str = ""
    for index, item in enumerate(texts):
        text = item["text"]
        score = item["score"]
        if score and score < _MIN_SCORE:
            continue

        full = _FULL_CAPTION.match(text) or _ATTACHED_CAPTION.match(text)
        if full:
            kind, number, raw_title = full.groups()
            title = _clean_title(raw_title)
            if not title or _is_reference(title):
                continue
            return _compose_caption(
                kind, number, title, texts, index + 1, item, item
            )

        bare = _NUMBER_ONLY_CAPTION.match(text)
        if not bare:
            continue
        kind, number = bare.group(1), bare.group(2)
        # 先看同一水平行左侧是否已有标题：小字号标题可能被拆成
        # 「标题 | 图8」，此时编号后面的下一行其实是标题的换行续写。
        preceding = _find_preceding_title(texts, index)
        if preceding:
            title, _title_index = preceding
            return _compose_caption(
                kind, number, title, texts, index + 1, item, item
            )
        # 否则向后找一行标题（如「表 1」和「软线拉力试验」被拆成上下两行）。
        following = _find_following_title(texts, index + 1)
        if following:
            title, title_index = following
            return _compose_caption(
                kind,
                number,
                title,
                texts,
                title_index + 1,
                texts[title_index],
                item,
            )
        if not number_only:
            number_only = f"{kind}{number}"

    return number_only


def _compose_caption(
    kind: str,
    number: str,
    title: str,
    texts: list[dict[str, Any]],
    start: int,
    anchor: dict[str, Any],
    number_line: dict[str, Any],
) -> str:
    """拼接标题；标题换行时继续吸收下一行（最多两行）。

    ``anchor`` 是当前标题最后一行（用于 top 间距），``number_line`` 用于
    left 对齐判断：续行通常比「图 14」缩进更靠右，而正文会回到页边距。
    """

    parts = [title]
    previous = anchor
    for offset in range(start, min(len(texts), start + 2)):
        line = texts[offset]
        if not _is_continuation(line, previous, number_line):
            break
        parts.append(_clean_title(line["text"]))
        previous = line
    return f"{kind}{number} {''.join(parts)}"


def _same_caption_row(left: dict[str, Any], right: dict[str, Any]) -> bool:
    """两行 top 坐标接近（同一标题行）；缺少坐标时不做这种合并。"""

    left_top = left.get("top")
    right_top = right.get("top")
    if left_top is None or right_top is None:
        return False
    return abs(float(left_top) - float(right_top)) <= 8


def _is_continuation(
    line: dict[str, Any],
    previous: dict[str, Any],
    number_line: dict[str, Any],
) -> bool:
    """判断一行是否可能是上一行标题的换行续写。"""

    text = line["text"]
    if not text:
        return False
    if (
        _NUMBER_ONLY_CAPTION.match(text)
        or _FULL_CAPTION.match(text)
        or _ATTACHED_CAPTION.match(text)
    ):
        return False
    if _looks_like_header(text):
        return False

    title = _clean_title(text)
    if not title or _is_reference(title):
        return False
    if len(title) > 30 or title.endswith(("。", "；", ";", "，", ",")):
        return False
    if len(re.findall(r"[\u4e00-\u9fff]", title)) < 1:
        return False

    # 上一行以句末标点结尾，说明标题已经完整，不应该再吸收下一行。
    previous_title = _clean_title(previous["text"])
    if previous_title.endswith(("。", "；", ";", "，", ",")):
        return False

    top = line.get("top")
    previous_top = previous.get("top")
    left = line.get("left")
    number_left = number_line.get("left")
    if top is None or previous_top is None or left is None or number_left is None:
        return False
    gap = float(top) - float(previous_top)
    # 续行在下、间距不超过约两行；且比编号行缩进更靠右（正文通常回到页边）。
    if gap <= 0 or gap > 150:
        return False
    if float(left) <= float(number_left) + 6:
        return False
    return True


def _find_following_title(
    texts: list[dict[str, Any]], start: int
) -> tuple[str, int] | None:
    """在编号行之后最多两行内找标题；遇到表头/正文句子就放弃。"""

    for offset in range(start, min(len(texts), start + 2)):
        text = texts[offset]["text"]
        if not text:
            continue
        # 下一张图的编号或正文引用：标题已经断了。
        if (
            _NUMBER_ONLY_CAPTION.match(text)
            or _FULL_CAPTION.match(text)
            or _ATTACHED_CAPTION.match(text)
        ):
            return None
        if _looks_like_header(text):
            return None
        title = _clean_title(text)
        if not title or _is_reference(title):
            return None
        # 标题通常短、不以句末标点结束；长句说明这是表格正文或段落。
        if len(title) > 40 or title.endswith(("。", "；", ";", "，", ",")):
            return None
        if not re.search(r"[\u4e00-\u9fffA-Za-z]", title):
            return None
        return title, offset

    return None


def _find_preceding_title(
    texts: list[dict[str, Any]], end: int
) -> tuple[str, int] | None:
    """编号行同水平位置、左侧紧邻的标题行（OCR 行序颠倒时使用）。

    只接受与编号行同一水平线、位于编号右侧、以中文为主的短行；
    缺坐标（旧测试/旧 Worker）或图纸尺寸（150 / R170）一律不合并。
    """

    number_line = texts[end]
    for offset in range(end - 1, max(-1, end - 3), -1):
        line = texts[offset]
        text = line["text"]
        if not text:
            continue
        if not _same_caption_row(line, number_line):
            return None
        number_left = number_line.get("left")
        current_left = line.get("left")
        if number_left is not None and current_left is not None:
            if float(current_left) <= float(number_left):
                return None
        if (
            _NUMBER_ONLY_CAPTION.match(text)
            or _FULL_CAPTION.match(text)
            or _ATTACHED_CAPTION.match(text)
        ):
            return None
        if _looks_like_header(text):
            return None
        title = _clean_title(text)
        if not title or _is_reference(title):
            return None
        if len(title) > 40 or title.endswith(("。", "；", ";", "，", ",")):
            return None
        # 前置行必须是中文标题；尺寸数字/字母（150、R170、M12）直接拒绝。
        if len(re.findall(r"[\u4e00-\u9fff]", title)) < 2:
            return None
        if not re.search(r"[\u4e00-\u9fffA-Za-z]", title):
            return None
        return title, offset

    return None


def build_caption_result(payload: dict[str, Any]) -> dict[str, Any]:
    """把 Worker 的 ``{lines: [...]}`` 转成接口响应。

    ``caption`` 为建议标题；``text`` 是整张图的 OCR 文本，便于用户查看/排错；
    ``lines`` 只保留文本与置信度，不向前端暴露坐标细节。
    """

    raw_lines = payload.get("lines") if isinstance(payload, dict) else None
    lines = [line for line in raw_lines or [] if isinstance(line, dict)]
    caption = extract_caption(lines)
    return {
        "caption": caption,
        "text": "\n".join(
            str(line.get("text", "")).strip()
            for line in lines
            if str(line.get("text", "")).strip()
        ),
        "lines": [
            {
                "text": str(line.get("text", "")).strip(),
                "score": round(float(line.get("score") or 0), 4),
            }
            for line in lines
            if str(line.get("text", "")).strip()
        ],
    }
