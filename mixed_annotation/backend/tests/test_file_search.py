"""跨项目文件名搜索（storage.search_files + /api/search/files）测试。

所有用例使用独立临时项目目录，不触碰 ``backend/data`` 的真实文件。
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import _env  # noqa: F401  # 必须在 config/storage 之前导入

import storage

_EXPECTED_KEYS = {
    "project_id",
    "project_name",
    "file_id",
    "file_name",
    "standard_name",
    "status",
    "page_count",
    "progress",
    "updated_at",
}


class FileSearchTestBase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="labelfast-file-search-")
        root = Path(self._tmp.name)
        self.projects_dir = root / "projects"
        self.index_path = root / "projects.json"
        self._patchers = [
            mock.patch.object(storage, "PROJECTS_DIR", self.projects_dir),
            mock.patch.object(storage, "PROJECTS_INDEX_PATH", self.index_path),
            mock.patch.object(storage, "_FILE_DIR_CACHE", {}),
            # 测试里禁用 5 秒 TTL 缓存，保证创建文件后立即可见。
            mock.patch.object(storage, "_SEARCH_CACHE_TTL", 0.0),
        ]
        for patcher in self._patchers:
            patcher.start()
        storage.reset_search_cache()

    def tearDown(self) -> None:
        storage.reset_search_cache()
        for patcher in reversed(self._patchers):
            patcher.stop()
        self._tmp.cleanup()

    # -- 工具 ---------------------------------------------------------

    def new_project(self, name: str) -> dict:
        return storage.create_project(name, [], [])

    def create_file(
        self,
        project_id: str,
        name: str,
        *,
        status: str = "completed",
        page_count: int = 0,
        progress: int = 100,
        updated_at: str = "2026-06-01T00:00:00Z",
        source_filename: str | None = None,
        with_name: bool = True,
        standard_name: str = "",
    ) -> dict:
        """创建真实文件目录与 meta.json，并写入指定的展示字段。"""

        meta, _ = storage.create_file(
            project_id,
            name,
            ".pdf",
            source_type="pdf",
            enable_table=True,
            enable_formula=False,
            dpi=200,
            initial_status="uploading" if status == "uploading" else "uploaded",
        )
        meta_path = storage.file_dir(meta) / "meta.json"
        data = json.loads(meta_path.read_text(encoding="utf-8"))
        data.update(
            status=status,
            page_count=page_count,
            progress=progress,
            updated_at=updated_at,
            standard_name=standard_name,
        )
        if source_filename is not None:
            data["source_filename"] = source_filename
        if not with_name:
            data.pop("name", None)
        meta_path.write_text(
            json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return data

    def search(self, query: str, **kwargs) -> dict:
        return storage.search_files(query, **kwargs)

    def file_names(self, result: dict) -> list[str]:
        return [item["file_name"] for item in result["items"]]


class FileSearchMatchingTests(FileSearchTestBase):
    def test_separator_and_case_variants_match(self) -> None:
        project = self.new_project("国标v4.3黄泽川v2")
        created = self.create_file(project["id"], "GB_T 33061.1-2016.pdf")

        for query in (
            "GB_T 33061.1-2016",
            "GB/T 33061.1-2016",
            "GB-T-33061.1-2016",
            "gb_t33061.1",
            "ＧＢ＿Ｔ　３３０６１.１－２０１６",  # 全角
            "  GB_T   33061.1-2016  ",
        ):
            result = self.search(query)
            self.assertEqual(result["total"], 1, msg=query)
            self.assertEqual(len(result["items"]), 1, msg=query)
            self.assertEqual(result["items"][0]["file_id"], created["id"])

    def test_plain_substring_matches(self) -> None:
        project = self.new_project("项目")
        self.create_file(project["id"], "GB_T 33061.1-2016.pdf")

        self.assertEqual(self.search("33061")["total"], 1)
        self.assertEqual(self.search("33061.1")["total"], 1)
        self.assertEqual(self.search("2016")["total"], 1)

    def test_multi_token_and_semantics(self) -> None:
        project = self.new_project("项目")
        self.create_file(project["id"], "GB_T 33061.1-2016.pdf")
        self.create_file(project["id"], "别的标准.pdf")

        self.assertEqual(self.search("GB 33061")["total"], 1)
        self.assertEqual(self.search("GB 33061 2016")["total"], 1)
        self.assertEqual(self.search("GB 9999")["total"], 0)
        # 每个词元都必须出现；只有一个词元命中不算。
        self.assertEqual(self.search("33061 9999")["total"], 0)

    def test_non_contiguous_tokens_match_but_rank_below_prefix(self) -> None:
        project = self.new_project("项目")
        self.create_file(project["id"], "GB X 33061.pdf")
        self.create_file(project["id"], "GB 33061.pdf")

        result = self.search("GB 33061")

        self.assertEqual(result["total"], 2)
        self.assertEqual(self.file_names(result), ["GB 33061.pdf", "GB X 33061.pdf"])

    def test_empty_and_separator_only_queries_return_empty(self) -> None:
        project = self.new_project("项目")
        self.create_file(project["id"], "GB_T 33061.1-2016.pdf")

        for query in ("", "   ", "\t\n", "/", "_-/\\", " － "):
            result = self.search(query)
            self.assertEqual(result["query"], query)
            self.assertEqual(result["total"], 0, msg=query)
            self.assertEqual(result["items"], [], msg=query)

    def test_source_filename_used_as_fallback(self) -> None:
        project = self.new_project("项目")
        created = self.create_file(
            project["id"],
            "任意名称.pdf",
            with_name=False,
            source_filename="GB_T 9999-2020.pdf",
        )

        result = self.search("GB 9999")

        self.assertEqual(result["total"], 1)
        self.assertEqual(result["items"][0]["file_id"], created["id"])
        self.assertEqual(result["items"][0]["file_name"], "GB_T 9999-2020.pdf")


class FileSearchFilteringTests(FileSearchTestBase):
    def test_uploading_status_is_filtered_out(self) -> None:
        project = self.new_project("项目")
        self.create_file(project["id"], "match uploading.pdf", status="uploading")
        done = self.create_file(project["id"], "match done.pdf", status="completed")

        result = self.search("match")

        self.assertEqual(result["total"], 1)
        self.assertEqual(result["items"][0]["file_id"], done["id"])
        self.assertNotEqual(result["items"][0]["status"], "uploading")

    def test_corrupt_meta_is_skipped(self) -> None:
        project = self.new_project("项目")
        good = self.create_file(project["id"], "match good.pdf")
        broken_dir = storage._project_dir(project["id"]) / "files" / "坏文件"
        (broken_dir / "markdown").mkdir(parents=True)
        (broken_dir / "meta.json").write_text("{not json", encoding="utf-8")

        result = self.search("match")

        self.assertEqual(result["total"], 1)
        self.assertEqual(result["items"][0]["file_id"], good["id"])

    def test_results_span_projects_with_correct_metadata(self) -> None:
        first = self.new_project("国标v4.3黄泽川v2")
        second = self.new_project("另一个项目")
        file_a = self.create_file(first["id"], "GB_T 33061.1-2016.pdf")
        file_b = self.create_file(second["id"], "GB_T 33061.1-2016.pdf")
        self.create_file(second["id"], "不相关.pdf")

        result = self.search("33061")

        self.assertEqual(result["total"], 2)
        by_project = {item["project_id"]: item for item in result["items"]}
        self.assertEqual(set(by_project), {first["id"], second["id"]})
        self.assertEqual(by_project[first["id"]]["project_name"], "国标v4.3黄泽川v2")
        self.assertEqual(by_project[second["id"]]["project_name"], "另一个项目")
        self.assertEqual(by_project[first["id"]]["file_id"], file_a["id"])
        self.assertEqual(by_project[second["id"]]["file_id"], file_b["id"])
        for item in result["items"]:
            self.assertEqual(set(item), _EXPECTED_KEYS)


class FileSearchOrderingTests(FileSearchTestBase):
    def test_exact_then_prefix_then_substring(self) -> None:
        project = self.new_project("项目")
        self.create_file(project["id"], "扫描件 GB 33061.pdf")
        self.create_file(project["id"], "GB 33061.pdf 副本")
        self.create_file(project["id"], "GB 33061.pdf")

        result = self.search("GB 33061.pdf")

        self.assertEqual(result["total"], 3)
        self.assertEqual(
            self.file_names(result),
            ["GB 33061.pdf", "GB 33061.pdf 副本", "扫描件 GB 33061.pdf"],
        )

    def test_substring_earlier_position_first(self) -> None:
        project = self.new_project("项目")
        self.create_file(project["id"], "xx abc.pdf")
        self.create_file(project["id"], "x abc.pdf")

        result = self.search("abc")

        self.assertEqual(
            self.file_names(result), ["x abc.pdf", "xx abc.pdf"]
        )

    def test_tie_break_page_count_updated_at_file_name(self) -> None:
        project = self.new_project("项目")
        self.create_file(
            project["id"],
            "abc low.pdf",
            page_count=3,
            updated_at="2026-01-01T00:00:00Z",
        )
        self.create_file(
            project["id"],
            "abc high.pdf",
            page_count=10,
            updated_at="2026-01-01T00:00:00Z",
        )
        self.create_file(
            project["id"],
            "abc newer.pdf",
            page_count=10,
            updated_at="2026-02-01T00:00:00Z",
        )
        self.create_file(
            project["id"],
            "abc zzz.pdf",
            page_count=10,
            updated_at="2026-01-01T00:00:00Z",
        )

        result = self.search("abc")

        self.assertEqual(
            self.file_names(result),
            ["abc newer.pdf", "abc high.pdf", "abc zzz.pdf", "abc low.pdf"],
        )


class FileSearchContractTests(FileSearchTestBase):
    def test_item_fields_and_values(self) -> None:
        project = self.new_project("国标v4.3黄泽川v2")
        created = self.create_file(
            project["id"],
            "GB_T 33061.1-2016.pdf",
            status="completed",
            page_count=22,
            progress=100,
            updated_at="2026-12-07T14:12:00Z",
        )

        result = self.search("GB_T 33061.1-2016")

        self.assertEqual(result["query"], "GB_T 33061.1-2016")
        self.assertEqual(result["total"], 1)
        self.assertEqual(
            result["items"][0],
            {
                "project_id": project["id"],
                "project_name": "国标v4.3黄泽川v2",
                "file_id": created["id"],
                "file_name": "GB_T 33061.1-2016.pdf",
                "standard_name": "",
                "status": "completed",
                "page_count": 22,
                "progress": 100,
                "updated_at": "2026-12-07T14:12:00Z",
            },
        )

    def test_item_includes_standard_name(self) -> None:
        project = self.new_project("项目")
        self.create_file(
            project["id"],
            "GB_T 9271-2008.pdf",
            standard_name="色漆和清漆 标准试板",
        )

        result = self.search("9271")

        self.assertEqual(result["total"], 1)
        self.assertEqual(
            result["items"][0]["standard_name"], "色漆和清漆 标准试板"
        )

    def test_limit_truncates_items_but_total_is_full_count(self) -> None:
        project = self.new_project("项目")
        for index in range(5):
            self.create_file(project["id"], f"doc {index}.pdf")

        result = self.search("doc", limit=2)

        self.assertEqual(result["total"], 5)
        self.assertEqual(len(result["items"]), 2)

        full = self.search("doc", limit=100)
        self.assertEqual(full["total"], 5)
        self.assertEqual(len(full["items"]), 5)

    def test_storage_limit_is_clamped(self) -> None:
        project = self.new_project("项目")
        for index in range(3):
            self.create_file(project["id"], f"doc {index}.pdf")

        self.assertEqual(len(self.search("doc", limit=0)["items"]), 1)
        self.assertEqual(len(self.search("doc", limit=-5)["items"]), 1)
        self.assertEqual(len(self.search("doc", limit=1000)["items"]), 3)

    def test_http_endpoint_contract_and_validation(self) -> None:
        try:
            from fastapi.testclient import TestClient
        except ImportError:  # pragma: no cover - 依赖缺失时跳过
            self.skipTest("未安装 FastAPI TestClient")

        import app as app_module

        project = self.new_project("国标v4.3黄泽川v2")
        created = self.create_file(project["id"], "GB_T 33061.1-2016.pdf")
        client = TestClient(app_module.app)

        response = client.get(
            "/api/search/files",
            params={"q": "GB_T 33061.1-2016", "limit": 20},
        )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["query"], "GB_T 33061.1-2016")
        self.assertEqual(payload["total"], 1)
        self.assertEqual(payload["items"][0]["file_id"], created["id"])
        self.assertEqual(payload["items"][0]["project_name"], "国标v4.3黄泽川v2")

        # 缺省 limit=20 生效，空查询返回空结果。
        empty = client.get("/api/search/files", params={"q": ""})
        self.assertEqual(empty.status_code, 200)
        self.assertEqual(empty.json(), {"query": "", "total": 0, "items": []})

        # limit 超出 1-100 由 FastAPI 校验拦截。
        self.assertEqual(
            client.get("/api/search/files", params={"q": "GB", "limit": 0}).status_code,
            422,
        )
        self.assertEqual(
            client.get("/api/search/files", params={"q": "GB", "limit": 101}).status_code,
            422,
        )

    def test_cache_returns_entries_within_ttl_and_reset_clears(self) -> None:
        project = self.new_project("项目")
        self.create_file(project["id"], "alpha.pdf")
        with mock.patch.object(storage, "_SEARCH_CACHE_TTL", 60.0):
            storage.reset_search_cache()
            self.assertEqual(self.search("alpha")["total"], 1)
            # 缓存未过期：新写入的文件暂不可见。
            self.create_file(project["id"], "alpha 2.pdf")
            self.assertEqual(self.search("alpha")["total"], 1)
            # 重置后立即看到新文件。
            storage.reset_search_cache()
            self.assertEqual(self.search("alpha")["total"], 2)


if __name__ == "__main__":
    unittest.main()
