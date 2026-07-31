"""清洗 data/ 中所有记录的 major_group 字段 (院校专业组代码).

用 normalizer.clean_major_group() 把:
  - "04"  → "004"  (补前导 0 到 3 位)
  - "加4专业组化学" → "004"  (Umi-OCR 字符错)
  - "专业组化学"    → ""    (无数字, 清空)

不重跑爬虫, 直接读 JSON -> 清洗 -> 写回.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from crawler.normalizer import clean_major_group


def _fix(records: list[dict]) -> tuple[list[dict], int, Counter]:
    fixed: list[dict] = []
    changed = 0
    changes: Counter = Counter()
    for r in records:
        old = r.get("major_group") or ""
        new = clean_major_group(old)
        if new != old:
            changed += 1
            changes[f"{old!r} → {new!r}"] += 1
        r["major_group"] = new if new else None
        fixed.append(r)
    return fixed, changed, changes


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--data-dir", default="data")
    p.add_argument("--dry-run", action="store_true")
    args = p.parse_args()

    root = args.data_dir
    total_changed = 0
    total_files = 0
    sample_changes: Counter = Counter()

    for sub in ("by_province", "by_school"):
        base = os.path.join(root, sub)
        if not os.path.isdir(base):
            continue
        for fn in os.listdir(base):
            if not fn.endswith(".json"):
                continue
            fp = os.path.join(base, fn)
            d = json.load(open(fp, encoding="utf-8"))
            if "records" in d:
                records, changed, changes = _fix(d["records"])
                total_changed += changed
                total_files += 1
                sample_changes.update(changes)
                if changed and not args.dry_run:
                    with open(fp, "w", encoding="utf-8") as f:
                        json.dump(d, f, ensure_ascii=False, indent=2)

    print(f"\n共 {total_files} 个文件, {total_changed} 处 major_group 改动"
          + (" (dry-run)" if args.dry_run else " ✅ 已写回"))
    if sample_changes:
        print("\n改动 Top 20:")
        for k, v in sample_changes.most_common(20):
            print(f"  {v:4d}  {k}")


if __name__ == "__main__":
    main()