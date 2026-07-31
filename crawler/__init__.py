"""高考投档线采集与导出框架。

数据流:
    数据源(BaseCrawler.fetch -> list[Record])
        -> pipeline.write_dataset  (去重 / 分组)
        -> data/by_province/<省>/<年>_<科类slug>.json   (按省查校用)
        -> data/by_school/<学校代码>.json               (搜校查分用)
        -> data/schools_index.json                       (搜索联想用)
        -> data/index.json                               (省份/年份/科类目录)

详见 README.md。
"""

from .base import Record, BaseCrawler
from .pipeline import write_dataset, build_index

__all__ = ["Record", "BaseCrawler", "write_dataset", "build_index"]
