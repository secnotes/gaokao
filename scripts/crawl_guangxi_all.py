"""批量采集广西 2024-2026 全维度(本科/专科普通批, 一次出物理+历史两科)。

列表页(gb18030)翻页找「YYYY年本科普通批/高职高专普通批院校专业组投档最低分数线
（首选物理/历史科目组）」文章(排除征集/提前/艺术/体育) -> 文章内嵌 HTML 表格解析 ->
Record(院校代码=国标码直用; 无位次; 物理/历史各一篇, 一次 fetch 出两科)。

2026 专科若未发布会自动跳过(文章找不到)。文章 HTML 已缓存则复用。

    python scripts/crawl_guangxi_all.py
"""
from __future__ import annotations

import os
import sys
import traceback

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from crawler.sources.guangxi import Crawler
from crawler.pipeline import write_dataset, rebuild_by_school

# (年, 批次): 一次 run 出物理+历史两科(物理/历史各一篇文章)
DIMS = [
    (2024, "本科普通批"), (2024, "高职高专普通批"),
    (2025, "本科普通批"), (2025, "高职高专普通批"),
    (2026, "本科普通批"),                       # 已有, 缓存 HTML
    (2026, "高职高专普通批"),                   # 可能未发布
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
