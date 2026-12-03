"""AI 辅助标注服务（DeepSeek）。

职责边界
--------
本模块只做「取数据 → 组 prompt → 调模型 → 校验并回填偏移」四件事：

- **不写任何文件**：建议只作为响应返回，是否落库由用户在界面上确认后走既有的
  标注保存接口，因此 AI 失败永远不会污染 ``annotations.json``；
- **不碰路由/存储细节**：数据读取全部通过 ``storage`` 的公开函数完成，
  文件系统路径只经由 ``storage.blocks_path`` 解析。

为什么要分批
------------
一次把整篇国标塞给模型有三个问题：上下文超限、单次超时、以及一旦 JSON 解析
失败全部作废。这里按「单批 ≤7000 字符、≤25 块」串行调用，整体最多产出 120 条
建议，单批最多 40 条。串行而非并发是刻意选择：DeepSeek 对并发有速率限制，
串行让「部分成功」的语义简单——先成功的批次结果保留，后续批次失败不影响已
经拿到的建议。

偏移可信度
----------
模型只能看到块的纯文本，回填的 ``start/end`` 一律由服务端在请求文本里重新定位
得到，绝不采用模型给出的任何数字。定位失败的片段直接丢弃（宁可少标，不可错标）：
块文本与 canonical text 可能因为公式、表格分隔符、换行折叠而不完全一致。

凭据安全
--------
API Key 只出现在 HTTP 请求头里；异常与日志一律先经过 ``_redact`` 脱敏，
错误提示对外只暴露状态与可公开的错误原因。
"""

from __future__ import annotations

import json
import logging
import re
import time
from typing import Any, Iterable, Sequence

import httpx

import storage
from config import (
    AI_ANNOTATE_BATCH_MAX_BLOCKS,
    AI_ANNOTATE_BATCH_MAX_CHARS,
    AI_ANNOTATE_BATCH_MAX_SUGGESTIONS,
    AI_ANNOTATE_BLOCK_MAX_CHARS,
    AI_ANNOTATE_FEWSHOT_MAX_CHARS,
    AI_ANNOTATE_FEWSHOT_MAX_FILES,
    AI_ANNOTATE_FEWSHOT_MAX_PER_LABEL,
    AI_ANNOTATE_GROUP_MIN_CHARS,
    AI_ANNOTATE_GROUP_MIN_COVERAGE,
    AI_ANNOTATE_MAX_SUGGESTIONS,
    AI_ANNOTATE_MIN_CANDIDATE_CHARS,
    AI_ANNOTATE_QUOTE_MAX_CHARS,
    AI_ANNOTATE_SECTION_MAX_CHARS,
    AI_ANNOTATE_QUOTE_MIN_CHARS,
    DEEPSEEK_API_URL,
    DEEPSEEK_CONNECT_TIMEOUT,
    DEEPSEEK_MAX_TOKENS,
    DEEPSEEK_MODEL,
    DEEPSEEK_TEMPERATURE,
    DEEPSEEK_TIMEOUT,
    get_deepseek_api_key,
)
from errors import BadRequestError, ServiceError

logger = logging.getLogger(__name__)

# 允许送模型的块类型：正文、列表、引用。
# 标题/图片/表格/代码块刻意排除：
# - heading 多是章节名，属于 prompt 里明确要求「不要标」的内容；
# - image 没有可标文本；
# - html 基本是表格（或复杂排版），表格内容不属于知识正文，且与 canonical text
#   的分隔符差异大，偏移极易定位失败；
# - code 基本只出现在附录示例里。
# 需要放开某类块时只改这一处即可，服务层其余逻辑与块类型无关。
_ANNOTATABLE_BLOCK_TYPES = frozenset(
    {"paragraph", "list", "quote", "blockquote"}
)

# 列表项：a）/b)、1）/2)、（1）等。国标正文由 MinerU 拆成一行一块，
# 但人工标注通常把「引导句 + 整个列表」视为一条知识，因此送模型前先合并。
_LIST_ITEM_RE = re.compile(r"^\s*[（(]?(?:[a-zA-Z]|[0-9]{1,2})[）).、]\s*")
_LIST_CUE_RE = re.compile(r"(?:如下|下列|包括|以下)[^。；;]*[：:]\s*$")
# 一级章节标题：1–9 单数字 + 空格（5 试验原则）；附录 A。
_TOP_CHAPTER_RE = re.compile(r"^\s*(\d)(?![.\d])\s*\S")
_APPENDIX_RE = re.compile(r"^\s*附\s*录\s*([A-Z])")


def _top_chapter_key(text: str) -> str:
    """从一级标题提取章节号；普通小节（5.1 / 31 水和试剂）不改变章节。"""

    normalized = str(text or "").strip()
    appendix = _APPENDIX_RE.match(normalized)
    if appendix:
        return f"附录{appendix.group(1)}"
    chapter = _TOP_CHAPTER_RE.match(normalized)
    if chapter:
        return f"第{chapter.group(1)}章"
    return ""

