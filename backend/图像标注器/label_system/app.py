import os
import json
import uuid
import zipfile
import io
import shutil
import logging
from pathlib import Path
from tempfile import NamedTemporaryFile
from datetime import datetime, timezone
from fastapi import FastAPI, HTTPException, Body, Query
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from typing import List, Optional

if __package__:
    from .box_outputs import _valid_boxes, sync_box_outputs
else:
    from box_outputs import _valid_boxes, sync_box_outputs

logger = logging.getLogger(__name__)

app = FastAPI()

# Allow CORS just in case, though we serve from same origin
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Default paths (relative to where the script might be run, assuming root or inside label_system)
# We try to find the project root.
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(BASE_DIR)
PROJECTS_FILE = os.path.join(PROJECT_ROOT, "projects.json")

# 离线静态资源（Vue.js / Tailwind CDN 本地副本，用于无互联网环境）
STATIC_DIR = os.path.join(BASE_DIR, "static")
if os.path.isdir(STATIC_DIR):
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="minimind_static")

# 默认路径为空 — 进入平台时不应预填任何路径，由用户选择/创建项目后自动生成
DEFAULT_IMAGE_DIR = ""
DEFAULT_JSONL_PATH = ""
DEFAULT_JSONL_FILENAME = "标注结果_qa.jsonl"

# 默认示例项目：图片目录存在但未登记时自动补入项目列表，保证图像/问答标注有默认可选项目
DEFAULT_EXAMPLE_PROJECT_NAME = "示例项目"
DEFAULT_EXAMPLE_PROJECT_DIR = f"projects/{DEFAULT_EXAMPLE_PROJECT_NAME}"
DEFAULT_EXAMPLE_PROJECT_ID = str(uuid.uuid5(uuid.NAMESPACE_URL, "data-annotation-tool/example-project"))

def _resolve_path(path: str) -> str:
    """将相对路径转为绝对路径（相对于 PROJECT_ROOT）。已是绝对路径则直接返回。"""
    if os.path.isabs(path):
        return path
    return os.path.join(PROJECT_ROOT, path)

def _ensure_dir(path: str):
    """确保目录存在（先 resolve 路径）。"""
    os.makedirs(_resolve_path(path), exist_ok=True)

class Config(BaseModel):
    image_dir: str
    jsonl_path: str

class Project(BaseModel):
    id: str
    name: str
    project_dir: str = ""
    image_dir: str = ""
    jsonl_path: str = ""
    box_jsonl_path: str = ""
    labels: List[str] = Field(default_factory=list)  # 框选标签列表，按项目独立保存
    last_image: str = ""

# Store current config in memory（启动时为空，等待用户选择/创建项目）
current_config = Config(image_dir="", jsonl_path="")
current_project_name = ""
current_project_id = ""
active_project: Optional[Project] = None

def _normalize_rel_path(path: str) -> str:
    """统一项目内相对路径格式，避免 Windows 反斜杠导致比较失效。"""
    return (path or "").replace("\\", "/").strip("/")

def _sanitize_project_name(project_name: str) -> str:
    safe_name = "".join(c for c in project_name if c.isalnum() or c in (' ', '-', '_')).strip()
    if not safe_name:
        safe_name = "default"
    return safe_name

def _build_project_paths(project_name: str) -> dict:
    safe_name = _sanitize_project_name(project_name)
    project_dir = f"projects/{safe_name}"
    return {
        "project_dir": project_dir,
        "image_dir": f"{project_dir}/images",
        "jsonl_path": f"{project_dir}/{DEFAULT_JSONL_FILENAME}",
        "box_jsonl_path": f"{project_dir}/标注结果_boxes.jsonl",
    }

def _build_default_example_project() -> Optional[Project]:
    """构建默认示例项目；图片目录不存在时返回 None，避免凭空重建已删除的项目。"""
    image_dir = f"{DEFAULT_EXAMPLE_PROJECT_DIR}/images"
    if not os.path.isdir(_resolve_path(image_dir)):
        return None
    return Project(
        id=DEFAULT_EXAMPLE_PROJECT_ID,
        name=DEFAULT_EXAMPLE_PROJECT_NAME,
        project_dir=DEFAULT_EXAMPLE_PROJECT_DIR,
        image_dir=image_dir,
        jsonl_path=f"{DEFAULT_EXAMPLE_PROJECT_DIR}/{DEFAULT_JSONL_FILENAME}",
        box_jsonl_path=f"{DEFAULT_EXAMPLE_PROJECT_DIR}/标注结果_boxes.jsonl",
        labels=_stored_box_labels(f"{DEFAULT_EXAMPLE_PROJECT_DIR}/标注结果_boxes.jsonl"),
        last_image="",
    )

