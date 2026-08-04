"""批量采集福建 2024-2025 全维度投档线(本科/专科 × 物理/历史)。

umi-OCR 本地服务监听 1225 端口(非默认 1224), 通过 umi_url 指定。
每维度: fetch(列表页->zip->PDF->渲染->OCR->解析) -> write_dataset。
2026 专科批官方未发布, 不采集(同安徽/湖北/江苏); 2026 本科批已采集。

    python scripts/crawl_fujian_all.py
"""
from __future__ import annotations

import csv
import os
import sys
import traceback

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from crawler.sources.fujian import Crawler
from crawler.pipeline import write_dataset, rebuild_by_school

UMI_URL = "http://127.0.0.1:1225"

# 2024/2025 全维度(本科/专科 × 物理/历史); 2026 专科未发布、本科 reprocess 用新逻辑
DIMS = [
    (2024, "物理类", "本科批"),
    (2024, "物理类", "高职（专科）批"),
    (2024, "历史类", "本科批"),
    (2024, "历史类", "高职（专科）批"),
    (2025, "物理类", "本科批"),
    (2025, "物理类", "高职（专科）批"),
    (2025, "历史类", "本科批"),
    (2025, "历史类", "高职（专科）批"),
    (2026, "物理类", "本科批"),
    (2026, "历史类", "本科批"),
]


def main() -> None:
    results = []
    for year, cat, batch in DIMS:
        tag = f"{year} {cat} {batch}"
        print(f"\n===== {tag} =====", flush=True)
        try:
            c = Crawler(year=year, category=cat, batch=batch,
                        ocr="umi", umi_url=UMI_URL)
            csv_path = os.path.join(c.raw_dir, "table.csv")
            if os.path.exists(csv_path):
                # table.csv 已有(OCR 过), 免重跑 OCR 直接重解析(用最新 normalizer/_scan_row)
                with open(csv_path, encoding="utf-8-sig", newline="") as f:
                    rows = list(csv.reader(f))
                print(f"[reprocess] {tag}: 读 table.csv {len(rows)} 行", flush=True)
                records = c.rows_to_records(rows)
            else:
                records = c.fetch()
            if not records:
                print(f"[warn] {tag}: 0 条记录", flush=True)
                results.append((tag, 0, "0 records"))
                continue
            write_dataset(records, "data")
            print(f"[ok] {tag}: {len(records)} 条已写出", flush=True)
            results.append((tag, len(records), "ok"))
        except Exception as e:
            print(f"[fail] {tag}: {e}", flush=True)
            traceback.print_exc()
            results.append((tag, 0, f"fail: {e}"))

    print("\n===== 重建 by_school =====", flush=True)
    rebuild_by_school("data")

    print("\n===== 汇总 =====", flush=True)
    for tag, n, st in results:
        print(f"  {tag}: {n} 条 [{st}]", flush=True)
    print("[done] 全部完成", flush=True)


if __name__ == "__main__":
    main()
