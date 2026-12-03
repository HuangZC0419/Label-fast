"""区域 OCR「自动方向识别」的纯单元测试。

不加载 RapidOCR 模型（CI 可能没有 onnxruntime 权重）：
- 纯函数（_has_caption_line / _score_lines / _looks_upright）直接喂行数据；
- recognize 的旋转逻辑用假引擎覆盖，靠「标记像素落在哪个角」反推当前角度。
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PIL import Image

import region_ocr

_MARKER = (255, 0, 0)


def _corners(image: Image.Image) -> list[tuple[int, int]]:
    return [
        (0, 0),
        (image.width - 1, 0),
        (image.width - 1, image.height - 1),
        (0, image.height - 1),
    ]


def _build_marker_map() -> dict[int, int]:
    """建立「标记像素所在角 → 旋转角度」的映射（运行时实测，避免写死 PIL 的旋转方向）。"""

    probe = Image.new("RGB", (8, 5), (255, 255, 255))
    probe.putpixel((0, 0), _MARKER)
    mapping: dict[int, int] = {}
    for angle in region_ocr._ROTATION_ORDER:
        rotated = (
            probe
            if angle % 360 == 0
            else probe.rotate(angle, expand=True, fillcolor=(255, 255, 255))
        )
        for index, point in enumerate(_corners(rotated)):
            if rotated.getpixel(point) == _MARKER:
                mapping[index] = angle
    return mapping


_MARKER_ANGLE = _build_marker_map()


def _angle_of(image: Image.Image) -> int:
    for index, point in enumerate(_corners(image)):
        if image.getpixel(point) == _MARKER:
            return _MARKER_ANGLE.get(index, 0)
    return 0


def _prepared(width: int, height: int) -> Image.Image:
    """构造一张带左上角标记的「预处理后」图，供 _prepare_image 的替身返回。"""

    image = Image.new("RGB", (width, height), (255, 255, 255))
    image.putpixel((0, 0), _MARKER)
    return image


def _box(top: float, left: float, width: float = 200.0, height: float = 20.0):
    return [
        [left, top],
        [left + width, top],
        [left + width, top + height],
        [left, top + height],
    ]


def _line(text: str, score: float, top: float = 10.0, left: float = 10.0):
    return [_box(top, left), text, score]


def _lines(*specs: tuple[str, float]) -> list[dict]:
    """把 (文本, 置信度) 直接做成行结构，供纯函数测试使用。"""

    return [
        {"text": text, "score": score, "top": float(index * 30), "left": 10.0}
        for index, (text, score) in enumerate(specs)
    ]


def _geo_lines(*specs: tuple[str, float, float, float]) -> list[dict]:
    """带框几何的行：(文本, 置信度, 宽, 高)，用于竖向框判定测试。"""

    return [
        {
            "text": text,
            "score": score,
            "top": float(index * 30),
            "left": 10.0,
            "_w": width,
            "_h": height,
        }
        for index, (text, score, width, height) in enumerate(specs)
    ]


def _hbox(top: float, left: float = 10.0):
    """宽扁框（水平文字）：w=300 > h=20。"""

    return _box(top, left, 300.0, 20.0)


def _vbox(top: float, left: float = 10.0):
    """高瘦框（竖排/侧扫文字）：h=300 > w=20。"""

    return _box(top, left, 20.0, 300.0)


def _fragment_rows(count: int, vertical_count: int = 0, score: float = 0.6, prefix: str = "碎"):
    """批量造 OCR 行：前 vertical_count 条是竖向框，其余是水平框。"""

    rows = []
    for index in range(count):
        box = _vbox(index * 40.0) if index < vertical_count else _hbox(index * 40.0)
        rows.append([box, f"{prefix}{index}", score])
    return rows


class _FakeEngine:
    """按「当前图片处于哪个角度」返回预设结果，并记录调用顺序。"""

    def __init__(self, table: dict[int, list]) -> None:
        self.table = table
        self.calls: list[int] = []

    def __call__(self, image: Image.Image):
        angle = _angle_of(image)
        self.calls.append(angle)
        return self.table.get(angle, []), 0.001


_CAPTION_0 = [_line("表2 A-A方向D的减小值", 0.96, top=12)]
_CAPTION_90 = [_line("表2 A-A方向D的减小值", 0.94, top=18)]
_CAPTION_180 = [_line("表2 A-A方向D的减小值", 0.93, top=24)]

# 旋转 90° 后真实出现的碎片（低字符数、无中文、无标题）。
_JUNK = [
    _line("UILLI", 0.55, top=10),
    _line("X", 0.90, top=40),
    _line("4'0", 0.85, top=70),
    _line("9'0", 0.85, top=100),
]

# —— 按真实「表10」OCR 框几何复刻的场景 ——
# 错误方向：26 行、13 个竖向框（50%）、无标题（表10 旋转 90° 时的 0° 结果）。
_WRONG_SIDE_26 = _fragment_rows(26, 13, score=0.6)
# 另一种错误方向：70 行、61 个竖向框（87%），且凑出一个假标题「表14 B栏」。
_FAKE_CAPTION = [[_vbox(0.0), "表14 B栏", 0.95]] + _fragment_rows(69, 60, score=0.95)
# 竖向碎片（无标题），用来填充 90° 这一档。
_VERTICAL_FRAGMENTS = _fragment_rows(70, 61, score=0.95)
# 正确方向：81 行、7 个竖向框（≈9%）、标题正确。
_CORRECT_TABLE = [
    [_hbox(0.0), "表10 鉴定及质量一致性检验项目表", 0.99]
] + _fragment_rows(80, 7, score=0.95)


def _run_recognize(prepared: Image.Image, engine: _FakeEngine) -> tuple[list[dict], _FakeEngine]:
    with mock.patch.object(region_ocr, "_prepare_image", lambda _buf: prepared), \
            mock.patch.object(region_ocr, "_get_engine", lambda: engine):
        result = region_ocr.recognize(b"fake-image")
    return result, engine


class RegionOrientationPureTests(unittest.TestCase):
    def test_caption_line_detection(self) -> None:
        for text in ("表2 A-A方向D的减小值", "图 3-1 液压系统", "表1.1 尺寸", "表 A.2 备注", "图3"):
            self.assertTrue(
                region_ocr._has_caption_line(_lines((text, 0.9))), text
            )

    def test_caption_line_rejects_garbage(self) -> None:
        for text in ("UILLI", "X", "4'0", "9'0", "", "序号 名称"):
            self.assertFalse(
                region_ocr._has_caption_line(_lines((text, 0.9))), text
            )

    def test_caption_bonus_is_applied(self) -> None:
        plain = region_ocr._score_lines(_lines(("A-A方向D的减小值", 0.9)))
        with_caption = region_ocr._score_lines(_lines(("表2 A-A方向D的减小值", 0.9)))
        # 多出「表2」+ 空格的字符分，外加固定 bonus。
        extra_chars = len("表2 A-A方向D的减小值") - len("A-A方向D的减小值")
        self.assertAlmostEqual(
            with_caption - plain, extra_chars * (0.4 + 0.9) + 60.0, places=2
        )

    def test_rotated_garbage_scores_lower_than_normal_table(self) -> None:
        garbage = region_ocr._score_lines(_JUNK)
        normal = region_ocr._score_lines(
            _lines(
                ("表2 A-A方向D的减小值", 0.96),
                ("螺纹规格", 0.94),
                ("M8×1.25", 0.92),
            )
        )
        self.assertLess(garbage, normal)
        self.assertLess(garbage, 70.0)

    def test_low_confidence_and_empty_lines_do_not_count(self) -> None:
        self.assertEqual(region_ocr._score_lines(_lines(("", 0.99), ("低置信", 0.2))), 0.0)
        self.assertFalse(region_ocr._looks_upright(_lines(("", 0.99), ("低置信", 0.2))))

    def test_looks_upright_accepts_caption(self) -> None:
        self.assertTrue(region_ocr._looks_upright(_lines(("表2 A-A方向D的减小值", 0.9))))

    def test_looks_upright_accepts_chinese_table(self) -> None:
        # 无标题、但中文密集且置信度高（真实表头/表格正文）。
        self.assertTrue(
            region_ocr._looks_upright(
                _lines(
                    ("序号 螺纹规格 抗拉强度 最小拉力载荷", 0.95),
                    ("1 M8×1.25 800MPa 29.4kN", 0.93),
                    ("2 M16×2 600MPa 122.5kN", 0.92),
                )
            )
        )

    def test_looks_upright_accepts_english_table(self) -> None:
        self.assertTrue(
            region_ocr._looks_upright(
                _lines(("Specification 12.5", 0.9), ("Tensile kN", 0.9), ("Elong %", 0.9))
            )
        )

    def test_looks_upright_rejects_rotated_garbage(self) -> None:
        self.assertFalse(region_ocr._looks_upright(_JUNK))
        self.assertFalse(region_ocr._looks_upright([]))

    # —— 框几何（竖向框）相关 ——
    def test_vertical_ratio_counts_tall_boxes(self) -> None:
        lines = _geo_lines(
            ("表14 B栏", 0.95, 20.0, 300.0),
            ("晶粒流线", 0.95, 20.0, 300.0),
            ("螺纹公称直径", 0.95, 300.0, 20.0),
            ("0.5", 0.95, 300.0, 20.0),
        )
        self.assertAlmostEqual(region_ocr._vertical_ratio(lines), 0.5)

    def test_vertical_ratio_is_zero_without_geometry(self) -> None:
        self.assertEqual(region_ocr._vertical_ratio(_lines(("表14 B栏", 0.9))), 0.0)
        self.assertEqual(region_ocr._vertical_ratio(_JUNK), 0.0)

    def test_vertical_caption_is_not_upright(self) -> None:
        # 旋转图凑出的「标题」：框是高瘦的，即便命中标题也不能提前返回。
        lines = _geo_lines(
            ("表14 B栏", 0.95, 20.0, 300.0),
            ("晶粒流线", 0.95, 20.0, 300.0),
            ("显微组织", 0.95, 20.0, 300.0),
            ("抗拉强度", 0.95, 20.0, 300.0),
        )
        self.assertGreater(region_ocr._vertical_ratio(lines), 0.4)
        self.assertFalse(region_ocr._looks_upright(lines))

    def test_vertical_veto_needs_enough_lines(self) -> None:
        # 只有 2 行时不启用几何否决（小截图里两行竖排数字仍是正常情况）。
        lines = _geo_lines(("表2", 0.95, 20.0, 300.0), ("A-A", 0.95, 20.0, 300.0))
        self.assertTrue(region_ocr._looks_upright(lines))

    def test_direction_score_penalizes_vertical_fragments(self) -> None:
        fake = region_ocr._direction_score(
            [
                {
                    "text": "表14 B栏",
                    "score": 0.95,
                    "top": 0.0,
                    "left": 0.0,
                    "_w": 20.0,
                    "_h": 300.0,
                }
            ]
        )
        real = region_ocr._direction_score(
            [
                {
                    "text": "表10 鉴定及质量一致性检验项目表",
                    "score": 0.99,
                    "top": 0.0,
                    "left": 0.0,
                    "_w": 300.0,
                    "_h": 20.0,
                }
            ]
        )
        self.assertLess(fake, real)


class RegionOrientationRecognizeTests(unittest.TestCase):
    def test_landscape_caption_returns_zero_degree_once(self) -> None:
        engine = _FakeEngine({0: _CAPTION_0, 90: _JUNK, 270: _JUNK, 180: _JUNK})
        result, engine = _run_recognize(_prepared(320, 120), engine)

        self.assertEqual([line["text"] for line in result], ["表2 A-A方向D的减小值"])
        # 0° 已正立，只跑一次推理。
        self.assertEqual(engine.calls, [0])

    def test_tall_image_uses_rotated_result(self) -> None:
        engine = _FakeEngine({0: _JUNK, 90: _CAPTION_90, 270: _JUNK, 180: _JUNK})
        result, engine = _run_recognize(_prepared(120, 300), engine)

        self.assertEqual([line["text"] for line in result], ["表2 A-A方向D的减小值"])
        self.assertEqual(result[0]["score"], 0.94)
        # 0°（原方向）失败后立刻用 90° 结果收工。
        self.assertEqual(engine.calls, [0, 90])

    def test_upside_down_image_uses_180_result(self) -> None:
        engine = _FakeEngine({0: _JUNK, 90: _JUNK, 270: _JUNK, 180: _CAPTION_180})
        result, engine = _run_recognize(_prepared(320, 120), engine)

        self.assertEqual([line["text"] for line in result], ["表2 A-A方向D的减小值"])
        self.assertEqual(result[0]["score"], 0.93)
        self.assertEqual(engine.calls, [0, 90, 270, 180])

    def test_vertical_fragments_do_not_block_rotated_caption(self) -> None:
        """0° 26 行 50% 竖向框（无标题）不能被判 upright，必须继续试到 270°。"""
        engine = _FakeEngine(
            {
                0: _WRONG_SIDE_26,
                90: _VERTICAL_FRAGMENTS,
                270: _CORRECT_TABLE,
                180: _JUNK,
            }
        )
        result, engine = _run_recognize(_prepared(220, 280), engine)

        texts = [line["text"] for line in result]
        self.assertIn("表10 鉴定及质量一致性检验项目表", texts)
        self.assertEqual(len(result), 81)
        self.assertEqual(engine.calls, [0, 90, 270])

    def test_fake_caption_in_vertical_fragments_is_rejected(self) -> None:
        """90° 70 行 87% 竖向框 + 假标题「表14 B栏」不能提前返回，须选 180°。"""
        engine = _FakeEngine(
            {
                0: _JUNK,
                90: _FAKE_CAPTION,
                270: _VERTICAL_FRAGMENTS,
                180: _CORRECT_TABLE,
            }
        )
        result, engine = _run_recognize(_prepared(320, 120), engine)

        texts = [line["text"] for line in result]
        self.assertIn("表10 鉴定及质量一致性检验项目表", texts)
        self.assertFalse(any("表14" in text for text in texts))
        self.assertEqual(engine.calls, [0, 90, 270, 180])

    def test_all_garbage_returns_best_score_without_raising(self) -> None:
        table = {
            0: [_line("UILLI", 0.8, top=10)],
            90: [_line("X4'0", 0.9, top=10), _line("9'0", 0.9, top=40)],
            270: [_line("X", 0.9, top=10)],
            180: [_line("Y", 0.9, top=10)],
        }
        engine = _FakeEngine(table)
        result, engine = _run_recognize(_prepared(320, 120), engine)

        self.assertEqual([line["text"] for line in result], ["X4'0", "9'0"])
        self.assertEqual(engine.calls, [0, 90, 270, 180])

    def test_run_keeps_geometry_but_recognize_strips_it(self) -> None:
        engine = _FakeEngine({0: _CAPTION_0})
        lines = region_ocr._run(engine, _prepared(320, 120))
        self.assertEqual(lines[0]["_w"], 200.0)
        self.assertEqual(lines[0]["_h"], 20.0)

        result, _engine = _run_recognize(_prepared(320, 120), _FakeEngine({0: _CAPTION_0}))
        self.assertEqual(set(result[0]), {"text", "score", "top", "left"})

    def test_row_structure_is_unchanged(self) -> None:
        engine = _FakeEngine({0: _CAPTION_0})
        result, _engine = _run_recognize(_prepared(320, 120), engine)

        self.assertEqual(set(result[0]), {"text", "score", "top", "left"})

    def test_empty_bytes_skips_engine(self) -> None:
        engine = _FakeEngine({0: _CAPTION_0})
        with mock.patch.object(region_ocr, "_get_engine", lambda: engine):
            self.assertEqual(region_ocr.recognize(b""), [])
        self.assertEqual(engine.calls, [])

    def test_pipeline_loaded_reflects_engine_state(self) -> None:
        """Worker /health 依赖 region_ocr.pipeline_loaded，重构时不能丢。"""

        with mock.patch.object(region_ocr, "_engine", None):
            self.assertFalse(region_ocr.pipeline_loaded())
        with mock.patch.object(region_ocr, "_engine", object()):
            self.assertTrue(region_ocr.pipeline_loaded())


if __name__ == "__main__":
    unittest.main()
