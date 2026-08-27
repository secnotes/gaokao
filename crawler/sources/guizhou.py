"""贵州省招生考试院(zsksy.guizhou.gov.cn)投档线爬虫。

数据源: 「投档情况」栏目(/ygpt/tdqk/)「贵州省YYYY年高考普通类本科批/高职(专科)批投档情况」
文章, 文章挂 **两份文本型 PDF**(物理/历史各一份, 科类在 PDF 首行「（首选科目物理/历史）」)。

流程:
    1. 列表页 /ygpt/tdqk/(第1页) / index_{N-1}.html(第2页起, CMS createPageHTML 共17页) 翻页找
       「普通类{batch}投档情况」文章(排除征集/提前/艺术/体育; 兼容 2025/2026 与 2024 两种标题)
    2. 文章页取所有 .pdf 附件(2 份), 下载后读首行「首选科目物理/历史」识别科类
    3. pymupdf(fitz) find_tables 解析全 PDF -> 行
    4. 行 -> Record

贵州 3+1+2: 物理类/历史类, **按「专业」投档**(同重庆/浙江/山东), 一行=一校一专业。
PDF 9 列: 序号/院校代码/院校名称/专业代码/专业名称/招考类型/投档数/投档最低分/投档最低位次。
**院校代码是贵州本地码**(0001=阿坝师范学院, 非国标码), school_code 用 resolve_school(校名)
解析国标码(解析率 ~100%); **有分数 + 有位次**; major_group=专业代码+专业名称(如 "523 理科试验班(理科各专业)");
note=招考类型(如 一般统考生/国家专项计划)。
校名只有地名/校区后缀((北京)/(宣城校区)等, 保留), 无备注型后缀需剥; PDF 无水印, 数据干净。

独立运行(一次出物理+历史两科):
    python -m crawler.sources.guizhou --year 2026 --batch 本科批
通过注册表:
    python -m crawler.cli run-province guizhou --kwargs year=2026 batch=本科批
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

PROVINCE = "guizhou"

LIST_P1 = "https://zsksy.guizhou.gov.cn/ygpt/tdqk/"
LIST_PN = "https://zsksy.guizhou.gov.cn/ygpt/tdqk/index_{n}.html"
UA = {"User-Agent": "Mozilla/5.0"}

LINK_RE = re.compile(r'<a[^>]*href=["\']([^"\']+)["\'][^>]*>(.*?)</a>', re.S)
_CODE_RE = re.compile(r"^\d{4}$")            # 院校代号(本地码, 4位数字)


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


def _detect_category(pdf_path: str, pdf_url: str = "") -> str:
    """识别科类(三种标识):
    2024 本科: 文件名 -物理组合/-历史组合; 2024 专科: PDF 内容 ...-物理组合/-历史组合;
    2025/2026: PDF 首行 首选科目物理/历史。"""
    if "物理组合" in pdf_url:
        return "物理类"
    if "历史组合" in pdf_url:
        return "历史类"
    import fitz
    with fitz.open(pdf_path) as doc:
        txt = doc[0].get_text()
    if "首选科目历史" in txt or "历史组合" in txt:
        return "历史类"
    if "首选科目物理" in txt or "物理组合" in txt:
        return "物理类"
    return ""


class Crawler(BaseCrawler):
    name = "guizhou"

    def __init__(self, year: int = 2026, category: str = "",
                 batch: str = "本科批", max_pages: int = 17,
                 raw_dir: str | None = None, **_ignored):
        self.year = int(year)
        self.category = category or ""        # 空 = 一次出物理+历史两科
        self.batch = batch
        self.max_pages = int(max_pages)
        bslug = batch_slug(self.batch)
        self.raw_dir = raw_dir or os.path.join(
            "raw", "guizhou", f"{self.year}_{bslug}")

    # ---------- 1. 列表页 -> 目标文章 ----------
    def _iter_articles(self):
        # 分页: 第1页 /ygpt/tdqk/, 第N页 index_{N-1}.html (CMS createPageHTML)
        for page in range(1, self.max_pages + 1):
            url = LIST_P1 if page == 1 else LIST_PN.format(n=page - 1)
            try:
                html = _get_html(url)
            except Exception:
                continue
            for href, txt in LINK_RE.findall(html):
                if not re.search(r"t\d+_\d+\.html$", href):
                    continue
                title = re.sub(r"<[^>]+>", "", txt).strip()
                if title:
                    yield title, urljoin(url, href)

    def _match_article(self, title: str) -> bool:
        if f"{self.year}年" not in title:
            return False
        if "普通类" not in title:
            return False
        # 不强制"投档情况": 2024 本科正式文章标题是「(普通类本科批)」无该后缀
        if any(x in title for x in ("征集", "提前", "艺术", "体育")):
            return False
        want = "专科" if "专科" in self.batch else "本科"
        if want == "本科" and "本科批" not in title:
            return False
        if want == "专科" and "专科" not in title:
            return False
        return True

    def find_article(self) -> tuple[str, str] | None:
        for title, href in self._iter_articles():
            if self._match_article(title):
                return title, href
        return None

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
        # 文件名取 URL 末段, 两份 PDF 分别缓存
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
    def rows_to_records(self, rows: list[list], cat: str) -> list[Record]:
        set_year(self.year)
        def _norm(c):
            return re.sub(r"\s+", "", str(c))
        # 表头行: 含"院校代码"+"投档最低分"(兼容"投档\n最低分")
        hdr_idx = next((i for i, r in enumerate(rows)
                        if any("院校代码" in _norm(c) for c in r)
                        and any("投档最低分" in _norm(c) for c in r)), None)
        if hdr_idx is None:
            print(f"[guizhou] 未找到表头行 [{cat}]")
            return []
        hdr = [_norm(c) for c in rows[hdr_idx]]
        col: dict[str, int] = {}
        for i, name in enumerate(hdr):
            if "院校代码" in name:
                col["code"] = i
            elif "院校名称" in name:
                col["name"] = i
            elif "专业代码" in name:
                col["mgcode"] = i
            elif "专业名称" in name:
                col["major"] = i
            elif "招考类型" in name:
                col["zktype"] = i
            elif "投档最低分" in name:
                col["score"] = i
            elif "投档最低位次" in name:
                col["rank"] = i
        if not all(k in col for k in ("code", "name", "mgcode", "major", "score")):
            print(f"[guizhou] 表头缺列: {hdr}")
            return []

        def g(r, key):
            i = col.get(key)
            return str(r[i]).strip() if i is not None and i < len(r) else ""

        records: list[Record] = []
        for r in rows[hdr_idx + 1:]:
            code = g(r, "code")
            if not _CODE_RE.fullmatch(code):     # 跳过表头/续行/说明
                continue
            name = clean_school_name(g(r, "name"))   # 去校区换行(宣城校\n区 -> 宣城校区)
            if not name or len(name) < 2:
                continue
            mg_code = re.sub(r"[^A-Za-z0-9]", "", g(r, "mgcode"))  # 专业代码
            major_name = g(r, "major").replace("\n", "").strip()   # 专业名称
            mg = f"{mg_code} {major_name}".strip() or None          # 专业代码 + 专业名称 -> major_group
            zktype = g(r, "zktype").replace("\n", "").strip() or None  # 招考类型 -> note
            score = to_int(g(r, "score"))
            # 投档最低分为空 = 无出档考生(缺额, 未投出)。保留记录, min_score=null,
            # 前端显示 "-"(同福建/广东/湖南/广西口径); rank 同样为空则 null。
            # (贵州 PDF 空=真空字符串, 非水印污染, 无需去非数字字符)
            rank = to_int(g(r, "rank"))

            info = resolve_school(name)
            if info["match_type"] == "none":
                records.append(Record(
                    school_code=ensure_code(name),
                    school_name=name, school_province="",
                    year=self.year, province="贵州", category=cat,
                    batch=self.batch or "本科批",
                    min_score=score, min_rank=rank,
                    tags=infer_tags(name), major_group=mg or None,
                    note=zktype, origin="unrepaired", fixes=[],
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
                year=self.year, province="贵州", category=cat,
                batch=self.batch or "本科批",
                min_score=score, min_rank=rank,
                tags=info["tags"], major_group=mg or None,
                note=zktype, origin=origin, fixes=fixes,
            ))

        # 去重: 同(国标码, 科类, 专业代号)只留一条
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
        art = self.find_article()
        if not art:
            raise SystemExit(
                f"[guizhou] 列表页未找到 {self.year} 年 {self.batch} 普通类投档情况文章。"
                f"可调大 --max-pages。")
        title, url = art
        print(f"[guizhou] 文章: {title}\n  {url}")
        pdf_urls = self.extract_pdf_urls(url)
        if not pdf_urls:
            raise SystemExit(f"[guizhou] 文章无 PDF 附件: {url}")
        all_records: list[Record] = []
        meta = []
        for pdf_url in pdf_urls:
            pdf_path = self.download_pdf(pdf_url)
            cat = _detect_category(pdf_path, pdf_url)
            if not cat:
                print(f"[guizhou] PDF 科类识别失败: {pdf_url}")
                continue
            if self.category and cat != self.category:
                continue
            print(f"[guizhou] PDF[{cat}]: {pdf_url}")
            rows = self.parse_pdf(pdf_path)
            recs = self.rows_to_records(rows, cat)
            print(f"[guizhou] [{cat}] {len(rows)} 行 -> {len(recs)} 条 Record")
            all_records.extend(recs)
            meta.append({"category": cat, "url": pdf_url,
                         "rows": len(rows), "records": len(recs)})
        from collections import Counter
        cc = Counter(r.category for r in all_records)
        print(f"[guizhou] 合计 {len(all_records)} 条 Record ({dict(cc)})")
        save_source_meta({
            "province": "贵州", "year": self.year,
            "category": self.category or "物理类+历史类",
            "batch": self.batch, "article": url, "title": title,
            "pdfs": meta, "record_count": len(all_records),
            "per_category": dict(cc),
            "source": "贵州省招生考试院 https://zsksy.guizhou.gov.cn/ygpt/tdqk/",
            "form": "文本型 PDF(物理/历史各一份); 按专业投档; 本地院校码->国标码; 有分数+位次; major_group=专业代码+专业名称; note=招考类型",
        }, os.path.join(self.raw_dir, "source.json"))
        return all_records


# --------------------------- 命令行 ---------------------------
def _main(argv=None):
    p = argparse.ArgumentParser(prog="guizhou", description="贵州省投档线爬虫")
    p.add_argument("--year", type=int, default=2026)
    p.add_argument("--category", default="",
                   help="留空=一次出物理+历史两科; 或 物理类/历史类 单独出")
    p.add_argument("--batch", default="本科批", help="本科批 / 高职专科批")
    p.add_argument("--max-pages", type=int, default=17, help="列表页翻页上限")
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
