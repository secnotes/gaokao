"""内蒙古自治区教育考试院(www.nm.zsks.cn)投档线爬虫。

数据源: 「普通高考/信息查询」(/kszs/ptgk/xxcx/)「YYYY年普通高考批量投档最高分最低分查询」
页面, 页面内嵌多个数据页链接(直链 HTML), 每个数据页通过 AJAX 加载 **td.json**(投档数据)。

流程:
    1. 查询页 /kszs/ptgk/xxcx/{YY}gktdzgzdf/ 提取数据页链接(带锚文本标题)
    2. 标题定批次+轮次, 整页排除 提前批/对口/艺体; 每批只取**最小轮次**(第1次投档)
    3. 每个数据页的 td.json 在同目录 ../data/td.json, 批量下载合并
    4. 过滤 普通类(物理类/历史类), 映射 -> Record

**轮次口径**: 官网每批按轮次发多页(「第N次投档」), 第1次=平行志愿主投档, 其后为
征集/补录轮, 同(校/科类/组)大量重复且分数不同。只取每批第1次, 与其它省"排除征集志愿"
口径一致。(2025 年早期版本曾按 URL 字典序合并全部轮次, 本科批 r3/r4 恰好排在 r1 之前,
约 200 组的征集分数覆盖了主投档分, 已于 2026-09 修复并重爬。)

**提前批陷阱**: 2026 起站点另发「本科提前批B段」「高职（专科）提前批」数据页, 其中含
JHLBMC=普通类、KLMC=物理类/历史类的记录(如定向培养军士生 19 条), 记录级 JHLBMC/KLMC
过滤挡不住 —— 须按页面标题整页排除, 记录级再以 PCMC 含"提前"兜底。

内蒙 3+1+2: 物理类/历史类, 按「院校专业组」投档。td.json 字段: YXDH(院校代号,本地码)/
YXMC(院校名称)/KLMC(科类)/PCMC(批次)/ZYZDH(专业组代号)/ZDF(最低分)/ZGF(最高分)/
JHLBMC(计划类别,过滤普通类)/TDRS(投档人数)/同分排序项(不收)。
**院校代号是本地码**(005=北方民族大学), school_code 用 resolve_school(校名) 解析国标码;
**无位次**, min_rank=None; major_group=专业组代号; note=None。

独立运行(一次出本科+专科, 物理+历史):
    python -m crawler.sources.neimenggu --year 2025
通过注册表:
    python -m crawler.cli run-province neimenggu --kwargs year=2025
"""

from __future__ import annotations

import argparse
import os
import re
import json

import requests

from ..base import BaseCrawler, Record, to_int
from ..constants import batch_slug
from ..normalizer import (resolve_school, ensure_code, set_year,
                          clean_school_name, infer_tags)
from ..utils.io import save_source_meta

PROVINCE = "neimenggu"

QUERY_URL = "https://www.nm.zsks.cn/kszs/ptgk/xxcx/{yy}gktdzgzdf/"
UA = {"User-Agent": "Mozilla/5.0"}

LINK_RE = re.compile(r'(https?://[^"\'\s]*{yy}gktdlq/[^"\'\s]*\.html)')

# 页面级排除: 标题含这些词的数据页整页不收。提前批页内含普通类记录(定向军士生等),
# 记录级 JHLBMC/KLMC 过滤挡不住, 必须整页排除; 对口/艺体在此提前排除(记录级仍兜底)。
_PAGE_EXCLUDE = ("提前", "对口", "艺术", "体育")

# 标题「第N次投档」-> 轮次; 第1次=平行志愿主投档, 其后为征集/补录轮
_ROUND_RE = re.compile(r"第([一二三四五六七八九十\d]+)次投档")
_CN_NUM = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5,
           "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}


