"""原始产物落盘: 保存下载的图片与 OCR 还原的表格 CSV。

目录约定(raw_dir 由各省爬虫指定, 如 raw/anhui/2026_physics/):
    raw/<省>/<年>_<科类slug>/
        img/0001.jpg          下载的原图(按顺序)
        table.csv             OCR 合并后的整表
        source.json           文章元信息(标题/URL/图片清单)
"""

from __future__ import annotations

import csv
import json
import os


def save_table_csv(rows: list[list[str]], csv_path: str) -> str:
    os.makedirs(os.path.dirname(csv_path) or ".", exist_ok=True)
    with open(csv_path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        for r in rows:
            w.writerow(r)
    return csv_path


def save_source_meta(meta: dict, json_path: str) -> str:
    os.makedirs(os.path.dirname(json_path) or ".", exist_ok=True)
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)
    return json_path


def img_path(raw_dir: str, index: int, ext: str = ".jpg") -> str:
    return os.path.join(raw_dir, "img", f"{index:04d}{ext}")
