"""公式类图表（kind=formula）的契约测试。"""

from __future__ import annotations

import unittest

import _env  # noqa: F401  # 必须在 config/storage 之前导入

import storage
from schemas import FigureCreate


class FormulaFigureContractTests(unittest.TestCase):
    def test_schema_accepts_formula_kind(self) -> None:
        payload = FigureCreate(
            kind="formula",
            page=1,
            bbox=[10, 10, 110, 60],
            caption="公式1",
        )
        self.assertEqual(payload.kind, "formula")

    def test_formula_id_has_own_prefix(self) -> None:
        self.assertEqual(storage.next_figure_id([], "formula"), "fml_0001")
        figures = [
            {"id": "fml_0002"},
            {"id": "fig_0009"},
            {"id": "tbl_0004"},
        ]
        self.assertEqual(storage.next_figure_id(figures, "formula"), "fml_0003")

    def test_normalize_keeps_formula(self) -> None:
        record = storage._normalize_figure_record(
            {
                "id": "fml_0001",
                "kind": "formula",
                "caption": "公式1",
                "page": 2,
                "bbox": [1, 2, 3, 4],
            }
        )
        self.assertEqual(record["kind"], "formula")

    def test_unknown_kind_still_falls_back_to_figure(self) -> None:
        record = storage._normalize_figure_record({"kind": "equation"})
        self.assertEqual(record["kind"], "figure")


if __name__ == "__main__":
    unittest.main()
