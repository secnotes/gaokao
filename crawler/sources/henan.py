"""河南省投档线爬虫(河南省阳光高考信息平台 gaokao.haedu.cn)。

河南官网不发布投档线; 本数据源为「河南省阳光高考」的「在豫招生院校投档分数查询」
https://gaokao.haedu.cn/ctd/ 。该站是 Vue SPA, 数据由 4 个 POST(form-urlencoded,
仅需 UA)接口提供:

    POST /api/yggk/submit/year       -> 可选年份 [2014..2025]
    POST /api/yggk/submit/science    -> 科类 (year=) ; 2025=[历史,物理], <=2024=[文科,理科]
    POST /api/yggk/submit/batch      -> 批次 (year=&science_class=)
    POST /api/yggk/submit            -> 主查询 (year&science_class&batch&page&num)
                                        返回 {list:[{school_code,school_name,min_score,
                                        min_score_precedence,science_class,batch,...}], total}

反爬: 静态字体 wryh.ttf 把数字 + 部分高频汉字映射到韩文区码点。解码见
``crawler/utils/henan_font.py``(数字用 year 已知明文, 汉字用学校库字典传播 +
NCC 兜底)。school_code 为明文(河南本省院校代号)。

流程:
    1. bootstrap 数字码点(探测多个年份的 year 已知明文, 冷启动一次, 之后走缓存)
    2. 分页抓 /yggk/submit(num=500) -> 全量混淆记录
    3. 建字体 char_map(字典传播, 按字体哈希缓存)
    4. 逐条解码 + resolve_school 补国标码/省份/标签 -> Record(origin=json/cleaned)

维度: 一次 fetch() 产出一个 (year, category, batch)。河南 2025 起新高考(物理/历史),
2024 及以前老高考(文科/理科)——科类由调用方按年份传(见 CATEGORY_TO_SCIENCE)。

独立运行:
    python -m crawler.sources.henan --year 2025 --category 物理类
    python -m crawler.sources.henan --year 2025 --category 物理类 --list-dims
通过注册表:
    python -m crawler.cli run-province henan --kwargs year=2025 category=物理类
"""

from __future__ import annotations

import argparse
import os
import re
import time

from ..base import BaseCrawler, Record
from ..constants import CATEGORY_SLUG, batch_slug
from ..normalizer import resolve_school, ensure_code, set_year
from ..utils import henan_font
from ..utils.io import save_source_meta

PROVINCE = "henan"

API_BASE = "https://www.gaokao.haedu.cn/api"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120 Safari/537.36")

# 项目科类(Record.category 用) -> 接口 science_class 参数(裸称, 不带"类")
CATEGORY_TO_SCIENCE = {
    "物理类": "物理", "历史类": "历史",
    "文科": "文科", "理科": "理科", "综合": "综合",
}

# 数字 bootstrap 探测年份(并集覆盖 0-9): 2014(2014) 2016 2017 2018 2019 2023 2025
DIGIT_PROBE_YEARS = [2014, 2016, 2017, 2018, 2019, 2023, 2025]

# 河南位次上限(本科批约 50 万以内), 超出视为解码/列错位, 置 None
RANK_SANITY = 2_000_000
SCORE_SANITY = (100, 800)

_PAREN = re.compile(r"[（(][^（）()]*[)）]")


def _core_name(name: str) -> str:
    """去掉括号备注(中外合作办学/办学地点/联办等), 留核心校名供身份解析。

    河南接口把合作办学/校区等信息直接拼在校名后的括号里; 这些长备注会让
    resolve_school 的模糊匹配失败。先用完整名解析, 失败再退到核心名。
    """
    s = _PAREN.sub("", name).strip()
    return s or name


def _resolve(name: str) -> dict:
    """先按完整校名解析, 命中失败再退到去括号核心名(保国标码/标签)。"""
    info = resolve_school(name)
    if info["match_type"] != "none":
        return info
    core = _core_name(name)
    if core and core != name:
        info2 = resolve_school(core)
        if info2["match_type"] != "none":
            return info2
    return info


def _post(path: str, params: dict, retries: int = 3,
          timeout: float = 30.0, delay: float = 0.25) -> dict:
    """POST form-urlencoded; 返回 {code,msg,data}. 带 UA + 退避重试。"""
    import requests
    url = f"{API_BASE}/{path}"
    last = None
    for _ in range(retries):
        try:
            time.sleep(delay)
            r = requests.post(url, data=params, timeout=timeout,
                              headers={"User-Agent": UA})
            r.raise_for_status()
            return r.json()
        except (requests.RequestException, ValueError) as e:
            last = e
            time.sleep(1.0)
    raise RuntimeError(f"接口请求失败 {url}: {last}")


def _years() -> list[int]:
    d = _post("yggk/submit/year", {})
    return list(d.get("data") or [])


def _sciences(year: int) -> list[str]:
    d = _post("yggk/submit/science", {"year": year})
    return list(d.get("data") or [])


def _batches(year: int, science: str) -> list[str]:
    d = _post("yggk/submit/batch", {"year": year, "science_class": science})
    return list(d.get("data") or [])


