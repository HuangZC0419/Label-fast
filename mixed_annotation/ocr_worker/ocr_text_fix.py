"""OCR 结果中的数字/符号常见误识别修正。

针对标准文档里高频出现的两类问题：
1. 数字被认成形近字母：``2OOmm``、``l00mm``、``1O.5``；
2. 乘号被识别成 ``x`` / ``X`` / ``*`` / ``✕``：``200mmx200mm``。

约束：
- **只做等长替换**（O→0、l→1、x→× 都是单字符替换），不增删字符，
  这样转换阶段已算好的 pages.json 字符偏移不会漂移；
- 只在「数字上下文」内替换，避免把 ``OD``、``O型圈``、``ISO`` 等词改坏；
- 跳过 ``` 代码块，避免改动代码内容。
"""

from __future__ import annotations

import re

# 数字块：至少含一个数字，由数字与常见混淆字符组成，后面可跟单位。
# 前后不能紧挨字母/数字，避免命中 ISO9001、型号 A1 这类编号。
_NUMERIC_CHUNK = re.compile(
    r"(?<![A-Za-z0-9])([0-9OoIl][0-9OoIl.,\-~]*)(?=[A-Za-zμ℃°%/]{0,8}(?![A-Za-z0-9]))"
)

# 乘号：只改符号本身，保留两侧空格与单位，保证长度不变。
# 允许「200mm x 200mm」这种数字后带单位的写法。
_MULTIPLY_SIGN = re.compile(
    r"([0-9OoIl])([A-Za-zμ℃°%/]{0,6})([ \t]*)[xX*✕╳](?=[ \t]*[0-9OoIl])"
)

_DIGIT = re.compile(r"\d")


def _fix_numeric_chunk(match: re.Match[str]) -> str:
    chunk = match.group(1)
    if not _DIGIT.search(chunk):
        return chunk

    chars = list(chunk)
    for index, char in enumerate(chars):
        if char in "Oo" and index > 0:
            # 首字符的 O 可能是「O 型圈 / O2」等真实字母，保持不动。
            chars[index] = "0"
        elif char in "Il":
            leading_number = (
                index == 0
                and len(chars) > 1
                and chars[1].isdigit()
            )
            if index > 0 or leading_number:
                chars[index] = "1"
    return "".join(chars)


def _fix_multiply(match: re.Match[str]) -> str:
    # 数字、单位、符号前空格原样保留，符号统一成 U+00D7。
    return f"{match.group(1)}{match.group(2)}{match.group(3)}×"


def normalize_ocr_line(line: str) -> str:
    """修正单行文本；不改变长度。"""

    normalized = _MULTIPLY_SIGN.sub(_fix_multiply, line)
    return _NUMERIC_CHUNK.sub(_fix_numeric_chunk, normalized)


def normalize_ocr_text(markdown: str) -> str:
    """逐行修正 OCR 文本；代码块（```）内保持原样。"""

    lines = markdown.splitlines(keepends=True)
    in_fence = False
    result: list[str] = []

    for line in lines:
        stripped = line.lstrip()
        if stripped.startswith("```"):
            in_fence = not in_fence
            result.append(line)
            continue
        result.append(line if in_fence else normalize_ocr_line(line))

    return "".join(result)
