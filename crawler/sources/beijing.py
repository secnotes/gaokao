"""北京教育考试院(www.bjeea.cn)投档线爬虫。

北京是**第二批新高考**(2017 启动, **2020 首考**): **3+3 模式**, 不分文理, 科类=**综合**。
- **本科普通批**: 按「院校专业组」投档(专业组代号 + 选考要求, 同黑龙江/安徽的「组号 选科」)。
- **专科普通批**: 按「专业」投档(专业代号 + 专业名称, 同河北/重庆)。

数据源: /html/gkgz/tzgg/list_347_N.html 「YYYY年北京市高招本科/专科（高职）普通批录取投档线」
文章, 挂一份**文本型 PDF**(3+3 单一科类, 无物理/历史分文件)。pymupdf find_tables 直读。

PDF 11 列(序号/院校代号/院校名称/专业组代号/选考/总分/语文/数学/外语/三科选考/其他要求):
  - 院校代号多为国标码(1003=中国人民公安大学), 军校等为本省代号(0321=陆军工程大学) ->
    resolve_school(校名) 统一到国标码。
  - major_group = 专业组代号 + 选考(如"01 物理"/"02 物理＋化学"/"01 不限"); note = 其他要求(若非空)。
  - min_score = 总分(整数); **无位次**。

独立运行:
    python -m crawler.sources.beijing --year 2026 --batch 本科普通批
通过注册表:
    python -m crawler.cli run-province beijing --kwargs year=2026 batch=本科普通批
"""

from __future__ import annotations

import argparse
import os
import re
from urllib.parse import urljoin

import requests

from ..base import BaseCrawler, Record, to_int
from ..constants import batch_slug
from ..normalizer import resolve_school, ensure_code, set_year
from ..utils.io import save_source_meta

PROVINCE = "beijing"

LIST_URL = "https://www.bjeea.cn/html/gkgz/tzgg/list_347_{page}.html"

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"}

# 列表页文章: <a href="/html/gkgz/tzgg/YYYY/MMDD/NNNNN.html">标题</a>
LINK_RE = re.compile(r'<a[^>]+href="(/html/gkgz/tzgg/\d{4}/\d{4}/\d+\.html)"[^>]*>(.*?)</a>', re.S)
TAG_RE = re.compile(r"<[^>]+>")
PDF_RE = re.compile(r'href="([^"]+\.pdf)"', re.I)

# 院校代号(国标码/本省代号, 4-5 位数字; 容许字母前缀)
CODE_RE = re.compile(r"^[A-Za-z]?\d{3,5}$")

# "北京教育考试院" 水印渗入单元格的碎片字(选考列/其他要求列/校名偶发前缀)
_WATERMARK_CHARS = "育院北考试教"


def _clean_xkao(text: str) -> tuple[str, str | None]:
    """选考列清洗 -> (干净选考, 括号备注)。

    PDF 水印"北京教育考试院"渗入选考列, 出现「育\\n物理＋化学」; 另有「(中外合办)」
    被并入选考。剥水印碎片+换行, 提取括号备注(中外合办/合作办学…)返回 note。
        '育\\n物理＋化学'        -> ('物理＋化学', None)
        '物理＋化学(中外合办)'   -> ('物理＋化学', '中外合办')
    """
    s = (text or "").strip()
    note = None
    m = re.search(r"[（(]([^）()]*)[)）]", s)
    if m:
        note = m.group(1).replace("\n", "").strip()
        s = re.sub(r"[（(][^）()]*[)）]", "", s)
    s = s.replace("\n", "").strip()
    s = re.sub(rf"^[{re.escape(_WATERMARK_CHARS)}]+\s*", "", s)   # 去前导水印字
    return s.strip("＋ "), note

# 标题含这些词的文章不收
_EXCLUDE = ("提前", "征集", "艺术", "体育", "分数分布", "控制分数", "分数线",
            "面试", "政审", "军检", "单招", "保送")


def _get_html(url: str, retries: int = 3) -> str:
    import time
    last = None
    for _ in range(retries):
        try:
            r = requests.get(url, timeout=30, headers=UA)
            if r.status_code == 404:
                return ""
            r.raise_for_status()
            return r.content.decode("utf-8", "replace")
        except Exception as e:
            last = e
            time.sleep(0.8)
    raise last


