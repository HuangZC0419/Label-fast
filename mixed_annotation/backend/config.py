"""主应用运行配置。

所有可调参数集中在此处，避免业务代码中出现硬编码路径或端口。
"""

from __future__ import annotations

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = BASE_DIR.parent
# 仓库根目录 = mixed_annotation/backend 的上两级。仅用于定位本地凭据等
# 非运行数据文件，不参与任何业务路径解析。
REPO_ROOT = PROJECT_ROOT.parent

DATA_DIR = Path(
    os.getenv("BACKEND_DATA_DIR", str(BASE_DIR / "data"))
).expanduser().resolve()
PROJECTS_INDEX_PATH = DATA_DIR / "projects.json"
PROJECTS_DIR = DATA_DIR / "projects"

# 全局文件分类标签目录（跨所有项目共享）。文件结构与其它数据文件一致：
# ``{"tags": ["机械装配"]}``。目录文件缺失或损坏时读取回退到默认标签；
# 首次新增标签会把默认标签一并写入，避免丢失。
FILE_TAGS_PATH = DATA_DIR / "file_tags.json"
# 用元组避免被调用方就地修改；storage 读取时复制为列表。
DEFAULT_FILE_TAGS: tuple[str, ...] = ("机械装配",)

FRONTEND_DIST = Path(
    os.getenv("FRONTEND_DIST", str(PROJECT_ROOT / "frontend" / "dist"))
).expanduser().resolve()

OCR_WORKER_URL = os.getenv("OCR_WORKER_URL", "http://127.0.0.1:8870").rstrip("/")
OCR_POLL_INTERVAL = float(os.getenv("OCR_POLL_INTERVAL_SECONDS", "1"))
OCR_CONNECT_TIMEOUT = float(os.getenv("OCR_CONNECT_TIMEOUT_SECONDS", "10"))
OCR_STATUS_TIMEOUT = float(os.getenv("OCR_STATUS_TIMEOUT_SECONDS", "15"))
OCR_SUBMIT_TIMEOUT = float(os.getenv("OCR_SUBMIT_TIMEOUT_SECONDS", "120"))
OCR_DOWNLOAD_TIMEOUT = float(os.getenv("OCR_DOWNLOAD_TIMEOUT_SECONDS", "300"))
# 图表小图 OCR（标题预填）：单张小图通常 1–2 秒，这里给足模型首次加载余量。
OCR_REGION_TIMEOUT = float(os.getenv("OCR_REGION_TIMEOUT_SECONDS", "60"))
# 队列在提交前探测 Worker /health，超时必须足够短，避免拖住夜间串行队列。
OCR_HEALTH_TIMEOUT = float(os.getenv("OCR_HEALTH_TIMEOUT_SECONDS", "3"))
OCR_TASK_TIMEOUT = float(os.getenv("OCR_TASK_TIMEOUT_SECONDS", str(6 * 60 * 60)))
# 夜间串行队列的单文件超时：默认 1 小时，避免一个卡死任务占住队首整夜。
# 普通单文件转换仍使用上面的 OCR_TASK_TIMEOUT（6 小时）。
OCR_QUEUE_TASK_TIMEOUT = float(
    os.getenv("MIX_QUEUE_TASK_TIMEOUT_SECONDS", str(60 * 60))
)
OCR_MAX_CONSECUTIVE_POLL_ERRORS = int(
    os.getenv("OCR_MAX_CONSECUTIVE_POLL_ERRORS", "5")
)

MAX_UPLOAD_BYTES = int(os.getenv("MAX_UPLOAD_MB", "100")) * 1024 * 1024
MAX_MARKDOWN_BYTES = int(os.getenv("MAX_MARKDOWN_MB", "20")) * 1024 * 1024
# 前端离屏截图上传的 PNG 上限，防止单次标注请求占用过多内存/磁盘。
MAX_FIGURE_BYTES = int(os.getenv("MAX_FIGURE_MB", "20")) * 1024 * 1024
MAX_EXTRACTED_RESULT_BYTES = (
    int(os.getenv("MAX_EXTRACTED_RESULT_MB", "1024")) * 1024 * 1024
)
MAX_RESULT_ZIP_BYTES = int(os.getenv("MAX_RESULT_ZIP_MB", "1024")) * 1024 * 1024

DEFAULT_DPI = 200
MIN_DPI = 72
MAX_DPI = 600
DEFAULT_ENABLE_TABLE = True
DEFAULT_ENABLE_FORMULA = False

# 扩展名白名单：用于识别源类型和返回正确的 Content-Type。
ALLOWED_UPLOADS: dict[str, tuple[str, str]] = {
    ".pdf": ("pdf", "application/pdf"),
    ".png": ("image", "image/png"),
    ".jpg": ("image", "image/jpeg"),
    ".jpeg": ("image", "image/jpeg"),
}

# 原始文件写入时使用的统一文件名后缀（实际扩展名取自白名单）。
SOURCE_STEM = "source"

# 标注版 PDF 导出（原 PDF + 标注叠加）：委托仓库根目录的导出脚本执行。
# 首次无 OCR 缓存时脚本会调用 MinerU，单次请求超时默认 10 分钟。
OVERLAY_EXPORT_TIMEOUT = float(
    os.getenv("OVERLAY_EXPORT_TIMEOUT_SECONDS", "600")
)
# MinerU 默认地址；请求时仍优先读取环境变量 MINERU_API_URL，便于部署时覆盖。
OVERLAY_MINERU_API_URL_DEFAULT = "http://127.0.0.1:18000"


