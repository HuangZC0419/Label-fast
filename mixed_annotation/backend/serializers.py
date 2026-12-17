"""API 输出裁剪，避免把内部并发令牌暴露给客户端。"""

from __future__ import annotations

from typing import Any

_INTERNAL_FILE_FIELDS = {
    "conversion_token",
    # 文件目录名是内部实现，API 始终以 file_id 标识文件。
    "dir_name",
    "queue_seq",
    "queue_retry_count",
}


def serialize_file(meta: dict[str, Any]) -> dict[str, Any]:
    result = {
        key: value
        for key, value in meta.items()
        if key not in _INTERNAL_FILE_FIELDS
    }
    # 全局文件分类标签：旧 meta.json 没有该字段，对外统一表现为 []；
    # 非列表/非字符串的脏数据直接过滤，避免前端拿到不可预期的类型。
    raw_tags = result.get("file_tags")
    result["file_tags"] = (
        [item for item in raw_tags if isinstance(item, str)]
        if isinstance(raw_tags, list)
        else []
    )
    return result


def serialize_annotation(record: dict[str, Any]) -> dict[str, Any]:
    return {
        "text": record.get("text", ""),
        "spans": record.get("spans", []),
        "relations": record.get("relations", []),
        "paragraphs": record.get("paragraphs", []),
        "figures": record.get("figures", []),
        "updated_at": record.get("updated_at", ""),
    }
