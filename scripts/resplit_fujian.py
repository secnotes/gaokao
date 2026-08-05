"""福建: 选科(原在 note)并入 major_group, note 置空。校名不动。

只做最小改动解决"选科被前端显示到备注列"的问题: note 里本是选科(化学/不限…),
挪到 major_group -> "500 化学"; note 置空 -> 前端不显示备注列(无 note)。
校名里的备注/组号(中外合作/组1…)保持原样, 不做复杂剥离(那是之前被放弃的方案)。

    python scripts/resplit_fujian.py
"""
from __future__ import annotations

import glob
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from crawler.pipeline import rebuild_by_school


def resplit(rec: dict) -> dict:
    note = rec.get("note")          # 福建 note = 选科(化学/不限/化学+生物…)
    if note:
        mg = f"{rec.get('major_group') or ''} {note}".strip()
        rec["major_group"] = mg or None
        rec["note"] = None           # 选科已并入 major_group, note 置空
    return rec


def main() -> None:
    for f in sorted(glob.glob("data/by_province/fujian/*.json")):
        with open(f, encoding="utf-8") as fh:
            d = json.load(fh)
        for r in d["records"]:
            resplit(r)
        with open(f, "w", encoding="utf-8") as fh:
            json.dump(d, fh, ensure_ascii=False, indent=2)
        print(f"[ok] {f.split('/')[-1]}: {len(d['records'])} 条", flush=True)
    print("\n===== 重建 by_school =====", flush=True)
    rebuild_by_school("data")
    print("[done] 福建选科并入 major_group 完成", flush=True)


if __name__ == "__main__":
    main()
