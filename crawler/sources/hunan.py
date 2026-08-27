"""湖南省教育考试院(jyt.hunan.gov.cn)投档线爬虫。

数据源: 「招考资讯」栏目(/jyt/sjyt/hnsjyksy/web/ksyzkzx/)「湖南省YYYY年普通高校招生
本科批/高职专科批(普通类)第一次投档分数线」文章, 文章挂一个 **zip 附件**(内含一份 xlsx)。

流程:
    1. 列表页 index[_N].html (静态分页, **http://** -- 站点 HTTPS 的 TLS 握手在
       OpenSSL 3.x 下报 bad ecpoint, 走明文 http 同内容) 按年/批次匹配「正式投档」文章
       (排除征集/提前/楚怡/艺术/体育/职高/军士…; 主文章以"第一次投档分数线"结尾,
       变体如"(楚怡工匠计划)"带尾括号被排除)
    2. 文章页取第一个 .zip 附件链接(托管在 www.hneeb.cn, HTTPS 正常)
    3. 下载 zip(缓存 raw/hunan/<年>_<科类>_<层次>/attach.zip) -> 解压出 xlsx(file.xlsx)
    4. 自写 strict-OOXML 解析器读 xlsx(WPS 生成的 strict 命名空间, openpyxl 不兼容)
    5. 行 -> Record(按科类列过滤; 单 sheet 含物理+历史两科)

湖南 3+1+2: 物理类/历史类(科类列"普通类(首选物理/历史)"), 按「院校专业组」投档。
**一张 xlsx 同时含物理类+历史类**(科类列区分), 故一次解析即产出两科 Record,
write_dataset 按 category 自动分文件, 无需按科类分别跑。
xlsx 给的是 **湖南本地院校代号**(如 1101=北京大学, 非国标码), 故 school_code 用
resolve_school(校名) 解析出的国标码; xlsx **无位次列**(同福建), min_rank=None;
major_group = 专业组编号(如 105 / V07); note = 专业组名称括号备注(国家专项/高校专项…)
+ 备注列(投档成绩不低于…); 投档线为空=线上生源不足, 跳过。

独立运行(一次出物理+历史两科):
    python -m crawler.sources.hunan --year 2026 --batch 本科批
通过注册表:
    python -m crawler.cli run-province hunan --kwargs year=2026 batch=本科批
"""

from __future__ import annotations

import argparse
import os
import re
import zipfile
import xml.etree.ElementTree as ET
from urllib.parse import urljoin

from ..base import BaseCrawler, Record, to_int
from ..constants import batch_slug
from ..normalizer import (resolve_school, ensure_code, set_year,
                          clean_school_name, infer_tags)
from ..utils.io import save_source_meta

PROVINCE = "hunan"

# 列表页: 第 1 页 index.html, 第 N 页 index_N.html。走 http(TLS 握手坏)。
LIST_URL = "http://jyt.hunan.gov.cn/jyt/sjyt/hnsjyksy/web/ksyzkzx/index{page}.html"
UA = {"User-Agent": "Mozilla/5.0"}

# 科类列文本 -> 项目科类
CAT_MAP = {"首选历史": "历史类", "首选物理": "物理类"}

# 标题里出现这些词的不是目标(普通批普通类第一次投档)文章
_EXCLUDE = ("征集", "提前", "军士", "定向", "楚怡", "艺术", "体育",
            "职高", "预科", "非通用", "运动")

LINK_RE = re.compile(r'<a[^>]*href=["\']([^"\']+)["\'][^>]*>(.*?)</a>', re.S)
_PAREN = re.compile(r"[（(]([^（）()]*)[)）]")


def _strip_ns(tag: str) -> str:
    return re.sub(r"\{[^}]+\}", "", tag)


def parse_xlsx(path: str) -> list[dict]:
    """读 xlsx(兼容 WPS 的 strict OOXML) -> 行列表, 每行 {列字母: 文本}。

    openpyxl/pandas 不认 strict 命名空间, 故剥命名空间后按 OOXML 结构直解:
    sharedStrings.xml 存共享串, sheetN.xml 的 <c r="A1" t="s"><v>idx</v></c>
    引用之; t="s" 取共享串, 否则 <v> 即值, inline串 <is>。
    """
    rows: list[dict] = []
    with zipfile.ZipFile(path) as z:
        # 共享串
        ss: list[str] = []
        if "xl/sharedStrings.xml" in z.namelist():
            root = ET.fromstring(z.read("xl/sharedStrings.xml"))
            for si in root:
                txt = "".join(n.text or "" for n in si.iter()
                              if _strip_ns(n.tag) == "t")
                ss.append(txt)
        # 各 sheet(本项目各省附件均为单 sheet)
        sheet_files = [n for n in z.namelist()
                       if re.match(r"xl/worksheets/sheet\d+\.xml$", n)]
        for sf in sorted(sheet_files):
            root = ET.fromstring(z.read(sf))
            for row in root.iter():
                if _strip_ns(row.tag) != "row":
                    continue
                cells: dict[str, str] = {}
                for c in row:
                    if _strip_ns(c.tag) != "c":
                        continue
                    ref = c.attrib.get("r", "")
                    mcol = re.match(r"[A-Z]+", ref)
                    col = mcol.group(0) if mcol else ""
                    t = c.attrib.get("t", "")
                    val = ""
                    for sub in c:
                        tn = _strip_ns(sub.tag)
                        if tn == "v":
                            val = sub.text or ""
                        elif tn == "is":      # inline 串
                            val = "".join(x.text or "" for x in sub.iter()
                                          if _strip_ns(x.tag) == "t")
                    if t == "s":
                        try:
                            val = ss[int(val)]
                        except (ValueError, IndexError):
                            pass
                    if col:
                        cells[col] = val
                if cells:
                    rows.append(cells)
    return rows


