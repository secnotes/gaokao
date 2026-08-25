"""山东省教育招生考试院(sdzk.cn)投档线爬虫。

数据源: sdzk.cn 院校投档情况页面(CID=47)
发布形态: 文章页 xls 附件下载
流程:
    1. 列表页提取文章链接
    2. 按年份/志愿次数匹配文章(普通类常规批第N次志愿投档情况表)
    3. 文章页提取 xls 下载链接
    4. 下载 xls -> xlrd 解析
    5. 行 -> Record(院校代号+名称合在一起, 需正则拆分; 无分数, 只有位次)

山东3+3: 科类=综合, 常规批分段(第1次=本科, 第2次=本科征集+专科)
独立运行:
    python -m crawler.sources.shandong --year 2026 --batch 常规批第1次志愿
通过注册表:
    python -m crawler.cli run-province shandong --kwargs year=2026 batch=常规批第1次志愿
"""

from __future__ import annotations

import argparse
import os
import re

import requests

from ..base import BaseCrawler, Record, to_int
from ..constants import CATEGORY_SLUG, batch_slug
from ..normalizer import resolve_school, ensure_code, set_year
from ..utils.io import save_source_meta

PROVINCE = "shandong"

LIST_URL = "https://www.sdzk.cn/NewsList.aspx?BCID=1198&CID=47"

# 院校代号及名称: "A001北京大学" -> 代号=A001, 名称=北京大学
_CODE_NAME_RE = re.compile(r'^([A-Z]\d{3,4})(.+)$')
# 专业代号及名称: "17 文科试验班类(不限选考科目类专业)" -> 代号=17, 名称=文科试验班类...
_MAJOR_RE = re.compile(r'^(\d+)\s*(.*)$')


def _parse_school(full: str) -> tuple[str, str]:
    """'A001北京大学' -> ('A001', '北京大学')"""
    s = str(full or "").strip()
    m = _CODE_NAME_RE.match(s)
    if m:
        return m.group(1), m.group(2).strip()
    return "", s


def _parse_major(full: str) -> tuple[str, str]:
    """'17 文科试验班类(不限选考科目类专业)' -> ('17', '文科试验班类(不限选考科目类专业)')"""
    s = str(full or "").strip()
    m = _MAJOR_RE.match(s)
    if m:
        return m.group(1), m.group(2).strip()
    return "", s


def _parse_subject(s: str) -> str:
    """选考科目要求规整: '物理、化学' -> '物理+化学'"""
    s = str(s or "").strip()
    if not s or s == "不限":
        return "不限"
    return s.replace("、", "+")


