"""清洗已落盘 data/ 中所有记录的 note 字段 (OCR 边界错误: 括号缺失/尾巴噪声).

不重跑爬虫; 直接读 JSON -> 调 normalizer.clean_note -> 写回.
by_province / by_school / schools_index 三处都会刷新.

用法(在项目根):
    .venv/bin/python scripts/clean_notes.py
    .venv/bin/python scripts/clean_notes.py --dry-run    # 只打印统计, 不写
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from crawler.normalizer import clean_note


def _clean(records: list[dict]) -> tuple[list[dict], int]:
    cleaned: list[dict] = []
    changed = 0
    for r in records:
        old = r.get("note")
        new = clean_note(old)
        if new != old:
            changed += 1
        r["note"] = new
        cleaned.append(r)
    return cleaned, changed


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--data-dir", default="data")
    p.add_argument("--dry-run", action="store_true")
    args = p.parse_args()

    root = args.data_dir
    total_changed = 0
    total_files = 0

    # ---- by_province/*.json ----
    bp = os.path.join(root, "by_province")
    if os.path.isdir(bp):
        for prov in os.listdir(bp):
            prov_dir = os.path.join(bp, prov)
            if not os.path.isdir(prov_dir):
                continue
            for fn in os.listdir(prov_dir):
                if not fn.endswith(".json"):
                    continue
                fp = os.path.join(prov_dir, fn)
                d = json.load(open(fp, encoding="utf-8"))
                records, changed = _clean(d.get("records", []))
                total_changed += changed
                total_files += 1
                print(f"  [{prov}/{fn}] {changed} 条 note 改动")
                if not args.dry_run:
                    with open(fp, "w", encoding="utf-8") as f:
                        json.dump(d, f, ensure_ascii=False, indent=2)

    # ---- by_school/*.json ----
    bs = os.path.join(root, "by_school")
    if os.path.isdir(bs):
        for fn in os.listdir(bs):
            if not fn.endswith(".json"):
                continue
            fp = os.path.join(bs, fn)
            d = json.load(open(fp, encoding="utf-8"))
            records, changed = _clean(d.get("records", []))
            total_changed += changed
            total_files += 1
            if not args.dry_run:
                with open(fp, "w", encoding="utf-8") as f:
                    json.dump(d, f, ensure_ascii=False, indent=2)

    print(f"\n共 {total_files} 个文件, {total_changed} 处 note 改动"
          + (" (dry-run)" if args.dry_run else " ✅ 已写回"))


if __name__ == "__main__":
    main()