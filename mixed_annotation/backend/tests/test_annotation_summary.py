"""全局标注统计 ``storage.annotation_summary`` 与 ``GET /api/stats/annotation-summary`` 测试。

所有用例把 ``storage.PROJECTS_DIR`` 指向独立临时目录，并按磁盘真实布局
（项目目录 / project.json / files/<文件目录>/meta.json + annotations.json）
构造数据，验证统计口径与 ``export_annotation_summary.py`` 一致。
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import _env  # noqa: F401  # 必须在 config/storage 之前导入

import storage

# 哨兵：区分「不写 project.json」与「写入空内容」。
_UNSET = object()

# 标签目录文件缺失时回退到默认标签「结构装配」；本文件所有用例都不给文件
# 打标签，因此期望它始终以 0 使用出现（即使没有任何项目/文件）。
_DEFAULT_FILE_TAG_STATS = [
    {
        "name": "结构装配",
        "documents": 0,
        "knowledge": 0,
        "figures": 0,
        "formulas": 0,
        "entries": 0,
    }
]


class AnnotationSummaryTestBase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="labelfast-ann-summary-")
        self.root = Path(self._tmp.name)
        self.projects_dir = self.root / "projects"
        self.projects_dir.mkdir(parents=True, exist_ok=True)
        self.file_tags_path = self.root / "file_tags.json"
        self._patchers = [
            mock.patch.object(storage, "PROJECTS_DIR", self.projects_dir),
            # 不读写真实数据目录的标签目录；缺失时按默认标签统计。
            mock.patch.object(storage, "FILE_TAGS_PATH", self.file_tags_path),
        ]
        for patcher in self._patchers:
            patcher.start()

    def tearDown(self) -> None:
        for patcher in reversed(self._patchers):
            patcher.stop()
        self._tmp.cleanup()

    # -- 构造磁盘数据 ---------------------------------------------------

    def _write_raw(self, path: Path, text: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def _write_json(self, path: Path, payload: object) -> None:
        self._write_raw(
            path, json.dumps(payload, ensure_ascii=False, indent=2)
        )

    def _make_project(
        self, dir_name: str, name: object = _UNSET
    ) -> Path:
        """创建项目目录；``name`` 为 ``_UNSET`` 时不写 project.json。"""

        project_dir = self.projects_dir / dir_name
        (project_dir / "files").mkdir(parents=True, exist_ok=True)
        if name is not _UNSET:
            self._write_json(
                project_dir / "project.json",
                {"id": "0" * 32, "name": name},
            )
        return project_dir

    def _make_file(
        self,
        project_dir: Path,
        dir_name: str,
        annotations: object = _UNSET,
        *,
        meta: object = _UNSET,
    ) -> Path:
        """创建文件目录。

        - ``meta`` 为 ``_UNSET`` 时写一份最小可用 meta.json，
          传字符串时按原文写入（用于构造损坏 JSON），传 ``None`` 时不写；
        - ``annotations`` 为 ``_UNSET`` 时不写 annotations.json，
          传字符串时按原文写入（用于构造损坏 JSON）。
        """

        file_dir = project_dir / "files" / dir_name
        file_dir.mkdir(parents=True, exist_ok=True)
        if meta is _UNSET:
            self._write_json(
                file_dir / "meta.json", {"id": dir_name, "name": dir_name}
            )
        elif meta is None:
            pass
        elif isinstance(meta, str):
            self._write_raw(file_dir / "meta.json", meta)
        else:
            self._write_json(file_dir / "meta.json", meta)

        if isinstance(annotations, str):
            self._write_raw(file_dir / "annotations.json", annotations)
        elif annotations is not _UNSET:
            self._write_json(file_dir / "annotations.json", annotations)
        return file_dir

    # -- 断言工具 -------------------------------------------------------

    def _assert_summary(
        self,
        *,
        projects: int,
        documents: int,
        knowledge: int,
        figures: int,
        formulas: int = 0,
    ) -> dict:
        summary = storage.annotation_summary()
        self.assertEqual(
            summary,
            {
                "projects": projects,
                "documents": documents,
                "knowledge": knowledge,
                "figures": figures,
                "formulas": formulas,
                "entries": knowledge + figures,
                "file_tags": _DEFAULT_FILE_TAG_STATS,
            },
        )
        return summary


class AnnotationSummaryCountTests(AnnotationSummaryTestBase):
    def test_counts_spans_only_figures_only_and_mixed_files(self) -> None:
        """只有 spans、只有 figures、两者都有的文件都算已标注文档。"""

        alpha = self._make_project("甲项目", "项目甲")
        # 只有实体：2 条知识。
        self._make_file(
            alpha,
            "f1",
            {
                "text": "正文",
                "spans": [
                    {"id": "s1", "label": "材料", "text": "45 钢"},
                    {"id": "s2", "label": "工艺", "text": "淬火"},
                ],
                "relations": [],
                "paragraphs": [],
                "figures": [],
            },
        )
        # 只有图表：1 张图。
        self._make_file(
            alpha,
            "f2",
            {
                "text": "正文",
                "spans": [],
                "relations": [],
                "paragraphs": [],
                "figures": [{"id": "fig1", "kind": "figure", "caption": "结构图"}],
            },
        )

        beta = self._make_project("乙项目", "项目乙")
        # 两者都有：1 条知识 + 2 张图表。
        self._make_file(
            beta,
            "f3",
            {
                "text": "正文",
                "spans": [{"id": "s3", "label": "尺寸", "text": "10 mm"}],
                "relations": [],
                "paragraphs": [],
                "figures": [
                    {"id": "fig2", "kind": "table", "caption": "参数表"},
                    {"id": "fig3", "kind": "formula", "caption": "计算公式"},
                ],
            },
        )

        self._assert_summary(
            projects=2, documents=3, knowledge=3, figures=3, formulas=1
        )

    def test_formulas_counted_separately_within_figures(self) -> None:
        """figures 仍为 figure/table/formula 合计，formulas 只数 formula。"""

        project = self._make_project("公式项目", "公式项目")
        self._make_file(
            project,
            "f1",
            {
                "text": "正文",
                "spans": [],
                "relations": [],
                "paragraphs": [],
                "figures": [
                    {"id": "fig1", "kind": "figure"},
                    {"id": "tbl1", "kind": "table"},
                    {"id": "fml1", "kind": "formula"},
                    # 非 dict 条目不计入 figures / formulas。
                    "坏数据",
                ],
            },
        )

        summary = self._assert_summary(
            projects=1, documents=1, knowledge=0, figures=3, formulas=1
        )
        self.assertEqual(summary["entries"], 3)

    def test_files_without_annotations_are_not_counted(self) -> None:
        """无 annotations.json、空列表、只有非 dict 条目的文件都不计数。"""

        project = self._make_project("丙项目", "项目丙")
        # 完全没有 annotations.json。
        self._make_file(project, "f1", meta=_UNSET)
        # spans / figures 都是空列表。
        self._make_file(
            project, "f2", {"text": "", "spans": [], "figures": []}
        )
        # 字段缺失。
        self._make_file(project, "f3", {"text": "正文"})
        # 只有非 dict 条目：按「没有 dict 条目」处理。
        self._make_file(
            project, "f4", {"spans": [1, "坏数据", None], "figures": [2, []]}
        )
        # spans / figures 不是列表。
        self._make_file(project, "f5", {"spans": "坏数据", "figures": {"a": 1}})

        self._assert_summary(projects=0, documents=0, knowledge=0, figures=0)

    def test_ignores_files_without_meta_json(self) -> None:
        """没有 meta.json 的目录不算文件，其中的标注也不进入统计。"""

        project = self._make_project("丁项目", "项目丁")
        self._make_file(
            project,
            "f1",
            {"spans": [{"id": "s1"}], "figures": []},
            meta=None,
        )
        self._make_file(
            project,
            "f2",
            {"spans": [{"id": "s2"}], "figures": []},
        )

        self._assert_summary(projects=1, documents=1, knowledge=1, figures=0)

    def test_projects_deduplicated_by_name(self) -> None:
        """同名项目（目录名带 (2) 后缀）只算一个覆盖项目。"""

        first = self._make_project("同名项目", "同名项目")
        second = self._make_project("同名项目 (2)", "同名项目")
        for project_dir, file_id in ((first, "f1"), (second, "f2")):
            self._make_file(
                project_dir,
                file_id,
                {"spans": [{"id": "s-" + file_id}], "figures": []},
            )

        self._assert_summary(projects=1, documents=2, knowledge=2, figures=0)

    def test_project_without_json_uses_dir_name(self) -> None:
        """缺少 project.json 时项目名回退目录名，统计照常进行。"""

        project = self._make_project("无元数据项目")
        self._make_file(
            project, "f1", {"spans": [{"id": "s1"}], "figures": []}
        )
        other = self._make_project("目录名各异", "")
        self._make_file(
            other, "f2", {"spans": [], "figures": [{"id": "fig1"}]}
        )

        self._assert_summary(projects=2, documents=2, knowledge=1, figures=1)


class AnnotationSummaryCorruptTests(AnnotationSummaryTestBase):
    def test_corrupt_annotations_json_is_skipped(self) -> None:
        """损坏的 annotations.json 跳过，不影响其它文件的统计。"""

        project = self._make_project("戊项目", "项目戊")
        self._make_file(project, "broken", "{不是合法 JSON")
        self._make_file(project, "ok", {"spans": [{"id": "s1"}], "figures": []})

        self._assert_summary(projects=1, documents=1, knowledge=1, figures=0)

    def test_corrupt_project_json_falls_back_to_dir_name(self) -> None:
        """project.json 损坏时用目录名做项目名，标注仍被统计。"""

        project = self._make_project("己项目")
        self._write_raw(project / "project.json", "{坏掉的 JSON")
        self._make_file(
            project, "f1", {"spans": [{"id": "s1"}, {"id": "s2"}], "figures": []}
        )
        # 目录名与另一个项目名不同，因此算两个覆盖项目。
        named = self._make_project("庚目录", "项目庚")
        self._make_file(
            named, "f2", {"spans": [], "figures": [{"id": "fig1"}]}
        )

        summary = self._assert_summary(
            projects=2, documents=2, knowledge=2, figures=1
        )
        self.assertEqual(summary["entries"], 3)

    def test_non_dict_annotations_json_is_skipped(self) -> None:
        """annotations.json 是合法 JSON 但不是对象（如数组）时跳过。"""

        project = self._make_project("辛项目", "项目辛")
        self._make_file(project, "list", [{"spans": [{"id": "s1"}]}])
        self._make_file(project, "null", "null")

        self._assert_summary(projects=0, documents=0, knowledge=0, figures=0)

    def test_corrupt_meta_json_does_not_break_scan(self) -> None:
        """统计只看 meta.json 是否存在，元数据本身损坏也不影响口径。"""

        project = self._make_project("壬项目", "项目壬")
        self._make_file(
            project,
            "f1",
            {"spans": [{"id": "s1"}], "figures": []},
            meta="{损坏的元数据",
        )

        self._assert_summary(projects=1, documents=1, knowledge=1, figures=0)

    def test_missing_projects_dir_returns_zeros(self) -> None:
        """PROJECTS_DIR 不存在时返回全 0，不抛异常。"""

        with mock.patch.object(
            storage, "PROJECTS_DIR", self.root / "not-exists"
        ):
            self.assertEqual(
                storage.annotation_summary(),
                {
                    "projects": 0,
                    "documents": 0,
                    "knowledge": 0,
                    "figures": 0,
                    "formulas": 0,
                    "entries": 0,
                    "file_tags": _DEFAULT_FILE_TAG_STATS,
                },
            )


class AnnotationSummaryReadOnlyTests(AnnotationSummaryTestBase):
    def test_does_not_modify_any_file(self) -> None:
        """统计过程只读：调用前后所有文件内容不变。"""

        project = self._make_project("癸项目", "项目癸")
        self._make_file(
            project,
            "f1",
            {"spans": [{"id": "s1"}, {"id": "s2"}], "figures": [{"id": "fig1"}]},
        )
        self._make_file(project, "broken", "{坏的 JSON")

        before = {
            str(path.relative_to(self.root)): path.read_bytes()
            for path in self.root.rglob("*")
            if path.is_file()
        }
        storage.annotation_summary()
        after = {
            str(path.relative_to(self.root)): path.read_bytes()
            for path in self.root.rglob("*")
            if path.is_file()
        }
        self.assertEqual(before, after)


class AnnotationSummaryRouteTests(AnnotationSummaryTestBase):
    def _client(self):
        try:
            from fastapi.testclient import TestClient
        except ImportError:  # pragma: no cover - 依赖缺失时跳过
            self.skipTest("未安装 FastAPI TestClient")

        import app as app_module

        return TestClient(app_module.app)

    def test_get_annotation_summary(self) -> None:
        project = self._make_project("接口项目", "接口项目")
        self._make_file(
            project,
            "f1",
            {"spans": [{"id": "s1"}, {"id": "s2"}], "figures": [{"id": "fig1"}]},
        )

        response = self._client().get("/api/stats/annotation-summary")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {
                "projects": 1,
                "documents": 1,
                "knowledge": 2,
                "figures": 1,
                "formulas": 0,
                "entries": 3,
                "file_tags": _DEFAULT_FILE_TAG_STATS,
            },
        )

    def test_route_does_not_leak_details(self) -> None:
        """接口只返回数量：不出现明细字段（文件、文本、路径等）。"""

        project = self._make_project("明细项目", "明细项目")
        self._make_file(
            project,
            "f1",
            {
                "spans": [{"id": "s1", "text": "秘密内容", "label": "材料"}],
                "figures": [{"id": "fig1", "caption": "秘密图表"}],
            },
        )

        payload = self._client().get("/api/stats/annotation-summary").json()

        self.assertEqual(
            set(payload),
            {
                "projects",
                "documents",
                "knowledge",
                "figures",
                "formulas",
                "entries",
                "file_tags",
            },
        )
        serialized = json.dumps(payload, ensure_ascii=False)
        self.assertNotIn("秘密内容", serialized)
        self.assertNotIn("秘密图表", serialized)


if __name__ == "__main__":
    unittest.main()