class Crawler(BaseCrawler):
    name = "neimenggu"

    def __init__(self, year: int = 2025, batch: str = "",
                 raw_dir: str | None = None, **_ignored):
        self.year = int(year)
        self.batch = batch or ""        # 空 = 本科+专科都出
        self.yy = str(year)[2:]         # "25"
        self.raw_dir = raw_dir or os.path.join("raw", "neimenggu", str(year))

    def _get(self, url: str, retries: int = 3) -> str:
        import time
        last = None
        for _ in range(retries):
            try:
                r = requests.get(url, timeout=30, headers=UA)
                r.raise_for_status()
                return r.content.decode("utf-8", "replace")
            except Exception as e:
                last = e
                time.sleep(0.8)
        raise last

    def _get_json(self, url: str, retries: int = 3):
        import time
        last = None
        for _ in range(retries):
            try:
                r = requests.get(url, timeout=30, headers=UA)
                r.raise_for_status()
                return r.json()
            except Exception as e:
                last = e
                time.sleep(0.8)
        raise last

    # ---------- 1. 查询页 -> 数据页 URL -> td.json ----------
    def find_data_pages(self) -> list[str]:
        """查询页提取数据页 URL, 按(批次, 轮次升序)返回。

        用锚文本标题(而非 URL 字典序)定批次与轮次: URL slug 的排序与轮次无关
        (2025 本科批 r3/r4 的 slug 恰好排在 r1 之前), 早期按 URL 排序合并导致
        征集轮分数覆盖主投档分。现在每批只取**最小轮次**的数据页。
        """
        html = self._get(QUERY_URL.format(yy=self.yy))
        pat = (r'<a[^>]+href=["\']?(https?://[^"\'\s]*{yy}gktdlq/[^"\'\s]*\.html)'
               r'["\']?[^>]*>(.*?)</a>').format(yy=self.yy)
        # batch -> {轮次: url}(同批同轮只留首个)
        by_batch: dict[str, dict[int, str]] = {}
        for url, inner in re.findall(pat, html, re.S):
            title = re.sub(r"<[^>]+>|\s+", "", inner)
            if not title or any(k in title for k in _PAGE_EXCLUDE):
                continue
            m = _ROUND_RE.search(title)
            if m:
                n = _CN_NUM.get(m.group(1))
                if n is None:
                    n = int(m.group(1)) if m.group(1).isdigit() else 99
            else:
                n = 1                       # 无轮次标记视作第1次
            batch = "本科" if "本科" in title else "专科"
            by_batch.setdefault(batch, {}).setdefault(n, url)
        pages: list[str] = []
        for batch in sorted(by_batch):
            rounds = by_batch[batch]
            n = min(rounds)                 # 每批只取最小轮次(第1次=主投档)
            pages.append(rounds[n])
            print(f"[neimenggu] 数据页[{batch}批 第{n}次投档]: {rounds[n]}"
                  f" (跳过其余 {len(rounds) - 1} 个后续轮次页)")
        return pages

    def fetch_all_json(self, page_urls: list[str]) -> list[dict]:
        """每个数据页的 td.json(在 ../data/td.json) 批量下载合并。"""
        all_recs: list[dict] = []
        for u in page_urls:
            # /25gktdlq/XXX/tj/tdzgzdf.html -> /25gktdlq/XXX/data/td.json
            json_url = u.rsplit("/tj/", 1)[0] + "/data/td.json"
            try:
                data = self._get_json(json_url)
                all_recs.extend(data)
                print(f"[neimenggu] {json_url.split('/')[-3]}: {len(data)} 条")
            except Exception as e:
                print(f"[neimenggu] ERR {json_url}: {e}")
        return all_recs

    # ---------- 2. JSON 记录 -> Record ----------
    def records_from_json(self, raw: list[dict]) -> list[Record]:
        set_year(self.year)
        records: list[Record] = []
        for d in raw:
            jhlb = (d.get("JHLBMC") or "").strip()
            if jhlb != "普通类":               # 只要普通类(排除民族班/对口/艺体)
                continue
            cat = (d.get("KLMC") or "").strip()
            if cat not in ("物理类", "历史类"):  # 排除专项类/艺术类/体育类
                continue
            batch = (d.get("PCMC") or "").strip()
            if not batch:
                continue
            if "提前" in batch:             # 提前批页漏网兜底(页面级已整页排除)
                continue
            if self.batch:
                want = "专科" if "专科" in self.batch else "本科"
                if want == "本科" and "本科" not in batch:
                    continue
                if want == "专科" and "专科" not in batch:
                    continue
            name = clean_school_name((d.get("YXMC") or "").strip())
            if not name or len(name) < 2:
                continue
            score = to_int(d.get("ZDF"))
            if score is None:
                continue
            mg = (d.get("ZYZDH") or "").strip() or None

            info = resolve_school(name)
            if info["match_type"] == "none":
                records.append(Record(
                    school_code=ensure_code(name),
                    school_name=name, school_province="",
                    year=self.year, province="内蒙古", category=cat,
                    batch=batch,
                    min_score=score, min_rank=None,
                    tags=infer_tags(name), major_group=mg, note=None,
                    origin="unrepaired", fixes=[],
                ))
                continue
            origin, fixes = "json", []
            if info["match_type"] in ("fuzzy", "branch", "fixed"):
                origin = "cleaned"
                fixes.append(f"school_name:{info['match_type']}")
            records.append(Record(
                school_code=ensure_code(info["matched"] or name, info["code"]),
                school_name=info["matched"] or name,
                school_province=info["province"],
                year=self.year, province="内蒙古", category=cat,
                batch=batch,
                min_score=score, min_rank=None,
                tags=info["tags"], major_group=mg, note=None,
                origin=origin, fixes=fixes,
            ))

        seen, out = set(), []
        for r in records:
            key = (r.school_code, r.category, r.batch, r.major_group or "")
            if key in seen:
                continue
            seen.add(key)
            out.append(r)
        return out

    # ---------- 主入口 ----------
    def fetch(self) -> list[Record]:
        page_urls = self.find_data_pages()
        if not page_urls:
            raise SystemExit(
                f"[neimenggu] 查询页未找到 {self.year} 年数据页链接: "
                f"{QUERY_URL.format(yy=self.yy)}")
        print(f"[neimenggu] 找到 {len(page_urls)} 个数据页")
        raw = self.fetch_all_json(page_urls)
        print(f"[neimenggu] 合计 {len(raw)} 条原始记录")
        records = self.records_from_json(raw)
        from collections import Counter
        cc = Counter(r.category for r in records)
        bc = Counter(r.batch for r in records)
        print(f"[neimenggu] 得 {len(records)} 条 Record ({dict(cc)}, {dict(bc)})")
        os.makedirs(self.raw_dir, exist_ok=True)
        save_source_meta({
            "province": "内蒙古", "year": self.year,
            "batch": self.batch or "本科+专科",
            "data_pages": len(page_urls), "raw_count": len(raw),
            "record_count": len(records), "per_category": dict(cc),
            "per_batch": dict(bc),
            "source": "内蒙古招生考试信息网 https://www.nm.zsks.cn/kszs/ptgk/xxcx/",
            "form": "数据页 AJAX 加载 td.json; 按院校专业组; 本地码->国标码; 无位次; 普通类; "
                    "每批只取第1次投档(排除征集轮); 整页排除提前批/对口/艺体",
        }, os.path.join(self.raw_dir, "source.json"))
        return records


# --------------------------- 命令行 ---------------------------
def _main(argv=None):
    p = argparse.ArgumentParser(prog="neimenggu", description="内蒙古投档线爬虫")
    p.add_argument("--year", type=int, default=2025)
    p.add_argument("--batch", default="", help="留空=本科+专科; 或 本科批/高职专科批")
    p.add_argument("--raw-dir", default=None)
    p.add_argument("--data-dir", default="data")
    args = p.parse_args(argv)

    c = Crawler(year=args.year, batch=args.batch, raw_dir=args.raw_dir)
    records = c.fetch()
    from ..pipeline import write_dataset
    write_dataset(records, args.data_dir)


if __name__ == "__main__":
    _main()