# 中文引号/括号包裹的片段：模型有时会把整句再包一层引号，导致逐字匹配失败。
_QUOTE_WRAPPERS = (
    ("“", "”"),
    ("‘", "’"),
    ("「", "」"),
    ('"', '"'),
    ("'", "'"),
    ("《", "》"),
)

_WHITESPACE_RE = re.compile(r"\s+")


class _ResponseFormatError(RuntimeError):
    """模型返回内容两次都无法解析为约定 JSON（内部异常，对外收敛为 502）。"""


# ---------------------------------------------------------------------------
# 通用小工具
# ---------------------------------------------------------------------------


def _redact(message: str, secret: str) -> str:
    """把消息里可能出现的凭据替换掉；``secret`` 为空时原样返回。"""

    text = str(message or "")
    if secret:
        text = text.replace(secret, "***")
    return text


def _clean_labels(raw: Any) -> list[str]:
    """把项目字典里的标签收敛为「去空白、去重、保序」的字符串列表。"""

    if not isinstance(raw, (list, tuple)):
        return []
    result: list[str] = []
    seen: set[str] = set()
    for item in raw:
        label = (item if isinstance(item, str) else str(item or "")).strip()
        if not label or label in seen:
            continue
        seen.add(label)
        result.append(label)
    return result


def _shorten(text: str, limit: int) -> str:
    """把示例文本压成单行并截断，避免 few-shot 吃掉 prompt 预算。"""

    compact = _WHITESPACE_RE.sub(" ", str(text or "")).strip()
    if len(compact) <= limit:
        return compact
    return compact[:limit].rstrip()


def _read_json_soft(path) -> Any:
    """容错的只读 JSON：任何失败都返回 None，由调用方决定错误语义。"""

    try:
        with path.open("r", encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError, UnicodeError):
        return None


# ---------------------------------------------------------------------------
# 数据读取
# ---------------------------------------------------------------------------


def _load_blocks(file_meta: dict[str, Any]) -> list[dict[str, Any]]:
    """读取 blocks.json；缺失或格式不对按 400 处理（客户端需要先完成转换）。"""

    path = storage.blocks_path(file_meta)
    if not path.is_file():
        raise BadRequestError(
            "该文件还没有分块数据，请先完成转换并打开一次正文后再使用 AI 辅助标注"
        )
    data = _read_json_soft(path)
    if not isinstance(data, dict) or not isinstance(data.get("blocks"), list):
        raise BadRequestError("该文件的分块数据格式不正确，请重新转换后再试")
    return [item for item in data["blocks"] if isinstance(item, dict)]


_SKIP_SECTION_TITLES = ("前言", "前 言", "目次", "引言", "封面", "参考文献")


