"""用 data_ref/schools.csv (教育部 1308 本科校名) 核对并校正 OCR 错字校名.

不重跑爬虫, 直接读 data/ -> 调 normalizer.resolve_school 模糊匹配 -> 写回.
by_province / by_school / schools_index 三处都会刷新.

用法(在项目根):
    .venv/bin/python scripts/clean_school_names.py
    .venv/bin/python scripts/clean_school_names.py --dry-run   # 只打印, 不写
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from crawler.normalizer import resolve_school, clean_school_name


def _fix(records: list[dict]) -> tuple[list[dict], int, Counter]:
    fixed: list[dict] = []
    changed = 0
    changes: Counter = Counter()
    for r in records:
        old = r.get("school_name") or ""
        if not old:
            fixed.append(r)
            continue
        # 0. 先做字符替换: 【→（  】→）  (→（  )→）
        s = clean_school_name(old)
        if s != old:
            r["school_name"] = s
            old = s
            changes[f"字符替换: {old}"] += 1
        info = resolve_school(old, fuzzy=True, fuzzy_cutoff=0.6)
        matched = info.get("matched")
        if matched and matched != old:
            r["school_name"] = matched
            r["school_province"] = r.get("school_province") or info.get("province", "")
            old_code = r.get("school_code") or ""
            if (old_code.startswith("s_") or not old_code.isdigit()) and info.get("code"):
                r["school_code"] = info["code"]
            if info.get("tags"):
                r["tags"] = info["tags"]
            changed += 1
            changes[f"{old} → {matched}"] += 1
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
                records, changed, changes = _fix(d.get("records", []))
                total_changed += changed
                total_files += 1
                sample_changes.update(changes)
                if changed:
                    print(f"  [{prov}/{fn}] {changed} 条校名改动")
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
            # by_school 的 records 字段含义不同 (year/province/category/...), 校名在顶层
            old_name = d.get("school_name", "")
            if old_name:
                s = clean_school_name(old_name)
                if s != old_name:
                    d["school_name"] = s
                    old_name = s
                    total_changed += 1
                info = resolve_school(old_name, fuzzy=True, fuzzy_cutoff=0.6)
                matched = info.get("matched")
                if matched and matched != old_name:
                    sample_changes[f"{old_name} → {matched}"] += 1
                    d["school_name"] = matched
                    old_name = matched
                    if info.get("province"):
                        d["school_province"] = info["province"]
                    if info.get("code"):
                        d["school_code"] = info["code"]
                    total_changed += 1
                # 总是刷新 tags (即使校名没改): 从 school_tags.csv 读最新
                if info.get("tags"):
                    if d.get("tags") != info["tags"]:
                        d["tags"] = info["tags"]
                        total_changed += 1
            # 顺便修 records[] 里的 school_name (如有)
            records, changed, changes = _fix(d.get("records", []))
            total_changed += changed
            total_files += 1
            if not args.dry_run:
                with open(fp, "w", encoding="utf-8") as f:
                    json.dump(d, f, ensure_ascii=False, indent=2)

    # 重建 schools_index
    from crawler.pipeline import _rebuild_schools_index
    if not args.dry_run:
        _rebuild_schools_index(root)

    print(f"\n共 {total_files} 个文件, {total_changed} 处校名改动"
          + (" (dry-run)" if args.dry_run else " ✅ 已写回"))
    if sample_changes:
        print("\n改动 Top 20:")
        for k, v in sample_changes.most_common(20):
            print(f"  {v:4d}  {k}")


if __name__ == "__main__":
    main()