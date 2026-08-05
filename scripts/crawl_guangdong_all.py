"""批量采集广东 2024-2026 全维度(本科/专科 × 物理/历史)。

列表页找「我省YYYY年普通高考本科批次正式投档」(本科, 标题含年份) / 「我省专科批次
普通类及艺体类正式投档」(专科, 标题无年份, 靠发布日期区分) -> 普通类 历史/物理 PDF
附件 -> fitz 解析 -> Record(国标码直用 + 选科/备注分离)。

2026 专科若未发布会自动跳过(文章找不到)。本科维度 file.pdf 已缓存则复用。

    python scripts/crawl_guangdong_all.py
"""
from __future__ import annotations

import os
import sys
import traceback

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from crawler.sources.guangdong import Crawler
from crawler.pipeline import write_dataset, rebuild_by_school

DIMS = [
    (2024, "物理类", "本科批"), (2024, "历史类", "本科批"),
    (2024, "物理类", "专科批"), (2024, "历史类", "专科批"),
    (2025, "物理类", "本科批"), (2025, "历史类", "本科批"),
    (2025, "物理类", "专科批"), (2025, "历史类", "专科批"),
    (2026, "物理类", "本科批"), (2026, "历史类", "本科批"),   # 已有, 缓存 PDF
    (2026, "物理类", "专科批"), (2026, "历史类", "专科批"),   # 可能未发布
]


def main() -> None:
    results = []
    for year, cat, batch in DIMS:
        tag = f"{year} {cat} {batch}"
        print(f"\n===== {tag} =====", flush=True)
        try:
            c = Crawler(year=year, category=cat, batch=batch)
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
