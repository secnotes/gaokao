"""辽宁招生考试之窗(www.lnzsks.com)投档线爬虫。

数据源: /listinfo/NewsList_1104_N.html 「YYYY年辽宁省普通高等学校招生录取
普通类本科批/高职（专科）批投档最低分」文章, 挂两份 **xlsx** 附件
(物理学科类/历史学科类各一份)。文件名后缀 l/w 不可靠(l=物理 w=历史, 取 理科l/文科w
旧制), **靠工作表名** (物理学科类/历史学科类) 定科类。

辽宁 3+1+2(第三批, 2021 首考): 物理类/历史类, **按「专业」投档**(一行=一校一专业,
同重庆/贵州/山东, 非按院校专业组)。xlsx 12 列:
    院校编号 | 招生院校 | 专业编号 | 招生专业 | 投档最低分 | 投档最低分相同考生排序项×7(不收)
  - 院校编号多为本省 4 位代号(0378=安徽财经大学), 军校/公安/特殊带字母前缀
    (J002/Dxxx/Xxxx) -> resolve_school(校名) 解析国标码(跨省一致)。
  - code regex 放宽到 [A-Za-z]?\\d{3,5}, 不漏字母前缀代号。
  - major_group = 专业编号; note = 招生专业; min_score = 投档最低分(整数, 含政策加分);
    **无位次**, min_rank=None。

一篇文章含物理+历史两份 xlsx, 一次 fetch 出两科(category 留空=两科; 传 物理类/历史类 单出)。

独立运行(一次出物理+历史两科):
    python -m crawler.sources.liaoning --year 2026 --batch 本科批
通过注册表:
    python -m crawler.cli run-province liaoning --kwargs year=2026 batch=本科批
"""

from __future__ import annotations

import argparse
import os
import re
from urllib.parse import urljoin

import requests

from ..base import BaseCrawler, Record, to_int
from ..constants import batch_slug
from ..normalizer import resolve_school, ensure_code, set_year, clean_school_name, infer_tags
from ..utils.io import save_source_meta

PROVINCE = "liaoning"

LIST_URL = "https://www.lnzsks.com/listinfo/NewsList_1104_{page}.html"
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"}

# 列表页文章链接: <a href="../newsinfo/IMS_....htm">标题</a> (href 相对 /listinfo/)
LINK_RE = re.compile(r'<a[^>]+href=["\']?(\.\./newsinfo/IMS_[^"\'>\s]+\.htm)["\']?[^>]*>(.*?)</a>', re.S)
TAG_RE = re.compile(r"<[^>]+>")
# 附件: 2026 直挂 .xlsx; 2024 挂 .zip(内含 xlsx); 2025 挂加密 .xlsx(OLE2, 跳过)
ATTACH_RE = re.compile(r'href=["\']?([^"\'>\s]+\.(?:xlsx|zip))["\']?', re.I)

# 院校编号: 4-5 位数字 或 字母前缀+数字(军校/公安/特殊, 如 J002/D1234/X001)
CODE_RE = re.compile(r"^[A-Za-z]?\d{3,5}$")


