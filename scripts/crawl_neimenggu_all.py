"""批量采集内蒙古 2025 普通高考投档线(本科+专科, 物理+历史)。

查询页提取数据页链接 -> 每个数据页 AJAX 加载 td.json -> 合并过滤普通类 -> Record。
2026 未公布会自动跳过。

    python scripts/crawl_neimenggu_all.py
"""
from __future__ import annotations

import os
import sys
import traceback

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from crawler.sources.neimenggu import Crawler
from crawler.pipeline import write_dataset, rebuild_by_school

DIMS = [
    (2025,),           # 已有
    (2026,),           # 可能未发布
]


def main() -> None:
    results = []
    for dim in DIMS:
        year = dim[0]
        tag = f"{year}"
        print(f"\n===== {tag} =====", flush=True)
        try:
            c = Crawler(year=year)
            records = c.fetch()
            if records:
                write_dataset(records, "data")
            print(f"[ok] {tag}: {len(records)} 条", flush=True)
            results.append((tag, len(records), "ok" if records else "skip(未发布)"))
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
