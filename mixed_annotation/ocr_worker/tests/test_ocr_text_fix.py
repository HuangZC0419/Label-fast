"""OCR 数字/符号修正的纯单元测试。"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ocr_text_fix import normalize_ocr_line, normalize_ocr_text


class OcrTextFixTests(unittest.TestCase):
    def test_zero_letter_confusion(self) -> None:
        self.assertEqual(normalize_ocr_line("2OOmm×2OOmm"), "200mm×200mm")
        self.assertEqual(normalize_ocr_line("1O.5"), "10.5")
        self.assertEqual(normalize_ocr_line("2,OOO"), "2,000")

    def test_one_letter_confusion(self) -> None:
        self.assertEqual(normalize_ocr_line("l00mm×1O0mm"), "100mm×100mm")
        self.assertEqual(normalize_ocr_line("I0mm"), "10mm")

    def test_leading_letter_o_is_kept(self) -> None:
        # O 型圈 / O2 是真实字母，不能改成 0。
        self.assertEqual(normalize_ocr_line("O型圈 2Omm"), "O型圈 20mm")
        self.assertEqual(normalize_ocr_line("O2 含量"), "O2 含量")

    def test_multiply_sign_normalization_keeps_spacing_and_length(self) -> None:
        cases = [
            "200mmx200mm",
            "200mmX200mm",
            "200mm✕200mm",
            "200mm╳200mm",
            "200mm*200mm",
            "200 x 200",
            "200 x 200 x 50",
        ]
        for source in cases:
            fixed = normalize_ocr_line(source)
            self.assertEqual(len(fixed), len(source), source)
            self.assertIn("×", fixed)
            self.assertNotIn("x", fixed)
            self.assertNotIn("X", fixed)
            self.assertNotIn("*", fixed)

    def test_does_not_touch_codes_or_dates(self) -> None:
        for text in ["ISO 9001", "2026-11-30", "GB/T 4458.5-2003", "A1 型"]:
            self.assertEqual(normalize_ocr_line(text), text)

    def test_code_fence_is_untouched(self) -> None:
        source = "正文 2OOmm\n```\nvalue = 2OOmm x 2OOmm\n```\n尾部 2OOmm"
        fixed = normalize_ocr_text(source)
        self.assertIn("正文 200mm", fixed)
        self.assertIn("value = 2OOmm x 2OOmm", fixed)
        self.assertIn("尾部 200mm", fixed)
        self.assertEqual(len(fixed), len(source))

    def test_length_is_preserved(self) -> None:
        source = "尺寸 2OOmm x 2O0mm，公差 1O.5mm。"
        self.assertEqual(len(normalize_ocr_text(source)), len(source))


if __name__ == "__main__":
    unittest.main()