def _libreoffice_to_plain_xlsx(path: str) -> str:
    """OLE2 结构的 xlsx -> LibreOffice headless 转成明文 xlsx(缓存), 返回新路径。

    辽宁 2025 / 2024专科批 的 xlsx 是 OLE2 复合文档(含 EncryptedPackage 流; **无密码可开**,
    LibreOffice/Excel/WPS 直读, 但 openpyxl/xlrd 报 BadZipFile / 找不到 workbook)。走 soffice
    转一层即得标准 zip-xlsx, openpyxl 可读。转换结果缓存到 raw/<...>/_lo_plain/。
    需系统装 libreoffice-calc(``sudo apt install libreoffice-calc``)。
    """
    import subprocess
    outdir = os.path.join(os.path.dirname(path), "_lo_plain")
    os.makedirs(outdir, exist_ok=True)
    out = os.path.join(outdir, os.path.basename(path))
    if os.path.exists(out) and os.path.getsize(out) > 0:
        with open(out, "rb") as f:
            if f.read(4) == b"PK\x03\x04":       # 已转过的明文缓存
                return out
    try:
        subprocess.run(
            ["soffice", "--headless", "--norestore",
             "-env:UserInstallation=file:///tmp/lo_gaokao",
             "--convert-to", "xlsx", "--outdir", outdir, path],
            check=True, capture_output=True, timeout=300,
        )
    except (FileNotFoundError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as e:
        raise RuntimeError(
            f"LibreOffice 转换 OLE2 xlsx 失败(需装 libreoffice-calc): {path}\n  {e}"
        )
    if not (os.path.exists(out) and os.path.getsize(out) > 0):
        raise RuntimeError(f"LibreOffice 转换未产出文件: {path}")
    return out

# 标题里出现即排除(非普通批正式投档)
_EXCLUDE = ("征集", "提前", "体育", "艺术", "保送", "分数线", "分段", "面试",
            "政审", "军士", "公安", "定向", "预科", "降分", "中职")


def _get_html(url: str, retries: int = 3) -> str:
    """取页面文本(站点 UTF-8, 带 BOM; 无 charset 头, 显式 utf-8 解码)。"""
    import time
    last = None
    for _ in range(retries):
        try:
            r = requests.get(url, timeout=30, headers=UA)
            r.raise_for_status()
            return r.content.decode("utf-8-sig", "replace")   # utf-8-sig 去 BOM
        except Exception as e:
            last = e
            time.sleep(0.8)
    raise last


def _detect_category(sheet_name: str, rows: list, name_hint: str = "") -> str | None:
    """xlsx -> 科类(物理类/历史类)。依次看: 工作表名 -> 内部文件名 -> 首行标题单元格。

    2026 工作表名直接是"物理学科类"/"历史学科类"; 2024 zip 内部文件名含"（物理学科类）";
    兜底扫前 5 行找"（物理学科类）"等。
    """
    for txt in (sheet_name, name_hint):
        if txt and "物理" in txt and "学科类" in txt:
            return "物理类"
        if txt and "历史" in txt and "学科类" in txt:
            return "历史类"
    for r in rows[:5]:
        for c in (r or ()):
            if c and "物理" in str(c) and "学科类" in str(c):
                return "物理类"
            if c and "历史" in str(c) and "学科类" in str(c):
                return "历史类"
    return None


class Crawler(BaseCrawler):
    name = "liaoning"

    def __init__(self, year: int = 2026, category: str = "",
                 batch: str = "本科批", max_pages: int = 30,
                 raw_dir: str | None = None, **_ignored):
        self.year = int(year)
        self.category = category or ""      # 空 = 一次出物理+历史两科
        self.batch = batch
        self.max_pages = int(max_pages)
        bslug = batch_slug(self.batch)
        # 一篇文章两科, 共用 raw 按 (年, 层次) 存
        self.raw_dir = raw_dir or os.path.join("raw", "liaoning", f"{self.year}_{bslug}")

    # ---------- 1. 列表页 -> 目标文章 ----------
    def _iter_articles(self):
        for page in range(1, self.max_pages + 1):
            try:
                html = _get_html(LIST_URL.format(page=page))
            except Exception:
                continue
            for href, inner in LINK_RE.findall(html):
                title = TAG_RE.sub("", inner).strip()
                if title:
                    yield title, urljoin(LIST_URL, href)

    def _match(self, title: str) -> bool:
        """普通类正式投档文章(一篇文章含物理+历史两 xlsx, 标题不分科类)。"""
        if f"{self.year}年" not in title:
            return False
        if "投档最低分" not in title:
            return False
        if "普通类" not in title:
            return False
        if any(k in title for k in _EXCLUDE):
            return False
        # 2026 标题"辽宁省2026年...普通类本科批..."; 2025"2025年辽宁省...普通类高职（专科）批..."
        if "本科" in self.batch:
            return "本科批" in title and "提前" not in title
        return "专科" in title          # 普通类高职（专科）批; 提前批已被 _EXCLUDE 排除

    def find_article(self) -> tuple[str, str] | None:
        for title, url in self._iter_articles():
            if self._match(title):
                return title, url
        return None

    # ---------- 2. 文章页 -> 附件 (xlsx / zip) ----------
    def extract_attachment_urls(self, article_url: str) -> list[str]:
        html = _get_html(article_url)
        seen, out = set(), []
        for href in ATTACH_RE.findall(html):
            href = href.strip().strip("\"'")
            if href.lower().endswith((".xlsx", ".zip")) and href not in seen:
                seen.add(href)
                out.append(urljoin(article_url, href))
        return out

    # ---------- 3. 下载附件 (xlsx 直存; zip 解压出内部 xlsx) ----------
    def download_attachment(self, url: str) -> tuple[str, str]:
        """下载 .xlsx 或 .zip 附件; zip 解压出内部 xlsx。返回 (xlsx_path, 内部文件名)。

        2024 附件是 .zip(内含命名含科类的 xlsx); 2026 是直挂 .xlsx。
        """
        os.makedirs(self.raw_dir, exist_ok=True)
        fname = url.rsplit("/", 1)[-1]
        path = os.path.join(self.raw_dir, fname)
        if not (os.path.exists(path) and os.path.getsize(path) > 0):
            r = requests.get(url, timeout=180, headers=UA)
            with open(path, "wb") as f:
                f.write(r.content)
        if fname.lower().endswith(".zip"):
            return self._extract_xlsx_from_zip(path)
        return path, ""

    @staticmethod
    def _extract_xlsx_from_zip(zip_path: str) -> tuple[str, str]:
        import zipfile
        with zipfile.ZipFile(zip_path) as zf:
            target = next((n for n in zf.namelist() if n.lower().endswith(".xlsx")), None)
            if not target:
                raise SystemExit(f"[liaoning] zip 内无 xlsx: {zip_path}")
            inner_name = target.rsplit("/", 1)[-1]
            out = os.path.join(os.path.dirname(zip_path), inner_name)
            if not (os.path.exists(out) and os.path.getsize(out) > 0):
                with zf.open(target) as src, open(out, "wb") as dst:
                    dst.write(src.read())
        return out, inner_name

    # ---------- 4. xlsx -> 行 ----------
    @staticmethod
    def parse_xlsx(path: str) -> tuple[list[list], str]:
        """返回 (二维行, 工作表名)。read_only + data_only 省内存、取计算值。

        OLE2 结构(2025 / 2024专科批 的 xlsx, 魔数 d0cf11e0; openpyxl 报 BadZipFile 但
        LibreOffice 可无密码读) -> 先经 LibreOffice 转明文 xlsx 再解析。
        """
        import openpyxl
        with open(path, "rb") as f:
            magic = f.read(4)
        if magic == b"\xd0\xcf\x11\xe0":           # OLE2 复合文档 -> LibreOffice 转明文
            path = _libreoffice_to_plain_xlsx(path)
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        ws = wb.active
        rows = [list(r) for r in ws.iter_rows(values_only=True)]
        sheet = ws.title or ""
        wb.close()
        return rows, sheet

    # ---------- 5. 行 -> Record ----------
    def rows_to_records(self, rows: list[list], cat: str) -> list[Record]:
        set_year(self.year)
        records: list[Record] = []
        for r in rows:
            if not r or len(r) < 5:
                continue
            code = str(r[0]).strip() if r[0] is not None else ""
            if not CODE_RE.fullmatch(code):       # 跳过标题/表头/说明行
                continue
            name = clean_school_name(str(r[1]).strip() if r[1] is not None else "")
            if not name or len(name) < 2 or name.isdigit():
                continue
            mg = re.sub(r"[^A-Za-z0-9]", "", str(r[2]).strip() if r[2] is not None else "")
            note = str(r[3]).strip() if r[3] is not None else ""
            note = re.sub(r"\s+", "", note) or None    # 招生专业, 去单元格内折行
            score = to_int(r[4])
            if score is None:                     # 无出档, 跳过
                continue

            info = resolve_school(name)
            origin, fixes = "xls", []
            if info["match_type"] in ("fixed", "fuzzy", "branch"):
                origin = "cleaned"
                fixes.append(f"school_name:{info['match_type']}")

            records.append(Record(
                school_code=ensure_code(info["matched"] or name, info["code"]),
                school_name=info["matched"] or name,
                school_province=info["province"],
                year=self.year, province="辽宁", category=cat,
                batch=self.batch or "本科批",
                min_score=score, min_rank=None,    # 辽宁按专业投档表无位次列
                tags=info["tags"], major_group=mg or None, note=note,
                origin=origin, fixes=fixes,
            ))

        # 去重: 同(国标码, 科类, 专业编号)只留一条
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
                f"[liaoning] 列表页未找到 {self.year} 年 {self.batch} 普通类投档最低分文章。"
                f"可用 --list 核对标题, 或调大 --max-pages。")
        title, url = art
        print(f"[liaoning] 文章: {title}\n  {url}")

        attach_urls = self.extract_attachment_urls(url)
        if not attach_urls:
            raise SystemExit(f"[liaoning] 文章页未找到 xlsx/zip 附件: {url}")
        print(f"[liaoning] 附件: {len(attach_urls)} 份")

        all_records: list[Record] = []
        meta = []
        for xu in attach_urls:
            try:
                path, inner_name = self.download_attachment(xu)
                rows, sheet = self.parse_xlsx(path)
            except RuntimeError as e:           # LibreOffice 未装 / 转换失败
                print(f"[liaoning]   ✗ {os.path.basename(xu)} 解析失败: {e}")
                continue
            cat = _detect_category(sheet, rows, inner_name)
            if not cat:
                print(f"[liaoning]   ⚠ {os.path.basename(path)} 无法识别科类(工作表名={sheet!r}), 跳过")
                continue
            if self.category and cat != self.category:
                print(f"[liaoning]   - {os.path.basename(path)} [{cat}] 与请求 {self.category} 不符, 跳过")
                continue
            recs = self.rows_to_records(rows, cat)
            print(f"[liaoning]   {os.path.basename(path)} [{cat}] sheet={sheet!r}: "
                  f"{len(rows)} 行 -> {len(recs)} 条 Record")
            all_records.extend(recs)
            meta.append({"category": cat, "url": xu, "sheet": sheet,
                         "rows": len(rows), "records": len(recs)})

        from collections import Counter
        cc = Counter(r.category for r in all_records)
        print(f"[liaoning] 合计 {len(all_records)} 条 Record ({dict(cc)})")
        save_source_meta({
            "province": "辽宁", "year": self.year,
            "category": self.category or "物理类+历史类",
            "batch": self.batch, "article": url, "title": title,
            "xlsx": meta, "record_count": len(all_records), "per_category": dict(cc),
            "source": "辽宁招生考试之窗 https://www.lnzsks.com/listinfo/NewsList_1104_{}.html".format("1"),
            "form": "xlsx 附件; 按专业投档; 本地院校码(含字母前缀)->国标码; 无位次; 物理/历史各一份(工作表名定科类)",
        }, os.path.join(self.raw_dir, "source.json"))
        return all_records


# --------------------------- 命令行 ---------------------------
def _main(argv=None):
    p = argparse.ArgumentParser(prog="liaoning", description="辽宁省投档线爬虫")
    p.add_argument("--year", type=int, default=2026)
    p.add_argument("--category", default="",
                   help="留空=一次出物理+历史两科; 或 物理类/历史类 单独出")
    p.add_argument("--batch", default="本科批", help="本科批 / 专科批")
    p.add_argument("--max-pages", type=int, default=30, help="列表页翻页上限")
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
        return
    records = c.fetch()
    from ..pipeline import write_dataset
    write_dataset(records, args.data_dir)


if __name__ == "__main__":
    _main()