def _candidate_blocks(blocks: Iterable[dict[str, Any]]) -> list[dict[str, str]]:
    """筛选可标注块并截断：返回 ``[{"id":..., "text":...}]``（顺序不变）。

    截断必须发生在「送模型」这一步，校验 quote 时也以同一份截断文本为准：
    模型没看到的尾部内容不可能有可信的 quote，放行只会引入错标风险。
    前言/目次/引言里的修订说明不属于「实际性内容」，在送模型前直接排除。
    """

    result: list[dict[str, Any]] = []
    filtered: list[dict[str, Any]] = []
    chapter_key = ""
    has_chapters = any(
        str(block.get("type") or "") == "heading"
        and _top_chapter_key(str(block.get("text") or ""))
        for block in blocks
    )
    for position, block in enumerate(blocks):
        block_type = str(block.get("type") or "")
        block_text = block.get("text")
        block_text = block_text.strip() if isinstance(block_text, str) else ""
        block_id = str(block.get("id") or "").strip()
        section = str(block.get("sectionTitle") or "").strip()
        # 一级标题只用来标记后面的内容属于哪一章，本身不送模型；
        # 但章节级合并时把节内标题也保留在逻辑块里，保证 quote 能跨小节连续命中。
        if block_type == "heading":
            detected = _top_chapter_key(block_text)
            if detected:
                chapter_key = detected
            if has_chapters and chapter_key and block_text:
                filtered.append(
                    {
                        "id": block_id,
                        "text": block_text,
                        "section": section,
                        "section_key": section,
                        "chapter_key": chapter_key,
                        "heading": True,
                        "order": (
                            block["index"]
                            if isinstance(block.get("index"), int)
                            else position
                        ),
                    }
                )
            continue
        # 有章节结构时，第一章之前的封面/发布信息不属于正文知识。
        if has_chapters and not chapter_key:
            continue
        block_id = str(block.get("id") or "").strip()
        if not block_id:
            continue
        if block_type not in _ANNOTATABLE_BLOCK_TYPES:
            continue
        if any(title in section for title in _SKIP_SECTION_TITLES):
            continue
        text = block_text
        if len(text) < max(
            AI_ANNOTATE_QUOTE_MIN_CHARS, AI_ANNOTATE_MIN_CANDIDATE_CHARS
        ):
            continue
        if len(text) > AI_ANNOTATE_BLOCK_MAX_CHARS:
            text = text[:AI_ANNOTATE_BLOCK_MAX_CHARS].rstrip()
        filtered.append(
            {
                "id": block_id,
                "text": text,
                "section": section,
                "section_key": str(block.get("sectionId") or "").strip()
                or section,
                "chapter_key": chapter_key,
                "order": (
                    block["index"]
                    if isinstance(block.get("index"), int)
                    else position
                ),
            }
        )

    # 有章节元数据时按章节合并：人工标注通常把「5 试验原则」这一整节
    # 作为一个知识条目，而不是把节内每段/每条拆成多个标签。
    # 章节过长（> AI_ANNOTATE_SECTION_MAX_CHARS）才按顺序拆成多个逻辑块。
    index = 0
    while index < len(filtered):
        block = filtered[index]
        group_key = str(
            block.get("chapter_key") or block.get("section_key") or ""
        )
        if not group_key:
            result.append({"id": block["id"], "text": block["text"]})
            index += 1
            continue
        end = index
        group_chars = len(block["text"])
        while (
            end + 1 < len(filtered)
            and str(
                filtered[end + 1].get("chapter_key")
                or filtered[end + 1].get("section_key")
                or ""
            )
            == group_key
            and int(filtered[end + 1].get("order") or 0)
            == int(filtered[end].get("order") or 0) + 1
            and group_chars + len(filtered[end + 1]["text"])
            <= AI_ANNOTATE_SECTION_MAX_CHARS
        ):
            end += 1
            group_chars += len(filtered[end]["text"])
        # 只包含章节标题、下面没有正文的分组不送模型（避免把标题当知识）。
        if not any(
            not filtered[position].get("heading")
            for position in range(index, end + 1)
        ):
            index = end + 1
            continue
        result.append(
            {
                "id": block["id"],
                "text": "\n".join(
                    filtered[position]["text"]
                    for position in range(index, end + 1)
                ),
                "grouped": end > index,
            }
        )
        index = end + 1

    # 没有章节元数据（旧 blocks / 测试夹具）时保留列表级别的合并规则。
    while index < len(filtered):
        block = filtered[index]
        if not _LIST_ITEM_RE.match(block["text"]):
            result.append({"id": block["id"], "text": block["text"]})
            index += 1
            continue

        group_start = index
        if (
            index > 0
            and result
            and result[-1]["id"] == filtered[index - 1]["id"]
            and _LIST_CUE_RE.search(filtered[index - 1]["text"])
        ):
            result.pop()
            group_start = index - 1

        end = index
        while (
            end + 1 < len(filtered)
            and _LIST_ITEM_RE.match(filtered[end + 1]["text"])
        ):
            end += 1

        result.append(
            {
                "id": filtered[group_start]["id"],
                "text": "\n".join(
                    filtered[position]["text"]
                    for position in range(group_start, end + 1)
                ),
                "grouped": end > group_start,
            }
        )
        index = end + 1

    return result


def _span_text(span: dict[str, Any], document_text: str) -> str:
    """取一条历史 span 的原文：优先 ``span.text``，缺失时按偏移从正文截取。"""

    text = span.get("text")
    if isinstance(text, str) and text.strip():
        return text
    try:
        start = int(span.get("start"))
        end = int(span.get("end"))
    except (TypeError, ValueError):
        return ""
    if 0 <= start < end <= len(document_text):
        return document_text[start:end]
    return ""


def collect_examples(
    labels: Sequence[str], exclude_file_id: str = ""
) -> dict[str, list[str]]:
    """扫描全库已有标注，按当前项目的标签名收集 few-shot 示例。

    - 只认「标签名完全一致」的实体标注（``spans[].label``），段落标签不参与：
      两者颗粒度不同，混进来会把模型带偏到「按段落」而不是「按片段」；
    - 每个标签最多 ``AI_ANNOTATE_FEWSHOT_MAX_PER_LABEL`` 条互不相同的文本，
      单条截断到 ``AI_ANNOTATE_FEWSHOT_MAX_CHARS`` 字，体现人工标注的颗粒度；
    - 扫描文件数有上限，收集齐了提前结束：示例只占 prompt 的一小部分预算，
      不能为了它把请求拖到分钟级；跨库读取失败也只降级为「无示例」。
    """

    wanted = list(dict.fromkeys(label for label in labels if label))
    if not wanted:
        return {}
    pending = set(wanted)
    examples: dict[str, list[str]] = {label: [] for label in wanted}
    seen: dict[str, set[str]] = {label: set() for label in wanted}
    scanned = 0

    try:
        projects = storage.list_projects()
    except Exception:  # noqa: BLE001 - 示例收集绝不能让主流程 500
        logger.warning("AI 辅助标注：读取项目列表失败，跳过示例收集", exc_info=True)
        return {}

    for project in projects:
        if not pending:
            break
        project_id = str(project.get("id") or "")
        if not project_id:
            continue
        try:
            metas = storage.list_files(project_id)
        except Exception:  # noqa: BLE001 - 单个项目损坏不影响其它项目
            logger.warning("AI 辅助标注：读取项目文件列表失败：%s", project_id)
            continue
        for meta in metas:
            if scanned >= AI_ANNOTATE_FEWSHOT_MAX_FILES or not pending:
                break
            if not isinstance(meta, dict) or not storage.has_annotations_for(meta):
                continue
            file_id = str(meta.get("id") or "")
            if not file_id or file_id == exclude_file_id:
                continue
            scanned += 1
            try:
                data = storage.load_annotations(file_id)
            except Exception:  # noqa: BLE001 - 坏标注文件按跳过处理
                logger.warning("AI 辅助标注：读取标注失败，跳过：%s", file_id)
                continue
            raw_text = data.get("text")
            document_text = raw_text if isinstance(raw_text, str) else ""
            for span in data.get("spans") or []:
                if not isinstance(span, dict):
                    continue
                label = str(span.get("label") or "").strip()
                if label not in pending:
                    continue
                sample = _shorten(
                    _span_text(span, document_text), AI_ANNOTATE_FEWSHOT_MAX_CHARS
                )
                if len(sample) < AI_ANNOTATE_QUOTE_MIN_CHARS or sample in seen[label]:
                    continue
                seen[label].add(sample)
                examples[label].append(sample)
                if len(examples[label]) >= AI_ANNOTATE_FEWSHOT_MAX_PER_LABEL:
                    pending.discard(label)

    return {label: samples for label, samples in examples.items() if samples}


