"""续跑安徽 OCR: 用 LLM 后端处理剩余图片, 接续已有 paddle 输出.

设计:
- 不动 crawler/sources/anhui.py 主流程
- 复用 Crawler.extract_images / ocr_images / rows_to_records
- 新 rows append 到现有 table.csv, 最后整批重解析 + write_dataset
- write_dataset 会覆盖 by_province (因整张图集已合并); by_school 自动跨次合并

用法(在项目根):
    .venv/bin/python scripts/continue_anhui_llm.py                    # 默认 LLM 跑图 3-17
    .venv/bin/python scripts/continue_anhui_llm.py --start-index 3   # 同上
    .venv/bin/python scripts/continue_anhui_llm.py --start-index 5 --max-images 5  # 分批
"""
from __future__ import annotations

import argparse
import csv
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from crawler.sources.anhui import Crawler
from crawler.pipeline import write_dataset


def main() -> None:
    p = argparse.ArgumentParser(description="续跑安徽 OCR (LLM 后端)")
    p.add_argument("--year", type=int, default=2026)
    p.add_argument("--category", default="物理类")
    p.add_argument("--batch", default="普通本科批")
    p.add_argument("--ocr", default="llm", help="OCR 后端: llm/paddle/auto")
    p.add_argument("--start-index", type=int, default=3,
                   help="从第 N 张图开始处理 (1-indexed, 默认 3 = 接续 paddle 已跑的前 2 张)")
    p.add_argument("--max-images", type=int, default=0,
                   help="本次最多处理几张图 (0=到末尾, 分批调试用)")
    args = p.parse_args()

    crawler = Crawler(
        year=args.year, category=args.category, batch=args.batch,
        ocr=args.ocr,
    )

    # 1. 匹配文章, 拿到全部图 URL
    articles = crawler.list_articles()
    if not articles:
        raise SystemExit("未匹配到文章")
    article = articles[0]
    print(f"[continue] 文章: {article['title']} ({article['date']})")
    all_urls = crawler.extract_images(article["url"])
    print(f"[continue] 文章共 {len(all_urls)} 张图")

    # 2. 切片
    start = max(1, args.start_index)
    if args.max_images:
        end_idx = min(start - 1 + args.max_images, len(all_urls))
    else:
        end_idx = len(all_urls)
    new_urls = all_urls[start - 1:end_idx]
    print(f"[continue] 本次处理: 第 {start} ~ {end_idx} 张, 共 {len(new_urls)} 张")
    if not new_urls:
        print("[continue] 切片后无图片可处理")
        return

    # 3. OCR 新图片 (后端会自动切块; 已下载的图被缓存跳过)
    #    start_index 保证图片编号与文章原图一致, 避免与 paddle 已跑的 1~2 冲突
    new_rows = crawler.ocr_images(new_urls, start_index=start)
    print(f"[continue] LLM OCR 合计: {len(new_rows)} 行")

    # 4. 追加到 table.csv (保留已有 paddle 行)
    csv_path = os.path.join(crawler.raw_dir, "table.csv")
    os.makedirs(os.path.dirname(csv_path), exist_ok=True)
    n_before = 0
    if os.path.exists(csv_path):
        with open(csv_path, encoding="utf-8-sig", newline="") as f:
            n_before = sum(1 for _ in csv.reader(f))
    with open(csv_path, "a", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        for r in new_rows:
            w.writerow(r)
    print(f"[continue] table.csv: {n_before} 行 -> 新增 {len(new_rows)} 行 ({csv_path})")

    # 5. 读完整 table.csv, 重解析为 Record
    with open(csv_path, encoding="utf-8-sig", newline="") as f:
        all_rows = [row for row in csv.reader(f)]
    print(f"[continue] table.csv 现共 {len(all_rows)} 行 (含旧 paddle)")
    records = crawler.rows_to_records(all_rows)
    print(f"[continue] 解析得到 {len(records)} 条 Record")

    # 6. 写数据集 (覆盖 by_province/anhui/2026_physics.json; by_school 自动合并)
    write_dataset(records, "data")
    print("[continue] ✅ 完成")


if __name__ == "__main__":
    main()