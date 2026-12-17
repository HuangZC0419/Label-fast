"""全局文件分类标签测试：目录增删、文件标签写入、API 契约与统计口径。

所有用例把 ``PROJECTS_DIR`` / ``PROJECTS_INDEX_PATH`` / ``FILE_TAGS_PATH``
指向独立临时目录，不读写 ``backend/data`` 的真实业务数据。
"""

from __future__ import annotations

import json
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest import mock

import _env  # noqa: F401  # 必须在 config/storage 之前导入

import storage
from errors import BadRequestError, ConflictError, NotFoundError

DEFAULT_TAG = "机械装配"


class FileTagTestBase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="labelfast-file-tags-")
        self.root = Path(self._tmp.name)
        self.projects_dir = self.root / "projects"
        self.index_path = self.root / "projects.json"
        self.file_tags_path = self.root / "file_tags.json"
        self._patchers = [
            mock.patch.object(storage, "PROJECTS_DIR", self.projects_dir),
            mock.patch.object(storage, "PROJECTS_INDEX_PATH", self.index_path),
            mock.patch.object(storage, "FILE_TAGS_PATH", self.file_tags_path),
            mock.patch.object(storage, "_FILE_DIR_CACHE", {}),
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

    # -- 构造数据 -------------------------------------------------------

    def new_project(self, name: str = "测试项目") -> dict:
        return storage.create_project(name, [], [])

    def new_file(
        self,
        project_id: str,
        name: str = "document.pdf",
        *,
        annotations: object | None = None,
        file_tags: list[str] | None = None,
    ) -> dict:
        """创建真实文件目录；``annotations`` 传字符串时按原文写入（损坏用例）。"""

        meta, _ = storage.create_file(
            project_id,
            name,
            ".pdf",
            source_type="pdf",
            enable_table=True,
            enable_formula=False,
            dpi=200,
            initial_status="uploaded",
        )
        if file_tags is not None:
            self._update_meta(meta, {"file_tags": list(file_tags)})
        if annotations is not None:
            self._write_annotations(meta, annotations)
        return storage.get_file(meta["id"])

    def _update_meta(self, meta: dict, changes: dict) -> None:
        path = storage.file_dir(meta) / "meta.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        data.update(changes)
        path.write_text(
            json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    def _write_annotations(self, meta: dict, annotations: object) -> None:
        path = storage.file_dir(meta) / "annotations.json"
        if isinstance(annotations, str):
            path.write_text(annotations, encoding="utf-8")
        else:
            path.write_text(
                json.dumps(annotations, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )

    @staticmethod
    def annotations(spans: int = 0, figures: tuple[str, ...] = ()) -> dict:
        return {
            "text": "正文",
            "spans": [
                {"id": f"s{index}", "label": "材料", "text": "45 钢"}
                for index in range(spans)
            ],
            "relations": [],
            "paragraphs": [],
            "figures": [
                {"id": f"fig{index}", "kind": kind}
                for index, kind in enumerate(figures)
            ],
        }

    @staticmethod
    def tag_stats(
        name: str,
        documents: int = 0,
        knowledge: int = 0,
        figures: int = 0,
        formulas: int = 0,
    ) -> dict:
        return {
            "name": name,
            "documents": documents,
            "knowledge": knowledge,
            "figures": figures,
            "formulas": formulas,
            "entries": knowledge + figures,
        }

    def client(self):
        try:
            from fastapi.testclient import TestClient
        except ImportError:  # pragma: no cover - 依赖缺失时跳过
            self.skipTest("未安装 FastAPI TestClient")

        import app as app_module

        return TestClient(app_module.app)


class FileTagCatalogStorageTests(FileTagTestBase):
    def test_missing_catalog_returns_default_without_creating_file(self) -> None:
        self.assertEqual(storage.list_file_tags(), [DEFAULT_TAG])
        self.assertFalse(self.file_tags_path.exists())

    def test_add_persists_default_and_new_tags(self) -> None:
        tags = storage.add_file_tag("  新标签  ")

        self.assertEqual(tags, [DEFAULT_TAG, "新标签"])
        self.assertEqual(storage.list_file_tags(), [DEFAULT_TAG, "新标签"])
        self.assertEqual(
            json.loads(self.file_tags_path.read_text(encoding="utf-8")),
            {"tags": [DEFAULT_TAG, "新标签"]},
        )

    def test_add_duplicate_raises_409(self) -> None:
        with self.assertRaises(ConflictError) as ctx:
            storage.add_file_tag(DEFAULT_TAG)
        self.assertEqual(ctx.exception.status_code, 409)
        self.assertIn(DEFAULT_TAG, ctx.exception.detail)

        storage.add_file_tag("新标签")
        with self.assertRaises(ConflictError):
            storage.add_file_tag(" 新标签 ")
        self.assertEqual(storage.list_file_tags(), [DEFAULT_TAG, "新标签"])

    def test_add_invalid_name_raises_400(self) -> None:
        for name in ("", "   ", "x" * 31):
            with self.subTest(name=name):
                with self.assertRaises(BadRequestError) as ctx:
                    storage.add_file_tag(name)
                self.assertEqual(ctx.exception.status_code, 400)
        self.assertEqual(storage.list_file_tags(), [DEFAULT_TAG])
        self.assertFalse(self.file_tags_path.exists())

    def test_delete_unused_tag(self) -> None:
        storage.add_file_tag("新标签")

        self.assertEqual(storage.delete_file_tag(" 新标签 "), [DEFAULT_TAG])
        self.assertEqual(storage.list_file_tags(), [DEFAULT_TAG])
        self.assertEqual(
            json.loads(self.file_tags_path.read_text(encoding="utf-8")),
            {"tags": [DEFAULT_TAG]},
        )

    def test_delete_missing_tag_raises_404(self) -> None:
        with self.assertRaises(NotFoundError) as ctx:
            storage.delete_file_tag("不存在")
        self.assertEqual(ctx.exception.status_code, 404)

    def test_delete_tag_in_use_raises_409_with_usage_count(self) -> None:
        project = self.new_project("项目")
        first = self.new_file(project["id"], "a.pdf", file_tags=[DEFAULT_TAG])
        second = self.new_file(project["id"], "b.pdf", file_tags=[DEFAULT_TAG])

        with self.assertRaises(ConflictError) as ctx:
            storage.delete_file_tag(DEFAULT_TAG)
        self.assertEqual(ctx.exception.status_code, 409)
        self.assertEqual(
            ctx.exception.detail,
            f"标签「{DEFAULT_TAG}」仍被 2 个文件使用，无法删除",
        )
        self.assertIn(DEFAULT_TAG, storage.list_file_tags())

        storage.set_file_tags(first["id"], [])
        with self.assertRaises(ConflictError) as ctx:
            storage.delete_file_tag(DEFAULT_TAG)
        self.assertIn("1 个文件", ctx.exception.detail)

        # 最后一个使用文件取消标签后即可删除。
        storage.set_file_tags(second["id"], [])
        self.assertEqual(storage.delete_file_tag(DEFAULT_TAG), [])
        self.assertEqual(storage.list_file_tags(), [])

    def test_dirty_catalog_entries_are_cleaned(self) -> None:
        self.file_tags_path.write_text(
            json.dumps(
                {
                    "tags": [
                        " 机械装配 ",
                        "机械装配",
                        "",
                        1,
                        "x" * 31,
                        "其它",
                    ]
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

        self.assertEqual(storage.list_file_tags(), [DEFAULT_TAG, "其它"])


class FileTagAssignmentStorageTests(FileTagTestBase):
    def test_set_tags_dedupes_and_updates_meta(self) -> None:
        storage.add_file_tag("新标签")
        project = self.new_project("项目")
        meta = self.new_file(project["id"], "a.pdf")
        self._update_meta(meta, {"updated_at": "2000-01-01T00:00:00Z"})

        result = storage.set_file_tags(
            meta["id"], [DEFAULT_TAG, "新标签", " 新标签 ", DEFAULT_TAG]
        )

        self.assertEqual(result, [DEFAULT_TAG, "新标签"])
        saved = storage.get_file(meta["id"])
        self.assertEqual(saved["file_tags"], [DEFAULT_TAG, "新标签"])
        self.assertNotEqual(saved["updated_at"], "2000-01-01T00:00:00Z")

    def test_set_unknown_tag_raises_400_and_keeps_old_tags(self) -> None:
        project = self.new_project("项目")
        meta = self.new_file(project["id"], "a.pdf")
        storage.set_file_tags(meta["id"], [DEFAULT_TAG])

        with self.assertRaises(BadRequestError) as ctx:
            storage.set_file_tags(meta["id"], [DEFAULT_TAG, "不存在"])
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertIn("不存在", ctx.exception.detail)
        self.assertEqual(storage.get_file(meta["id"])["file_tags"], [DEFAULT_TAG])

    def test_set_invalid_tag_name_raises_400(self) -> None:
        project = self.new_project("项目")
        meta = self.new_file(project["id"], "a.pdf")

        for name in (" ", "x" * 31):
            with self.subTest(name=name):
                with self.assertRaises(BadRequestError) as ctx:
                    storage.set_file_tags(meta["id"], [name])
                self.assertEqual(ctx.exception.status_code, 400)
        self.assertEqual(storage.get_file(meta["id"])["file_tags"], [])

    def test_set_tags_missing_file_raises_404(self) -> None:
        with self.assertRaises(NotFoundError) as ctx:
            storage.set_file_tags(str(uuid.uuid4()), [DEFAULT_TAG])
        self.assertEqual(ctx.exception.status_code, 404)

    def test_empty_list_clears_tags(self) -> None:
        project = self.new_project("项目")
        meta = self.new_file(project["id"], "a.pdf")
        storage.set_file_tags(meta["id"], [DEFAULT_TAG])

        self.assertEqual(storage.set_file_tags(meta["id"], []), [])
        self.assertEqual(storage.get_file(meta["id"])["file_tags"], [])


class FileTagExposureTests(FileTagTestBase):
    def test_file_and_project_detail_expose_file_tags(self) -> None:
        project = self.new_project("项目")
        tagged = self.new_file(project["id"], "tagged.pdf")
        storage.set_file_tags(tagged["id"], [DEFAULT_TAG])
        plain = self.new_file(project["id"], "plain.pdf")

        client = self.client()

        detail = client.get(f"/api/files/{tagged['id']}")
        self.assertEqual(detail.status_code, 200)
        self.assertEqual(detail.json()["file_tags"], [DEFAULT_TAG])

        project_detail = client.get(f"/api/projects/{project['id']}")
        self.assertEqual(project_detail.status_code, 200)
        by_id = {item["id"]: item for item in project_detail.json()["files"]}
        self.assertEqual(by_id[tagged["id"]]["file_tags"], [DEFAULT_TAG])
        self.assertEqual(by_id[plain["id"]]["file_tags"], [])

    def test_old_meta_without_file_tags_exposes_empty_list(self) -> None:
        project = self.new_project("项目")
        meta = self.new_file(project["id"], "old.pdf")
        meta_path = storage.file_dir(meta) / "meta.json"
        data = json.loads(meta_path.read_text(encoding="utf-8"))
        data.pop("file_tags", None)
        meta_path.write_text(
            json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
        )

        response = self.client().get(f"/api/files/{meta['id']}")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["file_tags"], [])


class FileTagRouteTests(FileTagTestBase):
    def test_catalog_crud_contract(self) -> None:
        client = self.client()

        self.assertEqual(
            client.get("/api/file-tags").json(), {"tags": [DEFAULT_TAG]}
        )

        created = client.post("/api/file-tags", json={"name": " 新标签 "})
        self.assertEqual(created.status_code, 201)
        self.assertEqual(
            created.json(), {"tags": [DEFAULT_TAG, "新标签"]}
        )

        duplicate = client.post("/api/file-tags", json={"name": "新标签"})
        self.assertEqual(duplicate.status_code, 409)
        self.assertIn("新标签", duplicate.json()["detail"])

        for bad in ("", "   ", "x" * 31):
            with self.subTest(name=bad):
                response = client.post("/api/file-tags", json={"name": bad})
                self.assertEqual(response.status_code, 400)

        removed = client.delete("/api/file-tags/新标签")
        self.assertEqual(removed.status_code, 200)
        self.assertEqual(removed.json(), {"tags": [DEFAULT_TAG]})

        missing = client.delete("/api/file-tags/不存在")
        self.assertEqual(missing.status_code, 404)

    def test_delete_in_use_tag_returns_409_with_detail(self) -> None:
        project = self.new_project("项目")
        meta = self.new_file(project["id"], "a.pdf")
        storage.set_file_tags(meta["id"], [DEFAULT_TAG])

        response = self.client().delete(f"/api/file-tags/{DEFAULT_TAG}")

        self.assertEqual(response.status_code, 409)
        self.assertEqual(
            response.json()["detail"],
            f"标签「{DEFAULT_TAG}」仍被 1 个文件使用，无法删除",
        )
        self.assertIn(DEFAULT_TAG, storage.list_file_tags())
        self.assertEqual(storage.get_file(meta["id"])["file_tags"], [DEFAULT_TAG])

    def test_patch_file_tags_contract(self) -> None:
        project = self.new_project("项目")
        meta = self.new_file(project["id"], "a.pdf")
        client = self.client()
        client.post("/api/file-tags", json={"name": "新标签"})

        response = client.patch(
            f"/api/files/{meta['id']}/file-tags",
            json={"tags": ["新标签", DEFAULT_TAG, "新标签"]},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(), {"file_tags": ["新标签", DEFAULT_TAG]}
        )
        self.assertEqual(
            storage.get_file(meta["id"])["file_tags"], ["新标签", DEFAULT_TAG]
        )

        unknown = client.patch(
            f"/api/files/{meta['id']}/file-tags",
            json={"tags": ["不存在"]},
        )
        self.assertEqual(unknown.status_code, 400)
        self.assertIn("不存在", unknown.json()["detail"])

        missing = client.patch(
            f"/api/files/{uuid.uuid4()}/file-tags",
            json={"tags": [DEFAULT_TAG]},
        )
        self.assertEqual(missing.status_code, 404)

        cleared = client.patch(
            f"/api/files/{meta['id']}/file-tags", json={"tags": []}
        )
        self.assertEqual(cleared.status_code, 200)
        self.assertEqual(cleared.json(), {"file_tags": []})

        invalid_type = client.patch(
            f"/api/files/{meta['id']}/file-tags",
            json={"tags": DEFAULT_TAG},
        )
        self.assertEqual(invalid_type.status_code, 422)

    def test_annotation_summary_route_includes_tags_and_formulas(self) -> None:
        storage.add_file_tag("另一标签")
        project = self.new_project("项目")
        tagged = self.new_file(
            project["id"],
            "a.pdf",
            annotations=self.annotations(
                spans=2, figures=("figure", "formula")
            ),
        )
        storage.set_file_tags(tagged["id"], [DEFAULT_TAG, "另一标签"])
        # 未标注、未打标签的文件不影响标签统计。
        self.new_file(project["id"], "b.pdf")

        payload = self.client().get("/api/stats/annotation-summary").json()

        self.assertEqual(payload["projects"], 1)
        self.assertEqual(payload["documents"], 1)
        self.assertEqual(payload["knowledge"], 2)
        self.assertEqual(payload["figures"], 2)
        self.assertEqual(payload["formulas"], 1)
        self.assertEqual(payload["entries"], 4)
        self.assertEqual(
            payload["file_tags"],
            [
                self.tag_stats(
                    DEFAULT_TAG,
                    documents=1,
                    knowledge=2,
                    figures=2,
                    formulas=1,
                ),
                self.tag_stats(
                    "另一标签",
                    documents=1,
                    knowledge=2,
                    figures=2,
                    formulas=1,
                ),
            ],
        )

    def test_new_routes_do_not_shadow_existing_api(self) -> None:
        project = self.new_project("项目")
        meta = self.new_file(project["id"], "GB_T 33061.1-2016.pdf")
        client = self.client()

        search = client.get("/api/search/files", params={"q": "33061"})
        self.assertEqual(search.status_code, 200)
        self.assertEqual(search.json()["total"], 1)
        self.assertEqual(search.json()["items"][0]["file_id"], meta["id"])
        self.assertEqual(client.get(f"/api/files/{meta['id']}").status_code, 200)


class FileTagStatsTests(FileTagTestBase):
    def test_catalog_tags_with_zero_usage_and_extra_tags_in_order(self) -> None:
        storage.add_file_tag("未使用标签")
        project = self.new_project("项目")
        # 目录外的标签直接写 meta，模拟历史/外部数据。
        self.new_file(
            project["id"],
            "a.pdf",
            file_tags=["zzz", DEFAULT_TAG],
            annotations=self.annotations(spans=1),
        )
        self.new_file(
            project["id"],
            "b.pdf",
            file_tags=["aaa"],
            annotations=self.annotations(figures=("formula",)),
        )

        summary = storage.annotation_summary()

        self.assertEqual(
            [item["name"] for item in summary["file_tags"]],
            [DEFAULT_TAG, "未使用标签", "aaa", "zzz"],
        )
        self.assertEqual(
            summary["file_tags"],
            [
                self.tag_stats(DEFAULT_TAG, documents=1, knowledge=1),
                self.tag_stats("未使用标签"),
                self.tag_stats("aaa", documents=1, figures=1, formulas=1),
                self.tag_stats("zzz", documents=1, knowledge=1),
            ],
        )
        self.assertEqual(
            summary["documents"], 2
        )
        self.assertEqual(summary["knowledge"], 1)
        self.assertEqual(summary["figures"], 1)
        self.assertEqual(summary["formulas"], 1)

    def test_tag_documents_include_unannotated_files_across_projects(self) -> None:
        storage.add_file_tag("另一标签")

        alpha = self.new_project("甲项目")
        first = self.new_file(
            alpha["id"],
            "f1.pdf",
            annotations=self.annotations(
                spans=2, figures=("figure", "formula")
            ),
        )
        storage.set_file_tags(first["id"], [DEFAULT_TAG])
        # 没有 annotations.json，但仍算带标签的文档。
        second = self.new_file(alpha["id"], "f2.pdf")
        storage.set_file_tags(second["id"], [DEFAULT_TAG, "另一标签"])
        # 有标注但没有标签：只进全局统计。
        self.new_file(
            alpha["id"], "f3.pdf", annotations=self.annotations(spans=1)
        )

        beta = self.new_project("乙项目")
        fourth = self.new_file(
            beta["id"],
            "f4.pdf",
            annotations=self.annotations(spans=1, figures=("table",)),
        )
        storage.set_file_tags(fourth["id"], ["另一标签"])

        summary = storage.annotation_summary()

        self.assertEqual(summary["projects"], 2)
        self.assertEqual(summary["documents"], 3)
        self.assertEqual(summary["knowledge"], 4)
        self.assertEqual(summary["figures"], 3)
        self.assertEqual(summary["formulas"], 1)
        self.assertEqual(summary["entries"], 7)
        self.assertEqual(
            summary["file_tags"],
            [
                self.tag_stats(
                    DEFAULT_TAG,
                    documents=2,
                    knowledge=2,
                    figures=2,
                    formulas=1,
                ),
                self.tag_stats(
                    "另一标签",
                    documents=2,
                    knowledge=1,
                    figures=1,
                ),
            ],
        )

    def test_corrupt_meta_and_annotations_are_tolerated(self) -> None:
        project = self.new_project("损坏项目")

        # 标注损坏但 meta 标签有效：仍计入标签文档数，其余统计按 0。
        broken_annotations = self.new_file(
            project["id"], "broken-ann.pdf", file_tags=[DEFAULT_TAG]
        )
        self._write_annotations(broken_annotations, "{不是合法 JSON")

        # meta 损坏：不进任何标签，但其有效标注仍进全局统计。
        broken_meta = self.new_file(
            project["id"],
            "broken-meta.pdf",
            annotations=self.annotations(spans=1, figures=("formula",)),
        )
        (storage.file_dir(broken_meta) / "meta.json").write_text(
            "{坏掉的元数据", encoding="utf-8"
        )

        # 没有 meta.json：不算文件，标注也不计入。
        no_meta = self.new_file(
            project["id"],
            "no-meta.pdf",
            annotations=self.annotations(spans=5),
        )
        (storage.file_dir(no_meta) / "meta.json").unlink()

        # 正常文件：带默认标签。
        good = self.new_file(
            project["id"],
            "good.pdf",
            annotations=self.annotations(spans=1, figures=("figure",)),
        )
        storage.set_file_tags(good["id"], [DEFAULT_TAG])

        summary = storage.annotation_summary()

        self.assertEqual(summary["projects"], 1)
        self.assertEqual(summary["documents"], 2)
        self.assertEqual(summary["knowledge"], 2)
        self.assertEqual(summary["figures"], 2)
        self.assertEqual(summary["formulas"], 1)
        self.assertEqual(summary["entries"], 4)
        self.assertEqual(
            summary["file_tags"],
            [
                self.tag_stats(
                    DEFAULT_TAG,
                    documents=2,
                    knowledge=1,
                    figures=1,
                )
            ],
        )

    def test_corrupt_catalog_falls_back_without_writing(self) -> None:
        content = "{坏掉的标签目录"
        self.file_tags_path.write_text(content, encoding="utf-8")
        project = self.new_project("项目")
        meta = self.new_file(
            project["id"], "a.pdf", annotations=self.annotations(spans=2)
        )
        self._update_meta(meta, {"file_tags": [DEFAULT_TAG, "目录外"]})

        self.assertEqual(storage.list_file_tags(), [DEFAULT_TAG])

        summary = storage.annotation_summary()

        self.assertEqual(
            summary["file_tags"],
            [
                self.tag_stats(DEFAULT_TAG, documents=1, knowledge=2),
                self.tag_stats("目录外", documents=1, knowledge=2),
            ],
        )
        # 统计/读取只读：损坏的目录文件保持原样。
        self.assertEqual(
            self.file_tags_path.read_text(encoding="utf-8"), content
        )

    def test_catalog_with_invalid_structure_falls_back(self) -> None:
        self.file_tags_path.write_text(
            json.dumps({"tags": "不是数组"}, ensure_ascii=False),
            encoding="utf-8",
        )

        self.assertEqual(storage.list_file_tags(), [DEFAULT_TAG])
        summary = storage.annotation_summary()
        self.assertEqual(
            summary["file_tags"], [self.tag_stats(DEFAULT_TAG)]
        )


if __name__ == "__main__":
    unittest.main()
