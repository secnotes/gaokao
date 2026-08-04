"""重新 OCR + 解析福建专科批(2024/2025 × 物理/历史), 修复校名整列丢失。

旧 OCR 用 umi 7-列直方图聚类; 福建专科表左侧装饰列(批次/科类)x 频次压过右侧
数据列, 且校名列紧邻院校代号列, 导致校名列被挤出列中心而整列丢失 -> 34-39% 记录
把专业名当校名(unrepaired)。改用 flat 平铺重构(按 y 分行, 不做列聚类)后, 校名稳定
回表, 下游 _scan_row 按内容模式识别。

复用已缓存的 raw/fujian/<dim>/img/*.jpg(不重新下载/渲染), 覆盖 table.csv + by_province,
最后 rebuild_by_school 重建 by_school(顺带清本次修复后消失的 hash 孤儿文件)。

前置: umi-OCR 本地服务在 http://127.0.0.1:1225。

    python scripts/reprocess_fujian_zhuanke.py
"""
from __future__ import annotations

import glob
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from crawler.sources.fujian import Crawler
from crawler.pipeline import write_dataset, rebuild_by_school
from crawler.utils.io import save_table_csv

UMI_URL = "http://127.0.0.1:1225"

# 福建已采集的专科维度(2026 专科官方未发布, 不含)
DIMS = [
    (2024, "物理类", "高职（专科）批"),
    (2024, "历史类", "高职（专科）批"),
    (2025, "物理类", "高职（专科）批"),
    (2025, "历史类", "高职（专科）批"),
]


def main() -> None:
    results = []
    for year, cat, batch in DIMS:
        tag = f"{year} {cat} {batch}"
        c = Crawler(year=year, category=cat, batch=batch, ocr="umi", umi_url=UMI_URL)
        imgs = sorted(glob.glob(os.path.join(c.raw_dir, "img", "*.jpg")))
        if not imgs:
            print(f"[skip] {tag}: 无缓存图片 {c.raw_dir}/img/")
            results.append((tag, 0, "no images"))
            continue
        # 清同年代号->校名反查缓存: 避免读到旧 table.csv 的陈旧映射(虽是兜底)
        cache = getattr(Crawler, "_code_name_map_cache", None)
        if isinstance(cache, dict):
            cache.pop(year, None)
        print(f"\n===== {tag}: 重新 OCR {len(imgs)} 页 (flat) =====", flush=True)
        rows = c.ocr_images(imgs)
        save_table_csv(rows, os.path.join(c.raw_dir, "table.csv"))
        print(f"[fujian] OCR 合计 {len(rows)} 行, 解析...", flush=True)
        records = c.rows_to_records(rows)
        write_dataset(records, "data")
        print(f"[ok] {tag}: {len(records)} 条已写出", flush=True)
        results.append((tag, len(records), "ok"))

    print("\n===== 重建 by_school =====", flush=True)
    rebuild_by_school("data")

    print("\n===== 汇总 =====", flush=True)
    for tag, n, st in results:
        print(f"  {tag}: {n} 条 [{st}]", flush=True)
    print("[done] 福建专科数据重生成完成", flush=True)


if __name__ == "__main__":
    main()
