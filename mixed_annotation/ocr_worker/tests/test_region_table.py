"""区域 OCR 的表格黑边检测测试（不依赖 OCR 模型）。"""

from __future__ import annotations

import unittest

from PIL import Image, ImageDraw

import region_ocr


def _grid_image() -> Image.Image:
    image = Image.new("RGB", (600, 400), "white")
    draw = ImageDraw.Draw(image)
    for y in range(100, 361, 40):
        draw.line([(60, y), (540, y)], fill="black", width=2)
    for x in range(60, 541, 80):
        draw.line([(x, 100), (x, 360)], fill="black", width=2)
    draw.rectangle([60, 100, 540, 360], outline="black", width=3)
    return image


class RegionTableDetectionTests(unittest.TestCase):
    def test_detects_grid_box(self) -> None:
        boxes = region_ocr._detect_table_boxes(_grid_image())
        self.assertTrue(boxes)
        x, y, width, height = boxes[0]
        self.assertLessEqual(x, 65)
        self.assertLessEqual(y, 105)
        self.assertGreaterEqual(x + width, 535)
        self.assertGreaterEqual(y + height, 355)

    def test_marks_inside_line_not_outside_caption(self) -> None:
        boxes = region_ocr._detect_table_boxes(_grid_image())
        lines = [
            {
                "text": "表2 弯曲性能",
                "top": 25,
                "left": 100,
                "_right": 300,
                "_bottom": 55,
            },
            {
                "text": "n2.5",
                "top": 130,
                "left": 100,
                "_right": 180,
                "_bottom": 155,
            },
        ]
        region_ocr._mark_table_lines(lines, boxes)
        self.assertNotIn("_in_table", lines[0])
        self.assertTrue(lines[1].get("_in_table"))

    def test_blank_image_has_no_table(self) -> None:
        self.assertEqual(
            region_ocr._detect_table_boxes(Image.new("RGB", (400, 300), "white")),
            [],
        )


if __name__ == "__main__":
    unittest.main()
