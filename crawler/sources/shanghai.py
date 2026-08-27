"""上海市教育考试院(www.shmeea.edu.cn)投档线爬虫。

上海是**第一批新高考**(2014 启动, **2017 首考**): **3+3 模式**, 不分文理, 科类=**综合**,
按「院校专业组」投档。**660 分制**(语数外各 150 + 选考 3 门各 70)。

数据源: /page/02200/index_N.html 「YYYY年上海市普通高校招生本科/专科普通批次(平行志愿)
院校(专业组)投档分数线」文章, **直挂 PDF**(www `/download/` 或 cdn `/resource/upload/`),
文本型, pymupdf find_tables 直读。站点不稳(频繁断连), 全程带重试。

PDF 列: 院校专业组代码(0) | 院校专业组名称(含(组号))(1) | 投档线(2) | +7 末位投档考生成绩(不收)
  - 院校专业组名称「复旦大学(01)」-> name="复旦大学"(resolve 国标码), major_group="01"
  - 投档线: 「575」-> 575; 「580分及以上」(高分段屏蔽, 官方私下告知) -> 580 + note
  - PDF 水印「上海市教育考试院」渗入代码/分值单元格 -> 剥水印字(上海市教育考试院)+换行
  - **无位次**。

独立运行:
    python -m crawler.sources.shanghai --year 2026 --batch 本科普通批
通过注册表:
    python -m crawler.cli run-province shanghai --kwargs year=2026 batch=本科普通批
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

PROVINCE = "shanghai"

LIST_URL = "https://www.shmeea.edu.cn/page/02200/index{page}.html"

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"}

LINK_RE = re.compile(r'<a[^>]+href="([^"]+)"[^>]*>(.*?)</a>', re.S)
TAG_RE = re.compile(r"<[^>]+>")

# 院校专业组代码(上海本地, 5 位数字; col0 用于识别数据行)
CODE_RE = re.compile(r"^[A-Z]?\d{4,6}$")    # 本科纯数字(10101); 专科 G+4位(G1101)
# 水印「上海市教育考试院」渗入单元格的碎片字(仅用于清洗分值/代码列; 名称列不strip'上/海'以免误伤上海大学)
_SCORE_WATERMARK = "上海市教育考试院"

# 标题含这些词的不收
_EXCLUDE = ("征求", "艺体", "Q组", "提前", "加分", "问答", "负责", "访谈")


def _get_html(url: str, retries: int = 5) -> str:
    """站点不稳, 多重重试。"""
    import time
    last = None
    for _ in range(retries):
        try:
            r = requests.get(url, timeout=25, headers=UA)
            if r.status_code == 404:
                return ""
            r.raise_for_status()
            return r.content.decode("utf-8", "replace")
        except Exception as e:
            last = e
            time.sleep(1.2)
    raise last


def _parse_name_group(cell: str) -> tuple[str, str | None]:
    """「复旦大学(01)」-> ('复旦大学', '01'); 无组号 -> (name, None)。

    先剥前导「水印字+换行」(「上海市教育考试院」渗入名单元格, 如"上\\n上师天华"->"上师天华";
    只剥"水印字+换行"前缀, 不动"上海大学"这类无换行的合法名), 再去内部换行。
    """
    s = (cell or "").strip()
    s = re.sub(rf"^(?:[{re.escape(_SCORE_WATERMARK)}]\n)+", "", s)   # 前导"水印字+换行"
    s = s.replace("\n", "").strip()
    m = re.search(r"^(.+?)[（(]([^）()]*)[)）]\s*$", s)
    if m:
        return m.group(1).strip(), (m.group(2).strip() or None)
    return s, None


def _parse_score(cell: str) -> tuple[int | None, str | None]:
    """投档线单元格 -> (分数, note)。

    「575」-> (575, None);「580分及以上」(高分屏蔽)-> (580, '580分及以上（实际分数未公布）')。
    先剥水印碎片(上海市教育考试院)+换行。
    """
    s = re.sub(r"\s+", "", str(cell or ""))
    s = re.sub(rf"^[{re.escape(_SCORE_WATERMARK)}]+", "", s)        # 去前导水印字
    m = re.search(r"(\d+)\s*分\s*及以上", s)
    if m:
        return int(m.group(1)), f"{m.group(1)}分及以上（实际分数未公布）"
    digits = re.sub(r"[^\d]", "", s)
    return (to_int(digits) if digits else None), None


class Crawler(BaseCrawler):
    name = "shanghai"

    def __init__(self, year: int = 2026, category: str = "综合",
                 batch: str = "本科普通批", max_pages: int = 30,
                 raw_dir: str | None = None, **_ignored):
        self.year = int(year)
        self.category = category or "综合"
        self.batch = batch
        self.max_pages = int(max_pages)
        bslug = batch_slug(self.batch)
        self.raw_dir = raw_dir or os.path.join("raw", "shanghai", f"{self.year}_{bslug}")

    # ---------- 1. 列表页 -> 目标文章(直链 PDF) ----------
    def _iter_links(self):
        for page in range(1, self.max_pages + 1):
            url = LIST_URL.format(page="" if page == 1 else f"_{page}")
            try:
                html = _get_html(url)
            except Exception:
                continue
            if not html:
                continue
            for href, inner in LINK_RE.findall(html):
                title = TAG_RE.sub("", inner).strip()
                if title:
                    yield title, urljoin(url, href)

    def _match(self, title: str) -> bool:
        if f"{self.year}年" not in title:
            return False
        if "投档分数线" not in title:
            return False
        if any(k in title for k in _EXCLUDE):
            return False
        if "本科" in self.batch:
            return "本科普通批次" in title and "院校专业组" in title
        return "专科普通批次" in title and "院校" in title

    def find_pdf(self) -> tuple[str, str, str] | None:
        """返回 (标题, PDF url, 文章页url)。文章多为直链 PDF, 否则进文章页找 PDF。"""
        for title, href in self._iter_links():
            if not self._match(title):
                continue
            if href.lower().endswith(".pdf"):
                return title, href, href
            # 极少数: 文章页(非直链) -> 进页找 PDF
            try:
                html = _get_html(href)
            except Exception:
                continue
            m = re.search(r'href="([^"]+\.pdf)"', html, re.I)
            if m:
                return title, urljoin(href, m.group(1)), href
        return None

    # ---------- 2. 下载 PDF ----------
    def download_pdf(self, pdf_url: str) -> str:
        import time
        os.makedirs(self.raw_dir, exist_ok=True)
        path = os.path.join(self.raw_dir, "file.pdf")
        if os.path.exists(path) and os.path.getsize(path) > 0:
            return path
        last = None
        for _ in range(5):
            try:
                r = requests.get(pdf_url, timeout=120, headers=UA)
                r.raise_for_status()
                if r.content[:4] == b"%PDF":
                    with open(path, "wb") as f:
                        f.write(r.content)
                    return path
                last = "非 PDF"
            except Exception as e:
                last = e
            time.sleep(1.2)
        raise RuntimeError(f"下载 PDF 失败: {pdf_url} ({last})")

    # ---------- 3. PDF -> 行 ----------
    @staticmethod
    def parse_pdf(path: str) -> list[list]:
        import fitz
        rows: list[list] = []
        with fitz.open(path) as doc:
            for page in doc:
                for tab in page.find_tables().tables:
                    rows.extend(tab.extract())
        return rows

    # ---------- 4. 行 -> Record ----------
    def rows_to_records(self, rows: list[list]) -> list[Record]:
        set_year(self.year)
        records: list[Record] = []
        for r in rows:
            if not r or len(r) < 3:
                continue
            cells = [str(c).strip() if c is not None else "" for c in r]
            code = re.sub(rf"[{re.escape(_SCORE_WATERMARK)}\s]", "", cells[0])  # 代码列去水印
            if not CODE_RE.fullmatch(code):       # 跳过表头/说明行
                continue
            name, group = _parse_name_group(cells[1])
            if not name or len(name) < 2:
                continue
            score, score_note = _parse_score(cells[2])
            # 投档分为空 = 未投满/无出档(缺额)。保留记录, min_score=null,
            # 前端显示 "-"(同福建/广东/湖南/广西/贵州/山西/河北/北京口径)。

            info = resolve_school(name)
            origin, fixes = "pdf", []
            if info["match_type"] in ("fixed", "fuzzy", "branch"):
                origin = "cleaned"
                fixes.append(f"school_name:{info['match_type']}")

            records.append(Record(
                school_code=ensure_code(info["matched"] or name, info["code"]),
                school_name=(info["matched"] or name).replace("(", "（").replace(")", "）"),
                school_province=info["province"],
                year=self.year, province="上海", category=self.category,
                batch=self.batch or "本科普通批",
                min_score=score, min_rank=None,    # 上海投档表无位次列
                tags=info["tags"], major_group=group, note=score_note,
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
        found = self.find_pdf()
        if not found:
            raise SystemExit(
                f"[shanghai] 列表页未找到 {self.year} 年 {self.batch} 投档分数线 PDF。"
                f"(站点不稳, 可重试; 或调大 --max-pages。)")
        title, pdf_url, art_url = found
        print(f"[shanghai] 文章: {title}\n  PDF: {pdf_url}")

        pdf_path = self.download_pdf(pdf_url)
        rows = self.parse_pdf(pdf_path)
        print(f"[shanghai] PDF 解析 {len(rows)} 行(含表头/水印)")

        records = self.rows_to_records(rows)
        print(f"[shanghai] 得 {len(records)} 条 Record (综合)")
        save_source_meta({
            "province": "上海", "year": self.year, "category": self.category,
            "batch": self.batch, "title": title, "pdf": pdf_url, "article": art_url,
            "row_count": len(rows), "record_count": len(records),
            "source": "上海市教育考试院 https://www.shmeea.edu.cn/page/02200/",
            "form": "文本型 PDF(find_tables); 3+3 综合; 按院校专业组; 本地码->国标码; 高分段(≥580)屏蔽; 无位次",
        }, os.path.join(self.raw_dir, "source.json"))
        return records


# --------------------------- 命令行 ---------------------------
def _main(argv=None):
    p = argparse.ArgumentParser(prog="shanghai", description="上海市投档线爬虫(3+3 综合)")
    p.add_argument("--year", type=int, default=2026)
    p.add_argument("--category", default="综合", help="3+3 固定综合")
    p.add_argument("--batch", default="本科普通批", help="本科普通批 / 专科普通批")
    p.add_argument("--max-pages", type=int, default=30, help="列表页翻页上限")
    p.add_argument("--raw-dir", default=None)
    p.add_argument("--data-dir", default="data")
    p.add_argument("--list", action="store_true", help="仅列出匹配的文章后退出")
    args = p.parse_args(argv)

    c = Crawler(year=args.year, category=args.category, batch=args.batch,
                max_pages=args.max_pages, raw_dir=args.raw_dir)
    if args.list:
        for title, href in c._iter_links():
            if c._match(title):
                print(f"  {title}\n      {href}")
                break
        return
    records = c.fetch()
    from ..pipeline import write_dataset
    write_dataset(records, args.data_dir)


if __name__ == "__main__":
    _main()
