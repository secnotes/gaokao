"""浙江省教育考试院(zjzs.net)投档线爬虫。

数据源: zjzs.net/col/col45/index.html (统一高考栏目)
发布形态: 文章页 xls 附件下载(downfile.jsp)
流程:
    1. 列表页 datastore 提取文章链接
    2. 按年份/段(第一段/第二段)匹配文章
    3. 文章页提取 xls 下载链接
    4. 下载 xls -> xlrd 解析
    5. 行 -> Record(按专业投档, 非专业组)

浙江3+3: 科类=综合, 分段录取(第一段≈本科/第二段≈专科, 方案B映射)
独立运行:
    python -m crawler.sources.zhejiang --year 2026 --batch 普通类第一段
通过注册表:
    python -m crawler.cli run-province zhejiang --kwargs year=2026 batch=普通类第一段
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

PROVINCE = "zhejiang"

LIST_URL = "https://www.zjzs.net/col/col45/index.html?uid=100&pageNum={page}"


def _match_article(title: str, year: int, segment: str) -> bool:
    """匹配: 浙江省<year>年普通高校招生普通类<段>平行投档分数线"""
    if str(year) not in title:
        return False
    if "普通类" not in title:
        return False
    if segment not in title:
        return False
    if "平行投档" not in title:
        return False
    if any(k in title for k in ["征求", "艺术", "体育", "单独"]):
        return False
    return True


class Crawler(BaseCrawler):
    name = "zhejiang"

    def __init__(self, year: int = 2026, category: str = "综合",
                 batch: str = "普通类第一段", max_pages: int = 10,
                 raw_dir: str | None = None, **_ignored):
        self.year = int(year)
        self.category = category
        self.batch = batch
        self.max_pages = int(max_pages)
        self.segment = "第一段" if "第一段" in batch else "第二段"
        slug = CATEGORY_SLUG.get(category, "other")
        bslug = batch_slug(batch)
        self.raw_dir = raw_dir or os.path.join("raw", "zhejiang", f"{self.year}_{slug}_{bslug}")

    # ---------- 1. 列表页 -> 文章 ----------
    def list_articles(self) -> list[dict]:
        """从 zjzs.net dataproxy.jsp POST 翻页获取文章列表(jpage 插件)。"""
        articles = []
        dp_url = "https://www.zjzs.net/module/web/jpage/dataproxy.jsp"
        ajax_param = {"webid": "1", "path": "/", "columnid": "45", "unitid": "100",
                      "webname": "浙江省教育考试院官网", "permissiontype": "0"}
        headers = {"User-Agent": "Mozilla/5.0",
                   "Referer": "https://www.zjzs.net/col/col45/index.html?uid=100&pageNum=1",
                   "X-Requested-With": "XMLHttpRequest"}
        for page in range(1, self.max_pages + 1):
            sr = (page - 1) * 35 + 1
            er = page * 35
            url = f"{dp_url}?startrecord={sr}&endrecord={er}&perpage=35"
            r = requests.post(url, data=ajax_param, timeout=30, headers=headers)
            r.encoding = "utf-8"
            arts = re.findall(r'href="(/art/[^"]+)"[^>]*title="([^"]+)"', r.text)
            for href, title in arts:
                if _match_article(title, self.year, self.segment):
                    articles.append({"title": title, "url": "https://www.zjzs.net" + href})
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
            if "downfile" in a["href"] or ".xls" in a["href"].lower():
                href = a["href"]
                if not href.startswith("http"):
                    href = "https://www.zjzs.net" + href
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
        for r in range(1, sh.nrows):   # 跳表头
            rows.append([sh.cell_value(r, c) for c in range(sh.ncols)])
        return rows

    # ---------- 4. 行 -> Record ----------
    def rows_to_records(self, rows: list[list]) -> list[Record]:
        """行 -> Record(按专业投档; 专业代号->major_group, 专业名称->note)。

        浙江 xls 列: 学校代号(0)/学校名称(1)/专业代号(2)/专业名称(3)/计划数(4)/分数线(5)/位次(6)
        """
        records: list[Record] = []
        for r in rows:
            if len(r) < 7:
                continue
            name = str(r[1]).strip()
            major_code = str(r[2]).strip()
            major_name = str(r[3]).strip()
            score = to_int(r[5])
            rank = to_int(r[6])
            if not name or score is None or not (150 <= score <= 800):
                continue

            info = resolve_school(name)
            origin, fixes = "xls", []   # xls 直出(无需 OCR/PDF)
            if info["match_type"] in ("fixed", "fuzzy", "branch"):
                origin = "cleaned"; fixes.append(f"school_name:{info['match_type']}")
            records.append(Record(
                school_code=ensure_code(info["matched"] or name, info["code"]),
                school_name=(info["matched"] or name).replace("(", "（").replace(")", "）"),
                school_province=info["province"],
                year=self.year, province="浙江", category=self.category,
                batch=self.batch,
                min_score=score, min_rank=rank,
                tags=info["tags"],
                major_group=major_code or None,
                note=major_name or None,
                origin=origin, fixes=fixes,
            ))
        # 去重(同 code+name+major_code)
        seen, deduped = set(), []
        for r in records:
            key = (r.school_code, r.school_name, r.major_group or "")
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
                f"[zj] 未找到 {self.year} 年 {self.segment} 平行投档分数线文章"
            )
        article = articles[0]
        print(f"[zj] 选中: {article['title']}")

        xls_url = self.extract_xls_url(article["url"])
        if not xls_url:
            raise SystemExit("[zj] 文章页未找到 xls 下载链接")
        print(f"[zj] xls: {xls_url[:80]}...")

        xls_path = self.download_xls(xls_url)
        print(f"[zj] 下载: {xls_path}")

        rows = self.parse_xls(xls_path)
        print(f"[zj] xls 解析 {len(rows)} 行")

        save_source_meta({
            "province": "浙江", "year": self.year, "category": self.category,
            "batch": self.batch, "title": article["title"], "url": article["url"],
            "xls": xls_url, "row_count": len(rows),
        }, os.path.join(self.raw_dir, "source.json"))

        records = self.rows_to_records(rows)
        print(f"[zj] 解析得到 {len(records)} 条 Record")
        return records


# --------------------------- 命令行(独立运行) ---------------------------
def _main(argv=None):
    p = argparse.ArgumentParser(prog="zhejiang", description="浙江省投档线爬虫")
    p.add_argument("--year", type=int, default=2026)
    p.add_argument("--category", default="综合")
    p.add_argument("--batch", default="普通类第一段",
                   help="普通类第一段(≈本科) / 普通类第二段(≈专科)")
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
