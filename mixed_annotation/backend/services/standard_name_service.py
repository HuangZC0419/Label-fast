"""国标名称提取与解析。

三层来源（优先级从高到低）：
1. ``standard_name_overrides.json``：人工确认的 JS 覆盖表（按标准号归一化键）；
2. ``_openstd_names.json``：国家标准全文公开系统按标准号查询到的官方中文名称；
3. Markdown 首部启发式提取（见 ``extract_standard_name``）。

Markdown 由 MinerU 转写，标题常被 UDC、标准号、英文标题等噪声行拆开，
因此提取时先在「标准号 + 1 范围」之前收集中文候选行，再围绕英文标题锚点
合并前后相邻的标题片段。
"""

from __future__ import annotations

import json
import re
import threading
import unicodedata
from pathlib import Path
from typing import Any

_DATA_DIR = Path(__file__).resolve().parents[1] / "data"
OFFICIAL_CACHE_PATH = _DATA_DIR / "_openstd_names.json"
OVERRIDES_PATH = Path(__file__).resolve().parents[1] / "standard_name_overrides.json"

_CACHE_LOCK = threading.Lock()
_OFFICIAL_CACHE: dict[str, Any] = {"mtime": None, "data": {}}
_OVERRIDES_CACHE: dict[str, Any] = {"mtime": None, "data": {}}

CJK_RE = re.compile(r"[\u4e00-\u9fff]")
LATIN_RE = re.compile(r"[A-Za-z]")
STDNO_RE = re.compile(
    r"(?:GBJ|GBN|GB|GJB|HB|QJ|JB|YB|SY|SH|HG|JC|JG|JGJ|CJJ|CECS|DB\d*|JJG|JJF|ISO|IEC)"
    r"\s*[/_ ]?\s*T?\s*\d+(?:\.\d+)*[A-Z]?(?:\s*[-—–]\s*\d{1,4})?"
    r"(?:\s*/\s*(?:ISO|IEC)\s*\d+(?:\.\d+)*(?::\d{4})?)?",
    re.I,
)
STD_FROM_NAME_RE = re.compile(
    r"(?i)(?:GBJ|GBN|GB|GJB|HB|QJ|JB|YB|SY|SH|HG|JC|JG|JGJ|CJJ|CECS|DB\d*|JJG|JJF|ISO|IEC)"
    r"\s*[/_\-∕／ ]*\s*T?\s*[-—– ]*\s*\d+(?:\.\d+)*[A-Z]?(?:\s*[-—–]{1,2}\s*\d{1,4})?"
)
SECTION_WORDS = (
    "范围|范圍|主题内容|主題内容|主題|主题|适用范围|规范性引用文件|引用标准|引用標準|"
    "术语|術語|定义|定義|符号|符號|缩略语|分类|分類|技术要求|技術要求|试验方法|試驗方法|"
    "检验规则|檢驗規則|检验|檢驗|标志|標誌|包装|包裝|运输|運輸|贮存|貯存|型号|型號|名称|名稱|"
    "特性|尺寸|外形|重量|材料|试剂|試劑|仪器|儀器|取样|取樣|制样|计算|計算|结果|結果|附录|附錄|"
    "基本要求|一般规定|一般規定|产品分类|產品牌|牌号|牌號|总则|總則|概述|引言|方法概要|标记|"
    "标记示例|试验步骤|试验条件"
)
SECTION_HEAD_RE = re.compile(rf"^\d+(?:\.\d+)*\s*[.．、]?\s*(?:{SECTION_WORDS})")
CN_SECTION_HEAD_RE = re.compile(rf"^[一二三四五六七八九十]+\s*[、.．]?\s*(?:{SECTION_WORDS})")
SECTION_START_RE = re.compile(
    r"^#*\s*[1１]\s*[.．、]?\s*(范围|主题内容|适用范围|主题内容与适用范围|规范性引用文件|术语和定义)"
)

