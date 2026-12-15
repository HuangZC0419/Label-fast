"""标注版 PDF（原始 PDF + 标注叠加）导出服务。

生成工作完全委托仓库根目录的 ``export_annotation_overlay_pdf.py``（CLI）：
该脚本依赖 MinerU OCR 缓存与 pymupdf 排版，不适合在 Web 进程内重复实现。
本模块只负责：

- 校验文件、源 PDF 与标注数据是否存在；
- 组装子进程命令、超时控制与失败摘要；
- 把产物与 OCR 缓存持久化到 ``DATA_DIR`` 下的固定目录，避免重复 OCR。

路由层只调用 :func:`generate_overlay_pdf` 并返回 FileResponse。
"""

from __future__ import annotations

import logging
import os
import re
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import config
from errors import BadRequestError, ServiceError
from storage import file_dir, get_file

logger = logging.getLogger(__name__)

# 产物与 OCR 缓存目录：位于 DATA_DIR 下，随运行期数据一起备份/迁移。
EXPORT_DIR = config.DATA_DIR / "overlay_exports"
CACHE_DIR = config.DATA_DIR / "overlay_cache"

# 导出脚本在仓库根（代码而非数据），通过 config.REPO_ROOT 定位。
_EXPORT_SCRIPT = config.REPO_ROOT / "export_annotation_overlay_pdf.py"

# 失败时回传给前端的脚本输出尾部长度，避免把整段 OCR 日志塞进 detail。
_ERROR_TAIL_CHARS = 500

# 同一输出文件的生成锁：同一文件被并发请求时串行执行，避免两个导出进程
# 同时写同一个 PDF。锁粒度只到输出路径，不同文件之间互不阻塞。
_LOCKS: dict[str, threading.Lock] = {}
_LOCKS_GUARD = threading.Lock()

# 与导出脚本 extract_standard_number 保持同一套规则，生成与脚本一致的文件名。
_INVALID_PATH_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_STANDARD_NUMBER_PATTERN = re.compile(
    r"((?:GB|GJB|HB|QJ|JJG|JJF)\s*[\/_\-T]*\s*\d[\d\.]*(?:\s*[\-—–]\s*\d{4})?)",
    re.IGNORECASE,
)


def _safe_filename(name: str, fallback: str = "未命名") -> str:
    """清理文件名中的非法路径字符，规则与导出脚本的 ``safe_filename`` 一致。"""

    cleaned = _INVALID_PATH_CHARS.sub("_", (name or "").strip()).strip(" .")
    return cleaned[:120] or fallback


def standard_number_from_name(name: str) -> str:
    """从显示名提取标准号（如 ``GB_T 33061.1-2016``）；无法识别时返回空串。"""

    if not name:
        return ""
    normalized = (
        name.replace("∕", "/").replace("－", "-").replace("—", "-").replace("–", "-")
    )
    match = _STANDARD_NUMBER_PATTERN.search(normalized)
    if not match:
        return ""
    return re.sub(r"\s+", " ", match.group(1).strip())


def overlay_pdf_path(meta: dict[str, Any]) -> Path:
    """计算标注版 PDF 的输出路径：``EXPORT_DIR / <标准号>_标注版.pdf``。

    标准号优先从 ``meta.name`` 提取（规则同导出脚本）；提取不到时退回
    显示名去扩展名后的清理结果，保证任何文件都有一个可用的下载名。
    """

    name = str(meta.get("name") or "")
    standard = standard_number_from_name(name) or _safe_filename(Path(name).stem)
    return EXPORT_DIR / f"{_safe_filename(standard)}_标注版.pdf"


def _lock_for(path: Path) -> threading.Lock:
    key = str(path)
    with _LOCKS_GUARD:
        lock = _LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _LOCKS[key] = lock
        return lock


def _build_failure_detail(stdout: str, stderr: str) -> str:
    """把子进程输出整理成可读的中文错误摘要（优先 stderr，截取尾部）。"""

    combined = "\n".join(
        part for part in ((stderr or "").strip(), (stdout or "").strip()) if part
    )
    # 脚本对 MinerU 不可达有固定报错文案，单独翻译成对用户更友好的提示。
    if "MinerU API 不可达" in combined or "请先启动服务" in combined:
        return "标注版 PDF 生成失败：OCR 服务不可用，请确认 MinerU 服务已启动"
    tail = re.sub(r"\s+", " ", combined[-_ERROR_TAIL_CHARS:]).strip()
    if tail:
        return f"标注版 PDF 生成失败：{tail}"
    return "标注版 PDF 生成失败：导出脚本未返回错误信息"


def generate_overlay_pdf(file_id: str) -> Path:
    """生成（必要时覆盖）标注版 PDF，返回产物路径。

    同步阻塞：首次无 OCR 缓存时脚本要调用 MinerU，耗时约 30-90 秒；调用方
    应在工作线程中执行（同步路由由 FastAPI 自动放入线程池），避免阻塞
    事件循环。

    异常约定：

    - ``NotFoundError``：file_id 不存在（由 ``get_file`` 抛出）；
    - ``BadRequestError``：缺少 source.pdf / annotations.json；
    - ``ServiceError(500)``：脚本超时、启动失败或返回非 0。
    """

    meta = get_file(file_id)
    directory = file_dir(meta)
    source_pdf = directory / "source.pdf"
    annotations_json = directory / "annotations.json"
    if not source_pdf.is_file() or not annotations_json.is_file():
        raise BadRequestError("该文件尚未完成转换/标注，无法生成标注版 PDF")

    try:
        EXPORT_DIR.mkdir(parents=True, exist_ok=True)
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ServiceError(
            500, "标注版 PDF 输出目录不可用，请检查数据目录权限"
        ) from exc

    out_pdf = overlay_pdf_path(meta)
    mineru_url = os.getenv("MINERU_API_URL", config.OVERLAY_MINERU_API_URL_DEFAULT)
    command = [
        sys.executable,
        str(_EXPORT_SCRIPT),
        "--file-dir",
        str(directory),
        "--output",
        str(out_pdf),
        "--cache-dir",
        str(CACHE_DIR),
        "--mineru-api",
        mineru_url,
        "--no-preview",
    ]

    logger.info("开始生成标注版 PDF：file_id=%s output=%s", file_id, out_pdf)
    with _lock_for(out_pdf):
        try:
            completed = subprocess.run(
                command,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=config.OVERLAY_EXPORT_TIMEOUT,
            )
        except subprocess.TimeoutExpired as exc:
            out_pdf.unlink(missing_ok=True)
            raise ServiceError(
                500,
                f"标注版 PDF 生成超时（{int(config.OVERLAY_EXPORT_TIMEOUT)} 秒），"
                "请稍后重试",
            ) from exc
        except OSError as exc:
            out_pdf.unlink(missing_ok=True)
            raise ServiceError(500, "标注版 PDF 生成失败：无法启动导出进程") from exc

        if completed.returncode != 0 or not out_pdf.is_file():
            # 脚本先复制再叠加，失败时输出可能是半成品，必须清掉避免被下载。
            out_pdf.unlink(missing_ok=True)
            detail = _build_failure_detail(
                completed.stdout or "", completed.stderr or ""
            )
            logger.warning(
                "标注版 PDF 生成失败：file_id=%s rc=%s detail=%s",
                file_id,
                completed.returncode,
                detail,
            )
            raise ServiceError(500, detail)

    logger.info("标注版 PDF 生成完成：file_id=%s output=%s", file_id, out_pdf)
    return out_pdf
