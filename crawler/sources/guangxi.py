"""广西招生考试院(www.gxeea.cn)投档线爬虫。

数据源: 「普通高考--招生信息」栏目(/ptgk/zsxx.htm)「YYYY年本科普通批院校专业组
投档最低分数线（首选物理/历史科目组）」文章, 文章内是**内嵌 HTML 表格**(无附件)。

流程:
    1. 列表页 zsxx.htm(第1页) / zsxx_N.htm(第2页起), **gb18030** 编码, 翻页找
       「YYYY年本科普通批院校专业组投档最低分数线（首选物理/历史科目组）」文章
       (排除征集/提前/艺术/体育; 正式投档文章无"征集"字样)
    2. **物理/历史各一篇**文章(科类在标题里), 一次 fetch 两篇 -> 出两科 Record
    3. 解析文章内 <table>: 院校代码/院校名称/专业组/投档最低分/备注
    4. 行 -> Record

广西 3+1+2: 物理类/历史类(标题"首选物理/历史科目组"), 按「院校专业组」投档。
**院校代码即国标码**(10001=北京大学, 非本地码), school_code 直用; 表格**无位次列**
(同福建/湖南), min_rank=None; major_group=专业组(如 102/502); note=备注列
(国家专项计划/高校专项计划/马来西亚分校…); 投档最低分为空=无出档考生, 跳过。

独立运行(一次出物理+历史两科):
    python -m crawler.sources.guangxi --year 2026
通过注册表:
    python -m crawler.cli run-province guangxi --kwargs year=2026 batch=本科普通批
"""

from __future__ import annotations

import argparse
import os
import re
from urllib.parse import urljoin

import requests

from ..base import BaseCrawler, Record, to_int
from ..constants import batch_slug
from ..normalizer import (resolve_school, set_year,
                          clean_school_name, infer_tags)
from ..utils.io import save_source_meta

PROVINCE = "guangxi"

LIST_P1 = "https://www.gxeea.cn/ptgk/zsxx.htm"
LIST_PN = "https://www.gxeea.cn/ptgk/zsxx_{n}.htm"
UA = {"User-Agent": "Mozilla/5.0"}
ENC = "gb18030"

# 标题里"首选物理/历史科目组" -> 项目科类
CAT_FROM_TITLE = {"首选物理": "物理类", "首选历史": "历史类"}

LINK_RE = re.compile(r'<a[^>]*href=["\']([^"\']+)["\'][^>]*>(.*?)</a>', re.S)
_CODE_RE = re.compile(r"\d{4,5}")


def _get_html(url: str) -> str:
    r = requests.get(url, timeout=30, headers=UA)
    r.raise_for_status()
    return r.content.decode(ENC, "replace")          # 站点 gb18030


def parse_table(html: str) -> list[list[str]]:
    """文章内第一个 <table> -> 行列表(每行单元格文本)。"""
    m = re.search(r"<table.*?</table>", html, re.S | re.I)
    if not m:
        return []
    rows: list[list[str]] = []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", m.group(0), re.S | re.I):
        cells = [re.sub(r"<[^>]+>", "", c).strip()
                 for c in re.findall(r"<t[hd][^>]*>(.*?)</t[hd]>", tr, re.S | re.I)]
        # 反转义 HTML 实体
        cells = [_unescape(c) for c in cells]
        if cells:
            rows.append(cells)
    return rows


def _unescape(s: str) -> str:
    import html as _h
    return _h.unescape(s)


