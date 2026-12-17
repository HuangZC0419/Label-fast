"""国标名称提取与解析测试。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from services import standard_name_service as svc


GB9274_MD = """# 中华人民共和国国家标准
# 色漆和清漆 耐液体
UDC 667.6: 667 .613.3
GB 9274-88
# 介质的测定
# Paints and varnishes-Determination of resistance to liquids
本标准等效采用国际标准ISO 2812—1974《色漆和清漆——耐液体介质的测定》。
## 1 主题内容与适用范围
"""

GB9271_MD = """# 中华人民共和国国家标准
GB/T 9271-2008
代替GB/T9271—1988
中华人民共和国
国家标准
色漆和清漆标准试板 GB/T 9271—2008
# Paints and varnishes-Standard panels for testing
# 色漆和清漆 标准试板
"""

GB706_MD = """# 中华人民共和国国家标准热轧工字钢尺寸、外形、重量及允许偏差
UDC 669.14
GB 706-88
# Hot -ro lled beam steel-Dimensions, shape，weight and tolerances
## 1主题内容与适用范围
"""


class ExtractStandardNameTests(unittest.TestCase):
    def test_fragments_across_noise_lines_are_joined(self) -> None:
        self.assertEqual(
            svc.extract_standard_name(GB9274_MD),
            "色漆和清漆 耐液体 介质的测定",
        )

    def test_title_with_appended_standard_number(self) -> None:
        self.assertEqual(
            svc.extract_standard_name(GB9271_MD), "色漆和清漆标准试板"
        )

    def test_fused_prefix_is_removed(self) -> None:
        self.assertEqual(
            svc.extract_standard_name(GB706_MD),
            "热轧工字钢尺寸、外形、重量及允许偏差",
        )

    def test_spaced_ocr_title(self) -> None:
        md = """# 中华人民共和国国家标准
GB/T 9124-2000
全 国 标 准 化 技 术 委 员 会
# 钢 制 管 法 兰
# Steel pipe flanges
## 1 范围
"""
        self.assertEqual(svc.extract_standard_name(md), "钢制管法兰")

    def test_section_headings_are_ignored(self) -> None:
        md = """# 中华人民共和国国家标准
# 中心孔
# Center holes
## 1 主题内容与适用范围
本标准规定了中心孔的型式和尺寸。
## 2 引用标准
"""
        self.assertEqual(svc.extract_standard_name(md), "中心孔")

    def test_military_standard_prefix_typo(self) -> None:
        md = """# 中华人民共和国国家军用标准
FL 1116
GJB 420B-2015
代势GJB 420A-1996
# 航空工作液固体污染度分级
# Solid particle contamination classes for fluid of aviation
"""
        self.assertEqual(
            svc.extract_standard_name(md), "航空工作液固体污染度分级"
        )

    def test_industry_standard_title_after_english_heading(self) -> None:
        md = """# 中华人民共和国机械行业标准
JB/T 6045-2017
代替JB/T 6045-1992
## Fluxes for brazing
# 硬钎焊用钎剂
2017-11-07发布
"""
        self.assertEqual(svc.extract_standard_name(md), "硬钎焊用钎剂")


class FilenameTitleTests(unittest.TestCase):
    def test_title_after_standard_number(self) -> None:
        self.assertEqual(
            svc.title_from_filename("GJB 121.1-1986六角头螺栓.pdf"), "六角头螺栓"
        )
        self.assertEqual(
            svc.title_from_filename("24 GB-T 6.2--1988 蝶形螺母.pdf"), "蝶形螺母"
        )

    def test_filename_with_only_standard_number_has_no_title(self) -> None:
        self.assertEqual(svc.title_from_filename("110 GJB 420B-2015.pdf"), "")

    def test_filename_title_is_fallback_when_markdown_has_none(self) -> None:
        self.assertEqual(
            svc.resolve_standard_name("GJB 121.1-1986六角头螺栓.pdf", ""),
            ("六角头螺栓", "filename"),
        )


class StandardKeyTests(unittest.TestCase):
    def test_separators_and_year_forms_are_normalized(self) -> None:
        keys = {
            svc.standard_key("GB_T 9274-1988.pdf"),
            svc.standard_key("GB∕T 9274-1988.pdf"),
            svc.standard_key("GB-T 9274-88.pdf"),
            svc.standard_key("24 GB-T 9274--1988 色漆和清漆.pdf"),
        }
        self.assertEqual(keys, {"GB9274-1988"})

    def test_non_standard_file_has_no_key(self) -> None:
        self.assertEqual(svc.standard_key("测试文本.png"), "")


class ResolvePrecedenceTests(unittest.TestCase):
    def test_override_then_official_then_extracted(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            official = root / "official.json"
            overrides = root / "overrides.json"
            official.write_text(
                json.dumps({"GB9274-1988": {"name": "官方名称"}}, ensure_ascii=False),
                encoding="utf-8",
            )
            with mock.patch.object(svc, "OFFICIAL_CACHE_PATH", official), mock.patch.object(
                svc, "OVERRIDES_PATH", overrides
            ), mock.patch.object(svc, "_OFFICIAL_CACHE", {"mtime": None, "data": {}}):
                self.assertEqual(
                    svc.resolve_standard_name("GB_T 9274-1988.pdf", GB9274_MD),
                    ("官方名称", "official"),
                )
                overrides.write_text(
                    json.dumps({"GB9274-1988": "人工名称"}, ensure_ascii=False),
                    encoding="utf-8",
                )
                self.assertEqual(
                    svc.resolve_standard_name("GB_T 9274-1988.pdf", GB9274_MD),
                    ("人工名称", "override"),
                )
                official.write_text("{}", encoding="utf-8")
                overrides.write_text("{}", encoding="utf-8")
                with mock.patch.object(
                    svc, "_OFFICIAL_CACHE", {"mtime": None, "data": {}}
                ), mock.patch.object(
                    svc, "_OVERRIDES_CACHE", {"mtime": None, "data": {}}
                ):
                    self.assertEqual(
                        svc.resolve_standard_name("GB_T 9274-1988.pdf", GB9274_MD),
                        ("色漆和清漆 耐液体 介质的测定", "extracted"),
                    )


if __name__ == "__main__":
    unittest.main()
