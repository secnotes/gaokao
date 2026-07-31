"""生成"示例数据"以便开箱预览站点。

⚠️ 数据为虚构, 仅用于演示 UI 与数据结构, 不要用于真实参考。
真实数据请通过爬虫数据源(crawler.sources.*)采集。

用法(在项目根目录):
    python3 scripts/generate_sample_data.py
之后 data/ 下会生成 by_province/、by_school/、schools_index.json、index.json。
"""

import os
import sys

# 让脚本能在任意目录运行
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from crawler.base import Record
from crawler.normalizer import infer_tags
from crawler.pipeline import write_dataset

# (国标码, 校名, 所在地, 该校在"河北2024物理类"的基准分)
SCHOOLS = [
    ("10001", "北京大学",       "北京", 688),
    ("10003", "清华大学",       "北京", 690),
    ("10002", "中国人民大学",   "北京", 670),
    ("10006", "北京航空航天大学", "北京", 662),
    ("10007", "北京理工大学",   "北京", 658),
    ("10010", "北京化工大学",   "北京", 580),
    ("10248", "上海交通大学",   "上海", 686),
    ("10246", "复旦大学",       "上海", 684),
    ("10269", "华东师范大学",   "上海", 648),
    ("10335", "浙江大学",       "浙江", 682),
    ("10486", "武汉大学",       "湖北", 650),
    ("10558", "中山大学",       "广东", 645),
    ("10698", "西安交通大学",   "陕西", 652),
    ("10730", "兰州大学",       "甘肃", 610),
    ("11117", "扬州大学",       "江苏", 520),
]

# (录取省份, 科类, 该组合覆盖的年份)
COMBOS = [
    ("河北", "物理类", [2024, 2023, 2022]),
    ("河北", "历史类", [2024, 2023, 2022]),
    ("广东", "物理类", [2024]),
    ("山东", "综合",   [2024]),
]

PROV_OFFSET = {"河北": 0, "广东": -3, "山东": 2}


def _score(base: int, prov: str, cat: str, year: int) -> int:
    cat_off = -45 if cat == "历史类" else 0          # 历史类分数整体偏低
    year_off = (year - 2024) * 3                      # 年份越早分越低(虚构趋势)
    return int(base + PROV_OFFSET.get(prov, 0) + cat_off + year_off)


def _rank(score: int) -> int:
    # 位次随分数单调下降(虚构映射)
    return max(30, round(1200 - (score - 540) * 7))


def build() -> list[Record]:
    recs: list[Record] = []
    for prov, cat, years in COMBOS:
        for year in years:
            for code, name, loc, base in SCHOOLS:
                score = _score(base, prov, cat, year)
                recs.append(Record(
                    school_code=code,
                    school_name=name,
                    school_province=loc,
                    year=year,
                    province=prov,
                    category=cat,
                    batch="本科批",
                    min_score=score,
                    min_rank=_rank(score),
                    tags=infer_tags(name),
                    note="示例数据(虚构)",
                ))
    return recs


if __name__ == "__main__":
    data_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")
    write_dataset(build(), data_dir)
    print("示例数据已生成于:", data_dir)
