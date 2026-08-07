"""新疆教育考试院(www.xjzk.gov.cn)投档线爬虫。

数据源: 「高考高招/普通高考/通知公告」栏目(/gkgz/ptgk/tzgg/)「YYYY年普通高校招生普通类
{batch}投档情况」文章, 文章挂 **两份文本型 PDF**(文史/理工各一份, 科类在 PDF 首行
「（文史）/（理工）」)。

流程:
    1. 列表页 tzgg/(第1页) / index_{N}.shtml(第2页起) 翻页找「普通类{batch}投档情况」文章
       (排除征集/提前/艺术/体育/专项/单列/三校生/对口/高水平; 本科=本科一批次+本科二批次
       两篇合并, 专科=高职(专科)批次)
    2. 文章页取 .pdf 附件(2 份), 下载后读首行「（文史/理工）」识别科类
    3. pymupdf(fitz) find_tables 解析全 PDF -> 行
    4. 行 -> Record

新疆**老高考(文理分科)**: 科类=文科(文史)/理科(理工), 按**校**投档(一行=一校, 非按专业,
无专业组)。PDF 9 列: 院校代号/院校名称/计划数/投档人数/最高投档分/最低投档排序分(总分/
语数综同分排序)。**院校代号是本地码**(1001=北京大学, 非国标码10001), school_code 用
resolve_school(校名) 解析国标码; major_group=None(按校无专业组); note=None; **无位次**;
min_score=总分(最低投档分)。本科一批次+二批次合并为"本科批"。

独立运行(一次出文科+理科两科):
    python -m crawler.sources.xinjiang --year 2026 --batch 本科批
通过注册表:
    python -m crawler.cli run-province xinjiang --kwargs year=2026 batch=本科批
"""

from __future__ import annotations

import argparse
import os
import re
from urllib.parse import urljoin

import requests

from ..base import BaseCrawler, Record, to_int
from ..constants import batch_slug
from ..normalizer import (resolve_school, ensure_code, set_year,
                          clean_school_name, infer_tags)
from ..utils.io import save_source_meta

PROVINCE = "xinjiang"

LIST_P1 = "https://www.xjzk.gov.cn/gkgz/ptgk/tzgg/"
LIST_PN = "https://www.xjzk.gov.cn/gkgz/ptgk/tzgg/index_{n}.shtml"
UA = {"User-Agent": "Mozilla/5.0"}

LINK_RE = re.compile(r'<a[^>]*href=["\']([^"\']+)["\'][^>]*>(.*?)</a>', re.S)
_CODE_RE = re.compile(r"^\d{4,5}$")            # 院校代号(本地码, 4位数字)

# 标题里这些词的文章不收
_EXCLUDE = ("征集", "提前", "艺术", "体育", "专项", "单列", "三校生",
            "对口", "高水平", "运动队", "保送")


def _get_html(url: str, retries: int = 3) -> str:
    import time
    last = None
    for _ in range(retries):
        try:
            r = requests.get(url, timeout=30, headers=UA)
            r.raise_for_status()
            return r.content.decode("utf-8", "replace")      # 站点 utf-8
        except Exception as e:
            last = e
            time.sleep(0.8)
    raise last


def _detect_category(pdf_path: str) -> str:
    """读 PDF 首页前 200 字识别科类: 「（文史）」->文科 / 「（理工）」->理科。"""
    import fitz
    with fitz.open(pdf_path) as doc:
        txt = doc[0].get_text()[:300]
    if "文史" in txt:
        return "文科"
    if "理工" in txt:
        return "理科"
    return ""


