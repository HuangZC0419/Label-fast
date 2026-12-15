"""标注版 PDF 导出接口（GET /api/files/{file_id}/overlay-pdf）契约测试。

子进程被 mock（不真实调用 MinerU / pymupdf），只验证路由与服务层的契约：
成功下载、404、缺少源文件/标注 400、脚本失败 500 与半成品清理、命令参数。
所有数据落在独立临时目录，不触碰 ``backend/data``。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
import urllib.parse
import uuid
from pathlib import Path
from unittest import mock

import _env  # noqa: F401  # 必须在 config/storage 之前导入

import config
import storage
from services import overlay_export_service

PDF_BYTES = b"%PDF-1.4\n% overlay placeholder\n"


class OverlayExportTestBase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="labelfast-overlay-")
        root = Path(self._tmp.name)
        self.projects_dir = root / "projects"
        self.index_path = root / "projects.json"
        self.export_dir = root / "overlay_exports"
        self.cache_dir = root / "overlay_cache"
        self._patchers = [
            mock.patch.object(storage, "PROJECTS_DIR", self.projects_dir),
            mock.patch.object(storage, "PROJECTS_INDEX_PATH", self.index_path),
            mock.patch.object(storage, "_FILE_DIR_CACHE", {}),
            mock.patch.object(
                overlay_export_service, "EXPORT_DIR", self.export_dir
            ),
            mock.patch.object(overlay_export_service, "CACHE_DIR", self.cache_dir),
        ]
        for patcher in self._patchers:
            patcher.start()
        self.project = storage.create_project("标注版 PDF 导出测试", [], [])

    def tearDown(self) -> None:
        for patcher in reversed(self._patchers):
            patcher.stop()
        self._tmp.cleanup()

    # -- 工具 ---------------------------------------------------------

    def create_file(
        self,
        name: str = "GB_T 33061.1-2016.pdf",
        *,
        write_source: bool = True,
        write_annotations: bool = True,
    ) -> tuple[dict, Path]:
        meta, source_target = storage.create_file(
            self.project["id"],
            name,
            ".pdf",
            source_type="pdf",
            enable_table=True,
            enable_formula=False,
            dpi=200,
        )
        directory = storage.file_dir(meta)
        if write_source:
            source_target.write_bytes(b"%PDF-1.4 test source")
        if write_annotations:
            (directory / "annotations.json").write_text(
                json.dumps({"spans": [], "figures": []}), encoding="utf-8"
            )
        return meta, directory

    def client(self):
        try:
            from fastapi.testclient import TestClient
        except ImportError:  # pragma: no cover - 依赖缺失时跳过
            self.skipTest("未安装 FastAPI TestClient")

        import app as app_module

        return TestClient(app_module.app)

    def overlay_url(self, file_id: str) -> str:
        return f"/api/files/{file_id}/overlay-pdf"

    @staticmethod
    def _output_path(command: list[str]) -> Path:
        return Path(command[command.index("--output") + 1])

    def fake_success(self, pdf_bytes: bytes = PDF_BYTES):
        """模拟脚本成功：按 --output 写出占位 PDF 并返回 0。"""

        def _run(command, **kwargs):
            output = self._output_path(command)
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_bytes(pdf_bytes)
            return subprocess.CompletedProcess(
                command, 0, stdout="[统计] 生成完成", stderr=""
            )

        return _run

    def fake_failure(self, stderr: str, *, write_partial: bool = True):
        """模拟脚本失败：可选先写半成品，再返回 1。"""

        def _run(command, **kwargs):
            if write_partial:
                output = self._output_path(command)
                output.parent.mkdir(parents=True, exist_ok=True)
                output.write_bytes(b"%PDF partial")
            return subprocess.CompletedProcess(
                command, 1, stdout="[日志] 开始生成", stderr=stderr
            )

        return _run


class OverlayExportRouteTests(OverlayExportTestBase):
    def test_success_returns_pdf_with_filename(self) -> None:
        meta, _ = self.create_file()
        with mock.patch.object(
            overlay_export_service.subprocess,
            "run",
            side_effect=self.fake_success(),
        ):
            response = self.client().get(self.overlay_url(meta["id"]))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["content-type"], "application/pdf")
        disposition = response.headers.get("content-disposition", "")
        self.assertIn("attachment", disposition)
        self.assertIn("filename*=", disposition)
        decoded = urllib.parse.unquote(disposition)
        self.assertIn("GB_T 33061.1-2016_标注版.pdf", decoded)
        self.assertEqual(response.content, PDF_BYTES)
        # 产物与缓存目录都在 DATA_DIR 下自动创建。
        self.assertTrue(
            (self.export_dir / "GB_T 33061.1-2016_标注版.pdf").is_file()
        )
        self.assertTrue(self.cache_dir.is_dir())

    def test_unknown_file_returns_404(self) -> None:
        with mock.patch.object(
            overlay_export_service.subprocess, "run"
        ) as run_mock:
            response = self.client().get(self.overlay_url(str(uuid.uuid4())))

        self.assertEqual(response.status_code, 404)
        self.assertIn("文件不存在", response.json()["detail"])
        run_mock.assert_not_called()

    def test_missing_source_pdf_returns_400(self) -> None:
        meta, _ = self.create_file(write_source=False)
        with mock.patch.object(
            overlay_export_service.subprocess, "run"
        ) as run_mock:
            response = self.client().get(self.overlay_url(meta["id"]))

        self.assertEqual(response.status_code, 400)
        self.assertIn("尚未完成转换/标注", response.json()["detail"])
        run_mock.assert_not_called()

    def test_missing_annotations_returns_400(self) -> None:
        meta, _ = self.create_file(write_annotations=False)
        with mock.patch.object(
            overlay_export_service.subprocess, "run"
        ) as run_mock:
            response = self.client().get(self.overlay_url(meta["id"]))

        self.assertEqual(response.status_code, 400)
        self.assertIn("尚未完成转换/标注", response.json()["detail"])
        run_mock.assert_not_called()

    def test_script_failure_returns_500_with_summary_and_cleans_partial(
        self,
    ) -> None:
        meta, _ = self.create_file()
        stderr = "[错误] 模拟失败：文本定位异常"
        with mock.patch.object(
            overlay_export_service.subprocess,
            "run",
            side_effect=self.fake_failure(stderr),
        ):
            response = self.client().get(self.overlay_url(meta["id"]))

        self.assertEqual(response.status_code, 500)
        detail = response.json()["detail"]
        self.assertIn("标注版 PDF 生成失败", detail)
        self.assertIn("模拟失败：文本定位异常", detail)
        # 半成品必须被清理，避免前端下载到损坏的 PDF。
        self.assertFalse(
            (self.export_dir / "GB_T 33061.1-2016_标注版.pdf").exists()
        )

    def test_mineru_unavailable_maps_to_readable_detail(self) -> None:
        meta, _ = self.create_file()
        stderr = (
            "[错误] MinerU API 不可达（http://127.0.0.1:18000/health）。"
            "请先启动服务，或用 --cache-dir 指向已有 middle.json 缓存。"
        )
        with mock.patch.object(
            overlay_export_service.subprocess,
            "run",
            side_effect=self.fake_failure(stderr, write_partial=False),
        ):
            response = self.client().get(self.overlay_url(meta["id"]))

        self.assertEqual(response.status_code, 500)
        self.assertEqual(
            response.json()["detail"],
            "标注版 PDF 生成失败：OCR 服务不可用，请确认 MinerU 服务已启动",
        )

    def test_output_filename_falls_back_to_cleaned_stem(self) -> None:
        meta, _ = self.create_file(name="普通文档 01.pdf")
        with mock.patch.object(
            overlay_export_service.subprocess,
            "run",
            side_effect=self.fake_success(),
        ):
            response = self.client().get(self.overlay_url(meta["id"]))

        self.assertEqual(response.status_code, 200)
        decoded = urllib.parse.unquote(
            response.headers.get("content-disposition", "")
        )
        self.assertIn("普通文档 01_标注版.pdf", decoded)
        self.assertTrue(
            (self.export_dir / "普通文档 01_标注版.pdf").is_file()
        )

    def test_script_arguments_and_subprocess_options(self) -> None:
        meta, directory = self.create_file()
        expected_output = self.export_dir / "GB_T 33061.1-2016_标注版.pdf"
        with mock.patch.dict(
            os.environ, {"MINERU_API_URL": "http://127.0.0.1:19999"}
        ), mock.patch.object(
            overlay_export_service.subprocess,
            "run",
            side_effect=self.fake_success(),
        ) as run_mock:
            response = self.client().get(self.overlay_url(meta["id"]))

        self.assertEqual(response.status_code, 200)
        run_mock.assert_called_once()
        args, kwargs = run_mock.call_args
        self.assertEqual(
            args[0],
            [
                sys.executable,
                str(config.REPO_ROOT / "export_annotation_overlay_pdf.py"),
                "--file-dir",
                str(directory),
                "--output",
                str(expected_output),
                "--cache-dir",
                str(self.cache_dir),
                "--mineru-api",
                "http://127.0.0.1:19999",
                "--no-preview",
            ],
        )
        self.assertTrue(kwargs["capture_output"])
        self.assertTrue(kwargs["text"])
        self.assertEqual(kwargs["encoding"], "utf-8")
        self.assertEqual(kwargs["errors"], "replace")
        self.assertEqual(kwargs["timeout"], config.OVERLAY_EXPORT_TIMEOUT)


class OverlayExportServiceTests(OverlayExportTestBase):
    def test_standard_number_extraction(self) -> None:
        self.assertEqual(
            overlay_export_service.standard_number_from_name(
                "GB_T 33061.1-2016.pdf"
            ),
            "GB_T 33061.1-2016",
        )
        self.assertEqual(
            overlay_export_service.standard_number_from_name("普通文档.pdf"), ""
        )


if __name__ == "__main__":
    unittest.main()
