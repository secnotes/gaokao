"""省份爬虫注册表(自动发现)。

约定: 每个省份爬虫是 crawler/sources/<拼音代码>.py, 满足两点:
  1. 模块级常量 PROVINCE = "<拼音代码>"   (与 constants.PROVINCES 一致)
  2. 定义 class Crawler(BaseCrawler)        (各省自己的采集逻辑)

之后即可被自动发现:
    python -m crawler.cli provinces
    python -m crawler.cli run-province anhui --year 2026 --category 物理类

新增一个省 = 在 sources/ 下加一个文件, 无需改动别处。
"""

from __future__ import annotations

import importlib
import pkgutil

from . import sources
from .base import BaseCrawler


def _scan() -> dict[str, type[BaseCrawler]]:
    found: dict[str, type[BaseCrawler]] = {}
    for mod_info in pkgutil.iter_modules(sources.__path__):
        name = mod_info.name
        if name.startswith("_") or name == "template":
            continue
        try:
            mod = importlib.import_module(f"crawler.sources.{name}")
        except Exception as e:  # 某模块依赖未装等情况, 跳过但不中断
            print(f"[registry] 跳过 {name}: {e}")
            continue
        prov = getattr(mod, "PROVINCE", None)
        cls = getattr(mod, "Crawler", None)
        if prov and isinstance(cls, type) and issubclass(cls, BaseCrawler):
            found[prov] = cls
    return found


def list_provinces() -> list[str]:
    return sorted(_scan().keys())


def get_crawler(prov_code: str) -> type[BaseCrawler]:
    crawlers = _scan()
    if prov_code not in crawlers:
        raise SystemExit(
            f"未找到省份爬虫「{prov_code}」。已注册: {', '.join(crawlers) or '(无)'}\n"
            f"新建 crawler/sources/{prov_code}.py 即可添加。"
        )
    return crawlers[prov_code]
