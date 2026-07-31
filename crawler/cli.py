"""命令行入口。

常用:
    # 列出已注册的省份爬虫
    python -m crawler.cli provinces

    # 运行某省爬虫并导出 JSON(各省参数不同, --kwargs 透传)
    python -m crawler.cli run-province anhui --kwargs year=2026 category=物理类

    # 通用数据源(模块:类名)
    python -m crawler.cli run "crawler.sources.template:CsvTemplateSource" \\
        --kwargs csv_path=raw/x.csv year=2024 province=河北 category=物理类

    # 仅重建 index.json
    python -m crawler.cli index
"""

from __future__ import annotations

import argparse
import importlib
import inspect
import sys

from .pipeline import build_index, write_dataset, rebuild_by_school
from .base import Record
from .registry import list_provinces, get_crawler


def _parse_kwargs(items: list[str]) -> dict:
    kw: dict = {}
    for item in items:
        key, _, val = item.partition("=")
        if not key:
            continue
        if key in ("year", "max_pages"):
            val = int(val)
        kw[key] = val
    return kw


def _invoke_source(spec: str, kwargs: dict) -> list[Record]:
    module, _, obj = spec.partition(":")
    mod = importlib.import_module(module)
    target = getattr(mod, obj) if obj else getattr(mod, "build", None)
    if target is None:
        raise SystemExit(f"找不到数据源: {spec}")
    if inspect.isclass(target):
        return target(**kwargs).fetch()
    return target(**kwargs) if kwargs else target()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="crawler", description="高考投档线采集与导出")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("provinces", help="列出已注册的省份爬虫")

    rp = sub.add_parser("run-province", help="运行某省爬虫并导出 JSON")
    rp.add_argument("code", help="省份代码, 如 anhui / hebei")
    rp.add_argument("--data-dir", default="data")
    rp.add_argument("--kwargs", nargs="*", default=[], help="透传给爬虫的 key=value")

    run_p = sub.add_parser("run", help="运行通用数据源并导出 JSON")
    run_p.add_argument("source", help="'模块:类名' / '模块:函数' / '模块'")
    run_p.add_argument("--data-dir", default="data")
    run_p.add_argument("--kwargs", nargs="*", default=[], help="key=value 参数列表")

    idx_p = sub.add_parser("index", help="仅重建 index.json")
    idx_p.add_argument("--data-dir", default="data")

    rb_p = sub.add_parser(
        "rebuild-schools",
        help="从 by_province 完全重建 by_school + schools_index (清理脏数据)")
    rb_p.add_argument("--data-dir", default="data")

    args = parser.parse_args(argv)

    if args.cmd == "provinces":
        provs = list_provinces()
        print("已注册省份爬虫:", ", ".join(provs) or "(无)")
        print("新增省份: 在 crawler/sources/ 下新建 <拼音代码>.py")
        return 0

    if args.cmd == "run-province":
        crawler_cls = get_crawler(args.code)
        records = crawler_cls(**_parse_kwargs(args.kwargs)).fetch()
        if not records:
            print("[warn] 该省爬虫返回 0 条记录")
            return 0
        write_dataset(records, args.data_dir)
        return 0

    if args.cmd == "index":
        build_index(args.data_dir)
        print("[done] index.json 已重建")
        return 0

    if args.cmd == "rebuild-schools":
        rebuild_by_school(args.data_dir)
        return 0

    # run (通用数据源)
    records = _invoke_source(args.source, _parse_kwargs(args.kwargs))
    if not records:
        print("[warn] 数据源返回 0 条记录, 未写出任何文件")
        return 0
    write_dataset(records, args.data_dir)
    return 0


if __name__ == "__main__":
    sys.exit(main())