NOISE_PATTERNS = [
    r"^中华人民共和国",
    r"^国家(军用)?标[准淮]",
    r"^国家标准$",
    r"^标准$",
    r"^(机械行业|行业|国家军用|国家|地方|企业)标准$",
    r"^前\s*言$",
    r"^目\s*次$",
    r"^引\s*言$",
    r"^范\s*围$",
    r"^UDC\b",
    r"^ICS\b",
    r"^CCS\b",
    r"^FL\s*\d",
    r"^(GB|GJB|HB|QJ|JB|YB|SY|SH|HG|JC|JG|JGJ|CJJ|CECS|DB\d*|JJG|JJF|ISO|IEC)\s*[/\s]?[A-Z]*\s*\d",
    r"^[A-Z]{1,8}\s*\d+(?:\.\d+)?(?:[-—–]\d{1,4})?$",
    r"^\d{4}\s*[-—–]\s*\d{1,2}\s*[-—–]\s*\d{1,2}",
    r"^\d{4}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日",
    r"^代[替势行]",
    r"^本(标准|文件|规范|部分|指南|规程|导则|图集)",
    r"^为了",
    r"^自本",
    r"^请注意",
    r"^附[录绿]",
    r"^附加说明",
    r"^表\s*[A-Z]?\.?\d",
    r"^图\s*[A-Z]?\.?\d",
    r"^注\s*\d*\s*[:：]",
    r"^第\s*[0-9一二三四五六七八九十]+\s*部分",
    r"^[（(](?:资料性|规范性)",
    r"^(出版|发行|印刷|经销|书店|定价|书号|开本|印张|字数|印数|版权|举报|电话|传真|地址|邮编|邮政编码|网址|www\.|https?://|邮箱|E-?mail|ISBN|ISSN)",
    r"(出版社|出版发行|印刷厂|印刷有限公司|新华书店|发行中心|总编室|读者服务部|经销|定价|书号|开本|印张|字数|印数|版权|举报|电话|传真|地址|邮编|邮政编码|网址|邮箱|E-?mail|ISBN|ISSN)",
    r"主编|批准|施行日期|实施日期|发布日期|发布部门|归口|起草|提出|发布$|实施$",
    r"公告|通知|现批准|批准为|自\d{4}年",
    r"公司|集团|委员会|协会|研究院|研究所|设计院|大学出版社|学院|大学|标准化技术",
    r"(部|局|厅|院|所|中心)$",
    r"^该|^其|^此|^如|^以下|^如下|^下列|^其中",
    r"有效期至|标准状态|有效文件|现行有效|作废|被代替",
    r"库七七|标准下载",
    r"^(标准|规程|规范|产品|文件)名称\s*[:：]?",
    r"^标准号|^标准编号",
    r"^序号$",
    r"^[一二三四五六七八九十]+、",
    r"(状态|应用注释|功能类别|应用类别|形状类别|形式|采用符号|备注)\s*[:：]",
    r"(硬状态|软状态|冷拉|银亮|标记示例|续表|项次|分子式|分子量|杂质最高含量|含量不少于)",
    r"https?://|www\.",
]


def cjk_count(s: str) -> int:
    return len(CJK_RE.findall(s))


def latin_count(s: str) -> int:
    return len(LATIN_RE.findall(s))


def clean_line(s: str) -> str:
    s = s.strip()
    if not s:
        return ""
    if s.startswith("<table") or "<td" in s or "<tr" in s:
        return ""
    s = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", s)
    s = re.sub(r"<[^>]+>", " ", s)
    s = re.sub(r"^\s*#{1,6}\s*", "", s)
    s = re.sub(r"^\s*>\s*", "", s)
    s = re.sub(r"\*\*|__|`", "", s)
    s = re.sub(r"^\s*[-+*]\s+", "", s)
    s = re.sub(r"^\s*\d+\.\s+", "", s)
    return s.strip()


def normalize_spacing(s: str) -> str:
    s = re.sub(r"\s+", " ", s).strip()
    tokens = s.split(" ")
    out: list[str] = []
    for tok in tokens:
        if (
            out
            and (len(tok) <= 1 or len(out[-1]) <= 1)
            and (cjk_count(tok) + len(re.findall(r"\d", tok))) > 0
            and (cjk_count(out[-1]) + len(re.findall(r"\d", out[-1]))) > 0
        ):
            out[-1] += tok
        else:
            out.append(tok)
    s = " ".join(out)
    s = re.sub(r"(第)\s*(\d+)\s*(部分|章|节)", r"\1\2\3", s)
    s = re.sub(r"(\d)\s+(?=[\u4e00-\u9fff])", r"\1", s)
    s = re.sub(r"([A-Za-z])\s+(?=[\u4e00-\u9fff])", r"\1", s)
    return s.strip()