def _existing_spans(file_id: str) -> list[tuple[int, int]]:
    """读已有实体标注区间用于重叠过滤；读不到就当作「没有标注」。"""

    try:
        data = storage.load_annotations(file_id)
    except Exception:  # noqa: BLE001 - 重叠信息属于增强项，读失败不阻断 AI 标注
        logger.warning("AI 辅助标注：读取已有标注失败，按无标注处理：%s", file_id)
        return []
    ranges: list[tuple[int, int]] = []
    for span in data.get("spans") or []:
        if not isinstance(span, dict):
            continue
        try:
            start = int(span.get("start"))
            end = int(span.get("end"))
        except (TypeError, ValueError):
            continue
        if 0 <= start < end:
            ranges.append((start, end))
    return ranges


# ---------------------------------------------------------------------------
# Prompt
# ---------------------------------------------------------------------------

SYSTEM_PROMPT = (
    "你是一名严谨的国标/技术文档标注助手，服务于机械、材料、工艺类技术文件的人工标注流程。\n"
    "你的任务是：从给定文档分块中找出「实际性」内容，作为实体标注的候选片段。\n"
    "本任务重精度、不重召回：只有能把整个 section 完整、明确地归为某个标签时才输出；"
    "只覆盖半句话、半段、残缺表格或标签不确定时，宁可不标，也不要猜。\n"
    "判定标准：\n"
    "1. 只标有实质信息的内容：具体数值、参数、指标、公差、材料牌号、"
    "试验条件、操作步骤、判定规则、强制性要求（含“应”“不应”“不得”“必须”等）。\n"
    "2. 不要标：标题、目录、前言、修订说明（“第X章增加了…/删除了…/将…改为…/与上一版相比”）、"
    "参考文献、页码与图表编号、纯过渡句；如果标签列表里没有“适用范围/范围”类标签，"
    "也不要标注“本标准规定了…”这类范围概述句。\n"
    "3. quote 必须是该分块文本中逐字连续的子串，长度 "
    f"{AI_ANNOTATE_QUOTE_MIN_CHARS}–{AI_ANNOTATE_QUOTE_MAX_CHARS} 字；"
    "优先完整的句子或完整条目，不得跨分块、不得改写、不得省略、不得自行补字。\n"
    "4. label 必须严格取自用户给出的标签列表；无法确定对应哪个标签时宁可不标。\n"
    "5. 同一分块可以有多个片段，但不要为同一句话重复输出。\n"
    "6. 同一章节/小节（section）下的连续正文、列表属于一条知识：把节内所有段落、"
    "a)/b)/1) 列表项连成一条整体 quote，覆盖整个 section 主体，不要按段落、句子或列表项拆成多条。\n"
    "7. 不要标注表格内容（Markdown 中的 HTML 表格、表头、数据行）；表格不参与知识标注。\n"
    "8. 输出前自检：quote 必须覆盖该 section 的完整主体；如果只能截到局部，返回空数组。\n"
    "9. 只输出严格 JSON，不要 Markdown 代码块、不要任何解释文字，格式为："
    '{"annotations":[{"blockId":"b0001","quote":"原文片段","label":"标签名"}]}'
)


