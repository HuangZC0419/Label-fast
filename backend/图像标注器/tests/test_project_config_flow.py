import importlib
import io
import json
import shutil
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock
from xml.etree import ElementTree

from fastapi.testclient import TestClient
from PIL import Image, ImageChops


BACKEND_ROOT = Path(__file__).resolve().parents[2]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

image_app = importlib.import_module("图像标注器.label_system.app")
box_outputs = importlib.import_module("图像标注器.label_system.box_outputs")


class ProjectConfigFlowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = Path(tempfile.mkdtemp(prefix="image-labeler-tests-"))
        self.projects_root = self.temp_dir / "projects"
        self.projects_root.mkdir(parents=True, exist_ok=True)
        self.projects_file = self.temp_dir / "projects.json"
        self.projects_file.write_text("[]", encoding="utf-8")

        self.original_project_root = image_app.PROJECT_ROOT
        self.original_projects_file = image_app.PROJECTS_FILE
        self.original_current_config = image_app.current_config
        self.original_current_project_name = image_app.current_project_name
        self.original_current_project_id = image_app.current_project_id
        self.original_active_project = image_app.active_project

        image_app.PROJECT_ROOT = str(self.temp_dir)
        image_app.PROJECTS_FILE = str(self.projects_file)
        image_app.current_config = image_app.Config(image_dir="", jsonl_path="")
        image_app.current_project_name = ""
        image_app.current_project_id = ""
        image_app.active_project = None

        self.client = TestClient(image_app.app)

    def tearDown(self) -> None:
        image_app.PROJECT_ROOT = self.original_project_root
        image_app.PROJECTS_FILE = self.original_projects_file
        image_app.current_config = self.original_current_config
        image_app.current_project_name = self.original_current_project_name
        image_app.current_project_id = self.original_current_project_id
        image_app.active_project = self.original_active_project
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def read_projects(self):
        return json.loads(self.projects_file.read_text(encoding="utf-8"))

    def read_image_template(self) -> str:
        template_path = BACKEND_ROOT / "图像标注器" / "label_system" / "templates" / "index.html"
        return template_path.read_text(encoding="utf-8")

    def create_project(self, name, labels=None):
        payload = {"id": "", "name": name, "image_dir": "", "jsonl_path": ""}
        if labels is not None:
            payload["labels"] = labels
        response = self.client.post("/api/projects", json=payload)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_projects_start_empty_and_ignore_filesystem_directories(self):
        stray_project_dir = self.temp_dir / "projects" / "旧目录项目" / "images"
        stray_project_dir.mkdir(parents=True, exist_ok=True)
        (stray_project_dir / "1.png").write_bytes(b"fake")

        response = self.client.get("/api/projects")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), [])
        self.assertEqual(self.read_projects(), [])

    def test_create_project_is_create_only(self):
        response = self.client.post(
            "/api/projects",
            json={
                "id": "",
                "name": "项目A",
                "image_dir": "",
                "jsonl_path": "",
                "labels": ["猫", "狗"],
            },
        )

        self.assertEqual(response.status_code, 200)
        project = response.json()
        self.assertEqual(project["project_dir"], "projects/项目A")
        self.assertEqual(project["image_dir"], "projects/项目A/images")
        self.assertEqual(project["jsonl_path"], "projects/项目A/标注结果_qa.jsonl")
        self.assertEqual(project["box_jsonl_path"], "projects/项目A/标注结果_boxes.jsonl")
        self.assertTrue((self.temp_dir / "projects" / "项目A" / "images").is_dir())

        saved_projects = self.read_projects()
        self.assertEqual(saved_projects[0]["labels"], ["猫", "狗"])

        duplicate_name_response = self.client.post(
            "/api/projects",
            json={
                "id": "",
                "name": "项目A",
                "image_dir": "",
                "jsonl_path": "",
                "labels": [],
            },
        )
        self.assertEqual(duplicate_name_response.status_code, 400)

        update_attempt = self.client.post(
            "/api/projects",
            json={
                "id": project["id"],
                "name": "项目A-改名",
                "project_dir": project["project_dir"],
                "image_dir": project["image_dir"],
                "jsonl_path": project["jsonl_path"],
                "box_jsonl_path": project["box_jsonl_path"],
                "labels": ["新标签"],
            },
        )
        self.assertEqual(update_attempt.status_code, 400)
        self.assertEqual(project["project_dir"], "projects/项目A")
        self.assertEqual(saved_projects[0]["project_dir"], "projects/项目A")

    def test_save_current_project_persists_labels_and_progress_without_rename(self):
        create_response = self.client.post(
            "/api/projects",
            json={
                "id": "",
                "name": "保存项目",
                "image_dir": "",
                "jsonl_path": "",
                "labels": ["原标签"],
            },
        )
        self.assertEqual(create_response.status_code, 200)
        project = create_response.json()
        self.client.post(f"/api/projects/switch/{project['id']}")

        save_current_response = self.client.post(
            "/api/projects/current",
            json={
                "last_image": "3.png",
                "labels": ["新标签"],
            },
        )
        self.assertEqual(save_current_response.status_code, 200)
        saved_project = save_current_response.json()
        self.assertEqual(saved_project["name"], "保存项目")
        self.assertEqual(saved_project["labels"], ["新标签"])
        self.assertEqual(saved_project["last_image"], "3.png")

        renamed_save_attempt = self.client.post(
            "/api/projects/current",
            json={
                "name": "偷偷改名",
                "labels": ["其它标签"],
            },
        )
        self.assertEqual(renamed_save_attempt.status_code, 400)

        saved_projects = self.read_projects()
        self.assertEqual(saved_projects[0]["name"], "保存项目")
        self.assertEqual(saved_projects[0]["labels"], ["新标签"])
        self.assertEqual(saved_projects[0]["last_image"], "3.png")

    def test_save_current_project_persists_current_annotations(self):
        create_response = self.client.post(
            "/api/projects",
            json={
                "id": "",
                "name": "完整保存项目",
                "image_dir": "",
                "jsonl_path": "",
                "labels": ["旧标签"],
            },
        )
        self.assertEqual(create_response.status_code, 200)
        project = create_response.json()
        self.client.post(f"/api/projects/switch/{project['id']}")

        save_current_response = self.client.post(
            "/api/projects/current",
            json={
                "last_image": "1.png",
                "labels": ["猫", "狗"],
                "qa_records": [
                    {
                        "image": "1.png",
                        "user_content": "描述图片",
                        "assistant_content": "这是项目自己的问答标注",
                    }
                ],
                "box_records": [
                    {
                        "image": "1.png",
                        "boxes": [
                            {"x1": 1, "y1": 2, "x2": 11, "y2": 12, "label": "猫"}
                        ],
                    }
                ],
            },
        )
        self.assertEqual(save_current_response.status_code, 200)

        qa_path = self.temp_dir / "projects" / "完整保存项目" / "标注结果_qa.jsonl"
        boxes_path = self.temp_dir / "projects" / "完整保存项目" / "标注结果_boxes.jsonl"
        self.assertTrue(qa_path.exists())
        self.assertTrue(boxes_path.exists())

        qa_lines = [json.loads(line) for line in qa_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        box_lines = [json.loads(line) for line in boxes_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        self.assertEqual(qa_lines, [{
            "conversations": [
                {"role": "user", "content": "描述图片\n<image>"},
                {"role": "assistant", "content": "这是项目自己的问答标注"},
            ],
            "image": "1.png",
        }])
        self.assertEqual(box_lines, [{
            "image": "1.png",
            "boxes": [{"x1": 1, "y1": 2, "x2": 11, "y2": 12, "label": "猫"}],
        }])

    def test_same_image_name_is_isolated_between_projects(self):
        create_a = self.client.post(
            "/api/projects",
            json={
                "id": "",
                "name": "项目A",
                "image_dir": "",
                "jsonl_path": "",
                "labels": [],
            },
        )
        self.assertEqual(create_a.status_code, 200)
        project_a = create_a.json()

        create_b = self.client.post(
            "/api/projects",
            json={
                "id": "",
                "name": "项目B",
                "image_dir": "",
                "jsonl_path": "",
                "labels": [],
            },
        )
        self.assertEqual(create_b.status_code, 200)
        project_b = create_b.json()

        self.client.post(f"/api/projects/switch/{project_a['id']}")
        save_a = self.client.post(
            "/api/projects/current",
            json={
                "last_image": "same.png",
                "labels": ["A标签"],
                "qa_records": [
                    {
                        "image": "same.png",
                        "user_content": "A项目图片",
                        "assistant_content": "A项目答案",
                    }
                ],
                "box_records": [
                    {
                        "image": "same.png",
                        "boxes": [
                            {"x1": 10, "y1": 20, "x2": 30, "y2": 40, "label": "A标签"}
                        ],
                    }
                ],
            },
        )
        self.assertEqual(save_a.status_code, 200)

        self.client.post(f"/api/projects/switch/{project_b['id']}")
        save_b = self.client.post(
            "/api/projects/current",
            json={
                "last_image": "same.png",
                "labels": ["B标签"],
                "qa_records": [
                    {
                        "image": "same.png",
                        "user_content": "B项目图片",
                        "assistant_content": "B项目答案",
                    }
                ],
                "box_records": [
                    {
                        "image": "same.png",
                        "boxes": [
                            {"x1": 1, "y1": 2, "x2": 3, "y2": 4, "label": "B标签"}
                        ],
                    }
                ],
            },
        )
        self.assertEqual(save_b.status_code, 200)

        self.client.post(f"/api/projects/switch/{project_a['id']}")
        annotations_a = self.client.get("/api/annotations")
        self.assertEqual(annotations_a.status_code, 200)
        self.assertEqual(annotations_a.json()["box"], [{
            "image": "same.png",
            "boxes": [{"x1": 10, "y1": 20, "x2": 30, "y2": 40, "label": "A标签"}],
        }])
        self.assertEqual(annotations_a.json()["qa"], [{
            "conversations": [
                {"role": "user", "content": "A项目图片\n<image>"},
                {"role": "assistant", "content": "A项目答案"},
            ],
            "image": "same.png",
        }])
        self.assertEqual(self.client.get("/api/projects").json()[0]["labels"], ["A标签"])

        self.client.post(f"/api/projects/switch/{project_b['id']}")
        annotations_b = self.client.get("/api/annotations")
        self.assertEqual(annotations_b.status_code, 200)
        self.assertEqual(annotations_b.json()["box"], [{
            "image": "same.png",
            "boxes": [{"x1": 1, "y1": 2, "x2": 3, "y2": 4, "label": "B标签"}],
        }])
        self.assertEqual(annotations_b.json()["qa"], [{
            "conversations": [
                {"role": "user", "content": "B项目图片\n<image>"},
                {"role": "assistant", "content": "B项目答案"},
            ],
            "image": "same.png",
        }])
        projects_by_name = {project["name"]: project for project in self.client.get("/api/projects").json()}
        self.assertEqual(projects_by_name["项目A"]["labels"], ["A标签"])
        self.assertEqual(projects_by_name["项目B"]["labels"], ["B标签"])

    def test_switch_and_save_use_active_project_paths(self):
        create_response = self.client.post(
            "/api/projects",
            json={
                "id": "",
                "name": "保存项目",
                "image_dir": "",
                "jsonl_path": "",
                "labels": ["框"],
            },
        )
        self.assertEqual(create_response.status_code, 200)
        project = create_response.json()

        switch_response = self.client.post(f"/api/projects/switch/{project['id']}")
        self.assertEqual(switch_response.status_code, 200)

        save_response = self.client.post(
            "/api/save",
            json={
                "image": "demo.png",
                "user_content": "描述图片",
                "assistant_content": "这是一个测试",
            },
        )
        self.assertEqual(save_response.status_code, 200)

        save_boxes_response = self.client.post(
            "/api/save_boxes",
            json={
                "image": "demo.png",
                "boxes": [{"x1": 1, "y1": 2, "x2": 11, "y2": 12, "label": "框"}],
            },
        )
        self.assertEqual(save_boxes_response.status_code, 200)

        qa_path = self.temp_dir / "projects" / "保存项目" / "标注结果_qa.jsonl"
        boxes_path = self.temp_dir / "projects" / "保存项目" / "标注结果_boxes.jsonl"
        self.assertTrue(qa_path.exists())
        self.assertTrue(boxes_path.exists())

        qa_lines = [json.loads(line) for line in qa_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        box_lines = [json.loads(line) for line in boxes_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        self.assertEqual(qa_lines[-1]["image"], "demo.png")
        self.assertEqual(box_lines[-1]["boxes"][0]["label"], "框")

    def test_delete_project_removes_record_and_directory(self):
        create_response = self.client.post(
            "/api/projects",
            json={
                "id": "",
                "name": "待删除项目",
                "image_dir": "",
                "jsonl_path": "",
                "labels": ["框"],
            },
        )
        self.assertEqual(create_response.status_code, 200)
        project = create_response.json()
        project_dir = self.temp_dir / "projects" / "待删除项目"
        self.assertTrue(project_dir.exists())

        delete_response = self.client.delete(f"/api/projects/{project['id']}")
        self.assertEqual(delete_response.status_code, 200)
        self.assertEqual(self.read_projects(), [])
        self.assertFalse(project_dir.exists())

    def test_export_uses_real_annotation_filenames_by_mode(self):
        create_response = self.client.post(
            "/api/projects",
            json={
                "id": "",
                "name": "导出项目",
                "image_dir": "",
                "jsonl_path": "",
                "labels": ["框"],
            },
        )
        self.assertEqual(create_response.status_code, 200)
        project = create_response.json()
        self.client.post(f"/api/projects/switch/{project['id']}")
        self.client.post(
            "/api/projects/current",
            json={
                "last_image": "same.png",
                "labels": ["框"],
                "qa_records": [
                    {
                        "image": "same.png",
                        "user_content": "导出问答",
                        "assistant_content": "问答答案",
                    }
                ],
                "box_records": [
                    {
                        "image": "same.png",
                        "boxes": [
                            {"x1": 1, "y1": 2, "x2": 3, "y2": 4, "label": "框"}
                        ],
                    }
                ],
            },
        )

        qa_export = self.client.get("/api/export-zip?mode=qa")
        self.assertEqual(qa_export.status_code, 200)
        with zipfile.ZipFile(io.BytesIO(qa_export.content)) as zf:
            qa_names = set(zf.namelist())
        self.assertIn("导出项目/标注结果_qa.jsonl", qa_names)
        self.assertNotIn("导出项目/标注结果_boxes.jsonl", qa_names)

        box_export = self.client.get("/api/export-zip?mode=box")
        self.assertEqual(box_export.status_code, 200)
        with zipfile.ZipFile(io.BytesIO(box_export.content)) as zf:
            box_names = set(zf.namelist())
        self.assertIn("导出项目/标注结果_boxes.jsonl", box_names)
        self.assertNotIn("导出项目/标注结果_qa.jsonl", box_names)

    def test_export_zip_ignores_bad_qa_records_in_all_modes(self):
        project = self.create_project("坏问答导出", ["框"])
        root = self.temp_dir / project["project_dir"]
        Image.new("RGB", (60, 40), "white").save(root / "images" / "good.png")
        Image.new("RGB", (60, 40), "white").save(root / "images" / "boxonly.png")
        qa_records = [
            [1, 2, 3],
            "plain-string",
            {"conversations": [], "image": None},
            {"conversations": []},
            {"image": ""},
            {"image": 123},
            {"image": ["good.png"]},
            {"image": "missing.png", "conversations": []},
            {
                "conversations": [
                    {"role": "user", "content": "问题\n<image>"},
                    {"role": "assistant", "content": "答案"},
                ],
                "image": "good.png",
            },
        ]
        (root / "标注结果_qa.jsonl").write_text(
            "".join(json.dumps(record, ensure_ascii=False) + "\n" for record in qa_records),
            encoding="utf-8",
        )
        (root / "标注结果_boxes.jsonl").write_text(
            json.dumps({
                "image": "boxonly.png",
                "boxes": [{"x1": 1, "y1": 2, "x2": 10, "y2": 12, "label": "框"}],
            }, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )

        for mode in ("qa", "box", "all"):
            with self.subTest(mode=mode):
                response = self.client.get(f"/api/export-zip?mode={mode}")
                self.assertEqual(response.status_code, 200, response.text)
                with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
                    names = set(archive.namelist())
                self.assertIn("坏问答导出/README.txt", names)
                if mode in ("qa", "all"):
                    self.assertIn("坏问答导出/标注结果_qa.jsonl", names)
                else:
                    self.assertNotIn("坏问答导出/标注结果_qa.jsonl", names)
                if mode in ("box", "all"):
                    self.assertIn("坏问答导出/标注结果_boxes.jsonl", names)
                    self.assertIn("坏问答导出/images/good.png", names)
                    self.assertIn("坏问答导出/images/boxonly.png", names)
                else:
                    self.assertIn("坏问答导出/images/good.png", names)
                    self.assertNotIn("坏问答导出/images/boxonly.png", names)

    def test_legacy_boxes_generate_xml_and_previews_through_normal_api(self):
        project = self.client.post("/api/projects", json={"id": "", "name": "历史项目"}).json()
        root = self.temp_dir / project["project_dir"]
        original = root / "images" / "零件.png"
        Image.new("RGB", (120, 80), "white").save(original)
        Image.new("RGB", (30, 30), "white").save(root / "images" / "空图.png")
        record = {"image": original.name, "boxes": [
            {"x1": 95.2, "y1": 70.0, "x2": 22.1, "y2": 41.6, "label": "蒙皮"}
        ]}
        (self.temp_dir / project["box_jsonl_path"]).write_text(
            json.dumps(record, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        self.assertEqual(self.client.post(f"/api/projects/switch/{project['id']}").status_code, 200)
        self.assertEqual(self.client.get("/api/config").json()["labels"], ["蒙皮"])
        self.assertEqual(self.client.get("/api/annotations").json()["box"], [record])
        xml_path = root / "output" / "零件.xml"
        xml = ElementTree.parse(xml_path)
        self.assertEqual(xml.findtext("filename"), original.name)
        self.assertEqual(xml.findtext("object/name"), "蒙皮")
        # LabelImg 1.8.1 语义：先取 min/max，再向零截断（41.6 -> 41，不是 round 的 42）。
        self.assertEqual([int(node.text) for node in xml.findall("object/bndbox/*")], [22, 41, 95, 70])
        self.assertEqual(xml.findtext("object/truncated"), "0")
        self.assertEqual([int(node.text) for node in xml.findall("size/*")], [120, 80, 3])
        self.assertEqual(ElementTree.parse(root / "output" / "空图.xml").findall("object"), [])
        self.assertFalse((root / "images_out" / "空图.png").exists())
        preview_path = root / "images_out" / original.name
        with Image.open(original) as src, Image.open(preview_path) as preview:
            self.assertTrue(ImageChops.difference(src, preview).getbbox())
            self.assertEqual(src.getextrema(), ((255, 255),) * 3)
        with zipfile.ZipFile(io.BytesIO(self.client.get("/api/export-zip?mode=box").content)) as archive:
            self.assertEqual(archive.read("历史项目/output/零件.xml"), xml_path.read_bytes())
            self.assertEqual(archive.read("历史项目/images_out/零件.png"), preview_path.read_bytes())
        self.assertEqual(self.client.post("/api/save_boxes", json={"image": original.name, "boxes": []}).status_code, 200)
        self.assertFalse(preview_path.exists())
        self.assertEqual(ElementTree.parse(xml_path).findall("object"), [])
        self.assertNotIn(original.name, self.client.get("/api/images").json()["labeled"])
        self.client.post("/api/save", json={"image": original.name, "user_content": "内容", "assistant_content": "答案"})
        self.assertIn(original.name, self.client.get("/api/images").json()["labeled"])
        self.assertEqual(self.client.post("/api/projects/current", json={"box_records": [record]}).status_code, 200)
        self.assertTrue(preview_path.exists())

    def test_save_boxes_returns_labeled_and_persists_label_vocabulary(self):
        project = self.create_project("词表项目", ["已有甲", "已有乙"])
        root = self.temp_dir / project["project_dir"]
        image_path = root / "images" / "图1.png"
        Image.new("RGB", (120, 80), "white").save(image_path)

        save_response = self.client.post(
            "/api/save_boxes",
            json={
                "image": "图1.png",
                "boxes": [
                    {"x1": 15.8, "y1": 10.2, "x2": 60.9, "y2": 40.1, "label": "新标签乙"},
                    {"x1": 10.0, "y1": 5.0, "x2": 30.0, "y2": 20.0, "label": "新标签甲"},
                    {"x1": 20.0, "y1": 10.0, "x2": 40.0, "y2": 30.0, "label": "新标签乙"},
                ],
            },
        )
        self.assertEqual(save_response.status_code, 200)
        self.assertEqual(save_response.json(), {"status": "success", "labeled": True})

        expected_labels = ["已有甲", "已有乙", "新标签乙", "新标签甲"]
        self.assertEqual(self.read_projects()[0]["labels"], expected_labels)
        self.assertEqual(self.client.get("/api/projects").json()[0]["labels"], expected_labels)
        self.assertEqual(self.client.get("/api/config").json()["labels"], expected_labels)
        self.assertIn("图1.png", self.client.get("/api/images").json()["labeled"])

        xml_path = root / "output" / "图1.xml"
        preview_path = root / "images_out" / "图1.png"
        self.assertTrue(preview_path.exists())
        self.assertEqual(
            [node.text for node in ElementTree.parse(xml_path).findall("object/name")],
            ["新标签乙", "新标签甲", "新标签乙"],
        )

        clear_response = self.client.post("/api/save_boxes", json={"image": "图1.png", "boxes": []})
        self.assertEqual(clear_response.status_code, 200)
        self.assertEqual(clear_response.json(), {"status": "success", "labeled": False})
        self.assertFalse(preview_path.exists())
        self.assertEqual(ElementTree.parse(xml_path).findall("object"), [])
        self.assertNotIn("图1.png", self.client.get("/api/images").json()["labeled"])
        # 清空框后未被当前图使用的历史词表也必须保留，刷新项目列表后顺序稳定。
        self.assertEqual(self.read_projects()[0]["labels"], expected_labels)
        self.assertEqual(self.client.get("/api/projects").json()[0]["labels"], expected_labels)

        qa_response = self.client.post(
            "/api/save",
            json={"image": "图1.png", "user_content": "描述", "assistant_content": "答案"},
        )
        self.assertEqual(qa_response.status_code, 200)
        self.assertIn("图1.png", self.client.get("/api/images").json()["labeled"])

        with_qa_response = self.client.post("/api/save_boxes", json={"image": "图1.png", "boxes": []})
        self.assertEqual(with_qa_response.status_code, 200)
        self.assertEqual(with_qa_response.json(), {"status": "success", "labeled": True})
        self.assertFalse(preview_path.exists())
        self.assertEqual(ElementTree.parse(xml_path).findall("object"), [])
        self.assertEqual(self.read_projects()[0]["labels"], expected_labels)
        self.assertEqual(self.client.get("/api/projects").json()[0]["labels"], expected_labels)

        reuse_response = self.client.post(
            "/api/save_boxes",
            json={"image": "图1.png", "boxes": [
                {"x1": 2, "y1": 3, "x2": 20, "y2": 30, "label": "已有甲"}
            ]},
        )
        self.assertEqual(reuse_response.json(), {"status": "success", "labeled": True})
        self.assertEqual(self.read_projects()[0]["labels"], expected_labels)

    def test_current_project_labels_field_is_optional(self):
        project = self.create_project("词表保存", ["甲", "乙"])

        keep_response = self.client.post("/api/projects/current", json={"last_image": "x.png"})
        self.assertEqual(keep_response.status_code, 200)
        self.assertEqual(keep_response.json()["labels"], ["甲", "乙"])
        self.assertEqual(keep_response.json()["last_image"], "x.png")
        self.assertEqual(self.read_projects()[0]["labels"], ["甲", "乙"])

        null_response = self.client.post("/api/projects/current", json={"labels": None})
        self.assertEqual(null_response.status_code, 200)
        self.assertEqual(null_response.json()["labels"], ["甲", "乙"])
        self.assertEqual(self.read_projects()[0]["labels"], ["甲", "乙"])

        replace_response = self.client.post(
            "/api/projects/current", json={"labels": ["丙", "甲", "丙"]}
        )
        self.assertEqual(replace_response.status_code, 200)
        self.assertEqual(replace_response.json()["labels"], ["丙", "甲"])
        self.assertEqual(self.read_projects()[0]["labels"], ["丙", "甲"])
        self.assertEqual(self.client.get("/api/projects").json()[0]["labels"], ["丙", "甲"])
        self.assertEqual(self.client.get("/api/config").json()["labels"], ["丙", "甲"])

        empty_response = self.client.post("/api/projects/current", json={"labels": []})
        self.assertEqual(empty_response.status_code, 200)
        self.assertEqual(empty_response.json()["labels"], [])
        self.assertEqual(self.read_projects()[0]["labels"], [])

    def test_bad_box_records_do_not_drop_project_or_break_outputs(self):
        project = self.create_project("坏记录项目", ["项目标签"])
        project_id = project["id"]
        root = self.temp_dir / project["project_dir"]
        Image.new("RGB", (120, 80), "white").save(root / "images" / "有效.png")
        records = [
            {
                "image": "有效.png",
                "boxes": [
                    {"x1": 10, "y1": 10, "x2": 50, "y2": 40, "label": "好框甲"},
                    "bad-box",
                    {"x1": 10, "y1": 10, "x2": 50, "y2": 40, "label": 123},
                    {"x1": 10, "y1": 10, "x2": 50, "y2": 40, "label": None},
                    {"x1": "10", "y1": 10, "x2": 50, "y2": 40, "label": "坏坐标标签"},
                    {"x1": 20, "y1": 5, "x2": 60, "y2": 30, "label": "好框乙"},
                ],
            },
            {"image": "空值.png", "boxes": None},
            {"image": "字符串.png", "boxes": "oops"},
            {"image": "字典.png", "boxes": {"x1": 1}},
            [1, 2, 3],
            "plain-string",
            {"image": "缺框.png"},
        ]
        (root / "标注结果_boxes.jsonl").write_text(
            "".join(json.dumps(record, ensure_ascii=False) + "\n" for record in records),
            encoding="utf-8",
        )
        expected_labels = ["项目标签", "好框甲", "坏坐标标签", "好框乙"]

        projects_response = self.client.get("/api/projects")
        self.assertEqual(projects_response.status_code, 200)
        projects = projects_response.json()
        self.assertEqual(len(projects), 1)
        self.assertEqual(projects[0]["id"], project_id)
        self.assertEqual(projects[0]["labels"], expected_labels)
        self.assertEqual(
            image_app._stored_box_labels(project["box_jsonl_path"]),
            ["好框甲", "坏坐标标签", "好框乙"],
        )
        self.assertEqual(self.client.get("/api/projects").json()[0]["labels"], expected_labels)

        switch_response = self.client.post(f"/api/projects/switch/{project_id}")
        self.assertEqual(switch_response.status_code, 200, switch_response.text)
        xml_path = root / "output" / "有效.xml"
        self.assertEqual(
            [node.text for node in ElementTree.parse(xml_path).findall("object/name")],
            ["好框甲", "好框乙"],
        )
        self.assertTrue((root / "images_out" / "有效.png").exists())
        self.assertEqual(self.client.get("/api/config").json()["labels"], expected_labels)
        labeled = self.client.get("/api/images").json()["labeled"]
        self.assertIn("有效.png", labeled)
        self.assertNotIn("空值.png", labeled)
        self.assertNotIn("字符串.png", labeled)

        save_response = self.client.post(
            "/api/save_boxes",
            json={"image": "新图.png", "boxes": [
                {"x1": 1, "y1": 1, "x2": 20, "y2": 20, "label": "新增标签"}
            ]},
        )
        self.assertEqual(save_response.status_code, 200, save_response.text)
        self.assertEqual(save_response.json(), {"status": "success", "labeled": True})
        expected_after_save = expected_labels + ["新增标签"]
        self.assertEqual(self.read_projects()[0]["labels"], expected_after_save)
        self.assertEqual(self.client.get("/api/projects").json()[0]["labels"], expected_after_save)
        self.assertEqual(self.client.get("/api/config").json()["labels"], expected_after_save)

    def test_pascal_voc_xml_matches_labelimg_semantics(self):
        project_dir = self.temp_dir / "voc"
        image_dir = project_dir / "images"
        image_dir.mkdir(parents=True)
        source = image_dir / "多框.png"
        Image.new("RGB", (200, 100), "white").save(source)
        Image.new("RGB", (40, 30), "white").save(image_dir / "空.png")
        records = [{
            "image": "多框.png",
            "boxes": [
                {"x1": 95.9, "y1": 70.9, "x2": 22.9, "y2": 41.9, "label": "反序截断"},
                {"x1": 0.4, "y1": -3.2, "x2": 250.9, "y2": 100.9, "label": "越界"},
                {"x1": 10.5, "y1": 20.5, "x2": 199.9, "y2": 99.9, "label": "贴右下"},
                {"x1": 1.0, "y1": 10.0, "x2": 50.0, "y2": 60.0, "label": "贴左"},
                {"x1": 2.0, "y1": 2.0, "x2": 198.0, "y2": 98.0, "label": "内部"},
            ],
        }]
        images = ["多框.png", "空.png"]
        box_outputs.sync_box_outputs(project_dir, image_dir, images, records)

        xml_path = project_dir / "output" / "多框.xml"
        raw = xml_path.read_bytes()
        self.assertFalse(raw.startswith(b"\xef\xbb\xbf"))
        self.assertNotIn(b"<?xml", raw)
        self.assertNotIn(b"\r", raw)
        self.assertEqual(len(raw) - len(raw.rstrip(b"\n")), 1)
        self.assertTrue(raw.startswith(b"<annotation>\n\t<folder>images</folder>\n\t<filename>"))
        self.assertTrue(raw.endswith(b"</annotation>\n"))
        self.assertIn(b"\n\t\t<name>", raw)
        self.assertIn(b"\n\t\t\t<xmin>", raw)

        root = ElementTree.parse(xml_path).getroot()
        self.assertEqual(
            [child.tag for child in root],
            ["folder", "filename", "path", "source", "size", "segmented"] + ["object"] * 5,
        )
        self.assertEqual([node.text for node in root.findall("size/*")], ["200", "100", "3"])
        self.assertEqual([node.text for node in root.findall("object/name")], [
            "反序截断", "越界", "贴右下", "贴左", "内部",
        ])
        expected = [
            ("反序截断", "0", ["22", "41", "95", "70"]),
            ("越界", "1", ["1", "1", "200", "100"]),
            ("贴右下", "0", ["10", "20", "199", "99"]),
            ("贴左", "1", ["1", "10", "50", "60"]),
            ("内部", "0", ["2", "2", "198", "98"]),
        ]
        for obj, (name, truncated, coords) in zip(root.findall("object"), expected):
            self.assertEqual([child.tag for child in obj], ["name", "pose", "truncated", "difficult", "bndbox"])
            self.assertEqual(obj.findtext("name"), name)
            self.assertEqual(obj.findtext("pose"), "Unspecified")
            self.assertEqual(obj.findtext("truncated"), truncated)
            self.assertEqual(obj.findtext("difficult"), "0")
            self.assertEqual(
                [child.tag for child in obj.find("bndbox")],
                ["xmin", "ymin", "xmax", "ymax"],
            )
            self.assertEqual([node.text for node in obj.findall("bndbox/*")], coords)

        empty_xml = project_dir / "output" / "空.xml"
        self.assertEqual(ElementTree.parse(empty_xml).getroot().findall("object"), [])
        self.assertFalse((project_dir / "images_out" / "空.png").exists())

        preview = project_dir / "images_out" / "多框.png"
        self.assertTrue(preview.exists())
        with Image.open(source) as original, Image.open(preview) as rendered:
            self.assertEqual(rendered.mode, "RGB")
            self.assertEqual(rendered.size, (200, 100))
            self.assertIsNotNone(ImageChops.difference(original.convert("RGB"), rendered).getbbox())
        first_preview = preview.read_bytes()
        records[0]["boxes"][0]["label"] = "更换标签"
        box_outputs.sync_box_outputs(project_dir, image_dir, images, records)
        self.assertNotEqual(preview.read_bytes(), first_preview)

        box_outputs.sync_box_outputs(project_dir, image_dir, images, [{"image": "多框.png", "boxes": []}])
        self.assertFalse(preview.exists())
        self.assertEqual(ElementTree.parse(xml_path).getroot().findall("object"), [])

    def test_voc_depth_uses_labelimg_grayscale_rule(self):
        project_dir = self.temp_dir / "depth"
        image_dir = project_dir / "images"
        image_dir.mkdir(parents=True)
        specs = [
            ("gray_l.png", Image.new("L", (80, 60), 128), "PNG", "1"),
            ("gray_1.png", Image.new("1", (80, 60), 1), "PNG", "1"),
            ("gray_i.tiff", Image.new("I", (80, 60), 7), "TIFF", "1"),
            ("gray_f.tiff", Image.new("F", (80, 60), 0.5), "TIFF", "1"),
            ("rgba.png", Image.new("RGBA", (80, 60), (255, 0, 0, 128)), "PNG", "3"),
            ("palette.png", Image.new("P", (80, 60)), "PNG", "3"),
            ("rgb.jpg", Image.new("RGB", (80, 60), (10, 20, 30)), "JPEG", "3"),
        ]
        records = []
        for name, image, fmt, _ in specs:
            image.save(image_dir / name, format=fmt)
            records.append({
                "image": name,
                "boxes": [{"x1": 5, "y1": 5, "x2": 70, "y2": 50, "label": "部件"}],
            })
        images = [name for name, *_ in specs]
        box_outputs.sync_box_outputs(project_dir, image_dir, images, records)
        for name, _, _, depth in specs:
            with self.subTest(image=name):
                root = ElementTree.parse(project_dir / "output" / Path(name).with_suffix(".xml")).getroot()
                self.assertEqual(root.findtext("size/depth"), depth)
                self.assertEqual(root.findtext("object/name"), "部件")
                self.assertEqual(root.findtext("object/truncated"), "0")
                self.assertTrue((project_dir / "images_out" / name).exists())

    def test_invalid_utf8_box_file_keeps_project_registration(self):
        project = self.create_project("坏编码项目", ["已有词表"])
        root = self.temp_dir / project["project_dir"]
        (root / "标注结果_boxes.jsonl").write_bytes(
            b'{"image":"x.png","boxes":[{"label":"\xff\xfe"}]}\n'
        )

        response = self.client.get("/api/projects")
        self.assertEqual(response.status_code, 200)
        projects = response.json()
        self.assertEqual([item["id"] for item in projects], [project["id"]])
        self.assertEqual(projects[0]["labels"], ["已有词表"])
        saved_projects = self.read_projects()
        self.assertEqual([item["id"] for item in saved_projects], [project["id"]])
        self.assertEqual(saved_projects[0]["labels"], ["已有词表"])
        self.assertEqual(image_app._stored_box_labels(project["box_jsonl_path"]), [])

    def test_load_projects_does_not_rewrite_when_any_entry_is_skipped(self):
        project = self.create_project("登记保留项目", ["原有标签"])
        raw_projects = self.read_projects()
        raw_projects[0]["labels"] = ["原有标签", "原有标签"]
        raw_projects.append("坏登记条目")
        self.projects_file.write_text(
            json.dumps(raw_projects, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        before = self.projects_file.read_text(encoding="utf-8")

        response = self.client.get("/api/projects")
        self.assertEqual(response.status_code, 200)
        self.assertEqual([item["id"] for item in response.json()], [project["id"]])
        self.assertEqual(response.json()[0]["labels"], ["原有标签"])
        self.assertEqual(self.projects_file.read_text(encoding="utf-8"), before)

    def test_broken_image_is_isolated_in_switch_save_and_export(self):
        project = self.create_project("坏图项目", ["框"])
        project_id = project["id"]
        root = self.temp_dir / project["project_dir"]
        Image.new("RGB", (100, 80), "white").save(root / "images" / "good.png")
        (root / "images" / "broken.jpg").write_bytes(b"not a real jpeg")

        first_save = self.client.post(
            "/api/save_boxes",
            json={
                "image": "good.png",
                "boxes": [{"x1": 10, "y1": 10, "x2": 60, "y2": 50, "label": "初始框"}],
            },
        )
        self.assertEqual(first_save.status_code, 200, first_save.text)
        self.assertEqual(first_save.json(), {"status": "success", "labeled": True})
        self.assertTrue((root / "output" / "good.xml").exists())
        self.assertTrue((root / "images_out" / "good.png").exists())

        switch_response = self.client.post(f"/api/projects/switch/{project_id}")
        self.assertEqual(switch_response.status_code, 200, switch_response.text)
        self.assertEqual(image_app.active_project.id, project_id)
        self.assertTrue((root / "output" / "good.xml").exists())
        self.assertTrue((root / "images_out" / "good.png").exists())
        self.assertFalse((root / "output" / "broken.xml").exists())
        self.assertFalse((root / "images_out" / "broken.jpg").exists())

        save_current = self.client.post(
            "/api/projects/current",
            json={
                "last_image": "good.png",
                "labels": ["框", "更新框"],
                "box_records": [{
                    "image": "good.png",
                    "boxes": [{"x1": 20, "y1": 25, "x2": 70, "y2": 60, "label": "更新框"}],
                }],
            },
        )
        self.assertEqual(save_current.status_code, 200, save_current.text)
        body = save_current.json()
        for field in ("id", "name", "project_dir", "image_dir", "jsonl_path",
                      "box_jsonl_path", "labels", "last_image"):
            self.assertIn(field, body)
        self.assertEqual(body["id"], project_id)
        self.assertIn("output_warning", body)
        self.assertNotIn("output_warning", self.read_projects()[0])
        xml = ElementTree.parse(root / "output" / "good.xml")
        self.assertEqual(xml.findtext("object/name"), "更新框")
        self.assertEqual(
            [node.text for node in xml.findall("object/bndbox/*")],
            ["20", "25", "70", "60"],
        )
        self.assertTrue((root / "images_out" / "good.png").exists())
        self.assertFalse((root / "output" / "broken.xml").exists())
        self.assertFalse((root / "images_out" / "broken.jpg").exists())

        for mode in ("qa", "box", "all"):
            with self.subTest(mode=mode):
                export_response = self.client.get(f"/api/export-zip?mode={mode}")
                self.assertEqual(export_response.status_code, 200, export_response.text)
                with zipfile.ZipFile(io.BytesIO(export_response.content)) as archive:
                    names = set(archive.namelist())
                self.assertIn("坏图项目/README.txt", names)
                if mode in ("box", "all"):
                    self.assertIn("坏图项目/output/good.xml", names)
                    self.assertIn("坏图项目/images_out/good.png", names)
                    self.assertNotIn("坏图项目/output/broken.xml", names)
                    self.assertNotIn("坏图项目/images_out/broken.jpg", names)

    def test_output_failure_after_persistence_returns_success_with_warning(self):
        project = self.create_project("输出失败项目", ["旧标签"])
        project_id = project["id"]
        root = self.temp_dir / project["project_dir"]
        Image.new("RGB", (120, 80), "white").save(root / "images" / "good.png")

        with mock.patch.object(box_outputs, "_write_preview", side_effect=OSError("模拟预览失败")):
            response = self.client.post(
                "/api/save_boxes",
                json={
                    "image": "good.png",
                    "boxes": [{"x1": 10, "y1": 10, "x2": 60, "y2": 50, "label": "保留标签"}],
                },
            )
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["status"], "success")
        self.assertTrue(body["labeled"])
        self.assertIn("模拟预览失败", body["output_warning"])
        box_lines = [
            json.loads(line) for line in (root / "标注结果_boxes.jsonl")
            .read_text(encoding="utf-8").splitlines() if line.strip()
        ]
        self.assertEqual(box_lines[-1]["boxes"][0]["label"], "保留标签")
        self.assertEqual(self.read_projects()[0]["labels"], ["旧标签", "保留标签"])
        self.assertNotIn("output_warning", self.read_projects()[0])
        self.assertFalse((root / "images_out" / "good.png").exists())

        new_record = {"image": "good.png", "boxes": [
            {"x1": 5, "y1": 6, "x2": 30, "y2": 40, "label": "整项目标签"}
        ]}
        with mock.patch.object(box_outputs, "_write_preview", side_effect=OSError("模拟整项目预览失败")):
            current = self.client.post(
                "/api/projects/current",
                json={
                    "last_image": "good.png",
                    "labels": ["旧标签", "保留标签", "整项目标签"],
                    "box_records": [new_record],
                },
            )
        self.assertEqual(current.status_code, 200, current.text)
        current_body = current.json()
        for field in ("id", "name", "project_dir", "image_dir", "jsonl_path",
                      "box_jsonl_path", "labels", "last_image"):
            self.assertIn(field, current_body)
        self.assertEqual(current_body["id"], project_id)
        self.assertIn("模拟整项目预览失败", current_body["output_warning"])
        box_lines = [
            json.loads(line) for line in (root / "标注结果_boxes.jsonl")
            .read_text(encoding="utf-8").splitlines() if line.strip()
        ]
        self.assertEqual(box_lines[-1], new_record)
        self.assertNotIn("output_warning", self.read_projects()[0])

        with mock.patch.object(box_outputs, "_write_preview", side_effect=OSError("模拟切换预览失败")):
            switch_response = self.client.post(f"/api/projects/switch/{project_id}")
            self.assertEqual(switch_response.status_code, 200, switch_response.text)
            self.assertEqual(image_app.active_project.id, project_id)
            for mode in ("qa", "box", "all"):
                export_response = self.client.get(f"/api/export-zip?mode={mode}")
                self.assertEqual(export_response.status_code, 200, export_response.text)

        with mock.patch.object(image_app, "sync_box_outputs", side_effect=OSError("整个输出失败")):
            project_level_failure = self.client.post(
                "/api/save_boxes", json={"image": "good.png", "boxes": []}
            )
        self.assertEqual(project_level_failure.status_code, 200, project_level_failure.text)
        failure_body = project_level_failure.json()
        self.assertEqual(failure_body["status"], "success")
        self.assertFalse(failure_body["labeled"])
        self.assertIn("整个输出失败", failure_body["output_warning"])
        self.assertNotIn("output_warning", self.read_projects()[0])

    def test_exif_orientation_used_for_xml_and_preview(self):
        self.create_project("EXIF项目", ["竖框"])
        root = self.temp_dir / "projects" / "EXIF项目"
        exif = Image.Exif()
        exif[0x0112] = 6
        Image.new("RGB", (120, 80), "white").save(
            root / "images" / "旋转.jpg", format="JPEG", exif=exif
        )

        response = self.client.post(
            "/api/save_boxes",
            json={
                "image": "旋转.jpg",
                "boxes": [{"x1": 10, "y1": 20, "x2": 60, "y2": 100, "label": "竖框"}],
            },
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json(), {"status": "success", "labeled": True})
        xml = ElementTree.parse(root / "output" / "旋转.xml")
        self.assertEqual([int(node.text) for node in xml.findall("size/*")], [80, 120, 3])
        self.assertEqual(
            [int(node.text) for node in xml.findall("object/bndbox/*")],
            [10, 20, 60, 100],
        )
        self.assertEqual(xml.findtext("object/truncated"), "0")
        preview_path = root / "images_out" / "旋转.jpg"
        self.assertTrue(preview_path.exists())
        with Image.open(preview_path) as preview:
            self.assertEqual(preview.size, (80, 120))
            self.assertEqual(preview.getexif().get(0x0112, 1), 1)

    def test_labeled_requires_at_least_one_valid_box(self):
        project = self.create_project("有效框判定", ["框"])
        project_id = project["id"]
        root = self.temp_dir / project["project_dir"]
        records = []
        invalid_names = [
            "空对象.png", "坏元素.png", "缺坐标.png", "字符串坐标.png", "非字符串标签.png",
        ]
        boxes_by_image = {
            "空对象.png": [{}],
            "坏元素.png": ["bad"],
            "缺坐标.png": [{"x1": 1, "y1": 2, "x2": 3, "label": "缺坐标"}],
            "字符串坐标.png": [{"x1": "1", "y1": 2, "x2": 3, "y2": 4, "label": "字符串坐标"}],
            "非字符串标签.png": [{"x1": 1, "y1": 2, "x2": 3, "y2": 4, "label": 123}],
            "有效.png": [{"x1": 1, "y1": 2, "x2": 30, "y2": 20, "label": "有效"}],
        }
        for name, boxes in boxes_by_image.items():
            Image.new("RGB", (50, 40), "white").save(root / "images" / name)
            records.append({"image": name, "boxes": boxes})
        (root / "标注结果_boxes.jsonl").write_text(
            "".join(json.dumps(record, ensure_ascii=False) + "\n" for record in records),
            encoding="utf-8",
        )

        switch_response = self.client.post(f"/api/projects/switch/{project_id}")
        self.assertEqual(switch_response.status_code, 200, switch_response.text)
        labeled = set(self.client.get("/api/images").json()["labeled"])
        self.assertEqual(labeled, {"有效.png"})
        for name in invalid_names:
            xml_path = root / "output" / Path(name).with_suffix(".xml").name
            self.assertEqual(ElementTree.parse(xml_path).findall("object"), [], name)
            self.assertFalse((root / "images_out" / name).exists(), name)
        valid_xml = ElementTree.parse(root / "output" / "有效.xml")
        self.assertEqual([node.text for node in valid_xml.findall("object/name")], ["有效"])
        self.assertTrue((root / "images_out" / "有效.png").exists())

        clear_response = self.client.post("/api/save_boxes", json={"image": "有效.png", "boxes": []})
        self.assertEqual(clear_response.status_code, 200, clear_response.text)
        self.assertEqual(clear_response.json(), {"status": "success", "labeled": False})
        self.assertFalse((root / "images_out" / "有效.png").exists())

    def test_safe_persistence_preserves_uninterpretable_entries_on_writes(self):
        project = self.create_project("保留项目", ["原标签"])
        project_id = project["id"]
        bad_entries = [
            "非dict条目",
            {"name": "缺少id"},
            {"id": "", "name": "空id"},
            {"id": "bad-normalize", "name": "坏归一", "project_dir": ["not", "a", "path"]},
            None,
        ]
        raw_projects = self.read_projects()
        raw_projects.extend(bad_entries)
        self.projects_file.write_text(
            json.dumps(raw_projects, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        before_get = self.projects_file.read_text(encoding="utf-8")

        get_response = self.client.get("/api/projects")
        self.assertEqual(get_response.status_code, 200)
        self.assertEqual([item["id"] for item in get_response.json()], [project_id])
        self.assertEqual(self.projects_file.read_text(encoding="utf-8"), before_get)

        save_response = self.client.post(
            "/api/projects/current", json={"last_image": "新图.png", "labels": ["新词"]}
        )
        self.assertEqual(save_response.status_code, 200, save_response.text)
        self.assertEqual(save_response.json()["labels"], ["新词"])
        saved = self.read_projects()
        self.assertEqual(len(saved), 1 + len(bad_entries))
        self.assertEqual(saved[0]["id"], project_id)
        self.assertEqual(saved[0]["labels"], ["新词"])
        self.assertEqual(saved[0]["last_image"], "新图.png")
        self.assertEqual(saved[1:], bad_entries)

        create_response = self.client.post(
            "/api/projects", json={"id": "", "name": "新项目", "labels": ["新项目标签"]}
        )
        self.assertEqual(create_response.status_code, 200, create_response.text)
        new_project = create_response.json()
        saved = self.read_projects()
        self.assertEqual(len(saved), 2 + len(bad_entries))
        self.assertEqual(saved[0]["id"], project_id)
        self.assertEqual(saved[1]["id"], new_project["id"])
        self.assertEqual(saved[1]["name"], "新项目")
        self.assertEqual(saved[2:], bad_entries)

        delete_new = self.client.delete(f"/api/projects/{new_project['id']}")
        self.assertEqual(delete_new.status_code, 200, delete_new.text)
        saved = self.read_projects()
        self.assertEqual(len(saved), 1 + len(bad_entries))
        self.assertEqual(saved[0]["id"], project_id)
        self.assertEqual(saved[1:], bad_entries)

        delete_old = self.client.delete(f"/api/projects/{project_id}")
        self.assertEqual(delete_old.status_code, 200, delete_old.text)
        self.assertEqual(self.read_projects(), bad_entries)

        create_after_delete = self.client.post(
            "/api/projects", json={"id": "", "name": "删除后新项目", "labels": ["D"]}
        )
        self.assertEqual(create_after_delete.status_code, 200, create_after_delete.text)
        after_delete_project = create_after_delete.json()
        saved = self.read_projects()
        self.assertEqual(len(saved), 1 + len(bad_entries))
        self.assertEqual(saved[0]["id"], after_delete_project["id"])
        self.assertEqual(saved[1:], bad_entries)
        saved_ids = {item.get("id") for item in saved if isinstance(item, dict)}
        self.assertNotIn(project_id, saved_ids)
        self.assertNotIn(new_project["id"], saved_ids)

    def test_corrupt_projects_file_rejects_writes_without_changing_bytes(self):
        project = self.create_project("损坏登记项目", ["标签"])
        project_id = project["id"]
        root = self.temp_dir / project["project_dir"]
        Image.new("RGB", (60, 40), "white").save(root / "images" / "good.png")
        initial_save = self.client.post(
            "/api/save_boxes",
            json={
                "image": "good.png",
                "boxes": [{"x1": 1, "y1": 2, "x2": 20, "y2": 30, "label": "初始框"}],
            },
        )
        self.assertEqual(initial_save.status_code, 200, initial_save.text)
        box_path = root / "标注结果_boxes.jsonl"
        before_box = box_path.read_bytes()
        valid_projects_bytes = self.projects_file.read_bytes()

        for index, corrupt_bytes in enumerate((
            b'{"broken": [1, 2', b'{"id": "not-a-list"}', b'\xff\xfe',
        )):
            with self.subTest(corrupt=corrupt_bytes):
                self.projects_file.write_bytes(corrupt_bytes)
                create_response = self.client.post(
                    "/api/projects",
                    json={"id": "", "name": f"不应创建{index}", "labels": ["新"]},
                )
                self.assertEqual(create_response.status_code, 409, create_response.text)
                self.assertEqual(self.projects_file.read_bytes(), corrupt_bytes)

        corrupt_bytes = b'{"broken": [1, 2'
        self.projects_file.write_bytes(corrupt_bytes)
        save_current = self.client.post(
            "/api/projects/current", json={"labels": ["不应保存"]}
        )
        self.assertEqual(save_current.status_code, 409, save_current.text)
        self.assertEqual(self.projects_file.read_bytes(), corrupt_bytes)

        save_boxes = self.client.post(
            "/api/save_boxes",
            json={
                "image": "good.png",
                "boxes": [{"x1": 5, "y1": 6, "x2": 30, "y2": 40, "label": "不应保存"}],
            },
        )
        self.assertEqual(save_boxes.status_code, 409, save_boxes.text)
        self.assertEqual(self.projects_file.read_bytes(), corrupt_bytes)
        self.assertEqual(box_path.read_bytes(), before_box)

        delete_response = self.client.delete(f"/api/projects/{project_id}")
        self.assertEqual(delete_response.status_code, 409, delete_response.text)
        self.assertEqual(self.projects_file.read_bytes(), corrupt_bytes)
        self.assertTrue(root.exists())

        self.projects_file.write_bytes(valid_projects_bytes)
        recovered = self.client.post(
            "/api/save_boxes",
            json={
                "image": "good.png",
                "boxes": [{"x1": 3, "y1": 4, "x2": 25, "y2": 35, "label": "恢复框"}],
            },
        )
        self.assertEqual(recovered.status_code, 200, recovered.text)
        self.assertEqual(recovered.json()["status"], "success")

    def test_save_boxes_rolls_back_on_projects_persistence_failure(self):
        project = self.create_project("回滚框项目", ["旧标签"])
        project_id = project["id"]
        root = self.temp_dir / project["project_dir"]
        Image.new("RGB", (100, 80), "white").save(root / "images" / "good.png")
        initial = self.client.post(
            "/api/save_boxes",
            json={
                "image": "good.png",
                "boxes": [{"x1": 10, "y1": 10, "x2": 50, "y2": 40, "label": "初始框"}],
            },
        )
        self.assertEqual(initial.status_code, 200, initial.text)
        box_path = root / "标注结果_boxes.jsonl"
        before_box = box_path.read_bytes()
        before_projects = self.projects_file.read_bytes()
        old_active = image_app.active_project
        self.assertEqual(old_active.id, project_id)

        with mock.patch.object(
            image_app, "save_projects", side_effect=OSError("模拟项目登记写入失败")
        ):
            failed = self.client.post(
                "/api/save_boxes",
                json={
                    "image": "good.png",
                    "boxes": [{"x1": 1, "y1": 2, "x2": 30, "y2": 40, "label": "失败标签"}],
                },
            )
        self.assertEqual(failed.status_code, 500, failed.text)
        self.assertEqual(box_path.read_bytes(), before_box)
        self.assertEqual(self.projects_file.read_bytes(), before_projects)
        self.assertIs(image_app.active_project, old_active)
        self.assertEqual(image_app.active_project.labels, ["旧标签", "初始框"])
        box_records = [
            json.loads(line) for line in box_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        self.assertEqual(box_records[-1]["boxes"][0]["label"], "初始框")

        recovered = self.client.post(
            "/api/save_boxes",
            json={
                "image": "good.png",
                "boxes": [{"x1": 5, "y1": 6, "x2": 45, "y2": 55, "label": "恢复后标签"}],
            },
        )
        self.assertEqual(recovered.status_code, 200, recovered.text)
        self.assertEqual(recovered.json()["status"], "success")
        self.assertNotIn("output_warning", recovered.json())
        box_records = [
            json.loads(line) for line in box_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        self.assertEqual(box_records[-1]["boxes"][0]["label"], "恢复后标签")
        saved_labels = self.read_projects()[0]["labels"]
        self.assertIn("旧标签", saved_labels)
        self.assertIn("恢复后标签", saved_labels)

    def test_save_current_project_rolls_back_on_box_jsonl_failure(self):
        project = self.create_project("回滚整项目", ["旧标签"])
        project_id = project["id"]
        root = self.temp_dir / project["project_dir"]
        Image.new("RGB", (100, 80), "white").save(root / "images" / "good.png")
        initial = self.client.post(
            "/api/projects/current",
            json={
                "last_image": "good.png",
                "labels": ["旧标签", "QA标签", "框标签"],
                "qa_records": [{
                    "image": "good.png", "user_content": "旧问题", "assistant_content": "旧答案",
                }],
                "box_records": [{
                    "image": "good.png",
                    "boxes": [{"x1": 1, "y1": 2, "x2": 10, "y2": 12, "label": "旧框"}],
                }],
            },
        )
        self.assertEqual(initial.status_code, 200, initial.text)
        qa_path = root / "标注结果_qa.jsonl"
        box_path = root / "标注结果_boxes.jsonl"
        before_projects = self.projects_file.read_bytes()
        before_qa = qa_path.read_bytes()
        before_box = box_path.read_bytes()
        old_active = image_app.active_project

        real_write = image_app._write_jsonl_records

        def failing_write(path, records):
            if Path(image_app._resolve_path(path)).resolve() == box_path.resolve():
                raise OSError("模拟框文件写入失败")
            return real_write(path, records)

        with mock.patch.object(image_app, "_write_jsonl_records", side_effect=failing_write):
            failed = self.client.post(
                "/api/projects/current",
                json={
                    "last_image": "新图.png",
                    "labels": ["新标签"],
                    "qa_records": [{
                        "image": "good.png", "user_content": "新问题", "assistant_content": "新答案",
                    }],
                    "box_records": [{
                        "image": "good.png",
                        "boxes": [{"x1": 9, "y1": 9, "x2": 19, "y2": 29, "label": "新框"}],
                    }],
                },
            )
        self.assertEqual(failed.status_code, 500, failed.text)
        self.assertEqual(self.projects_file.read_bytes(), before_projects)
        self.assertEqual(qa_path.read_bytes(), before_qa)
        self.assertEqual(box_path.read_bytes(), before_box)
        self.assertIs(image_app.active_project, old_active)
        self.assertEqual(image_app.active_project.id, project_id)
        annotations = self.client.get("/api/annotations").json()
        self.assertIn("旧问题", annotations["qa"][0]["conversations"][0]["content"])
        self.assertEqual(annotations["box"][0]["boxes"][0]["label"], "旧框")

        recovered = self.client.post(
            "/api/projects/current",
            json={
                "last_image": "good.png",
                "labels": ["恢复标签"],
                "qa_records": [{
                    "image": "good.png", "user_content": "恢复问题", "assistant_content": "恢复答案",
                }],
                "box_records": [{
                    "image": "good.png",
                    "boxes": [{"x1": 2, "y1": 3, "x2": 20, "y2": 30, "label": "恢复框"}],
                }],
            },
        )
        self.assertEqual(recovered.status_code, 200, recovered.text)
        self.assertEqual(recovered.json()["labels"], ["恢复标签"])
        qa_lines = [
            json.loads(line) for line in qa_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        box_lines = [
            json.loads(line) for line in box_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        self.assertIn("恢复问题", qa_lines[-1]["conversations"][0]["content"])
        self.assertEqual(box_lines[-1]["boxes"][0]["label"], "恢复框")

    def test_list_images_tolerates_invalid_utf8_box_file_but_annotations_stays_strict(self):
        project = self.create_project("坏编码图片列表", [])
        root = self.temp_dir / project["project_dir"]
        Image.new("RGB", (50, 40), "white").save(root / "images" / "good.png")
        (root / "标注结果_boxes.jsonl").write_bytes(b"\xff\xfe\x00\x01")

        response = self.client.get("/api/images")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["images"], ["good.png"])
        self.assertEqual(response.json()["labeled"], [])

        with self.assertRaises(UnicodeDecodeError):
            self.client.get("/api/annotations")

        qa_response = self.client.post(
            "/api/save",
            json={"image": "good.png", "user_content": "内容", "assistant_content": "答案"},
        )
        self.assertEqual(qa_response.status_code, 200, qa_response.text)
        response = self.client.get("/api/images")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["labeled"], ["good.png"])

    @staticmethod
    def _extract_js_block(source: str, start_marker: str, end_marker: str) -> str:
        start = source.index(start_marker)
        end = source.index(end_marker, start + len(start_marker))
        return source[start:end]

    def test_image_template_uses_space_as_only_confirm_shortcut(self):
        template = self.read_image_template()
        handle_body = self._extract_js_block(
            template, "const handleKeydown = (e) => {", "const saveBoxes = async () => {"
        )

        # 旧版页面不再有 Ctrl+Enter 确认提示或保存分支。
        self.assertNotIn("Ctrl+Enter", template)
        self.assertNotIn("Ctrl + Enter", template)
        self.assertNotIn("ctrlKey && e.key === 'Enter'", template)
        self.assertNotIn("Enter", handle_body)

        qa_button_start = template.index('<button @click="saveAndNext"')
        qa_button_end = template.index("</button>", qa_button_start)
        qa_save_button = template[qa_button_start:qa_button_end]
        self.assertIn("保存并下一张", qa_save_button)
        self.assertIn(">Space</span>", qa_save_button)
        self.assertNotIn("Ctrl", qa_save_button)

        # 组合输入、修饰键组合与文本编辑目标都不触发保存。
        self.assertIn("if (e.isComposing || e.keyCode === 229) return;", handle_body)
        self.assertIn("if (e.ctrlKey || e.metaKey || e.altKey) return;", handle_body)
        self.assertIn(
            "const isTyping = tagName === 'INPUT' || tagName === 'TEXTAREA' || !!(target && target.isContentEditable);",
            handle_body,
        )
        typing_guard = handle_body.index("if (!isTyping) {")
        space_branch = handle_body.index("if (e.code === 'Space' || e.key === ' ') {")
        self.assertLess(typing_guard, space_branch)
        space_tail = handle_body[space_branch:]
        self.assertIn("e.preventDefault();", space_tail)
        self.assertIn("if (rightMode.value === 'qa') {", space_tail)
        self.assertEqual(space_tail.count("saveAndNext();"), 1)
        self.assertEqual(space_tail.count("saveBoxes();"), 1)

    def test_image_template_uses_physical_keys_and_releases_focus_after_success(self):
        template = self.read_image_template()
        handle_body = self._extract_js_block(
            template, "const handleKeydown = (e) => {", "const saveBoxes = async () => {"
        )
        non_typing = handle_body[handle_body.index("if (!isTyping) {"):]

        # A/D 优先使用物理键位 code，并保留 event.key 小写回退；数字快捷键不变。
        self.assertIn("const key = (e.key || '').toLowerCase();", non_typing)
        self.assertIn("if (e.code === 'KeyA' || key === 'a') {", non_typing)
        self.assertIn("if (e.code === 'KeyD' || key === 'd') {", non_typing)
        self.assertIn("prevImage();", non_typing)
        self.assertIn("nextImage();", non_typing)
        self.assertIn("/^[0-9]$/.test(e.key)", non_typing)

        # 输入控件绑定 ref，成功后调用 blur 释放焦点。
        self.assertIn(
            '<select v-model="currentProjectId" @change="onProjectSwitch" ref="projectSelectRef"',
            template,
        )
        self.assertIn('<input v-model="newProjectName" ref="newProjectNameRef"', template)
        self.assertIn('v-model="labelInput" ref="labelInputRef" @keyup.enter="addLabel"', template)
        self.assertIn("projectSelectRef, newProjectNameRef, labelInputRef,", template)

        switch_body = self._extract_js_block(
            template, "const onProjectSwitch = async () => {", "const createProject = async () => {"
        )
        self.assertLess(
            switch_body.index("await fetchImages(p.last_image || '');"),
            switch_body.index("projectSelectRef.value?.blur();"),
        )
        create_body = self._extract_js_block(
            template,
            "const createProject = async () => {",
            "const persistCurrentProject = async ({ silent = false } = {}) => {",
        )
        self.assertLess(
            create_body.index("newProjectName.value = '';"),
            create_body.index("newProjectNameRef.value?.blur();"),
        )
        add_label_body = self._extract_js_block(
            template, "const addLabel = () => {", "const selectLabel = (name) => {"
        )
        self.assertLess(
            add_label_body.index("labelInput.value = '';"),
            add_label_body.index("labelInputRef.value?.blur();"),
        )

        # 输入控件内 Esc 退出编辑；框选页 Esc 取消绘制。
        self.assertIn("target.blur();", handle_body)
        self.assertIn("rightMode.value === 'box' && (boxCreateActive.value || drawing.value)", handle_body)
        self.assertIn("cancelCurrentDrawing(true);", handle_body)

    def test_image_template_supports_escape_to_cancel_box_drawing(self):
        template = self.read_image_template()
        self.assertIn("const cancelCurrentDrawing = (deactivateBoxMode = false) => {", template)
        self.assertIn("if (e.key === 'Escape') {", template)
        self.assertIn("cancelCurrentDrawing(true);", template)


if __name__ == "__main__":
    unittest.main()