def is_noise(s: str) -> bool:
    for pat in NOISE_PATTERNS:
        if re.search(pat, s):
            return True
    if SECTION_HEAD_RE.match(s) or CN_SECTION_HEAD_RE.match(s):
        return True
    return False


def title_like(s: str) -> bool:
    if not s or cjk_count(s) < 2:
        return False
    if is_noise(s):
        return False
    body = re.sub(r"\s", "", s)
    if len(body) > 90:
        return False
    if re.search(r"[。；，]", s):
        return False
    if re.search(r"[<>$\\{}]", s):
        return False
    ratio = cjk_count(s) / max(1, len(body))
    mixed_ok = (
        cjk_count(s) >= 2
        and latin_count(s) >= 2
        and len(body) <= 50
        and not re.search(r"本(标准|文件|规范)|采用|规定|适用", s)
    )
    if ratio < 0.30 and not mixed_ok:
        return False
    return True


def strip_prefix(s: str) -> str:
    for _ in range(4):
        before = s
        s = re.sub(r"^(?:EN|EU)?\s*前\s*言\s*", "", s)
        s = re.sub(r"^中华人民共和国国家(军用)?标[准淮]", "", s)
        s = re.sub(r"^中华人民共和国机械行业标准", "", s)
        s = re.sub(r"^中华人民共和国", "", s)
        s = re.sub(r"^国家(军用)?标[准淮]", "", s)
        s = re.sub(r"^机械行业标准", "", s)
        s = re.sub(r"^国家标准", "", s)
        s = re.sub(r"^(?:部分)?代[替势行]", "", s)
        s = re.sub(r"^\d{4}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日\s*", "", s)
        s = re.sub(r"^中华人民共和国", "", s)
        s = s.strip(" ·-—")
        if s == before:
            break
    return s


def strip_edges(s: str) -> str:
    s = s.strip()
    for _ in range(4):
        before = s
        s = re.sub(r"\s*" + STDNO_RE.pattern + r"\s*$", "", s, flags=re.I).strip()
        s = re.sub(r"^" + STDNO_RE.pattern + r"\s*", "", s, flags=re.I).strip()
        s = re.sub(r"^[（(]?(?:ISO|IEC)[^）)]*[）)]?$", "", s, flags=re.I).strip()
        s = re.sub(r"\s*[（(](?:ISO|IEC)[^）)]*[）)]\s*$", "", s, flags=re.I).strip()
        s = re.sub(
            r"\s*[（(][^）)]*(?:GB|GJB|HB|QJ|JB|YB|SY|SH|HG)[/ ]?T?\s*\d[^）)]*[）)]\s*$",
            "",
            s,
            flags=re.I,
        ).strip()
        s = re.sub(
            r"\s*[（(]\s*[^）)]*(?:MOD|IDT|NEQ|EQV)[^）)]*[）)]\s*$",
            "",
            s,
            flags=re.I,
        ).strip()
        s = s.strip(" \t·•-—–_、，,;；:：")
        if s == before:
            break
    return s


def normalize_title(s: str) -> str:
    s = normalize_spacing(s)
    s = re.sub(r"\s*([：:（）()、，,。；;])\s*", r"\1", s)
    s = re.sub(r"[‘’'\"“”]", "", s)
    return s.strip()


def is_english_title(s: str) -> bool:
    if not s or cjk_count(s) > 0:
        return False
    latin = latin_count(s)
    if latin < 8:
        return False
    if re.match(r"^(UDC|ICS|CCS|FL|ISBN|ISSN|www\.|https?://)", s, re.I):
        return False
    if STDNO_RE.search(s) and latin < 25:
        return False
    if re.search(r"^[A-Za-z]{1,3}\s*\d+", s):
        return False
    words = re.findall(r"[A-Za-z]{2,}", s)
    if len(words) < 2 and len(words[0]) < 10:
        return False
    return True


def extract_zh_from_mixed(s: str) -> str:
    segs = re.findall(r"[\u4e00-\u9fff][\u4e00-\u9fff0-9\s、，：:；;（）()\-—–·]*", s)
    if not segs:
        return ""
    return "".join(segs).strip()


