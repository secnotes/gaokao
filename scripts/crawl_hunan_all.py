"""批量采集湖南 2024-2026 全维度(本科/专科, 一次出物理+历史两科)。

列表页(http://jyt.hunan.gov.cn, 站点 HTTPS 的 TLS 握手坏故走明文)找「湖南省YYYY年
普通高校招生本科批/高职专科批(普通类)第一次投档分数线」文章 -> zip(2026)/直接 xlsx
(2024/2025) 附件 -> strict-OOXML 解析 -> Record(本地院校代号->国标码; 无位次; 一表含两科,
按"首选物理/首选历史"区分, 一次 fetch 出物理+历史)。

2026 专科若未发布会自动跳过(文章找不到)。file.xlsx 已缓存则复用。

    python scripts/crawl_hunan_all.py
"""
from __future__ import annotations

import os
import sys
import traceback

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from crawler.sources.hunan import Crawler
from crawler.pipeline import write_dataset, rebuild_by_school

# (年, 批次): 一次 run 出物理+历史两科(同张 xlsx)
DIMS = [
    (2024, "本科批"), (2024, "高职专科批"),
    (2025, "本科批"), (2025, "高职专科批"),
    (2026, "本科批"),                       # 已有, 缓存 xlsx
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
