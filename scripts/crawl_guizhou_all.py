"""批量采集贵州 2024-2026 全维度(本科/专科普通批 × 物理/历史)。

列表页翻页找「贵州省YYYY年高考普通类{batch}投档情况」(2024 标题不同, 兼容) 文章 ->
文章挂两份文本型 PDF(物理/历史, 科类在文件名或 PDF 首行) -> pymupdf find_tables 解析 ->
Record(按专业投档; 本地院校码->国标码; 有分数+位次; 专业代号/名称清洗)。

物理/历史各一份 PDF, 一次 run 出两科。PDF 已缓存则复用(仅重解析)。

    python scripts/crawl_guizhou_all.py
"""
from __future__ import annotations

import os
import sys
import traceback

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from crawler.sources.guizhou import Crawler
from crawler.pipeline import write_dataset, rebuild_by_school

# (年, 批次): 一次 run 出物理+历史两科
DIMS = [
    (2024, "本科批"), (2024, "高职专科批"),
    (2025, "本科批"), (2025, "高职专科批"),
    (2026, "本科批"),                       # 已有, 缓存
    (2026, "高职专科批"),                   # 可能未发布
]


def main() -> None:
    results = []
    for year, batch in DIMS:
        tag = f"{year} {batch}"
        print(f"\n===== {tag} =====", flush=True)
        try:
            c = Crawler(year=year, batch=batch)      # category 留空 -> 出两科
            records = c.fetch()
            write_dataset(records, "data")
            print(f"[ok] {tag}: {len(records)} 条", flush=True)
            results.append((tag, len(records), "ok"))
        except SystemExit as e:
            print(f"[skip] {tag}: {e}", flush=True)
            results.append((tag, 0, f"skip: {e}"))
        except Exception as e:
            print(f"[fail] {tag}: {e}", flush=True)
            traceback.print_exc()
            results.append((tag, 0, f"fail: {e}"))

    print("\n===== 重建 by_school =====", flush=True)
    rebuild_by_school("data")

    print("\n===== 汇总 =====", flush=True)
    for tag, n, st in results:
        print(f"  {tag}: {n} 条 [{st}]", flush=True)
    print("[done]", flush=True)


if __name__ == "__main__":
    main()
