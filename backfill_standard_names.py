#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""为混合标注项目批量回填文件的中文国标名称（meta.json 的 standard_name）。

解析顺序见 services/standard_name_service.py：
人工覆盖表 > 国家标准全文公开系统缓存 > Markdown 首部启发式提取。

用法（在仓库根目录执行）：
    python backfill_standard_names.py            # 只补缺失的
    python backfill_standard_names.py --force    # 全部重算
    python backfill_standard_names.py --dry-run  # 只生成报告，不写 meta.json
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
BACKEND = ROOT / "mixed_annotation" / "backend"
sys.path.insert(0, str(BACKEND))

from services.standard_name_service import (  # noqa: E402
    resolve_standard_name,
    standard_key,
    std_from_name,
)


def _atomic_write(path: Path, data: dict) -> None:
    tmp = path.with_name(path.name + f".tmp-{os.getpid()}")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def main() -> int:
    ap = argparse.ArgumentParser(description="回填混合标注文件的国标名称")
    ap.add_argument("--force", action="store_true", help="已有 standard_name 也重新计算")
    ap.add_argument("--dry-run", action="store_true", help="只输出报告，不写 meta.json")
    args = ap.parse_args()

    data_dir = BACKEND / "data"
    projects_dir = data_dir / "projects"
    report_path = data_dir / "_standard_names_report.json"

    rows = []
    changed = 0
    skipped = 0
    for proj in sorted(projects_dir.iterdir()):
        if not proj.is_dir() or not (proj / "files").is_dir():
            continue
        for fdir in sorted((proj / "files").iterdir()):
            meta_path = fdir / "meta.json"
            if not meta_path.is_file():
                continue
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                skipped += 1
                continue
            file_name = str(meta.get("name") or fdir.name)
            md_path = fdir / "markdown" / "result.md"
            md_text = ""
            if md_path.is_file():
                try:
                    md_text = md_path.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    md_text = ""
            key = standard_key(file_name)
            prev = str(meta.get("standard_name") or "")
            name = ""
            source = ""
            if key:
                name, source = resolve_standard_name(file_name, md_text)
            row = {
                "project": proj.name,
                "file": file_name,
                "standard_key": key,
                "standard_name": name,
                "source": source or ("no-key" if not key else ("no-md" if not md_text else "empty")),
                "previous": prev,
                "dir": str(fdir),
                "has_markdown": bool(md_text),
            }
            rows.append(row)
            if not name:
                skipped += 1
                continue
            if prev == name:
                continue
            if args.force or not prev:
                changed += 1
                if not args.dry_run:
                    meta["standard_name"] = name
                    _atomic_write(meta_path, meta)

    report_path.write_text(
        json.dumps(
            {
                "total": len(rows),
                "changed": changed,
                "empty": sum(1 for r in rows if not r["standard_name"]),
                "rows": rows,
            },
            ensure_ascii=False,
            indent=1,
        ),
        encoding="utf-8",
    )
    print(
        f"文件 {len(rows)} 个 | 写入 {changed} 个"
        + ("（dry-run）" if args.dry_run else "")
        + f" | 空名称 {sum(1 for r in rows if not r['standard_name'])}"
    )
    print("报告：", report_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
