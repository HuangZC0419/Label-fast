"""图表标题自动预填的提取逻辑单测（纯函数，不依赖 OCR Worker）。"""

from __future__ import annotations

from services.caption_service import build_caption_result, extract_caption


def _lines(*texts: str, score: float = 0.95) -> list[dict]:
    return [{"text": text, "score": score} for text in texts]


def test_extract_common_caption() -> None:
    assert extract_caption(_lines("图3 液压系统原理图")) == "图3 液压系统原理图"
    assert extract_caption(_lines("图 3：液压系统原理图")) == "图3 液压系统原理图"
    assert extract_caption(_lines("表2 A-A方向D的减小值")) == "表2 A-A方向D的减小值"


def test_extract_title_detected_before_number() -> None:
    # 小字号标题被 OCR 拆成两块，且编号框的 y 坐标略低时，标题会排在编号前。
    lines = [
        {"text": "150", "score": 0.99, "top": 92.5, "left": 484.0},
        {"text": "495", "score": 0.99, "top": 184.0, "left": 253.0},
        {"text": "R170", "score": 0.99, "top": 451.5, "left": 391.0},
        {"text": "150", "score": 0.99, "top": 663.5, "left": 555.0},
        {"text": "弧度较大时的弧长注法", "score": 0.999, "top": 757.0, "left": 309.0},
        {"text": "图8", "score": 0.873, "top": 758.0, "left": 190.0},
    ]
    assert extract_caption(lines) == "图8 弧度较大时的弧长注法"


def test_append_wrapped_caption_continuation() -> None:
    # 图14 的标题在版面里换行：编号 + 第一行 + 第二行。
    lines = [
        {"text": "图14", "score": 0.999, "top": 532.5, "left": 228.0},
        {"text": "对称机件的尺寸线只画一个", "score": 0.999, "top": 533.0, "left": 318.0},
        {"text": "箭头的注法（一）", "score": 0.996, "top": 574.5, "left": 344.0},
        {"text": "这是下面的正文说明", "score": 0.99, "top": 620.0, "left": 100.0},
    ]
    assert (
        extract_caption(lines)
        == "图14 对称机件的尺寸线只画一个箭头的注法(一)"
    )


def test_table_cell_lines_are_not_joined_into_caption() -> None:
    lines = [
        {"text": "表 2 弯曲性能试验结果", "score": 0.99, "top": 100.0, "left": 100.0},
        {"text": "n2.5", "score": 0.99, "top": 140.0, "left": 130.0, "in_table": True},
        {"text": "1.2", "score": 0.99, "top": 170.0, "left": 130.0, "in_table": True},
        {"text": "其他表格文字", "score": 0.99, "top": 200.0, "left": 140.0, "in_table": True},
    ]
    assert extract_caption(lines) == "表2 弯曲性能试验结果"


def test_do_not_take_dimension_or_header_as_preceding_title() -> None:
    assert extract_caption(_lines("150", "图8")) == "图8"
    assert extract_caption(_lines("名称", "表2")) == "表2"
    # 不同水平线上的正文，不能被当作标题合并。
    lines = [
        {"text": "这是上方正文说明", "score": 0.99, "top": 300.0, "left": 100.0},
        {"text": "图8", "score": 0.99, "top": 760.0, "left": 190.0},
    ]
    assert extract_caption(lines) == "图8"


def test_extract_attached_caption_without_separator() -> None:
    # 中文规范里最常见的紧凑写法：编号后直接接标题。
    assert extract_caption(_lines("图1单元面积示例")) == "图1 单元面积示例"
    assert extract_caption(_lines("表2A-A方向D的减小值")) == "表2 A-A方向D的减小值"


def test_extract_number_only_caption() -> None:
    assert extract_caption(_lines("图1")) == "图1"
    assert extract_caption(_lines("OCR 其他文字", "表 2")) == "表2"


def test_extract_section_numbers_and_full_width() -> None:
    assert extract_caption(_lines("图 1.2 零件图")) == "图1.2 零件图"
    assert extract_caption(_lines("图３ 液压系统")) == "图3 液压系统"


def test_extract_appendix_table_numbers() -> None:
    # 国标附录里的表编号是字母 + 点号：表A.2、表B.1.1，不能只认纯数字。
    assert (
        extract_caption(_lines("表A.2 Si的实验室间试验所得结果（续）"))
        == "表A.2 Si的实验室间试验所得结果(续)"
    )
    assert (
        extract_caption(_lines("表A.2Si的实验室间试验所得结果"))
        == "表A.2 Si的实验室间试验所得结果"
    )
    assert extract_caption(_lines("表 A.2")) == "表A.2"
    assert extract_caption(_lines("图B.1 附录示意图")) == "图B.1 附录示意图"
    assert extract_caption(_lines("表A.2（续）")) == "表A.2 (续)"


def test_ignore_body_references() -> None:
    # 没有分隔符的正文引用，以及「图3 所示…」都不应当作标题。
    assert extract_caption(_lines("图3所示结构应满足要求")) == ""
    assert extract_caption(_lines("如图3 所示，应满足要求")) == ""
    assert extract_caption(_lines("图3 中所列的数值")) == ""
    assert extract_caption(_lines("图3和图4的尺寸")) == ""
    assert extract_caption(_lines("图3为示意结构")) == ""


def test_remove_spaces_between_chinese_characters() -> None:
    assert extract_caption(_lines("图3 液 压 系 统")) == "图3 液压系统"


def test_join_caption_split_across_lines() -> None:
    # OCR 把「表 1」和标题拆成两行时，向后一行补标题。
    assert (
        extract_caption(_lines("表1", "软线拉力试验", "类型", "重物质量/kg"))
        == "表1 软线拉力试验"
    )
    # 下一行是表头时不能拿来当标题，只能保留编号。
    assert extract_caption(_lines("表1", "类型", "重物质量/kg")) == "表1"


def test_skip_low_confidence_lines() -> None:
    assert extract_caption(_lines("图3 液压系统", score=0.2)) == ""


def test_build_caption_result_shape() -> None:
    result = build_caption_result(
        {
            "lines": [
                {"text": "图 4 试验装置", "score": 0.9876, "top": 10, "left": 2},
                {"text": "其余说明", "score": 0.9, "top": 40, "left": 2},
            ]
        }
    )
    assert result["caption"] == "图4 试验装置"
    assert result["text"] == "图 4 试验装置\n其余说明"
    assert result["lines"] == [
        {"text": "图 4 试验装置", "score": 0.9876},
        {"text": "其余说明", "score": 0.9},
    ]
