"""重排安徽现有记录: 选科(化学/物理/不限…)并入 major_group, note 只留备注(中外合作办学)。

数据模型统一: major_group = "组号 选科"(如 "001 化学"), note = 备注。
校名/分数/位次不变, 免重 OCR/LLM。读 data/by_province/anhui/*.json 原地重排后
rebuild_by_school。与 crawler 改用 split_major_group 后的全新跑结果一致。

    python scripts/resplit_anhui.py
"""
from __future__ import annotations

import glob
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from crawler.pipeline import rebuild_by_school

# 与 normalizer._SELECT_SUBJECTS 一致
SUBJ = ["思想政治", "物理", "化学", "生物", "历史", "地理", "技术", "通用技术", "不限"]


def resplit(mg, note):
    """旧 (major_group=组号, note=选科(+备注)) -> 新 (组号+选科, 备注)。"""
    s = note or ""
    found = [w for w in SUBJ if w in s]
    concrete = [w for w in found if w != "不限"]
    subj = "+".join(concrete) if concrete else ("不限" if "不限" in found else "")
    beizhu = "中外合作办学" if "中外合作办学" in s else ""
    new_mg = (f"{mg} {subj}".strip() if subj else (mg or None))
    return new_mg or None, (beizhu or None)


def main() -> None:
    files = sorted(glob.glob("data/by_province/anhui/*.json"))
    for f in files:
        with open(f, encoding="utf-8") as fh:
            d = json.load(fh)
        for r in d["records"]:
            r["major_group"], r["note"] = resplit(r.get("major_group"), r.get("note"))
        with open(f, "w", encoding="utf-8") as fh:
            json.dump(d, fh, ensure_ascii=False, indent=2)
        print(f"[ok] {f.split('/')[-1]}: {len(d['records'])} 条", flush=True)
    print("\n===== 重建 by_school =====", flush=True)
    rebuild_by_school("data")
    print("[done] 安徽 major_group/note 重排完成", flush=True)


if __name__ == "__main__":
    main()
