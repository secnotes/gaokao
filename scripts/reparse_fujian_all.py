"""仅重解析(不重 OCR)福建全部 10 维度, 应用 dedup 修复等解析层变更。

读 raw/fujian/<dim>/table.csv -> Crawler.rows_to_records(当前解析逻辑) -> write_dataset,
覆盖 by_province; 最后 rebuild_by_school。**不重新 OCR、不重新下载**, 仅复用已缓存的
table.csv 重跑解析+去重, 用于在 normalizer/_dedupe_records/_scan_row 改动后快速重建。

    python scripts/reparse_fujian_all.py
"""
from __future__ import annotations

import csv
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from crawler.sources.fujian import Crawler
from crawler.pipeline import write_dataset, rebuild_by_school

# 福建已采集全部维度(2026 专科未发布)
DIMS = [
    (2024, "物理类", "本科批"), (2024, "历史类", "本科批"),
    (2025, "物理类", "本科批"), (2025, "历史类", "本科批"),
    (2026, "物理类", "本科批"), (2026, "历史类", "本科批"),
    (2024, "物理类", "高职（专科）批"), (2024, "历史类", "高职（专科）批"),
    (2025, "物理类", "高职（专科）批"), (2025, "历史类", "高职（专科）批"),
]


def main() -> None:
    for year, cat, batch in DIMS:
        tag = f"{year} {cat} {batch}"
        c = Crawler(year=year, category=cat, batch=batch)
        csv_path = os.path.join(c.raw_dir, "table.csv")
        if not os.path.exists(csv_path):
            print(f"[skip] {tag}: 无 {csv_path}")
            continue
        # 清同年代号->校名反查缓存, 避免跨维度读到陈旧映射
        cache = getattr(Crawler, "_code_name_map_cache", None)
        if isinstance(cache, dict):
            cache.pop(year, None)
        with open(csv_path, encoding="utf-8-sig", newline="") as f:
            rows = list(csv.reader(f))
        records = c.rows_to_records(rows)
        write_dataset(records, "data")
        print(f"[ok] {tag}: {len(records)} 条", flush=True)

    print("\n===== 重建 by_school =====", flush=True)
    rebuild_by_school("data")
    print("[done] 福建全部维度重解析完成", flush=True)


if __name__ == "__main__":
    main()
