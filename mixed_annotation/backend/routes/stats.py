"""全局统计路由。

混合标注界面左上角的汇总数字：只返回数量，不返回任何明细。
统计口径与磁盘一致性判定全部在 ``storage.annotation_summary`` 内完成，
路由层只做「无参数 → 服务层调用」的翻译，保持职责单一。
"""

from __future__ import annotations

from fastapi import APIRouter

from storage import annotation_summary

router = APIRouter(prefix="/api/stats", tags=["stats"])


@router.get("/annotation-summary")
def get_annotation_summary() -> dict:
    """返回全局标注统计。

    响应示例::

        {
          "projects": 3,      # 有已标注文档的项目数（按项目名去重）
          "documents": 42,    # 已标注文档数（spans 或 figures 至少一条）
          "knowledge": 1560,  # 实体（spans）条目总数
          "figures": 87,      # 图表（figures）条目总数（含图/表/公式）
          "formulas": 12,     # figures 中 kind == "formula" 的条目数
          "entries": 1647,    # 多模态知识总数 = knowledge + figures
          "file_tags": [      # 全局文件分类标签统计（按标签目录顺序）
            {
              "name": "机械装配",
              "documents": 12,  # 带该标签的文件数（不要求已标注）
              "knowledge": 100,
              "figures": 20,
              "formulas": 3,
              "entries": 120
            }
          ]
        }

    服务层全程只读、不加全局写锁，且跳过损坏 JSON，因此该接口不会因为
    单个坏文件失败，也不会阻塞上传/标注等写请求。
    """

    return annotation_summary()