def _build_title(selected: list[tuple[int, str, bool]]) -> str:
    cleaned: list[tuple[str, bool]] = []
    for _, c, heading in selected:
        c = strip_prefix(c)
        c = strip_edges(c)
        c = normalize_title(c)
        if c and title_like(c):
            cleaned.append((c, heading))
    normed: list[tuple[str, str, bool]] = []
    for c, heading in cleaned:
        key = re.sub(r"[\s（）()、，,。；;:：\-—–]", "", c)
        if not key:
            continue
        if any(key == k for k, _, _ in normed):
            continue
        normed.append((key, c, heading))
    final = []
    for key, c, heading in normed:
        if any(key != k2 and key in k2 for k2, _, _ in normed):
            continue
        final.append(c)
    title = " ".join(final) if final else ""
    return normalize_title(strip_edges(title))


def extract_standard_name(markdown_text: str) -> str:
    """从 MinerU 的 result.md 提取中文标准名称（启发式）。"""

    raw_lines = markdown_text.splitlines()
    lines: list[tuple[int, str, bool]] = []
    for i, raw in enumerate(raw_lines):
        if i > 420:
            break
        heading = bool(re.match(r"^\s*#{1,6}\s+", raw))
        c = clean_line(raw)
        if not c:
            continue
        c = normalize_spacing(c)
        lines.append((i, c, heading))

    limit = len(lines)
    for k, (_, c, _) in enumerate(lines):
        if SECTION_START_RE.match(c):
            limit = k
            break
    lines = lines[: min(limit, 160)]

    cands: list[tuple[int, str, bool]] = []
    for k, (_, c, heading) in enumerate(lines):
        c2 = strip_prefix(c)
        if title_like(c2):
            cands.append((k, c2, heading))
        elif heading and cjk_count(c) >= 2 and latin_count(c) >= 6:
            zh = extract_zh_from_mixed(c)
            if zh and title_like(zh):
                cands.append((k, zh, heading))

    anchor = None
    for k, (_, c, _) in enumerate(lines):
        if is_english_title(c):
            anchor = k
            break

    selected: list[tuple[int, str, bool]] = []
    if anchor is not None:
        before = [c for c in cands if c[0] < anchor]
        after = [c for c in cands if c[0] > anchor]
        if before:
            chosen = [before[-1]]
            pos = before[-1][0]
            for prev in reversed(before[:-1]):
                between = pos - prev[0] - 1
                stop = any(
                    re.match(r"^(前\s*言|目\s*次|引\s*言)$", lines[j][1])
                    for j in range(prev[0] + 1, pos)
                )
                if between <= 6 and not stop:
                    chosen.insert(0, prev)
                    pos = prev[0]
                else:
                    break
            selected = chosen
        elif after:
            selected = [after[0]]
    else:
        headings = [c for c in cands if c[2]]
        selected = [headings[0]] if headings else (cands[:1] if cands else [])

    title = _build_title(selected)
    if not title:
        headings = [c for c in cands if c[2]]
        fallback = headings or cands
        if fallback:
            title = _build_title([fallback[0]])
    return title


# ---------------------------------------------------------------- 标准号归一化


def std_from_name(name: str) -> str:
    stem = name[:-4] if name.lower().endswith(".pdf") else name
    m = STD_FROM_NAME_RE.search(stem)
    return m.group(0).strip() if m else ""


def expand_year(num: str) -> str:
    s = unicodedata.normalize("NFKC", num).upper()
    s = s.replace("_", "/").replace("∕", "/").replace("／", "/")
    s = s.replace("—", "-").replace("–", "-")
    s = re.sub(r"\s+", " ", s).strip()
    m = re.match(
        r"^(GBJ|GBN|GB|GJB|HB|QJ|JB|YB|SY|SH|HG|JC|JG|JGJ|CJJ|CECS|DB\d*|JJG|JJF)"
        r"\s*([/_\-]?)\s*(T)?\s*[-—– ]?\s*(\d+(?:\.\d+)*)([A-Z]?)\s*[-—–]{1,2}\s*(\d{2,4})$",
        s,
    )
    if m:
        year = m.group(6)
        if len(year) == 2:
            year = ("20" if int(year) <= 30 else "19") + year
        prefix = m.group(1) + ("/T" if (m.group(2) or "").strip() or m.group(3) else "")
        suffix = m.group(5) or ""
        return f"{prefix} {m.group(4)}{suffix}-{year}"
    s2 = re.sub(r"\s*[/_\-]\s*T\s*", "/T ", s)
    s2 = re.sub(r"^GBT\b", "GB/T", s2)
    return re.sub(r"\s+", " ", s2).strip()