class Crawler(BaseCrawler):
    name = "beijing"

    def __init__(self, year: int = 2026, category: str = "综合",
                 batch: str = "本科普通批", max_pages: int = 15,
                 raw_dir: str | None = None, **_ignored):
        self.year = int(year)
        self.category = category or "综合"     # 3+3 固定综合
        self.batch = batch
        self.max_pages = int(max_pages)
        bslug = batch_slug(self.batch)
        self.raw_dir = raw_dir or os.path.join("raw", "beijing", f"{self.year}_{bslug}")

    # ---------- 1. 列表页 -> 目标文章 ----------
    def _iter_articles(self):
        """页码升序(p1=最新), 逐页 yield (标题, 文章url)。"""
        for page in range(1, self.max_pages + 1):
            try:
                html = _get_html(LIST_URL.format(page=page))
            except Exception:
                continue
            if not html:
                continue                        # 404 越界
            for href, inner in LINK_RE.findall(html):
                title = TAG_RE.sub("", inner).strip()
                if title:
                    yield title, urljoin(LIST_URL.format(page=page), href)

    def _match(self, title: str) -> bool:
        """普通批录取投档线文章(3+3 单一科类, 一篇文章一份 PDF)。"""
        if str(self.year) not in title:
            return False
        if "录取投档线" not in title:
            return False
        if any(k in title for k in _EXCLUDE):
            return False
        if "本科" in self.batch:
            return "本科普通批" in title          # 排除 本科提前批
        return "专科" in title and "普通批" in title   # 专科（高职）普通批; 提前批已被 _EXCLUDE

    def find_article(self) -> tuple[str, str] | None:
        for title, url in self._iter_articles():
            if self._match(title):
                return title, url
        return None

    # ---------- 2. 文章页 -> PDF ----------
    def extract_pdf_url(self, article_url: str) -> str | None:
        html = _get_html(article_url)
        m = PDF_RE.search(html)
        return urljoin(article_url, m.group(1)) if m else None

    # ---------- 3. 下载 PDF ----------
    def download_pdf(self, pdf_url: str) -> str:
        os.makedirs(self.raw_dir, exist_ok=True)
        path = os.path.join(self.raw_dir, "file.pdf")
        if os.path.exists(path) and os.path.getsize(path) > 0:
            return path
        r = requests.get(pdf_url, timeout=180, headers=UA)
        with open(path, "wb") as f:
            f.write(r.content)
        return path

    # ---------- 4. PDF -> 行 (fitz find_tables) ----------
    @staticmethod
    def parse_pdf(path: str) -> list[list]:
        import fitz
        rows: list[list] = []
        with fitz.open(path) as doc:
            for page in doc:
                for tab in page.find_tables().tables:
                    rows.extend(tab.extract())
        return rows

    # ---------- 4'. 内嵌 HTML 表格 -> 行(2024 等无 PDF 附件, 数据在文章页 table 里) ----------
    @staticmethod
    def parse_html_table(html: str) -> list[list]:
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(html, "html.parser")
        tbl = soup.find("table")
        if tbl is None:
            return []
        rows: list[list] = []
        for tr in tbl.find_all("tr"):
            cells = [c.get_text(" ", strip=True) for c in tr.find_all(["td", "th"])]
            if cells:
                rows.append(cells)
        return rows

    # ---------- 5. 行 -> Record ----------
    def rows_to_records(self, rows: list[list]) -> list[Record]:
        set_year(self.year)
        records: list[Record] = []
        is_zhuanke = "专科" in self.batch      # 专科=按专业投档; 本科=按院校专业组投档
        for r in rows:
            if not r or len(r) < 6:
                continue
            cells = [str(c).strip() if c is not None else "" for c in r]
            code = cells[1]
            if not CODE_RE.fullmatch(code) or cells[0] == "序号":   # 跳过表头/说明行
                continue
            name = cells[2].replace("\n", "")
            if not name or len(name) < 2 or name.isdigit():
                continue
            score = to_int(cells[5])
            # 总分为空 = 无出档考生(缺额, 未投出)。保留记录, min_score=null,
            # 前端显示 "-"(同福建/广东/湖南/广西/贵州/山西/河北口径)。

            if is_zhuanke:
                # 专科(按专业投档): 序号/代号/名/专业代号(3)/专业名称(4)/总分(5)/…
                major_group = re.sub(r"[^A-Za-z0-9]", "", cells[3]) or None   # 专业代号(去水印非字母数字)
                note = cells[4].replace("\n", "").strip() or None             # 专业名称
            else:
                # 本科(按专业组投档): 序号/代号/名/专业组代号(3)/选考(4)/总分(5)/…其他要求(10)
                group_code = cells[3]
                xk, xk_note = _clean_xkao(cells[4])     # 选考(已剥水印)
                other = re.sub(rf"[{re.escape(_WATERMARK_CHARS)}]", "", cells[10]) if len(cells) > 10 else ""
                other = re.sub(r"\s*;\s*", "; ", other.replace("\n", "").replace("；", ";")).strip("; ").strip()
                major_group = f"{group_code} {xk}".strip() if xk else (group_code or None)
                note_parts = [p for p in (xk_note, other) if p]
                note = "; ".join(note_parts) if note_parts else None   # 多短句用半角分号分隔

            info = resolve_school(name)
            origin, fixes = "pdf", []
            if info["match_type"] in ("fixed", "fuzzy", "branch"):
                origin = "cleaned"
                fixes.append(f"school_name:{info['match_type']}")

            records.append(Record(
                school_code=ensure_code(info["matched"] or name, info["code"]),
                school_name=(info["matched"] or name).replace("(", "（").replace(")", "）"),
                school_province=info["province"],
                year=self.year, province="北京", category=self.category,
                batch=self.batch or "本科普通批",
                min_score=score, min_rank=None,    # 北京投档表无位次列
                tags=info["tags"], major_group=major_group, note=note,
                origin=origin, fixes=fixes,
            ))

        # 去重: 同(国标码, 专业组)只留一条
        seen, out = set(), []
        for r in records:
            key = (r.school_code, r.major_group or "")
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
                f"[beijing] 列表页未找到 {self.year} 年 {self.batch} 录取投档线文章。"
                f"可用 --list 核对, 或调大 --max-pages。")
        title, url = art
        print(f"[beijing] 文章: {title}\n  {url}")

        pdf_url = self.extract_pdf_url(url)
        if pdf_url:
            print(f"[beijing] PDF: {pdf_url}")
            pdf_path = self.download_pdf(pdf_url)
            rows = self.parse_pdf(pdf_path)
            data_src = f"PDF {pdf_url}"
            print(f"[beijing] PDF 解析 {len(rows)} 行(含重复页眉)")
        else:
            # 2024 等: 无 PDF 附件, 数据在文章页内嵌 HTML 表格(同 11 列结构)
            print(f"[beijing] 无 PDF 附件, 解析内嵌 HTML 表格")
            html = _get_html(url)
            os.makedirs(self.raw_dir, exist_ok=True)
            with open(os.path.join(self.raw_dir, "article.html"), "w", encoding="utf-8") as f:
                f.write(html)            # 缓存源页供离线重解析
            rows = self.parse_html_table(html)
            data_src = f"HTML 表格 {url}"
            print(f"[beijing] HTML 表格解析 {len(rows)} 行(含表头)")

        records = self.rows_to_records(rows)
        print(f"[beijing] 得 {len(records)} 条 Record (综合)")
        save_source_meta({
            "province": "北京", "year": self.year, "category": self.category,
            "batch": self.batch, "article": url, "title": title, "data": data_src,
            "row_count": len(rows), "record_count": len(records),
            "source": "北京教育考试院 https://www.bjeea.cn/html/gkgz/tzgg/",
            "form": "PDF(2025/2026)或内嵌 HTML 表格(2024); 3+3 综合; 按院校专业组; 本地/国标码->国标码; 无位次",
        }, os.path.join(self.raw_dir, "source.json"))
        return records


# --------------------------- 命令行 ---------------------------
def _main(argv=None):
    p = argparse.ArgumentParser(prog="beijing", description="北京市投档线爬虫(3+3 综合)")
    p.add_argument("--year", type=int, default=2026)
    p.add_argument("--category", default="综合", help="3+3 固定综合")
    p.add_argument("--batch", default="本科普通批", help="本科普通批 / 专科普通批")
    p.add_argument("--max-pages", type=int, default=15, help="列表页翻页上限")
    p.add_argument("--raw-dir", default=None)
    p.add_argument("--data-dir", default="data")
    p.add_argument("--list", action="store_true", help="仅列出匹配的文章后退出")
    args = p.parse_args(argv)

    c = Crawler(year=args.year, category=args.category, batch=args.batch,
                max_pages=args.max_pages, raw_dir=args.raw_dir)
    if args.list:
        for title, u in c._iter_articles():
            if c._match(title):
                print(f"  {title}\n      {u}")
                break
        return
    records = c.fetch()
    from ..pipeline import write_dataset
    write_dataset(records, args.data_dir)


if __name__ == "__main__":
    _main()