def _query(year: int, science: str, batch: str, page: int,
           num: int, school_name: str = "") -> dict:
    """主查询, 返回 {list:[...], total}。"""
    params = {"year": year, "science_class": science, "batch": batch,
              "page": page, "num": num}
    if school_name:
        params["school_name"] = school_name
    d = _post("yggk/submit", params)
    data = d.get("data") or {}
    return {"list": data.get("list") or [], "total": data.get("total") or 0}


class Crawler(BaseCrawler):
    name = "henan"

    def __init__(self, year: int = 2025, category: str = "物理类",
                 batch: str = "普通本科批", num: int = 500,
                 raw_dir: str | None = None, **_ignored):
        self.year = int(year)
        self.category = category
        self.batch = batch
        self.num = int(num)
        self.science = CATEGORY_TO_SCIENCE.get(category, category.replace("类", ""))
        slug = CATEGORY_SLUG.get(category, "other")
        bslug = batch_slug(self.batch)
        self.raw_dir = raw_dir or os.path.join(
            "raw", "henan", f"{self.year}_{slug}_{bslug}")

    # ---------- 数字 bootstrap ----------
    def _bootstrap_digits(self, sample_item: dict) -> dict[int, str]:
        """探测多个年份的 year 已知明文 -> 全 10 个数字码点。

        sample_item: 本维度第一条记录(用于校验)。先校验硬编码 DEFAULT_DIGIT_MAP
        对本年度是否仍成立(字体未轮换); 成立则直接用, 省 7 次探测请求。
        """
        default = henan_font.DEFAULT_DIGIT_MAP
        resp_year = (sample_item or {}).get("year", "")
        if henan_font.verify_digit_map(default, resp_year, self.year):
            return dict(default)
        # 字体疑似轮换: 探测重建
        pairs = []
        for y in DIGIT_PROBE_YEARS:
            sci = "物理" if y >= 2025 else "理科"
            bt = "普通本科批" if y >= 2025 else "本科一批"
            try:
                q = _query(y, sci, bt, page=1, num=1)
                if q["list"]:
                    pairs.append((y, q["list"][0].get("year", "")))
            except RuntimeError:
                continue
            if len(henan_font.build_digit_map(pairs)) >= 10:
                break
        dm = henan_font.build_digit_map(pairs)
        if not henan_font.verify_digit_map(dm, resp_year, self.year):
            raise RuntimeError(
                "数字码点校验失败: 站点字体可能已更换, 请重删 data_ref/henan_font_map.json "
                "并重跑, 或核查 henan_font.DEFAULT_DIGIT_MAP。"
            )
        return dm

    # ---------- 抓全量 ----------
    def fetch_all(self) -> list[dict]:
        """分页抓本维度全量记录(混淆态)。"""
        first = _query(self.year, self.science, self.batch, page=1, num=self.num)
        total = first["total"]
        items = list(first["list"])
        pages = max(1, (total + self.num - 1) // self.num)
        print(f"[henan] {self.year} {self.category} {self.batch}: "
              f"total={total}, 抓 {pages} 页(num={self.num})", flush=True)
        for p in range(2, pages + 1):
            q = _query(self.year, self.science, self.batch, page=p, num=self.num)
            items.extend(q["list"])
            if not q["list"]:
                break
        return items

    # ---------- 单条 -> 解码后的中间行 ----------
    def _decode_item(self, item: dict, char_map: dict[int, str],
                     digit_map: dict[int, str]) -> dict | None:
        """混淆记录 -> 解码中间行 {name, score, rank, info}。脏行返回 None。"""
        name = henan_font.decode(item.get("school_name", ""), char_map).strip()
        score = henan_font.decode_int(item.get("min_score"), digit_map)
        if not name or len(name) < 2 or name.isdigit():
            return None
        if score is None or not (SCORE_SANITY[0] <= score <= SCORE_SANITY[1]):
            return None  # 无有效投档分
        rank = henan_font.decode_int(item.get("min_score_precedence"), digit_map)
        if rank is not None and rank > RANK_SANITY:
            rank = None
        return {"name": name, "score": score, "rank": rank,
                "info": _resolve(name)}

    # ---------- 主入口 ----------
    def fetch(self) -> list[Record]:
        set_year(self.year)
        items = self.fetch_all()
        if not items:
            raise SystemExit(
                f"[henan] 接口返回 0 条: {self.year} {self.category} {self.batch}")

        fpath = henan_font.font_path()
        db_names = henan_font.load_school_names()
        obf_names = [it.get("school_name", "") for it in items]

        cached = henan_font.cached_map(fpath)
        if cached is not None:
            char_map = cached
            # 数字仍需从缓存里取(缓存 char_map 已含数字)
            digit_map = {k: v for k, v in char_map.items() if v.isdigit()}
            print(f"[henan] 字体 char_map 命中缓存({len(char_map)} 码点)", flush=True)
        else:
            digit_map = self._bootstrap_digits(items[0])
            # 科类/批次已知明文种子(响应里这两个字段的混淆形态)
            seed: dict[int, str] = dict(digit_map)
            it0 = items[0]
            for resp, plain in ((it0.get("science_class", ""), self.science),
                                (it0.get("batch", ""), self.batch)):
                for rc, pc in zip(str(resp), str(plain)):
                    if henan_font._HANGUL(ord(rc)) and pc and not pc.isdigit():
                        seed.setdefault(ord(rc), pc)
            char_map = henan_font.build_char_map(obf_names, db_names, seed, fpath)
            print(f"[henan] 建字体 char_map: {len(char_map)} 码点 "
                  f"(其中汉字 {sum(1 for v in char_map.values() if not v.isdigit())})",
                  flush=True)

        # 解码全部记录 -> 中间行; 脏行跳过
        rows: list[dict] = []
        skipped = 0
        for it in items:
            row = self._decode_item(it, char_map, digit_map)
            if row is None:
                skipped += 1
            else:
                rows.append(row)

        # 按校分组(河南新高考按专业组投档, 接口不返回专业组号)。
        # 分组键含完整校名(含合作办学/校区备注), 避免同校的不同专业组/合作变体被合并。
        # 组内: 精确去重(同校同分同位次=完全重复), 按分降序合成专业组号 001/002…
        groups: dict[tuple, list[dict]] = {}
        for r in rows:
            info = r["info"]
            code = ensure_code(info["matched"] or r["name"], info["code"])
            key = (code, r["name"])
            groups.setdefault(key, []).append(r)

        records: list[Record] = []
        synthetic_groups = 0
        for (code, full_name), grp in groups.items():
            uniq: dict[tuple, dict] = {}
            for r in grp:
                uniq.setdefault((r["score"], r["rank"]), r)
            grp = sorted(uniq.values(),
                         key=lambda r: (-(r["score"] or 0), r["rank"] or 10**9))
            multi = len(grp) > 1
            if multi:
                synthetic_groups += 1
            for i, r in enumerate(grp):
                info = r["info"]
                origin, fixes = "json", []
                if info["match_type"] in ("fixed", "fuzzy", "branch"):
                    origin = "cleaned"
                    fixes.append(f"school_name:{info['match_type']}")
                if info["matched"] and info["matched"] != r["name"]:
                    # 用核心名兜底解析到国标码(合作办学/联办备注场景)
                    fixes.append("school_name:core")
                if multi:
                    origin = "cleaned"
                    fixes.append("major_group:synthetic")  # 接口无专业组号, 合成
                records.append(Record(
                    school_code=code,
                    school_name=r["name"],
                    school_province=info["province"],
                    year=self.year, province="河南", category=self.category,
                    batch=self.batch,
                    min_score=r["score"], min_rank=r["rank"],
                    tags=info["tags"],
                    major_group=f"{i + 1:03d}" if multi else None,
                    note=None, origin=origin, fixes=fixes,
                ))

        save_source_meta({
            "province": "河南", "year": self.year, "category": self.category,
            "batch": self.batch, "science_class": self.science,
            "source": "河南省阳光高考 https://gaokao.haedu.cn/ctd/",
            "api": f"{API_BASE}/yggk/submit",
            "total": len(items), "parsed": len(records), "skipped": skipped,
            "schools": len(groups), "synthetic_major_group_schools": synthetic_groups,
            "obfuscation": "静态字体 wryh.ttf(韩文区码点), 已解码",
            "note": ("接口按专业组投档但不返回专业组号; 同校多专业组已按分降序"
                     "合成 001/002…(fixes=major_group:synthetic)"),
        }, os.path.join(self.raw_dir, "source.json"))

        print(f"[henan] 解析 {len(records)} 条 / {len(groups)} 校 "
              f"(抓 {len(items)}, 跳过 {skipped}, "
              f"多专业组校 {synthetic_groups})", flush=True)
        return records


# --------------------------- 命令行 ---------------------------
def _main(argv=None):
    p = argparse.ArgumentParser(prog="henan", description="河南省投档线爬虫(阳光高考)")
    p.add_argument("--year", type=int, default=2025)
    p.add_argument("--category", default="物理类",
                   help="物理类/历史类(2025+), 文科/理科(<=2024)")
    p.add_argument("--batch", default="普通本科批",
                   help="如 普通本科批 / 本科一批 / 本科二批 / 高职高专批")
    p.add_argument("--num", type=int, default=500, help="每页条数(接口上限高)")
    p.add_argument("--raw-dir", default=None)
    p.add_argument("--data-dir", default="data")
    p.add_argument("--list-dims", action="store_true",
                   help="列出该年份可用科类/批课后退出")
    args = p.parse_args(argv)

    if args.list_dims:
        print(f"{args.year} 年科类: {', '.join(_sciences(args.year))}")
        for sci in _sciences(args.year):
            print(f"  {sci}: {', '.join(_batches(args.year, sci))}")
        return

    c = Crawler(year=args.year, category=args.category, batch=args.batch,
                num=args.num, raw_dir=args.raw_dir)
    records = c.fetch()
    from ..pipeline import write_dataset
    write_dataset(records, args.data_dir)


if __name__ == "__main__":
    _main()