def loose_key(num: str) -> str:
    s = unicodedata.normalize("NFKC", num or "").upper()
    s = s.replace("_", "/").replace("∕", "/").replace("／", "/")
    s = s.replace("—", "-").replace("–", "-")
    s = re.sub(r"\s+", "", s)
    s = s.replace("GB/T", "GB").replace("GB-T", "GB").replace("GBT", "GB")
    s = re.sub(r"-{2,}", "-", s)
    m = re.match(
        r"^(GBJ|GBN|GB|GJB|HB|QJ|JB|YB|SY|SH|HG|JC|JG|JGJ|CJJ|CECS|DB\d*|JJG|JJF)"
        r"(\d+(?:\.\d+)*[A-Z]?)-(\d{2,4})$",
        s,
    )
    if m:
        year = m.group(3)
        if len(year) == 2:
            year = ("20" if int(year) <= 30 else "19") + year
        s = f"{m.group(1)}{m.group(2)}-{year}"
    return s


def standard_key(file_name: str) -> str:
    raw = std_from_name(file_name)
    if not raw:
        return ""
    key = loose_key(expand_year(raw))
    return key


def title_from_filename(file_name: str) -> str:
    """文件名中「标准号」之后的部分常带中文标准名，作为兜底来源。"""

    if not std_from_name(file_name):
        return ""
    stem = file_name[:-4] if file_name.lower().endswith(".pdf") else file_name
    rest = re.sub(r"^\s*\d+[.\s、-]*", "", stem)
    m = STD_FROM_NAME_RE.search(rest)
    if m:
        rest = f"{rest[:m.start()]} {rest[m.end():]}"
    rest = re.sub(r"^\s*[-—–._]+\s*\d{2,4}\s*", "", rest)
    rest = re.sub(r"^\s*\d{4}\s+", "", rest)
    rest = re.sub(r"[\s_\-—–]+", " ", rest).strip(" ·-—_")
    if cjk_count(rest) < 2 or not title_like(rest):
        return ""
    return normalize_title(rest)


def _compare_key(s: str) -> str:
    return re.sub(r"[\s（）()、，,。；;:：\-—–]", "", s)


# ---------------------------------------------------------------- 缓存与人工覆盖


def _load_cached(path: Path, cache: dict[str, Any]) -> dict[str, Any]:
    try:
        stat = path.stat()
    except OSError:
        return {}
    mtime = stat.st_mtime_ns
    with _CACHE_LOCK:
        if cache.get("mtime") == mtime:
            return cache.get("data") or {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    with _CACHE_LOCK:
        cache["mtime"] = mtime
        cache["data"] = data
    return data


def official_name(key: str) -> str:
    if not key:
        return ""
    cache = _load_cached(OFFICIAL_CACHE_PATH, _OFFICIAL_CACHE)
    rec = cache.get(key)
    if isinstance(rec, dict):
        return str(rec.get("name") or "").strip()
    return ""


def override_name(key: str) -> str:
    if not key:
        return ""
    cache = _load_cached(OVERRIDES_PATH, _OVERRIDES_CACHE)
    value = cache.get(key)
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, dict):
        return str(value.get("name") or "").strip()
    return ""


def resolve_standard_name(file_name: str, markdown_text: str) -> tuple[str, str]:
    """返回 (名称, 来源)；来源：override / official / extracted / filename / ''。"""

    key = standard_key(file_name)
    if not key:
        return "", ""
    name = override_name(key)
    if name:
        return name, "override"
    name = official_name(key)
    if name:
        return name, "official"
    extracted = extract_standard_name(markdown_text)
    from_name = title_from_filename(file_name)
    if extracted and from_name:
        a, b = _compare_key(extracted), _compare_key(from_name)
        if a == b:
            name = extracted
        elif a in b or b in a:
            name = from_name if len(b) > len(a) else extracted
        else:
            name = extracted
    else:
        name = extracted or from_name
    if name:
        return name, ("extracted" if name == extracted else "filename")
    return "", ""


def derive_standard_name(file_name: str, markdown_text: str) -> str:
    return resolve_standard_name(file_name, markdown_text)[0]