class Crawler(BaseCrawler):
    name = "xinjiang"

    def __init__(self, year: int = 2026, category: str = "",
                 batch: str = "本科批", max_pages: int = 20,
                 raw_dir: str | None = None, **_ignored):
        self.year = int(year)
        self.category = category or ""        # 空 = 一次出文科+理科两科
        self.batch = batch
        self.max_pages = int(max_pages)
        bslug = batch_slug(self.batch)
        self.raw_dir = raw_dir or os.path.join(
            "raw", "xinjiang", f"{self.year}_{bslug}")

    # ---------- 1. 列表页 -> 目标文章(本科=一批次+二批次; 专科=高职专科批) ----------
    def _iter_articles(self):
        # 第1页 tzgg/, 第2页起 index_{n}.shtml (n=1,2,...; 含 index_1 若存在)
        urls = [LIST_P1] + [LIST_PN.format(n=n) for n in range(1, self.max_pages + 1)]
        seen_url = set()
        for url in urls:
            try:
                html = _get_html(url)
            except Exception:
                continue
            for href, txt in LINK_RE.findall(html):
                if not re.search(r"/c/\d{4}-\d{2}-\d{2}/\d+\.shtml$", href):
                    continue
                title = re.sub(r"<[^>]+>", "", txt).strip()
                # 标题在 <span class="txt"> 里, 去标签后即得
                title = re.sub(r"\s+", "", title)
                if title and href not in seen_url:
                    seen_url.add(href)
                    yield title, urljoin(url, href)

    def _match_article(self, title: str) -> bool:
        if f"{self.year}年" not in title:
            return False
        if "普通类" not in title or "投档情况" not in title:
            return False
        if any(x in title for x in _EXCLUDE):
            return False
        if "本科" in self.batch:
            # 本科一批次 + 本科二批次(保留分批标签, 不合并)
            if not ("本科一批次" in title or "本科二批次" in title):
                return False
        else:                                    # 专科
            if "专科" not in title:
                return False
        return True

    @staticmethod
    def _batch_from_title(title: str) -> str:
        """从文章标题提取原始批次名(保留分批标签, 不归一)。"""
        if "本科一批次" in title:
            return "本科一批次"
        if "本科二批次" in title:
            return "本科二批次"
        return "高职(专科)批"

    def find_articles(self) -> list[tuple[str, str]]:
        out: list[tuple[str, str]] = []
        seen = set()
        for title, href in self._iter_articles():
            if self._match_article(title) and href not in seen:
                seen.add(href)
                out.append((title, href))
        return out

    # ---------- 2. 文章页 -> PDF 附件(2份) ----------
    def extract_pdf_urls(self, article_url: str) -> list[str]:
        html = _get_html(article_url)
        urls: list[str] = []
        for href, _txt in LINK_RE.findall(html):
            if href.lower().split("?")[0].endswith(".pdf"):
                u = urljoin(article_url, href)
                if u not in urls:
                    urls.append(u)
        return urls

    def download_pdf(self, pdf_url: str) -> str:
        fn = pdf_url.rsplit("/", 1)[-1] or "file.pdf"
        path = os.path.join(self.raw_dir, fn)
        if os.path.exists(path) and os.path.getsize(path) > 0:
            return path
        os.makedirs(self.raw_dir, exist_ok=True)
        r = requests.get(pdf_url, timeout=180, headers=UA)
        with open(path, "wb") as f:
            f.write(r.content)
        return path

    # ---------- 3. PDF -> 行 ----------
    def parse_pdf(self, path: str) -> list[list]:
        import fitz
        rows: list[list] = []
        with fitz.open(path) as doc:
            for pg in doc:
                for tab in pg.find_tables().tables:
                    rows.extend(tab.extract())
        return rows

    # ---------- 4. 行 -> Record ----------
    def rows_to_records(self, rows: list[list], cat: str, batch: str) -> list[Record]:
        set_year(self.year)
        def _norm(c):
            return re.sub(r"\s+", "", str(c))
        # 表头行: 含"院校代号"; min_score 列(总分)在表头或下一子表头行
        hdr_idx = next((i for i, r in enumerate(rows[:10])
                        if any("院校代号" in _norm(c) for c in r)), None)
        if hdr_idx is None:
            print(f"[xinjiang] 未找到表头行 [{cat}]")
            return []
        col: dict[str, int] = {}
        for i in (hdr_idx, hdr_idx + 1):       # 表头 + 子表头(总分)
            if i >= len(rows):
                break
            for j, c in enumerate(rows[i]):
                nc = _norm(c)
                if "院校代号" in nc:
                    col["code"] = j
                elif "院校名称" in nc:
                    col["name"] = j
                elif nc == "总分":
                    col["score"] = j
        if not all(k in col for k in ("code", "name", "score")):
            print(f"[xinjiang] 表头缺列 [{cat}]: {col}")
            return []

        def g(r, key):
            i = col.get(key)
            return str(r[i]).strip() if i is not None and i < len(r) else ""

        records: list[Record] = []
        for r in rows[hdr_idx + 1:]:
            code = g(r, "code")
            if not _CODE_RE.fullmatch(code):     # 跳过表头/续行/说明
                continue
            name = clean_school_name(g(r, "name"))
            if not name or len(name) < 2:
                continue
            score = to_int(g(r, "score"))
            if score is None:                     # 无出档, 跳过
                continue

            info = resolve_school(name)
            if info["match_type"] == "none":
                records.append(Record(
                    school_code=ensure_code(name),
                    school_name=name, school_province="",
                    year=self.year, province="新疆", category=cat,
                    batch=batch,
                    min_score=score, min_rank=None,
                    tags=infer_tags(name), major_group=None, note=None,
                    origin="unrepaired", fixes=[],
                ))
                continue
            origin, fixes = "pdf", []
            if info["match_type"] in ("fuzzy", "branch", "fixed"):
                origin = "cleaned"
                fixes.append(f"school_name:{info['match_type']}")
            records.append(Record(
                school_code=ensure_code(info["matched"] or name, info["code"]),
                school_name=info["matched"] or name,
                school_province=info["province"],
                year=self.year, province="新疆", category=cat,
                batch=batch,
                min_score=score, min_rank=None,
                tags=info["tags"], major_group=None, note=None,
                origin=origin, fixes=fixes,
            ))

        # 去重: 同(国标码, 科类)只留一条(按校投档, 一校一条; 兜底防跨页重读)
        seen, out = set(), []
        for r in records:
            key = (r.school_code, r.category)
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
                f"[xinjiang] 列表页未找到 {self.year} 年 {self.batch} 普通类投档情况文章。"
                f"可调大 --max-pages。")
        all_records: list[Record] = []
        meta = []
        for title, url in arts:
            batch = self._batch_from_title(title)
            print(f"[xinjiang] 文章[{batch}]: {title[:50]}\n  {url}")
            pdf_urls = self.extract_pdf_urls(url)
            for pdf_url in pdf_urls:
                pdf_path = self.download_pdf(pdf_url)
                cat = _detect_category(pdf_path)
                if not cat:
                    print(f"[xinjiang] PDF 科类识别失败: {pdf_url}")
                    continue
                if self.category and cat != self.category:
                    continue
                rows = self.parse_pdf(pdf_path)
                recs = self.rows_to_records(rows, cat, batch)
                print(f"[xinjiang] [{cat}/{batch}] {len(rows)} 行 -> {len(recs)} 条 Record")
                all_records.extend(recs)
                meta.append({"category": cat, "batch": batch, "article": title,
                             "url": pdf_url, "rows": len(rows), "records": len(recs)})
        from collections import Counter
        cc = Counter(r.category for r in all_records)
        print(f"[xinjiang] 合计 {len(all_records)} 条 Record ({dict(cc)})")
        save_source_meta({
            "province": "新疆", "year": self.year,
            "category": self.category or "文科+理科",
            "batch": self.batch, "articles": [a[1] for a in arts],
            "pdfs": meta, "record_count": len(all_records),
            "per_category": dict(cc),
            "source": "新疆教育考试院 https://www.xjzk.gov.cn/gkgz/ptgk/tzgg/",
            "form": "文本型 PDF(文史/理工各一份); 按校投档; 本地院校码->国标码; 无位次; 老高考文理",
        }, os.path.join(self.raw_dir, "source.json"))
        return all_records


# --------------------------- 命令行 ---------------------------
def _main(argv=None):
    p = argparse.ArgumentParser(prog="xinjiang", description="新疆投档线爬虫")
    p.add_argument("--year", type=int, default=2026)
    p.add_argument("--category", default="",
                   help="留空=一次出文科+理科两科; 或 文科/理科 单独出")
    p.add_argument("--batch", default="本科批", help="本科批 / 高职专科批")
    p.add_argument("--max-pages", type=int, default=20, help="列表页翻页上限")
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