# ---------------------------------------------------------------------------
# AI 辅助标注（DeepSeek）
# ---------------------------------------------------------------------------
#
# 凭据来源优先级：环境变量 ``DEEPSEEK_API_KEY`` > 仓库根目录 ``API.txt`` 首行。
# API.txt 是纯本地凭据文件（已写入 .gitignore），因此路径由「backend 的上两级」
# 推导，而不是放在 DATA_DIR 下——它是配置而不是运行数据，备份/迁移数据目录时
# 不应该被一起搬走。
#
# 安全约束：key 只允许出现在 HTTP 请求头中。本模块不提供任何打印/格式化 key
# 的接口；``get_deepseek_api_key`` 只返回内存字符串，由调用方负责脱敏后再进
# 日志或异常 message。

API_KEY_FILE = Path(
    os.getenv("DEEPSEEK_API_KEY_FILE", str(REPO_ROOT / "API.txt"))
).expanduser().resolve()

DEEPSEEK_API_URL = os.getenv(
    "DEEPSEEK_API_URL", "https://api.deepseek.com/chat/completions"
)
DEEPSEEK_MODEL = os.getenv("DEEPSEEK_MODEL", "deepseek-chat")
# 单次 DeepSeek 请求超时（秒）；大文本整批复核可能需要几十秒。
DEEPSEEK_TIMEOUT = float(os.getenv("DEEPSEEK_TIMEOUT_SECONDS", "120"))
DEEPSEEK_CONNECT_TIMEOUT = float(
    os.getenv("DEEPSEEK_CONNECT_TIMEOUT_SECONDS", "10")
)
DEEPSEEK_TEMPERATURE = float(os.getenv("DEEPSEEK_TEMPERATURE", "0.1"))
DEEPSEEK_MAX_TOKENS = int(os.getenv("DEEPSEEK_MAX_TOKENS", "4000"))

# 单次请求文本上限，与 schemas.AiAnnotateInput 共用，避免两处各写一个数字。
AI_ANNOTATE_MAX_TEXT_CHARS = int(
    os.getenv("AI_ANNOTATE_MAX_TEXT_CHARS", "200000")
)
# 对外返回的建议条数上限（前端一次性预览，过多既慢也没人看）。
AI_ANNOTATE_MAX_SUGGESTIONS = int(
    os.getenv("AI_ANNOTATE_MAX_SUGGESTIONS", "120")
)
# 分批策略：单批字符总数 / 块数上限。串行调用，避免一次性超时。
AI_ANNOTATE_BATCH_MAX_CHARS = int(
    os.getenv("AI_ANNOTATE_BATCH_MAX_CHARS", "7000")
)
AI_ANNOTATE_BATCH_MAX_BLOCKS = int(
    os.getenv("AI_ANNOTATE_BATCH_MAX_BLOCKS", "25")
)
# 单批最多接受的模型建议条数（写进 prompt，也用于截断模型超额输出）。
AI_ANNOTATE_BATCH_MAX_SUGGESTIONS = 40
# 单个块送模型时的字符上限；超长段落截断，避免一块吃掉整批预算。
AI_ANNOTATE_BLOCK_MAX_CHARS = int(
    os.getenv("AI_ANNOTATE_BLOCK_MAX_CHARS", "2000")
)
# 同一章节合并后的逻辑块上限；章节过长时拆段，避免一次 quote 超出模型输出。
AI_ANNOTATE_SECTION_MAX_CHARS = int(
    os.getenv("AI_ANNOTATE_SECTION_MAX_CHARS", "3500")
)
# 建议片段（quote）长度下限/上限：太短的片段没有标注价值，太长会跨句。
AI_ANNOTATE_QUOTE_MIN_CHARS = 5
# 独立短块不送模型：没有章节上下文时，碎片化短句标出来反而干扰人工。
AI_ANNOTATE_MIN_CANDIDATE_CHARS = 5
AI_ANNOTATE_QUOTE_MAX_CHARS = 3000
# 章节级建议必须覆盖整节主体，避免只标出半句话/半段；宁可少标也不输出残缺结果。
AI_ANNOTATE_GROUP_MIN_COVERAGE = 0.55
AI_ANNOTATE_GROUP_MIN_CHARS = 20
# few-shot 示例：每个标签最多取几条、每条截断多少字。
AI_ANNOTATE_FEWSHOT_MAX_PER_LABEL = 3
AI_ANNOTATE_FEWSHOT_MAX_CHARS = 400
# 收集示例时最多扫描多少个已标注文件（避免大项目把请求拖成分钟级）。
AI_ANNOTATE_FEWSHOT_MAX_FILES = int(
    os.getenv("AI_ANNOTATE_FEWSHOT_MAX_FILES", "200")
)


def read_api_key_file() -> str:
    """读取 ``API.txt`` 首行（只读一行并 strip）。

    任何 IO / 编码 / 权限问题都按「未配置」处理并返回空串：读取本地凭据失败
    不应该让整个请求 500，上层会据此返回 503 中文提示。
    """

    try:
        # utf-8-sig：兼容 Windows 记事本保存时可能写入的 BOM。
        with API_KEY_FILE.open("r", encoding="utf-8-sig") as handle:
            line = handle.readline()
    except (OSError, UnicodeError):
        return ""
    return line.strip()


def get_deepseek_api_key() -> str:
    """返回 DeepSeek API Key：环境变量优先，其次仓库根目录 API.txt 首行。

    每次调用都重新读取（而不是模块加载时缓存一次），这样运行期替换凭据
    不需要重启服务，测试也能安全地把读取源指到临时文件。
    """

    env_value = os.getenv("DEEPSEEK_API_KEY", "").strip()
    if env_value:
        return env_value
    return read_api_key_file()
