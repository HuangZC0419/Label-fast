"""AI 辅助标注路由。

只做「请求体校验 → 服务层调用」的翻译，业务逻辑全部在
``services.ai_annotate_service``（与 labels/stats 路由保持同一风格）。
"""

from __future__ import annotations

from fastapi import APIRouter

from schemas import AiAnnotateInput
from services.ai_annotate_service import annotate_file

router = APIRouter(prefix="/api/files", tags=["ai"])


@router.post("/{file_id}/ai-annotate")
async def ai_annotate(file_id: str, payload: AiAnnotateInput) -> dict:
    """分析前端当前 canonical text，返回可写入 span 的建议区间。

    响应示例::

        {
          "suggestions": [
            {"start": 123, "end": 141,
             "text": "每组有效试样应不少于5个。",
             "label": "试验要求", "blockId": "b0077"}
          ],
          "stats": {"labels": 10, "blocks": 117, "batches": 1,
                    "raw": 12, "accepted": 10, "skipped_overlap": 2},
          "elapsed_ms": 12345,
          "model": "deepseek-chat"
        }

    该接口是**只读**的：不写 annotations.json，也不改任何文件；
    建议由前端预览、用户确认后再走既有的标注保存接口。
    """

    return await annotate_file(file_id, payload.text)
