"""数据源模板 —— 从 CSV 读取(最常见、最可控的形态)。

预期 CSV 列(列名可在 COLUMNS 里改映射):
    学校代码, 学校名称, 学校所在省份, 最低分, 最低位次, 专业组, 备注

行级元信息(年份/录取省份/科类/批次)通常来自文件名或命令行,
通过构造参数传入。运行示例:

    python -m crawler.cli run \\
        "crawler.sources.template:CsvTemplateSource" \\
        --kwargs csv_path=raw/河北_2024_物理类.csv year=2024 \\
                province=河北 category=物理类 batch=本科批

当你确定采集方式(HTML / Excel / PDF / 接口)后, 仿照本文件新建一个
类即可, 只需实现 fetch() 返回 list[Record], 其余管线复用。
"""

import csv

from ..base import BaseCrawler, Record, to_int
from ..normalizer import clean_school_name, infer_tags


class CsvTemplateSource(BaseCrawler):
    name = "csv_template"

    # 列名映射: Record 字段 -> CSV 表头
    COLUMNS = {
        "school_code": "学校代码",
        "school_name": "学校名称",
        "school_province": "学校所在省份",
        "min_score": "最低分",
        "min_rank": "最低位次",
        "major_group": "专业组",
        "note": "备注",
    }

    def __init__(self, csv_path: str, year: int, province: str,
                 category: str, batch: str = "普通批", **_ignored):
        self.csv_path = csv_path
        self.year = int(year)
        self.province = province
        self.category = category
        self.batch = batch

    def fetch(self) -> list[Record]:
        out: list[Record] = []
        with open(self.csv_path, encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                name = clean_school_name(self._cell(row, "school_name"))
                out.append(Record(
                    school_code=str(self._cell(row, "school_code") or ""),
                    school_name=name,
                    school_province=self._cell(row, "school_province") or "",
                    year=self.year,
                    province=self.province,
                    category=self.category,
                    batch=self.batch,
                    min_score=to_int(self._cell(row, "min_score")),
                    min_rank=to_int(self._cell(row, "min_rank")),
                    major_group=self._cell(row, "major_group") or None,
                    note=self._cell(row, "note") or None,
                    tags=infer_tags(name),
                ))
        print(f"[{self.name}] 读取 {len(out)} 行 <- {self.csv_path}")
        return out

    def _cell(self, row: dict, field: str) -> str:
        v = row.get(self.COLUMNS.get(field, field))
        return v.strip() if isinstance(v, str) else (v or "")