def _infer_project_dir(raw_project: dict) -> str:
    project_dir = _normalize_rel_path(raw_project.get("project_dir", ""))
    if project_dir:
        return project_dir

    image_dir = _normalize_rel_path(raw_project.get("image_dir", ""))
    if image_dir.endswith("/images"):
        return image_dir[:-len("/images")]

    jsonl_path = _normalize_rel_path(raw_project.get("jsonl_path", ""))
    if jsonl_path.endswith(".jsonl"):
        return os.path.dirname(jsonl_path).replace("\\", "/")
    if jsonl_path:
        return jsonl_path

    return ""

def _normalize_labels(labels: Optional[List[str]]) -> List[str]:
    # 只接受列表/元组；避免损坏的 labels（如字符串）被逐字符拆分或触发不可迭代异常。
    if not isinstance(labels, (list, tuple)):
        return []

    normalized = []
    seen = set()
    for label in labels:
        if not isinstance(label, str):
            continue
        value = label.strip()
        if value and value not in seen:
            normalized.append(value)
            seen.add(value)
    return normalized


def _merge_labels(*groups: Optional[List[str]]) -> List[str]:
    """按出现顺序稳定合并多组标签并去重，已有标签顺序保持不变。"""
    merged: List[str] = []
    for group in groups:
        merged.extend(group or [])
    return _normalize_labels(merged)

def _ensure_parent_dir_for_file(path: str):
    parent = os.path.dirname(_resolve_path(path))
    if parent:
        os.makedirs(parent, exist_ok=True)

def _ensure_project_structure(project: Project):
    for directory in ("output", "images_out"):
        os.makedirs(os.path.join(_resolve_path(project.project_dir), directory), exist_ok=True)
    os.makedirs(_resolve_path(project.image_dir), exist_ok=True)
    _ensure_parent_dir_for_file(project.jsonl_path)
    _ensure_parent_dir_for_file(project.box_jsonl_path)

def _set_active_project(project: Optional[Project]):
    global active_project, current_config, current_project_name, current_project_id
    active_project = project
    if project is None:
        current_config = Config(image_dir="", jsonl_path="")
        current_project_name = ""
        current_project_id = ""
        return

    current_config = Config(image_dir=project.image_dir, jsonl_path=project.jsonl_path)
    current_project_name = project.name
    current_project_id = project.id

def _snapshot_runtime_state():
    return (active_project, current_config, current_project_name, current_project_id)


def _restore_runtime_state(state):
    global active_project, current_config, current_project_name, current_project_id
    active_project, current_config, current_project_name, current_project_id = state


def _snapshot_files(paths: List[str]) -> dict:
    """写操作前保存文件原始字节；不存在的文件记为 None，回滚时删除。"""
    snapshots = {}
    for path in paths:
        abs_path = _resolve_path(path)
        if abs_path in snapshots:
            continue
        if os.path.exists(abs_path):
            with open(abs_path, "rb") as f:
                snapshots[abs_path] = f.read()
        else:
            snapshots[abs_path] = None
    return snapshots


def _restore_files(snapshots: dict) -> None:
    for abs_path, content in snapshots.items():
        try:
            if content is None:
                if os.path.exists(abs_path):
                    os.remove(abs_path)
            else:
                parent = os.path.dirname(abs_path)
                if parent:
                    os.makedirs(parent, exist_ok=True)
                with open(abs_path, "wb") as f:
                    f.write(content)
        except OSError as exc:
            logger.error("回滚文件失败 %s: %s", abs_path, exc)


def _raw_project_id(raw_project) -> Optional[str]:
    """仅把 dict 中非空字符串 id 视为可安全定位的登记标识。"""
    if not isinstance(raw_project, dict):
        return None
    raw_id = raw_project.get("id")
    if isinstance(raw_id, str) and raw_id:
        return raw_id
    return None