class Crawler(BaseCrawler):
    name = "shandong"

    def __init__(self, year: int = 2026, category: str = "综合",
                 batch: str = "常规批第1次志愿", max_pages: int = 5,
                 raw_dir: str | None = None, **_ignored):
        self.year = int(year)
        self.category = category
        self.batch = batch
        self.max_pages = int(max_pages)
        # 志愿次数: 第1次->benke, 第2次->zhuanke(需过滤本科征集)
        self.segment = "第1次" if "第1次" in batch else "第2次"
        slug = CATEGORY_SLUG.get(category, "other")
        bslug = batch_slug(batch)
        self.raw_dir = raw_dir or os.path.join("raw", "shandong", f"{self.year}_{slug}_{bslug}")

    # ---------- 1. 列表页 -> 文章 ----------
    def list_articles(self) -> list[dict]:
        """列表页找文章。sdzk.cn 用 ASP.NET 回发翻页(__doPostBack), GET page 不生效。"""
        s = requests.Session()
        s.headers.update({"User-Agent": "Mozilla/5.0"})
        url = LIST_URL
        r = s.get(url, timeout=30)
        r.encoding = "utf-8"

        articles = []
        # 检查第1页
        from bs4 import BeautifulSoup
        for a in BeautifulSoup(r.text, "html.parser").find_all("a", href=True):
            txt = a.get_text(strip=True)
            if (str(self.year) in txt and "普通类" in txt
                    and "常规批" in txt and self.segment in txt
                    and "投档情况表" in txt):
                href = a["href"]
                if not href.startswith("http"):
                    href = "https://www.sdzk.cn/" + href
                articles.append({"title": txt, "url": href})
        if articles:
            return articles

        # 第1页没找到, ASP.NET 回发翻页(最多翻5页)
        import re
        for page_idx in range(1, 6):
            vs = re.search(r'__VIEWSTATE[^>]*value="([^"]+)"', r.text)
            ev = re.search(r'__EVENTVALIDATION[^>]*value="([^"]+)"', r.text)
            if not vs:
                break
            # 翻页 eventTarget: ctl01$ctl0N (N=page_idx+1)
            target = f"ctl00$ContentPlaceHolder1$Repeater3$ctl00$RadListView1$DataPagerProducts$ctl01$ctl0{page_idx+1}"
            data = {
                "__EVENTTARGET": target,
                "__EVENTARGUMENT": "",
                "__VIEWSTATE": vs.group(1),
                "__EVENTVALIDATION": ev.group(1) if ev else "",
            }
            r = s.post(url, data=data, timeout=30)
            r.encoding = "utf-8"
            soup = BeautifulSoup(r.text, "html.parser")
            for a in soup.find_all("a", href=True):
                txt = a.get_text(strip=True)
                if (str(self.year) in txt and "普通类" in txt
                        and "常规批" in txt and self.segment in txt
                        and "投档情况表" in txt):
                    href = a["href"]
                    if not href.startswith("http"):
                        href = "https://www.sdzk.cn/" + href
                    articles.append({"title": txt, "url": href})
            if articles:
                break
        return articles

    # ---------- 2. 文章页 -> xls ----------
    def extract_xls_url(self, article_url: str) -> str | None:
        r = requests.get(article_url, timeout=30, headers={"User-Agent": "Mozilla/5.0"})
        r.encoding = "utf-8"
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(r.text, "html.parser")
        for a in soup.find_all("a", href=True):
            if ".xls" in a["href"].lower():
                href = a["href"]
                if not href.startswith("http"):
                    href = "https://www.sdzk.cn/" + href
                return href
        return None

    def download_xls(self, xls_url: str) -> str:
        path = os.path.join(self.raw_dir, "file.xls")
        os.makedirs(self.raw_dir, exist_ok=True)
        if os.path.exists(path) and os.path.getsize(path) > 0:
            return path
        r = requests.get(xls_url, timeout=120, headers={"User-Agent": "Mozilla/5.0"})
        with open(path, "wb") as f:
            f.write(r.content)
        return path

    # ---------- 3. xls -> 行 ----------
    def parse_xls(self, xls_path: str) -> list[list]:
        import xlrd
        set_year(self.year)
        sh = xlrd.open_workbook(xls_path).sheet_by_index(0)
        rows = []
        for r in range(2, sh.nrows):  # 跳标题行+表头行
            rows.append([sh.cell_value(r, c) for c in range(sh.ncols)])
        return rows

    # ---------- 4. 行 -> Record ----------
    def _is_header(self, row) -> bool:
        j = "".join(str(c or "") for c in row)
        return "代号" in j or "院校" in j or "层次" in j

    def rows_to_records(self, rows: list[list]) -> list[Record]:
        """山东 xls 列结构(跨年份有差异):
        第1次志愿(4列): 专业代号及名称(0)/院校代号及名称(1)/选考科目要求(2)/最低位次(3)
        第2次志愿 2026(5列): 层次(0)/专业代号及名称(1)/院校代号及名称(2)/选考科目要求(3)/最低位次(4)
        第2次志愿 2025(6列): 空(0)/层次(1)/专业代号及名称(2)/院校代号及名称(3)/投档计划数(4)/最低位次(5)
        第2次志愿含本科征集+专科, 按层次列过滤只保留专科。"""
        records: list[Record] = []
        for r in rows:
            if not r or self._is_header(r):
                continue
            r = [str(c or "").strip() for c in r]  # 统一转字符串

            # 检测列偏移: 2025 第2次有前导空列
            offset = 0
            if len(r) >= 6 and not r[0] and r[1] in ("本科", "专科"):
                offset = 1

            # 检测是否有层次列(第2次志愿)
            has_level = len(r) > offset and r[offset] in ("本科", "专科")
            if has_level:
                level = r[offset]
                if level == "本科":
                    continue  # 过滤本科征集, 只保留专科
                col_major = offset + 1
                col_school = offset + 2
                # 2026 第2次: 选考科目在 col+3, 位次在 col+4
                # 2025 第2次: 投档计划数在 col+3(无选考科目), 位次在 col+4
                col_rank = offset + 4
                # 判断是否有选考科目列: 看列内容是否像选科(含任一选科关键字)
                # (如 投档计划数 等数字列则不是; "物理、化学、思想政治"等三科
                # 组合含"+"后 isalpha 为 False, 不能用 isalpha 判断)
                col_subj_candidate = offset + 3
                subject_raw = r[col_subj_candidate] if len(r) > col_subj_candidate else ""
                if not any(k in subject_raw for k in
                           ("物理", "化学", "生物", "思想政治", "历史", "地理", "技术", "不限")):
                    subject_raw = ""  # 不是选科列(如投档计划数), 置空
            else:
                # 第1次志愿(4列)
                col_major = 0
                col_school = 1
                subject_raw = r[2] if len(r) > 2 else ""
                col_rank = 3

            school_code_raw, school_name = _parse_school(r[col_school] if len(r) > col_school else "")
            if not school_name or len(school_name) < 2:
                continue
            major_code, major_name = _parse_major(r[col_major] if len(r) > col_major else "")
            subject = _parse_subject(subject_raw)
            rank = to_int(r[col_rank] if len(r) > col_rank else "")
            if rank is None or rank <= 0:
                continue

            info = resolve_school(school_name)
            origin, fixes = "xls", []
            if info["match_type"] in ("fixed", "fuzzy", "branch"):
                origin = "cleaned"; fixes.append(f"school_name:{info['match_type']}")

            # 专业组 = 专业代号 + 选考科目(每个专业唯一, 避免被 pipeline 去重)
            major_group = f"{major_code} {subject}" if major_code else subject
            note = major_name or None  # 专业名称放备注

            records.append(Record(
                school_code=ensure_code(info["matched"] or school_name, info["code"]),
                school_name=info["matched"] or school_name,
                school_province=info["province"],
                year=self.year, province="山东", category=self.category,
                batch=self.batch,
                min_score=None, min_rank=rank,   # 山东无分数, 只有位次
                tags=info["tags"], major_group=major_group,
                note=note, origin=origin, fixes=fixes,
            ))
        # 去重(同 code+name+major_group)
        seen, deduped = set(), []
        for r in records:
            key = (r.school_code, r.school_name, r.major_group or "", r.note or "")
            if key in seen:
                continue
            seen.add(key)
            deduped.append(r)
        return deduped

    # ---------- 主入口 ----------
    def fetch(self) -> list[Record]:
        articles = self.list_articles()
        if not articles:
            raise SystemExit(
                f"[sd] 未找到 {self.year} 年 {self.batch} 投档情况表文章"
            )
        article = articles[0]
        print(f"[sd] 选中: {article['title']}")

        xls_url = self.extract_xls_url(article["url"])
        if not xls_url:
            raise SystemExit("[sd] 文章页未找到 xls 下载链接")
        print(f"[sd] xls: {xls_url[:80]}...")

        xls_path = self.download_xls(xls_url)
        print(f"[sd] 下载: {xls_path}")

        rows = self.parse_xls(xls_path)
        print(f"[sd] xls 解析 {len(rows)} 行")

        save_source_meta({
            "province": "山东", "year": self.year, "category": self.category,
            "batch": self.batch, "title": article["title"], "url": article["url"],
            "xls": xls_url, "row_count": len(rows),
        }, os.path.join(self.raw_dir, "source.json"))

        records = self.rows_to_records(rows)
        print(f"[sd] 解析得到 {len(records)} 条 Record")
        return records


# --------------------------- 命令行(独立运行) ---------------------------
def _main(argv=None):
    p = argparse.ArgumentParser(prog="shandong", description="山东省投档线爬虫")
    p.add_argument("--year", type=int, default=2026)
    p.add_argument("--category", default="综合")
    p.add_argument("--batch", default="常规批第1次志愿",
                   help="常规批第1次志愿(本科) / 常规批第2次志愿(本科征集+专科)")
    p.add_argument("--raw-dir", default=None)
    p.add_argument("--data-dir", default="data")
    args = p.parse_args(argv)

    c = Crawler(year=args.year, category=args.category, batch=args.batch,
                raw_dir=args.raw_dir)
    records = c.fetch()
    from ..pipeline import write_dataset
    write_dataset(records, args.data_dir)


if __name__ == "__main__":
    _main()
