"""数据模型与数据源基类。

一条 Record = 某校在某省/某年/某科类/某批次下的一条投档记录。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field, asdict
from typing import Optional


@dataclass
class Record:
    # —— 学校信息 ——
    school_code: str                       # 国标码/院校代码
    school_name: str                       # 院校名称
    school_province: str = ""              # 院校所在地(省份)

    # —— 投档维度 ——
    year: int = 0                          # 录取年份
    province: str = ""                     # 录取省份(考生所在省)
    category: str = ""                     # 科类中文名: 物理类/历史类/理科/文科/综合
    batch: str = "普通批"                  # 批次: 普通批/本科批/本科一批...

    # —— 投档数据 ——
    min_score: Optional[int] = None        # 最低投档分
    min_rank: Optional[int] = None         # 最低投档位次

    # —— 附加 ——
    tags: list = field(default_factory=list)         # 985/211/双一流...
    major_group: Optional[str] = None                # 院校专业组(新高考)
    note: Optional[str] = None                       # 备注(如中外合作/医学类)

    # —— 数据溯源(这条记录从哪来、被修过哪里) ——
    origin: str = "ocr"              # ocr=直出可信 / cleaned=规则修复 / llm=LLM修复 / unrepaired=未修复
    fixes: list = field(default_factory=list)  # 具体修复项, 如 ["school_name:fuzzy","major_group","note"]

    def to_dict(self) -> dict:
        return asdict(self)


class BaseCrawler(ABC):
    """数据源基类。

    每个具体数据源继承本类并实现 fetch(), 返回一组 Record。
    常见实现形态见 sources/template.py:
      - HTML 表格: requests + BeautifulSoup
      - Excel/CSV: pandas / csv
      - PDF:       先转文本(pdfplumber) 再解析
      - 接口:      requests 直接取 JSON
    """

    name: str = "base"

    @abstractmethod
    def fetch(self) -> list[Record]:
        """采集并返回 Record 列表(尚未去重/导出)。"""
        raise NotImplementedError


def to_int(value) -> Optional[int]:
    """宽松地把单元格转成 int, 失败返回 None。"""
    if value is None:
        return None
    s = str(value).strip().replace(",", "")
    if s in ("", "-", "—", "无"):
        return None
    try:
        return int(float(s))
    except (TypeError, ValueError):
        return None