def _build_messages(
    labels: Sequence[str],
    examples: dict[str, list[str]],
    batch: Sequence[dict[str, str]],
) -> list[dict[str, str]]:
    """组装 system + user 两条消息。

    示例放在「待标注分块」之前：先让模型看到人工颗粒度，再看正文，实测比反过来
    更稳定（模型不会把示例的措辞当成正文内容）。
    """

    parts: list[str] = []

    label_lines = ["【可用标签】（label 只能取下列值之一，逐字一致）"]
    label_lines.extend(f"- {label}" for label in labels)
    parts.append("\n".join(label_lines))

    if examples:
        example_lines = ["【已有人工标注示例】（仅用于对齐标注颗粒度，不要照抄）"]
        for label, samples in examples.items():
            for sample in samples:
                example_lines.append(f"标签「{label}」：{sample}")
        parts.append("\n".join(example_lines))

    block_lines = ["【待标注分块】（blockId 必须原样回填，不要修改或自造）"]
    for block in batch:
        block_lines.append(f"[{block['id']}]\n{block['text']}")
    parts.append("\n\n".join(block_lines))

    parts.append(
        "【输出要求】\n"
        f"1. 本批最多输出 {AI_ANNOTATE_BATCH_MAX_SUGGESTIONS} 条，按在正文中出现的顺序排列；\n"
        "2. quote 必须是上面某个分块里逐字连续的原文片段；\n"
        "3. 没有符合条件的内容时返回 {\"annotations\": []}；\n"
        "4. 只输出 JSON 对象本身。"
    )

    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": "\n\n".join(parts)},
    ]


def _batch_blocks(blocks: Sequence[dict[str, str]]) -> list[list[dict[str, str]]]:
    """按「字符总数 ≤ 7000、块数 ≤ 25」切批；顺序与原文一致。"""

    batches: list[list[dict[str, str]]] = []
    current: list[dict[str, str]] = []
    current_chars = 0
    for block in blocks:
        size = len(block["text"])
        if current and (
            current_chars + size > AI_ANNOTATE_BATCH_MAX_CHARS
            or len(current) >= AI_ANNOTATE_BATCH_MAX_BLOCKS
        ):
            batches.append(current)
            current = []
            current_chars = 0
        current.append(block)
        current_chars += size
    if current:
        batches.append(current)
    return batches


# ---------------------------------------------------------------------------
# DeepSeek 调用
# ---------------------------------------------------------------------------


def _new_async_client() -> httpx.AsyncClient:
    """创建 HTTP 客户端。

    独立成函数是为了测试能注入 ``httpx.MockTransport``，无需真实网络；
    ``trust_env=False`` 与其他上游客户端一致：不允许系统代理影响内网/直连行为。
    """

    timeout = httpx.Timeout(
        DEEPSEEK_TIMEOUT,
        connect=min(DEEPSEEK_CONNECT_TIMEOUT, DEEPSEEK_TIMEOUT),
        write=DEEPSEEK_TIMEOUT,
        pool=DEEPSEEK_CONNECT_TIMEOUT,
    )
    return httpx.AsyncClient(timeout=timeout, trust_env=False)


def _response_detail(response: httpx.Response) -> str:
    """从错误响应里取一段可公开的说明（截断 200 字，不含请求头）。"""

    try:
        payload = response.json()
    except ValueError:
        payload = None
    if isinstance(payload, dict):
        error = payload.get("error")
        if isinstance(error, dict):
            message = str(error.get("message") or "").strip()
            if message:
                return message[:200]
        detail = payload.get("detail") or payload.get("message")
        if isinstance(detail, str) and detail.strip():
            return detail.strip()[:200]
    text = (response.text or "").strip()
    if text:
        return text[:200]
    return str(response.reason_phrase or "")


async def _post(
    client: httpx.AsyncClient,
    payload: dict[str, Any],
    headers: dict[str, str],
) -> httpx.Response:
    """发送一次 chat/completions 请求，把网络层异常归一化为 502/504。"""

    try:
        return await client.post(DEEPSEEK_API_URL, json=payload, headers=headers)
    except httpx.TimeoutException:
        # 不把 exc 拼进 detail：超时信息里带 URL，没必要外泄；日志也只记类型。
        logger.warning("DeepSeek 调用超时（%s 秒）", DEEPSEEK_TIMEOUT)
        raise ServiceError(
            504, "DeepSeek 调用超时，请稍后重试或先减少待标注文本长度"
        ) from None
    except (httpx.HTTPError, httpx.InvalidURL, OSError) as exc:
        logger.warning("DeepSeek 请求失败：%s", type(exc).__name__)
        raise ServiceError(
            502,
            "无法连接 DeepSeek 服务，请检查网络或 DEEPSEEK_API_URL 配置",
        ) from None


