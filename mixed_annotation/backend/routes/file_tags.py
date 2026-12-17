"""全局文件分类标签路由。

标签目录跨所有项目共享，文件侧只保存标签名列表（``meta.json`` 的
``file_tags``）。路由层只做「请求 → 服务层调用」的翻译，校验、去重、
引用计数与写入全部在 ``storage`` 内完成。
"""

from __future__ import annotations

from fastapi import APIRouter, status

from schemas import FileTagCreate, FileTagsUpdate
from storage import (
    add_file_tag,
    delete_file_tag,
    list_file_tags,
    set_file_tags,
)

router = APIRouter(prefix="/api", tags=["file-tags"])


@router.get("/file-tags")
def get_file_tags() -> dict:
    """返回全局标签目录 ``{"tags": [...]}``（缺失/损坏回退默认标签）。"""

    return {"tags": list_file_tags()}


@router.post("/file-tags", status_code=status.HTTP_201_CREATED)
def post_file_tag(payload: FileTagCreate) -> dict:
    """新增标签；重名 409，名称为空/超长 400。返回最新完整目录。"""

    return {"tags": add_file_tag(payload.name)}


@router.delete("/file-tags/{name:path}")
def remove_file_tag(name: str) -> dict:
    """删除未被使用的标签；不存在 404，仍被文件使用 409。

    ``:path`` 允许标签名包含 ``/`` 等路径分隔符（前端需按 URL 编码提交）。
    """

    return {"tags": delete_file_tag(name)}


@router.patch("/files/{file_id}/file-tags")
def patch_file_tags(file_id: str, payload: FileTagsUpdate) -> dict:
    """覆盖文件的全局标签（去重、保序）；未知标签 400，文件不存在 404。"""

    return {"file_tags": set_file_tags(file_id, payload.tags)}