class Crawler(BaseCrawler):
    name = "guangxi"

    def __init__(self, year: int = 2026, category: str = "",
                 batch: str = "本科普通批", max_pages: int = 33,
                 raw_dir: str | None = None, **_ignored):
        self.year = int(year)
        self.category = category or ""        # 空 = 一次出物理+历史两科
        self.batch = batch
        self.max_pages = int(max_pages)
        bslug = batch_slug(self.batch)
        self.raw_dir = raw_dir or os.path.join(
            "raw", "guangxi", f"{self.year}_{bslug}")

    # ---------- 1. 列表页 -> 目标文章(物理+历史各一篇) ----------
    def _iter_articles(self):
        for page in range(1, self.max_pages + 1):
            url = LIST_P1 if page == 1 else LIST_PN.format(n=page)
            try:
                html = _get_html(url)
            except Exception:
                continue
            for href, txt in LINK_RE.findall(html):
                if "view/content_" not in href:
                    continue
                title = re.sub(r"<[^>]+>", "", txt).strip()
                if title:
                    yield title, urljoin(url, href)

    def _match_article(self, title: str) -> str | None:
        """匹配则返回科类(物理类/历史类), 否则 None。"""
        if f"{self.year}年" not in title:
            return None
        if "征集" in title or "提前" in title:
            return None
        if "艺术" in title or "体育" in title:
            return None
        if "院校专业组投档最低分数线" not in title:
            return None
        want = "专科" if "本科" not in self.batch else "本科"
        if want == "本科" and "本科普通批" not in title:
            return None
        if want == "专科" and "高职高专" not in title and "专科" not in title:
            return None
        for kw, cat in CAT_FROM_TITLE.items():
            if kw in title:
                return cat
        return None

    def find_articles(self) -> list[tuple[str, str, str]]:
        """返回 [(科类, 标题, url)] -- 物理+历史两篇。"""
        out: dict[str, tuple[str, str]] = {}    # cat -> (title, url)
        for title, href in self._iter_articles():
            cat = self._match_article(title)
            if cat and cat not in out:
                out[cat] = (title, href)
            if len(out) == 2:
                break
        return [(c, t, u) for c, (t, u) in out.items()]

    # ---------- 2. 文章页 -> 缓存 HTML ----------
    def fetch_article_html(self, title: str, url: str, cat: str) -> str:
        slug = {"物理类": "physics", "历史类": "history"}.get(cat, cat)
        path = os.path.join(self.raw_dir, f"{slug}.html")
        if os.path.exists(path) and os.path.getsize(path) > 0:
            with open(path, encoding=ENC) as f:
                return f.read()
        os.makedirs(self.raw_dir, exist_ok=True)
        html = _get_html(url)
        with open(path, "w", encoding=ENC) as f:
            f.write(html)
        return html

    # ---------- 3. 行 -> Record ----------
    def rows_to_records(self, rows: list[list[str]], cat: str) -> list[Record]:
        set_year(self.year)
        # 定位表头行(含"院校代码"+"投档最低分")
        hdr_idx = next((i for i, r in enumerate(rows)
                        if "院校代码" in r and "投档最低分" in r), None)
        if hdr_idx is None:
            print(f"[guangxi] 未找到表头行(院校代码/投档最低分) [{cat}]")
            return []
        hdr = rows[hdr_idx]
        col = {name: i for i, name in enumerate(hdr)}

        def g(r: list[str], name: str) -> str:
            i = col.get(name)
            return r[i].strip() if i is not None and i < len(r) else ""

        records: list[Record] = []
        for r in rows[hdr_idx + 1:]:
            code = g(r, "院校代码")
            if not _CODE_RE.fullmatch(code):       # 跳过说明/空行
                continue
            name = clean_school_name(g(r, "院校名称"))
            if not name or len(name) < 2:
                continue
            score = to_int(g(r, "投档最低分"))
            # 投档最低分为空 = 无出档考生(缺额, 未投出)。保留记录, min_score=null,
            # 前端显示 "-"(同福建/广东/湖南口径); 比查不到信息量大。
            # (广西 HTML 表格结构化, 空=真空缺额, 非 OCR 漏识别)
            mg = g(r, "专业组")
            note = g(r, "备注") or None

            info = resolve_school(name)
            if info["match_type"] == "none":
                records.append(Record(
                    school_code=code,              # 院校代码=国标码, 权威直用
                    school_name=name, school_province="",
                    year=self.year, province="广西", category=cat,
                    batch=self.batch or "本科普通批",
                    min_score=score, min_rank=None,
                    tags=infer_tags(name), major_group=mg or None, note=note,
                    origin="unrepaired", fixes=[],
                ))
                continue
            origin, fixes = "html", []
            if info["match_type"] in ("fuzzy", "branch", "fixed"):
                origin = "cleaned"
                fixes.append(f"school_name:{info['match_type']}")
            records.append(Record(
                school_code=code,                  # 院校代码=国标码
                school_name=info["matched"] or name,
                school_province=info["province"],
                year=self.year, province="广西", category=cat,
                batch=self.batch or "本科普通批",
                min_score=score, min_rank=None,
                tags=info["tags"], major_group=mg or None, note=note,
                origin=origin, fixes=fixes,
            ))

        # 去重: 同(国标码, 科类, 专业组)只留一条(科类进键, 防物理组与历史组同号误并)
        seen, out = set(), []
        for r in records:
            key = (r.school_code, r.category, r.major_group or "")
            if key in seen:
                continue
            seen.add(key)
            out.append(r)
        return out

    # ---------- 主入口 ----------
    def fetch(self) -> list[Record]:
        arts = self.find_articles()
        if not arts:
            raise SystemExit(
                f"[guangxi] 列表页未找到 {self.year} 年 {self.batch} 投档文章。"
                f"可调大 --max-pages。")
        all_records: list[Record] = []
        meta_arts = []
        for cat, title, url in arts:
            if self.category and cat != self.category:
                continue
            print(f"[guangxi] 文章[{cat}]: {title}\n  {url}")
            html = self.fetch_article_html(title, url, cat)
            rows = parse_table(html)
            recs = self.rows_to_records(rows, cat)
            print(f"[guangxi] [{cat}] {len(rows)} 行 -> {len(recs)} 条 Record")
            all_records.extend(recs)
            meta_arts.append({"category": cat, "title": title, "url": url,
                              "rows": len(rows), "records": len(recs)})
        from collections import Counter
        cc = Counter(r.category for r in all_records)
        print(f"[guangxi] 合计 {len(all_records)} 条 Record ({dict(cc)})")
        save_source_meta({
            "province": "广西", "year": self.year,
            "category": self.category or "物理类+历史类",
            "batch": self.batch, "articles": meta_arts,
            "record_count": len(all_records), "per_category": dict(cc),
            "source": "广西招生考试院 https://www.gxeea.cn/ptgk/zsxx.htm",
            "form": "文章内嵌 HTML 表格(gb18030); 院校代码=国标码直用; 无位次; 物理/历史各一篇",
        }, os.path.join(self.raw_dir, "source.json"))
        return all_records


# --------------------------- 命令行 ---------------------------
def _main(argv=None):
    p = argparse.ArgumentParser(prog="guangxi", description="广西投档线爬虫")
    p.add_argument("--year", type=int, default=2026)
    p.add_argument("--category", default="",
                   help="留空=一次出物理+历史两科; 或 物理类/历史类 单独出")
    p.add_argument("--batch", default="本科普通批", help="本科普通批 / 高职高专普通批")
    p.add_argument("--max-pages", type=int, default=33, help="列表页翻页上限")
    p.add_argument("--raw-dir", default=None)
    p.add_argument("--data-dir", default="data")
    args = p.parse_args(argv)

    c = Crawler(year=args.year, category=args.category, batch=args.batch,
                max_pages=args.max_pages, raw_dir=args.raw_dir)
    records = c.fetch()
    from ..pipeline import write_dataset
    write_dataset(records, args.data_dir)


if __name__ == "__main__":
    _main()
