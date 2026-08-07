"""批量采集新疆 2024-2026 全维度(本科一批/二批/专科, 文科+理科)。

列表页翻页找「YYYY年普通高校招生普通类{batch}投档情况」文章 -> 2026 文本型 PDF / 2024-2025
图片(需OCR, 自动跳过) -> pymupdf 解析 -> Record(按校投档; 本地院校码->国标码; 无位次;
本科一批次/二批次作独立层次 benke1/benke2)。

2024/2025 为图片维度(无 PDF)会自动跳过(返回 0 条); 2026 专科若未发布也会跳过。
PDF 已缓存则复用。

    python scripts/crawl_xinjiang_all.py
"""
from __future__ import annotations

import os
import sys
import traceback

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from crawler.sources.xinjiang import Crawler
from crawler.pipeline import write_dataset, rebuild_by_school

# (年, 批次): 一次 run 出文科+理科两科(本科=一批次+二批次两篇文章)
DIMS = [
    (2024, "本科批"), (2024, "高职专科批"),
    (2025, "本科批"), (2025, "高职专科批"),
    (2026, "本科批"),                       # 已有, 缓存 PDF
    (2026, "高职专科批"),                   # 可能未发布
]


def main() -> None:
    results = []
    for year, batch in DIMS:
        tag = f"{year} {batch}"
        print(f"\n===== {tag} =====", flush=True)
        try:
            c = Crawler(year=year, batch=batch)
            records = c.fetch()
            if records:
                write_dataset(records, "data")
            print(f"[ok] {tag}: {len(records)} 条", flush=True)
            results.append((tag, len(records), "ok" if records else "skip(图片/未发布)"))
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
