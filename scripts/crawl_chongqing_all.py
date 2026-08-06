"""批量采集重庆 2024-2026 全维度(本科/专科普通批 × 物理/历史)。

列表页翻页找「YYYY年重庆市普通高校招生信息表本科批/高职专科批-物理/历史-平行志愿」
PDF(排除征集/艺术/体育/提前/公安/降分) -> pymupdf find_tables 解析 -> Record(按专业投档;
本地院校码->国标码; 无位次; 校名剥备注型后缀保留地名/校区; 专业代号/名称去水印)。

物理/历史各一份 PDF, 一次 run 出两科。file.pdf 已缓存则复用(仅重解析)。

    python scripts/crawl_chongqing_all.py
"""
from __future__ import annotations

import os
import sys
import traceback

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from crawler.sources.chongqing import Crawler
from crawler.pipeline import write_dataset, rebuild_by_school

# (年, 批次): 一次 run 出物理+历史两科
DIMS = [
    (2024, "本科批"), (2024, "高职专科批"),
    (2025, "本科批"), (2025, "高职专科批"),
    (2026, "本科批"), (2026, "高职专科批"),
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