async def _call_chat(
    client: httpx.AsyncClient,
    api_key: str,
    messages: list[dict[str, str]],
) -> str:
    """调用 DeepSeek，返回 ``choices[0].message.content`` 原文。"""

    payload: dict[str, Any] = {
        "model": DEEPSEEK_MODEL,
        "messages": messages,
        "temperature": DEEPSEEK_TEMPERATURE,
        "max_tokens": DEEPSEEK_MAX_TOKENS,
        "response_format": {"type": "json_object"},
        "stream": False,
    }
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }

    response = await _post(client, payload, headers)
    if response.status_code == 400 and "response_format" in payload:
        # 部分兼容端点不认 response_format；去掉后重试一次——prompt 本身已经
        # 要求严格 JSON，解析层同样能容忍代码围栏。
        logger.info("DeepSeek 拒绝 response_format，降级重试一次")
        payload.pop("response_format", None)
        response = await _post(client, payload, headers)

    if response.status_code >= 400:
        detail = _redact(_response_detail(response), api_key)
        raise ServiceError(
            502, f"DeepSeek 调用失败（HTTP {response.status_code}）：{detail}"
        )

    try:
        body = response.json()
    except ValueError:
        raise ServiceError(502, "DeepSeek 返回了非 JSON 响应") from None
    try:
        content = body["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        raise ServiceError(502, "DeepSeek 响应格式不正确（缺少 choices/message）") from None
    if not isinstance(content, str):
        raise ServiceError(502, "DeepSeek 响应内容不是文本")
    return content


def _strip_code_fence(text: str) -> str:
    """取出第一个 ``` 代码块的内容（可带 language 标记，也可夹在解释文字中间）。"""

    start = text.find("```")
    if start < 0:
        return text
    rest = text[start + 3 :]
    newline = rest.find("\n")
    if newline < 0:
        return text
    body = rest[newline + 1 :]
    end = body.find("```")
    if end >= 0:
        body = body[:end]
    return body.strip()


def _parse_annotations(content: str) -> list[dict[str, Any]]:
    """解析模型输出：容忍 ```json 围栏、前后解释文字、裸数组。

    失败抛 ``ValueError``，由 ``_fetch_batch`` 决定是否重试。
    """

    text = (content or "").strip()
    if "```" in text:
        text = _strip_code_fence(text)
    if not text.startswith("{") and not text.startswith("["):
        match = re.search(r"[\[{]", text)
        if match is None:
            raise ValueError("响应中没有 JSON")
        text = text[match.start():]

    data = json.loads(text)
    if isinstance(data, dict):
        items = data.get("annotations")
    elif isinstance(data, list):
        items = data
    else:
        raise ValueError("响应不是对象或数组")
    if not isinstance(items, list):
        raise ValueError("annotations 不是数组")
    # 单条脏数据不应该让整批作废，这里只做类型收敛。
    return [item for item in items if isinstance(item, dict)]


async def _fetch_batch(
    client: httpx.AsyncClient,
    api_key: str,
    messages: list[dict[str, str]],
) -> list[dict[str, Any]]:
    """拉取并解析一批建议；JSON 解析失败时对同一批重试一次。"""

    for attempt in (1, 2):
        content = await _call_chat(client, api_key, messages)
        try:
            return _parse_annotations(content)
        except ValueError:
            logger.warning(
                "DeepSeek 返回内容无法解析为 JSON（第 %s 次尝试，长度 %s）",
                attempt,
                len(content or ""),
            )
    raise _ResponseFormatError("模型输出无法解析为约定 JSON")


# ---------------------------------------------------------------------------
# 偏移回填
# ---------------------------------------------------------------------------


def _tolerant_pattern(quote: str) -> re.Pattern[str] | None:
    """构造「忽略空白差异」的匹配模式。

    canonical text 由渲染后的 DOM 测得，块纯文本经过 Markdown 清洗，两者在
    换行、表格分隔、列表缩进上常有差异。这里允许片段中任意两个非空白字符
    之间出现任意空白（含零个），既保留逐字语义，又能跨过这类空白抖动。
    """

    chars = [char for char in quote if not char.isspace()]
    if not chars:
        return None
    body = r"\s*".join(re.escape(char) for char in chars)
    return re.compile(r"\s*" + body)


def find_quote(
    text: str,
    quote: str,
    cursor: dict[str, int] | None = None,
) -> tuple[int, int] | None:
    """在 ``text`` 中定位 ``quote``，返回 ``(start, end)`` 或 ``None``。

    先精确匹配，失败再按空白归一化匹配。``cursor`` 记录每个片段上次命中的
    结束位置：同一句话在文中出现多次时，按出现顺序依次取用，避免所有建议
    都堆在同一处（重复的会被重叠过滤掉，这里只是让分配更符合直觉）。
    """

    if not quote or not text:
        return None
    offset = (cursor or {}).get(quote, 0)

    def _record(start: int, end: int) -> tuple[int, int]:
        if cursor is not None:
            cursor[quote] = end
        return start, end

    start = text.find(quote, offset)
    if start >= 0:
        return _record(start, start + len(quote))
    pattern = _tolerant_pattern(quote)
    if pattern is not None:
        match = pattern.search(text, offset)
        if match is not None and match.end() > match.start():
            start, end = match.start(), match.end()
            # 容错模式允许片段前后出现空白；写入 span 时去掉这些空白，
            # 否则建议文本会以 \n/tab 开头，画布上的标签块也会带上空行。
            while start < end and text[start].isspace():
                start += 1
            while end > start and text[end - 1].isspace():
                end -= 1
            if end > start:
                return _record(start, end)

    if offset > 0:
        # 游标之后没有了，回头从头找：命中会落在已有区间上被去重。
        start = text.find(quote)
        if start >= 0:
            return _record(start, start + len(quote))
        if pattern is not None:
            match = pattern.search(text)
            if match is not None and match.end() > match.start():
                return _record(match.start(), match.end())
    return None


def _quote_variants(quote: str) -> list[str]:
    """生成候选片段：原文 + 去掉成对包裹引号后的形式。"""

    variants = [quote]
    for left, right in _QUOTE_WRAPPERS:
        if len(quote) > 2 and quote.startswith(left) and quote.endswith(right):
            inner = quote[1:-1].strip()
            if inner and inner not in variants:
                variants.append(inner)
            break
    return variants


def _prepare_suggestion(
    item: dict[str, Any],
    block_texts: dict[str, str],
    label_set: set[str],
) -> tuple[str, str, str] | None:
    """校验单条模型建议，返回 ``(blockId, quote, label)`` 或 ``None``。

    校验项：blockId 存在 → quote 类型/长度 → label 在项目字典内 →
    quote 是该块文本（送模型的那份）的可定位子串。
    """

    block_id = str(item.get("blockId") or "").strip()
    if not block_id or block_id not in block_texts:
        return None
    label = str(item.get("label") or "").strip()
    if label not in label_set:
        return None
    raw_quote = item.get("quote")
    if not isinstance(raw_quote, str):
        return None
    block_text = block_texts[block_id]
    for quote in _quote_variants(raw_quote.strip()):
        too_short = len(quote) < AI_ANNOTATE_QUOTE_MIN_CHARS
        too_long = len(quote) > AI_ANNOTATE_QUOTE_MAX_CHARS
        if too_short or too_long:
            continue
        if find_quote(block_text, quote) is not None:
            return block_id, quote, label
    return None


def _overlaps(start: int, end: int, ranges: Iterable[tuple[int, int]]) -> bool:
    """与任一已占用区间相交即视为重叠（首尾相接不算）。"""

    return any(
        start < other_end and other_start < end for other_start, other_end in ranges
    )


def _merge_grouped_suggestions(
    items: list[dict[str, Any]],
    grouped_ids: set[str],
    text: str,
    existing: list[tuple[int, int]],
) -> list[dict[str, Any]]:
    """把同一列表组内同标签的多条建议合并成一条。

    模型即使被要求整体标注，仍可能把 a)/b)/c) 拆开返回；这里做最后一道
    兜底。合并区间若覆盖到人工已有标注，则保持原样，避免整条被前端重叠过滤。
    """

    merged: list[dict[str, Any]] = []
    buckets: dict[tuple[str, str], list[dict[str, Any]]] = {}

    for item in items:
        block_id = str(item.get("blockId") or "")
        if block_id in grouped_ids:
            buckets.setdefault((block_id, str(item.get("label") or "")), []).append(item)
        else:
            merged.append(item)

    for (block_id, label), group in buckets.items():
        if len(group) == 1:
            merged.extend(group)
            continue
        start = min(int(item["start"]) for item in group)
        end = max(int(item["end"]) for item in group)
        if end - start > AI_ANNOTATE_QUOTE_MAX_CHARS or _overlaps(start, end, existing):
            merged.extend(group)
            continue
        merged.append(
            {
                "start": start,
                "end": end,
                "text": text[start:end],
                "label": label,
                "blockId": block_id,
            }
        )

    merged.sort(key=lambda item: (item["start"], item["end"]))
    return merged


def _filter_suggestion_coverage(
    items: list[dict[str, Any]],
    block_texts: dict[str, str],
) -> tuple[list[dict[str, Any]], int]:
    """建议必须覆盖所属逻辑块的主体，否则丢弃。

    模型经常只截取节内一句/一行（截图里的「盐酸(优级纯)质量分数。」就是典型），
    这类结果对人工没有帮助、还会污染画布。覆盖率按 canonical 偏移近似计算；
    少量空白/标点差异已由 quote 定位时的容错吸收。
    """

    kept: list[dict[str, Any]] = []
    skipped = 0
    for item in items:
        block_id = str(item.get("blockId") or "")
        candidate = block_texts.get(block_id, "")
        length = max(1, int(item["end"]) - int(item["start"]))
        if (
            length < AI_ANNOTATE_GROUP_MIN_CHARS
            or length / max(1, len(candidate)) < AI_ANNOTATE_GROUP_MIN_COVERAGE
        ):
            skipped += 1
            continue
        kept.append(item)
    return kept, skipped


# ---------------------------------------------------------------------------
# 对外入口
# ---------------------------------------------------------------------------


async def annotate_file(file_id: str, text: str) -> dict[str, Any]:
    """对单个文件执行 AI 辅助标注，返回可写入 span 的建议列表。

    响应契约（前端 ``aiAnnotate`` 按此消费，字段只增不改）：:

        {
          "suggestions": [{"start": 123, "end": 141, "text": "...",
                           "label": "试验要求", "blockId": "b0077"}],
          "stats": {"labels": 10, "blocks": 117, "batches": 1, "raw": 12,
                    "accepted": 10, "skipped_overlap": 2},
          "elapsed_ms": 12345,
          "model": "deepseek-chat"
        }

    错误语义：文件不存在 404、无标签/无分块 400、未配置 key 503、
    上游失败 502、上游超时 504，``detail`` 均为中文。
    """

    started = time.perf_counter()

    meta = storage.get_file(file_id)  # 不存在时抛 NotFoundError(404)
    project = storage.get_project(str(meta.get("project_id") or ""))
    labels = _clean_labels(project.get("labels"))
    if not labels:
        raise BadRequestError(
            "当前项目还没有标签，请先在项目设置中添加标签后再使用 AI 辅助标注"
        )

    candidates = _candidate_blocks(_load_blocks(meta))
    if not candidates:
        raise BadRequestError(
            "该文件没有可用于 AI 标注的正文段落（标题、图片、表格等已跳过）"
        )

    api_key = get_deepseek_api_key()
    if not api_key:
        raise ServiceError(
            503,
            "未配置 DeepSeek API Key：请设置环境变量 DEEPSEEK_API_KEY，"
            "或将 key 写入仓库根目录 API.txt",
        )

    label_set = set(labels)
    block_texts = {block["id"]: block["text"] for block in candidates}
    examples = collect_examples(labels, exclude_file_id=file_id)
    occupied: list[tuple[int, int]] = _existing_spans(file_id)
    existing_ranges = list(occupied)
    batches = _batch_blocks(candidates)
    grouped_ids = {
        str(candidate["id"]) for candidate in candidates if candidate.get("grouped")
    }

    suggestions: list[dict[str, Any]] = []
    seen_suggestions: set[tuple[str, str]] = set()
    skipped_duplicate = 0
    quote_cursor: dict[str, int] = {}
    raw_total = 0
    skipped_overlap = 0
    parsed_batches = 0
    executed_batches = 0
    reached_limit = False

    async with _new_async_client() as client:
        for batch in batches:
            executed_batches += 1
            messages = _build_messages(labels, examples, batch)
            try:
                items = await _fetch_batch(client, api_key, messages)
                parsed_batches += 1
            except _ResponseFormatError:
                if not parsed_batches:
                    raise ServiceError(
                        502, "DeepSeek 返回内容无法解析为 JSON，请重试"
                    ) from None
                # 已经有成功批次：丢一批好过整体失败，已拿到的建议仍然可用。
                logger.warning(
                    "AI 辅助标注：跳过无法解析的第 %s 批（共 %s 批）",
                    executed_batches,
                    len(batches),
                )
                continue

            raw_total += len(items)
            # 模型偶尔会超额输出：每批只接受前 N 条（与 prompt 里的约定一致）。
            for item in items[:AI_ANNOTATE_BATCH_MAX_SUGGESTIONS]:
                if len(suggestions) >= AI_ANNOTATE_MAX_SUGGESTIONS:
                    reached_limit = True
                    break
                prepared = _prepare_suggestion(item, block_texts, label_set)
                if prepared is None:
                    continue
                block_id, quote, label = prepared
                # 同一段原文（忽略空白）只保留一条：标准文档里同一句会在多个
                # 章节/方法里重复出现，全部标出来只会制造重复标签。
                duplicate_key = (label, _WHITESPACE_RE.sub("", quote))
                if duplicate_key in seen_suggestions:
                    skipped_duplicate += 1
                    continue
                located = find_quote(text, quote, quote_cursor)
                if located is None:
                    # 块文本与 canonical text 不一致：宁可丢弃，也不能编造偏移。
                    continue
                start, end = located
                if _overlaps(start, end, occupied):
                    skipped_overlap += 1
                    continue
                suggestions.append(
                    {
                        "start": start,
                        "end": end,
                        # 原文一律取 canonical text 的切片，保证与前端一致。
                        "text": text[start:end],
                        "label": label,
                        "blockId": block_id,
                    }
                )
                seen_suggestions.add(duplicate_key)
                occupied.append((start, end))
            if reached_limit:
                break

    suggestions = _merge_grouped_suggestions(
        suggestions, grouped_ids, text, existing_ranges
    )
    suggestions, skipped_incomplete = _filter_suggestion_coverage(
        suggestions, block_texts
    )
    suggestions.sort(key=lambda item: (item["start"], item["end"]))
    stats: dict[str, int] = {
        "labels": len(labels),
        "blocks": len(candidates),
        "batches": executed_batches,
        "raw": raw_total,
        "accepted": len(suggestions),
        "skipped_overlap": skipped_overlap,
    }
    if skipped_incomplete:
        stats["skipped_incomplete"] = skipped_incomplete
    if skipped_duplicate:
        stats["skipped_duplicate"] = skipped_duplicate
    return {
        "suggestions": suggestions,
        "stats": stats,
        "elapsed_ms": int(round((time.perf_counter() - started) * 1000)),
        "model": DEEPSEEK_MODEL,
    }