def _read_registry_entries() -> Optional[List]:
    """读取原始项目登记列表；文件存在但损坏/非 list 时拒绝写操作。"""
    abs_path = _resolve_path(PROJECTS_FILE)
    if not os.path.exists(abs_path):
        return None
    try:
        with open(abs_path, 'r', encoding='utf-8') as f:
            raw_entries = json.load(f)
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise HTTPException(
            status_code=409,
            detail=f"项目登记文件无法读取或解析，已拒绝覆盖以保护原登记：{exc}",
        ) from exc
    if not isinstance(raw_entries, list):
        raise HTTPException(status_code=409, detail="项目登记文件格式无效（应为列表），已拒绝覆盖以保护原登记")
    return raw_entries


def _load_active_project_from_disk() -> Optional[Project]:
    if not current_project_id:
        return None
    projects = load_projects()
    return next((p for p in projects if p.id == current_project_id), None)

def _require_active_project() -> Project:
    project = active_project or _load_active_project_from_disk()
    if project is None:
        raise HTTPException(status_code=400, detail="请先选择或创建一个项目")
    _set_active_project(project)
    return project

def _reconcile_legacy_project_dir(legacy_project_dir: str, canonical_project_dir: str) -> str:
    legacy_project_dir = _normalize_rel_path(legacy_project_dir)
    canonical_project_dir = _normalize_rel_path(canonical_project_dir)
    if not legacy_project_dir or legacy_project_dir == canonical_project_dir:
        return canonical_project_dir

    legacy_abs = _resolve_path(legacy_project_dir)
    canonical_abs = _resolve_path(canonical_project_dir)

    if os.path.normcase(os.path.abspath(legacy_abs)) == os.path.normcase(os.path.abspath(canonical_abs)):
        return canonical_project_dir

    if os.path.isdir(legacy_abs) and not os.path.exists(canonical_abs):
        os.makedirs(os.path.dirname(canonical_abs), exist_ok=True)
        try:
            shutil.move(legacy_abs, canonical_abs)
            return canonical_project_dir
        except OSError as exc:
            print(f"项目目录迁移失败，保留旧目录 {legacy_project_dir}: {exc}")

    if os.path.isdir(canonical_abs):
        return canonical_project_dir
    if os.path.isdir(legacy_abs):
        return legacy_project_dir
    return canonical_project_dir

def _normalize_project(raw_project: dict) -> Project:
    name = str(raw_project.get("name", "")).strip() or "default"
    canonical_paths = _build_project_paths(name)
    resolved_project_dir = _reconcile_legacy_project_dir(
        _infer_project_dir(raw_project),
        canonical_paths["project_dir"],
    )
    final_paths = _build_project_paths(os.path.basename(resolved_project_dir) or name)
    if _normalize_rel_path(resolved_project_dir) != _normalize_rel_path(canonical_paths["project_dir"]):
        final_paths = {
            "project_dir": resolved_project_dir,
            "image_dir": f"{resolved_project_dir}/images",
            "jsonl_path": f"{resolved_project_dir}/{DEFAULT_JSONL_FILENAME}",
            "box_jsonl_path": f"{resolved_project_dir}/标注结果_boxes.jsonl",
        }
    return Project(
        id=str(raw_project.get("id") or uuid.uuid4()),
        name=name,
        labels=_merge_labels(
            _normalize_labels(raw_project.get("labels", [])),
            _stored_box_labels(final_paths["box_jsonl_path"]),
        ),
        last_image=str(raw_project.get("last_image", "") or "").strip(),
        **final_paths,
    )

def _find_project_by_id(projects: List[Project], project_id: str) -> Optional[Project]:
    return next((project for project in projects if project.id == project_id), None)

def _save_single_project(project: Project) -> Project:
    _read_registry_entries()
    projects = load_projects()
    target = _find_project_by_id(projects, project.id)
    if target is None:
        raise HTTPException(status_code=404, detail="Project not found")

    updated_projects = [project if item.id == project.id else item for item in projects]
    save_projects(updated_projects)
    _set_active_project(project)
    return project

def _delete_single_project(project_id: str) -> None:
    _read_registry_entries()
    projects = load_projects()
    target = _find_project_by_id(projects, project_id)
    if target is None:
        raise HTTPException(status_code=404, detail="Project not found")

    updated_projects = [item for item in projects if item.id != project_id]
    save_projects(updated_projects, removed_ids={project_id})

    project_abs_dir = _resolve_path(target.project_dir)
    if os.path.isdir(project_abs_dir):
        shutil.rmtree(project_abs_dir, ignore_errors=True)

    if current_project_id == project_id:
        _set_active_project(None)

