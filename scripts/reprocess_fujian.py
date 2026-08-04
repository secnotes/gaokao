"""重新解析福建 table.csv(免重跑 OCR), 用增强后的 normalizer 修复 unrepaired 校名。

读 raw/fujian/<dim>/table.csv -> Crawler.rows_to_records(走新 normalizer) -> write_dataset
覆盖福建 by_province + by_school 福建维度替换; 最后 rebuild_by_school 从 by_province 完全
重建 by_school, 清理本次修复后不再产出的 hash 兜底孤儿文件(如 1_*.json / s_*.json)。

用途: normalizer 校名清洗增强(形近字/残括号/branch 后缀)后, 免重跑 OCR 重新生成福建数据。

    python scripts/reprocess_fujian.py
"""
from __future__ import annotations

import csv
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from crawler.sources.fujian import Crawler
from crawler.pipeline import write_dataset, rebuild_by_school


# 福建已采集的维度: (year, category, batch)
DIMS = [
    (2026, "物理类", "本科批"),
    (2026, "历史类", "本科批"),
]


def main() -> None:
    for year, category, batch in DIMS:
        crawler = Crawler(year=year, category=category, batch=batch)
        csv_path = os.path.join(crawler.raw_dir, "table.csv")
        if not os.path.exists(csv_path):
            print(f"[skip] {year} {category} {batch}: {csv_path} 不存在")
            continue
        with open(csv_path, encoding="utf-8-sig", newline="") as f:
            rows = [row for row in csv.reader(f)]
        print(f"[fujian] {year} {category} {batch}: 读 {len(rows)} 行 <- {csv_path}")
        records = crawler.rows_to_records(rows)
        print(f"[fujian] 解析 {len(records)} 条记录, 写数据集...")
        write_dataset(records, "data")

    # 从 by_province 完全重建 by_school, 清理本次修复后产生的 hash 孤儿文件
    print("[rebuild] 从 by_province 重建 by_school (清理 hash 孤儿)...")
    rebuild_by_school("data")
    print("[done] 福建数据重解析完成")


if __name__ == "__main__":
    main()
