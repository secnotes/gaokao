"""批量采集海南 2024-2026 全维度(本科/专科普通批, 综合 3+3 单科类)。

列表页翻页找「YYYY年海南省普通高校招生录取本科普通批/高职(专科)批...平行志愿院校
专业组投档[最低分|分数线]」文章(排除征集/预科/提前/专项/艺体) -> 2026 xls 附件 /
2024-2025 内嵌 HTML 表格 -> Record(院校本地码->国标码; 900分制标准分; 无位次;
科目要求代码解码进 major_group)。

2026 专科若未发布会自动跳过(文章找不到)。article.html / file.xls 已缓存则复用。

    python scripts/crawl_hainan_all.py
"""
from __future__ import annotations

import os
import sys
import traceback

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from crawler.sources.hainan import Crawler
from crawler.pipeline import write_dataset, rebuild_by_school

# (年, 批次): 海南 3+3 综合(单科类), 一次 run 出一个维度
DIMS = [
    (2024, "本科普通批"), (2024, "高职专科批"),
    (2025, "本科普通批"), (2025, "高职专科批"),
    (2026, "本科普通批"),                       # 已有, 缓存
    (2026, "高职专科批"),                       # 可能未发布
]


def main() -> None:
    results = []
    for year, batch in DIMS:
        tag = f"{year} {batch}"
        print(f"\n===== {tag} =====", flush=True)
        try:
            c = Crawler(year=year, batch=batch)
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