def _read_jsonl_records(path: str) -> List[dict]:
    abs_path = _resolve_path(path)
    if not os.path.exists(abs_path):
        return []

    records = []
    with open(abs_path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return records

def _write_jsonl_records(path: str, records: List[dict]):
    _ensure_parent_dir_for_file(path)
    abs_path = _resolve_path(path)
    with open(abs_path, "w", encoding="utf-8") as f:
        for record in records:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")


def _stored_box_labels(path: str) -> List[str]:
    """从框标注 JSONL 恢复标签，坏记录/坏框逐项跳过，不影响其余数据。

    框文件读取或解码失败时只放弃该文件的标签恢复，保留项目登记与项目已有词表。
    """
    try:
        records = _read_jsonl_records(path)
    except (OSError, UnicodeError) as exc:
        logger.warning("读取框标注文件失败，跳过标签恢复并保留项目登记 %s: %s", path, exc)
        return []
    labels: List[str] = []
    for record in records:
        if not isinstance(record, dict):
            continue
        boxes = record.get("boxes")
        if not isinstance(boxes, list):
            continue
        for box in boxes:
            if not isinstance(box, dict):
                continue
            label = box.get("label")
            if isinstance(label, str):
                labels.append(label)
    return _normalize_labels(labels)


def _sync_box_outputs(project: Project, records: List[dict], image: Optional[str] = None,
                      warnings: Optional[List[str]] = None) -> List[Path]:
    """同步派生输出；可预期的 IO/格式/字体失败只记警告，不否定已持久化数据。"""
    image_dir = _resolve_path(project.image_dir)
    try:
        return sync_box_outputs(
            Path(_resolve_path(project.project_dir)), Path(image_dir),
            _find_images_recursive(image_dir), records, image, errors=warnings,
        )
    except (OSError, ValueError) as exc:
        message = f"生成图像标注输出失败：{exc}"
        logger.warning(message)
        if warnings is not None:
            warnings.append(message)
        return []

def _upsert_annotation_record(path: str, image_name: str, entry: dict):
    records = _read_jsonl_records(path)
    replaced = False
    for idx, record in enumerate(records):
        if isinstance(record, dict) and record.get("image") == image_name:
            records[idx] = entry
            replaced = True
            break
    if not replaced:
        records.append(entry)
    _write_jsonl_records(path, records)

def _safe_read_jsonl_records(path: str) -> List[dict]:
    """仅用于派生状态展示：文件读取/解码失败时忽略该文件的已标注信息。"""
    try:
        return _read_jsonl_records(path)
    except (OSError, UnicodeError) as exc:
        logger.warning("读取标注文件失败，忽略该文件的已标注状态 %s: %s", path, exc)
        return []


def _get_labeled_images() -> set:
    """扫描当前项目的标注文件，返回已标注图片的文件名集合。"""
    labeled = set()
    project = active_project or _load_active_project_from_disk()
    if project is None:
        return labeled

    labeled.update(
        record["image"] for record in _safe_read_jsonl_records(project.jsonl_path)
        if isinstance(record, dict) and isinstance(record.get("image"), str) and record["image"]
    )
    labeled.update(
        record["image"] for record in _safe_read_jsonl_records(project.box_jsonl_path)
        if isinstance(record, dict) and isinstance(record.get("image"), str)
        and record["image"] and _valid_boxes(record.get("boxes"))
    )
    return labeled


def _collect_annotation_data() -> dict:
    """收集当前项目所有标注数据，返回 {qa_records: [...], box_records: [...]}。"""
    project = active_project or _load_active_project_from_disk()
    if project is None:
        return {"qa": [], "box": []}

    return {
        "qa": _read_jsonl_records(project.jsonl_path),
        "box": _read_jsonl_records(project.box_jsonl_path),
    }

@app.get("/api/annotations")
async def get_annotations():
    return _collect_annotation_data()

def load_projects() -> List[Project]:
    """加载项目列表，仅以 projects.json 为准，不自动恢复历史目录。"""
    projects_base = _resolve_path("projects")
    os.makedirs(projects_base, exist_ok=True)

    raw_data = []
    existing: List[Project] = []
    # 只要读取失败或任一条目被跳过，就绝不能把减少后的列表自动写回 projects.json。
    can_persist_normalization = True
    if os.path.exists(PROJECTS_FILE):
        try:
            with open(PROJECTS_FILE, 'r', encoding='utf-8') as f:
                raw_data = json.load(f)
        except Exception as e:
            print(f"Error loading projects: {e}")
            can_persist_normalization = False
        else:
            if isinstance(raw_data, list):
                for p in raw_data:
                    if _raw_project_id(p) is None:
                        print("跳过缺少有效 id 或非 dict 的项目登记条目，原条目保留在登记文件中")
                        can_persist_normalization = False
                        continue
                    try:
                        existing.append(_normalize_project(p))
                    except Exception as pex:
                        print(f"跳过无效项目条目: {pex}")
                        can_persist_normalization = False
            else:
                print("项目登记文件格式无效，跳过自动写回")
                can_persist_normalization = False

    valid_projects: List[Project] = []
    for p in existing:
        try:
            _ensure_project_structure(p)
            valid_projects.append(p)
        except OSError as e:
            print(f"跳过项目 '{p.name}'：无法创建项目目录 ({p.project_dir}): {e}")
            can_persist_normalization = False

    # 示例项目目录存在但未登记时自动补入列表（幂等），并置于列表首位作为默认项目
    if not any(p.name == DEFAULT_EXAMPLE_PROJECT_NAME for p in valid_projects):
        example_project = _build_default_example_project()
        if example_project is not None:
            try:
                _ensure_project_structure(example_project)
                valid_projects.insert(0, example_project)
            except OSError as e:
                print(f"跳过示例项目：无法创建项目目录 ({example_project.project_dir}): {e}")

    normalized_json = json.dumps(
        [p.model_dump() for p in valid_projects],
        ensure_ascii=False,
        sort_keys=True,
    )
    raw_json = json.dumps(raw_data, ensure_ascii=False, sort_keys=True)
    if can_persist_normalization and normalized_json != raw_json:
        save_projects(valid_projects)

    return valid_projects

def save_projects(projects: List[Project], removed_ids: Optional[set] = None):
    """安全写回项目登记：拒绝覆盖损坏文件，保留无法安全解释的原始条目。

    - 原文件存在但无法读取/不是 JSON 列表：抛 HTTPException(409)，不改动原文件。
    - 原列表中的非 dict、缺少/非字符串 id、无法归一的条目原样保留。
    - 传入的有效项目按 id 更新/追加；removed_ids 用于删除有效项目，避免被保留回来。
    """
    removed = set(removed_ids or ())
    raw_entries = _read_registry_entries()
    if raw_entries is None:
        raw_entries = []

    passed = {project.id: project for project in projects}
    # 有效项目严格按传入顺序写出（保持原有归一化/新增顺序），再追加无法安全解释的原始条目。
    output = [
        project.model_dump() for project in projects
        if project.id not in removed
    ]
    for raw_entry in raw_entries:
        raw_id = _raw_project_id(raw_entry)
        if raw_id is not None and (raw_id in removed or raw_id in passed):
            continue
        output.append(raw_entry)

    abs_path = _resolve_path(PROJECTS_FILE)
    parent = os.path.dirname(abs_path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    temporary_path = None
    try:
        with NamedTemporaryFile("w", encoding="utf-8", dir=parent or ".", delete=False) as tmp:
            temporary_path = tmp.name
            json.dump(output, tmp, ensure_ascii=False, indent=2)
        os.replace(temporary_path, abs_path)
    finally:
        if temporary_path:
            try:
                os.unlink(temporary_path)
            except OSError:
                pass

class LabelData(BaseModel):
    image: str
    user_content: str
    assistant_content: str

class BoxItem(BaseModel):
    x1: float = Field(allow_inf_nan=False)
    y1: float = Field(allow_inf_nan=False)
    x2: float = Field(allow_inf_nan=False)
    y2: float = Field(allow_inf_nan=False)
    label: str

class BoxLabelData(BaseModel):
    image: str
    boxes: List[BoxItem]

class SaveCurrentProjectData(BaseModel):
    # None 表示请求未提供 labels：保留项目当前词表；显式传列表才替换。
    labels: Optional[List[str]] = None
    last_image: str = ""
    name: str = ""
    qa_records: Optional[List[LabelData]] = None
    box_records: Optional[List[BoxLabelData]] = None

def _build_qa_entry(image: str, user_content: str, assistant_content: str) -> dict:
    user_text = str(user_content or "").strip()
    if not user_text.endswith("<image>"):
        user_text = f"{user_text}\n<image>"
    return {
        "conversations": [
            {"role": "user", "content": user_text},
            {"role": "assistant", "content": str(assistant_content or "")},
        ],
        "image": image,
    }

def _build_box_entry(image: str, boxes: List[BoxItem]) -> dict:
    return {
        "image": image,
        "boxes": [b.model_dump() for b in boxes],
    }

@app.get("/")
async def read_index():
    return FileResponse(os.path.join(BASE_DIR, "templates", "index.html"))

@app.get("/api/config")
async def get_config():
    project = active_project or _load_active_project_from_disk()
    return {
        "image_dir": current_config.image_dir,
        "jsonl_path": current_config.jsonl_path,
        "project_id": current_project_id,
        "project_name": current_project_name,
        "project_dir": project.project_dir if project else "",
        "box_jsonl_path": project.box_jsonl_path if project else "",
        "last_image": project.last_image if project else "",
        "labels": project.labels if project else [],
    }

@app.post("/api/config")
async def update_config(config: Config):
    global current_config
    # Verify paths exist
    # if not os.path.isdir(config.image_dir):
    #     raise HTTPException(status_code=400, detail="Image directory does not exist")
    # We don't enforce jsonl existence, we can create it.
    current_config = config
    return current_config

@app.get("/api/projects")
async def get_projects():
    return load_projects()

@app.post("/api/projects")
async def create_project(project: Project):
    _read_registry_entries()
    projects = load_projects()
    project_name = project.name.strip()
    if not project_name:
        raise HTTPException(status_code=400, detail="项目名称不能为空")
    if project.id:
        raise HTTPException(status_code=400, detail="该接口只支持新建项目")

    duplicate = next((p for p in projects if p.name == project_name), None)
    if duplicate:
        raise HTTPException(status_code=400, detail="项目名称已存在")

    canonical_paths = _build_project_paths(project_name)
    labels = _normalize_labels(project.labels)
    project = Project(
        id=str(uuid.uuid4()),
        name=project_name,
        labels=labels,
        last_image="",
        **canonical_paths,
    )
    projects.append(project)

    _ensure_project_structure(project)
    save_projects(projects)
    _set_active_project(project)
    return project

@app.post("/api/projects/switch/{project_id}")
async def switch_project(project_id: str):
    projects = load_projects()
    project = next((p for p in projects if p.id == project_id), None)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")

    _sync_box_outputs(project, _read_jsonl_records(project.box_jsonl_path))
    _set_active_project(project)
    return {"status": "success", "config": current_config}

@app.post("/api/projects/current")
async def save_current_project(data: SaveCurrentProjectData):
    previous_state = _snapshot_runtime_state()
    snapshots = {}
    try:
        current = _require_active_project()
        if data.name and data.name.strip() and data.name.strip() != current.name:
            raise HTTPException(status_code=400, detail="不支持修改项目名称")

        # 项目元数据与 QA/框 JSONL 是一个事务；输出同步等持久化成功后再做。
        snapshots = _snapshot_files([PROJECTS_FILE, current.jsonl_path, current.box_jsonl_path])
        updated_project = Project(
            id=current.id,
            name=current.name,
            project_dir=current.project_dir,
            image_dir=current.image_dir,
            jsonl_path=current.jsonl_path,
            box_jsonl_path=current.box_jsonl_path,
            labels=_normalize_labels(current.labels) if data.labels is None else _normalize_labels(data.labels),
            last_image=str(data.last_image or "").strip(),
        )
        saved_project = _save_single_project(updated_project)

        box_entries: List[dict] = []
        if data.qa_records is not None:
            qa_entries = [
                _build_qa_entry(item.image, item.user_content, item.assistant_content)
                for item in data.qa_records
                if str(item.image or "").strip()
            ]
            _write_jsonl_records(saved_project.jsonl_path, qa_entries)

        if data.box_records is not None:
            box_entries = [
                _build_box_entry(item.image, item.boxes)
                for item in data.box_records
                if str(item.image or "").strip()
            ]
            _write_jsonl_records(saved_project.box_jsonl_path, box_entries)
    except HTTPException:
        _restore_files(snapshots)
        _restore_runtime_state(previous_state)
        raise
    except Exception as e:
        _restore_files(snapshots)
        _restore_runtime_state(previous_state)
        raise HTTPException(status_code=500, detail=str(e))

    warnings: List[str] = []
    if data.box_records is not None:
        _sync_box_outputs(saved_project, box_entries, warnings=warnings)

    response = saved_project.model_dump()
    if warnings:
        response["output_warning"] = "；".join(warnings)
    return response

@app.delete("/api/projects/{project_id}")
async def delete_project(project_id: str):
    _delete_single_project(project_id)
    return {"status": "success"}

def _find_images_recursive(base_dir: str) -> list:
    """递归扫描目录中的所有图片文件，返回相对路径列表。"""
    result = []
    if not os.path.isdir(base_dir):
        return result
    for root, dirs, files in os.walk(base_dir):
        for f in files:
            if f.lower().endswith(('.png', '.jpg', '.jpeg', '.bmp', '.gif', '.webp')):
                # 返回相对于 base_dir 的路径
                rel = os.path.relpath(os.path.join(root, f), base_dir)
                result.append(rel)
    return sorted(result)


@app.get("/api/images")
async def list_images():
    project = active_project or _load_active_project_from_disk()
    if project is None:
        return {"images": [], "labeled": [], "error": "请先选择或创建一个项目。"}

    img_dir = _resolve_path(project.image_dir)
    if not img_dir or not os.path.exists(img_dir):
        return {
            "images": [],
            "labeled": [],
            "error": f"图片目录不存在: {project.image_dir}。请在项目配置中设置正确的图片文件夹路径。"
        }

    try:
        images = _find_images_recursive(img_dir)
        labeled = _get_labeled_images()
        return {"images": images, "labeled": list(labeled)}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/image_file/{filename:path}")
async def get_image(filename: str):
    # 在 image_dir 下查找（支持子目录）
    project = _require_active_project()
    img_dir = _resolve_path(project.image_dir)
    direct = os.path.join(img_dir, filename)
    if os.path.isfile(direct):
        return FileResponse(direct)
    # 递归查找
    for root, dirs, files in os.walk(img_dir):
        full = os.path.join(root, os.path.basename(filename))
        if os.path.isfile(full):
            return FileResponse(full)
    raise HTTPException(status_code=404, detail="Image not found")

@app.post("/api/save")
async def save_label(data: LabelData):
    # Automatically append <image> tag if not present (though frontend should strip it, we ensure it's here)
    # User requested format: "content": "text...\n<image>"
    entry = _build_qa_entry(data.image, data.user_content, data.assistant_content)

    project = _require_active_project()
    try:
        _upsert_annotation_record(project.jsonl_path, data.image, entry)
        return {"status": "success"}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

def get_boxes_path() -> str:
    project = _require_active_project()
    return _resolve_path(project.box_jsonl_path)

@app.post("/api/save_boxes")
async def save_boxes(data: BoxLabelData):
    previous_state = _snapshot_runtime_state()
    entry = _build_box_entry(data.image, data.boxes)
    snapshots = {}
    try:
        project = _require_active_project()
        # 盒子 JSONL 与 projects.json 是一个事务；任一失败都回滚到调用前状态。
        snapshots = _snapshot_files([PROJECTS_FILE, project.box_jsonl_path])
        # 以 projects.json 为准刷新当前项目，避免用内存旧词表覆盖磁盘上已有标签。
        latest_project = _load_active_project_from_disk() or project
        merged_labels = _merge_labels(
            latest_project.labels,
            project.labels,
            [box.label for box in data.boxes],
        )
        updated_project = latest_project.model_copy(update={"labels": merged_labels})
        _upsert_annotation_record(project.box_jsonl_path, data.image, entry)
        # 复用统一项目保存流程，让 active_project 与 projects.json 同步。
        project = _save_single_project(updated_project)
    except HTTPException:
        _restore_files(snapshots)
        _restore_runtime_state(previous_state)
        raise
    except Exception as e:
        _restore_files(snapshots)
        _restore_runtime_state(previous_state)
        raise HTTPException(status_code=500, detail=str(e))
    warnings: List[str] = []
    _sync_box_outputs(project, [entry], data.image, warnings=warnings)
    # 与 /api/images 的规则一致：仍有有效框，或仍有任一条 QA 记录，才算已标注。
    labeled = data.image in _get_labeled_images()
    response = {"status": "success", "labeled": labeled}
    if warnings:
        response["output_warning"] = "；".join(warnings)
    return response

@app.get("/api/export-zip")
async def export_zip(mode: str = Query("all", description="导出模式: qa | box | all")):
    """一键打包导出 ZIP — 包含标注数据 JSONL + 已标注图片。

    - mode=qa:   仅导出问答标注 + 对应图片
    - mode=box:  仅导出框选标注 + 对应图片
    - mode=all:  同时导出问答 + 框选 + 图片
    """
    buf = io.BytesIO()
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    project = _require_active_project()
    safe_name = _sanitize_project_name(project.name or "export")
    download_name = "".join(c for c in safe_name if c.isascii() and (c.isalnum() or c in (" ", "-", "_"))).strip() or "export"

    # 收集标注数据
    data = _collect_annotation_data()
    qa_records = data.get("qa", [])
    box_records = data.get("box", [])
    image_dir = _resolve_path(project.image_dir or DEFAULT_IMAGE_DIR)
    output_files = _sync_box_outputs(project, box_records) if mode in ("box", "all") else []
    image_names = _find_images_recursive(image_dir)
    qa_images = {
        Path(record["image"]) for record in qa_records
        if isinstance(record, dict) and isinstance(record.get("image"), str) and record["image"]
    }
    labeled_images = image_names if mode in ("box", "all") else [
        image for image in image_names if Path(image) in qa_images
    ]

    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as zf:
        # 问答标注
        if mode in ("qa", "all") and qa_records:
            jsonl_content = "\n".join(json.dumps(r, ensure_ascii=False) for r in qa_records) + "\n"
            zf.writestr(f"{safe_name}/{DEFAULT_JSONL_FILENAME}", jsonl_content)

        # 框选标注
        if mode in ("box", "all") and box_records:
            jsonl_content = "\n".join(json.dumps(r, ensure_ascii=False) for r in box_records) + "\n"
            zf.writestr(f"{safe_name}/标注结果_boxes.jsonl", jsonl_content)

        for path in output_files:
            try:
                zf.write(path, f"{safe_name}/{path.relative_to(_resolve_path(project.project_dir)).as_posix()}")
            except OSError as exc:
                logger.warning("写入导出输出失败，已跳过 %s: %s", path, exc)

        # 框选导出包含每份 XML 对应的原图。
        img_added = 0
        for img_name in sorted(labeled_images):
            try:
                zf.write(os.path.join(image_dir, img_name), f"{safe_name}/images/{img_name}")
            except OSError as exc:
                logger.warning("写入导出原图失败，已跳过 %s: %s", img_name, exc)
                continue
            img_added += 1

        # README
        lines = [
            f"图像标注导出包 — {project.name or '未命名项目'}",
            f"导出时间: {datetime.now(timezone.utc).isoformat()}",
            f"图片目录: {image_dir}",
            f"问答标注记录: {len(qa_records)} 条",
            f"框选标注记录: {len(box_records)} 条",
            f"导出原图: {img_added} 张",
            f"",
            f"文件结构:",
            f"  {safe_name}/",
        ]
        if mode in ("qa", "all") and qa_records:
            lines.append(f"    ├─ {DEFAULT_JSONL_FILENAME}  ({len(qa_records)} 条)")
        if mode in ("box", "all") and box_records:
            lines.append(f"    ├─ 标注结果_boxes.jsonl ({len(box_records)} 条)")
        if output_files:
            lines.extend(["    ├─ output/ （逐图 Pascal VOC XML）", "    ├─ images_out/ （带框和标签的预览）"])
        if img_added > 0:
            lines.append(f"    └─ images/              ({img_added} 张图片)")
        zf.writestr(f"{safe_name}/README.txt", "\n".join(lines) + "\n")

    return StreamingResponse(
        io.BytesIO(buf.getvalue()),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{download_name}_{ts}.zip"'}
    )


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="localhost", port=8080)