class Crawler(BaseCrawler):
    name = "hunan"

    def __init__(self, year: int = 2026, category: str = "",
                 batch: str = "本科批", max_pages: int = 25,
                 raw_dir: str | None = None, **_ignored):
        self.year = int(year)
        # category 空 = 一次出物理+历史两科(同张 xlsx); 指定则只出该科
        self.category = category or ""
        self.batch = batch
        self.max_pages = int(max_pages)
        bslug = batch_slug(self.batch)
        # 一份 xlsx 覆盖该 年+层次 的两科, raw 按 (年, 层次) 存(非按科类)
        self.raw_dir = raw_dir or os.path.join(
            "raw", "hunan", f"{self.year}_{bslug}")

    # ---------- 1. 列表页 -> 目标文章 ----------
    def _iter_articles(self):
        import requests
        for page in range(1, self.max_pages + 1):
            url = LIST_URL.format(page="" if page == 1 else f"_{page}")
            try:
                r = requests.get(url, timeout=30, headers=UA)
            except Exception:
                continue
            if r.status_code != 200:
                continue
            # 页面是 UTF-8 但无 charset 声明, requests 默认按 ISO-8859-1 解成乱码, 显式 utf-8
            html = r.content.decode("utf-8", "replace")
            for href, txt in LINK_RE.findall(html):
                if "ksyzkzx/" not in href or not href.endswith(".html"):
                    continue
                title = re.sub(r"<[^>]+>", "", txt).strip()
                if title:
                    yield title, urljoin(url, href)

    def _match_article(self, title: str) -> bool:
        if "普通高校招生" not in title:
            return False
        if any(x in title for x in _EXCLUDE):
            return False
        if f"{self.year}年" not in title:
            return False
        want = "专科" if "专科" in self.batch else "本科"
        if want == "本科" and "本科批" not in title:
            return False
        if want == "专科" and "专科批" not in title:
            return False
        if "(普通类)" not in title:
            return False
        # 主文章以"第一次投档分数线"结尾; 变体(楚怡工匠计划/艺术类…)带尾括号, 排除
        return title.endswith("第一次投档分数线")

    def find_article(self) -> tuple[str, str] | None:
        for title, href in self._iter_articles():
            if self._match_article(title):
                return title, href
        return None

    # ---------- 2. 文章页 -> 附件(zip 或 xlsx) ----------
    def extract_attachment_url(self, article_url: str) -> str | None:
        """文章页取数据附件 URL: 2026 挂 zip(hneeb.cn), 2024/2025 挂直接 xlsx
        (jyt 相对路径 <文章id>/files/<hash>.xlsx)。返回绝对 URL。"""
        import requests
        r = requests.get(article_url, timeout=30, headers=UA)
        html = r.content.decode("utf-8", "replace")
        for href, _txt in LINK_RE.findall(html):
            if re.search(r"\.(zip|xlsx|xls)(\?|$)", href, re.I):
                return urljoin(article_url, href.strip())
        m = re.search(r'href=["\']([^"\']+\.(?:zip|xlsx|xls))["\']', html, re.I)
        return urljoin(article_url, m.group(1)) if m else None

    # ---------- 3. 下载附件 -> 落地 xlsx ----------
    def download_and_extract(self, att_url: str) -> str:
        import requests
        os.makedirs(self.raw_dir, exist_ok=True)
        xlsx_path = os.path.join(self.raw_dir, "file.xlsx")
        if os.path.exists(xlsx_path) and os.path.getsize(xlsx_path) > 0:
            return xlsx_path
        if att_url.lower().split("?")[0].endswith(".zip"):
            zip_path = os.path.join(self.raw_dir, "attach.zip")
            if not (os.path.exists(zip_path) and os.path.getsize(zip_path) > 0):
                r = requests.get(att_url, timeout=180, headers=UA)
                with open(zip_path, "wb") as f:
                    f.write(r.content)
            with zipfile.ZipFile(zip_path) as zf:
                target = next((n for n in zf.namelist()
                               if n.lower().endswith((".xlsx", ".xls"))), None)
                if not target:
                    raise SystemExit(f"[hunan] zip 内无 xlsx: {zip_path}")
                with zf.open(target) as src, open(xlsx_path, "wb") as dst:
                    dst.write(src.read())
        else:                                   # 直接 xlsx 附件(2024/2025)
            r = requests.get(att_url, timeout=180, headers=UA)
            with open(xlsx_path, "wb") as f:
                f.write(r.content)
        return xlsx_path

    # ---------- 5. 行 -> Record ----------
    def rows_to_records(self, rows: list[dict]) -> list[Record]:
        set_year(self.year)
        # 定位表头行(含"院校代号"+"投档线")
        hdr_idx = None
        for i, r in enumerate(rows):
            vals = list(r.values())
            if "院校代号" in vals and "投档线" in vals:
                hdr_idx = i
                break
        if hdr_idx is None:
            print("[hunan] 未找到表头行(院校代号/投档线)")
            return []
        hdr = rows[hdr_idx]
        col_of = {name: letter for letter, name in hdr.items()}

        def g(r: dict, name: str) -> str:
            return (r.get(col_of.get(name, ""), "") or "").strip()

        records: list[Record] = []
        for r in rows[hdr_idx + 1:]:
            cat_cell = g(r, "科类")
            cat = next((c for k, c in CAT_MAP.items() if k in cat_cell), "")
            if not cat:                       # 非物理/历史行(空行/说明)跳过
                continue
            if self.category and cat != self.category:
                continue                      # 指定单科时只留该科
            name = clean_school_name(g(r, "院校名称"))
            if not name or len(name) < 2:
                continue
            score = to_int(g(r, "投档线"))
            # 投档线为空 = 线上生源不足(缺额, 未投出)。保留记录, min_score=None,
            # 前端分数列直接显示 "-"(不加备注, 与有分记录视觉一致)。
            mg = g(r, "专业组编号")
            mg_name = g(r, "专业组名称")
            note_mg = (_PAREN.search(mg_name).group(1).strip()
                       if _PAREN.search(mg_name) else "")
            beizhu = g(r, "备注")
            note = " ".join(x for x in (note_mg, beizhu) if x) or None

            info = resolve_school(name)
            if info["match_type"] == "none":
                records.append(Record(
                    school_code=ensure_code(name),
                    school_name=name, school_province="",
                    year=self.year, province="湖南", category=cat,
                    batch=self.batch or "本科批",
                    min_score=score, min_rank=None,
                    tags=infer_tags(name), major_group=mg or None, note=note,
                    origin="unrepaired", fixes=[],
                ))
                continue
            origin, fixes = "xlsx", []
            if info["match_type"] in ("fuzzy", "branch", "fixed"):
                origin = "cleaned"
                fixes.append(f"school_name:{info['match_type']}")
            records.append(Record(
                school_code=ensure_code(info["matched"] or name, info["code"]),
                school_name=info["matched"] or name,
                school_province=info["province"],
                year=self.year, province="湖南", category=cat,
                batch=self.batch or "本科批",
                min_score=score, min_rank=None,
                tags=info["tags"], major_group=mg or None, note=note,
                origin=origin, fixes=fixes,
            ))

        # 去重: 同(国标码, 科类, 专业组)只留一条。**科类进键** -- 同校物理组 101 与
        # 历史组 101 是不同专业组, 不加科类会误并(xlsx 内本应唯一, 兜底防跨页重读)。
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
                f"[hunan] 列表页未找到 {self.year} 年 {self.batch} 普通类第一次投档文章。"
                f"可调大 --max-pages。")
        title, url = art
        print(f"[hunan] 文章: {title}\n  {url}")
        att_url = self.extract_attachment_url(url)
        if not att_url:
            raise SystemExit(f"[hunan] 文章无 zip/xlsx 附件: {url}")
        print(f"[hunan] 附件: {att_url}")
        xlsx_path = self.download_and_extract(att_url)
        rows = parse_xlsx(xlsx_path)
        print(f"[hunan] xlsx 解析 {len(rows)} 行")
        records = self.rows_to_records(rows)
        from collections import Counter
        cc = Counter(r.category for r in records)
        print(f"[hunan] 得 {len(records)} 条 Record ({dict(cc)})")
        save_source_meta({
            "province": "湖南", "year": self.year,
            "category": self.category or "物理类+历史类",
            "batch": self.batch, "article": url, "title": title,
            "attachment": att_url, "row_count": len(rows),
            "record_count": len(records), "per_category": dict(cc),
            "source": "湖南省教育考试院 http://jyt.hunan.gov.cn/ (招考资讯)",
            "form": "zip(2026)/直接 xlsx(2024/2025) 附件, WPS strict OOXML; 本地院校代号->国标码; 无位次; 一表含两科",
        }, os.path.join(self.raw_dir, "source.json"))
        return records


# --------------------------- 命令行 ---------------------------
def _main(argv=None):
    p = argparse.ArgumentParser(prog="hunan", description="湖南省投档线爬虫")
    p.add_argument("--year", type=int, default=2026)
    p.add_argument("--category", default="",
                   help="留空=一次出物理+历史两科; 或 物理类/历史类 单独出")
    p.add_argument("--batch", default="本科批", help="本科批 / 高职专科批")
    p.add_argument("--max-pages", type=int, default=25, help="列表页翻页上限")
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
