"""江苏省教育考试院(jseea.cn)投档线爬虫。

数据源: jseea.cn/webfile/index/index_zkxx/ (招生考试信息栏目)
发布形态: 文章页 PDF 附件下载
流程:
    1. 列表页提取文章链接
    2. 按年份/科类/批次匹配文章(平行志愿投档线, 排除征求)
    3. 文章页提取 PDF 下载链接
    4. 下载 PDF -> pdfplumber 解析表格
    5. 行 -> Record(校名+专业组+选科从"院校专业组"列正则提取)

江苏3+1+2: 科类=物理类/历史类(官网称"物理等科目类"/"历史等科目类")
独立运行:
    python -m crawler.sources.jiangsu --year 2026 --category 物理类 --batch 本科批次
通过注册表:
    python -m crawler.cli run-province jiangsu --kwargs year=2026 category=物理类 batch=本科批次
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

PROVINCE = "jiangsu"

LIST_URL = "https://www.jseea.cn/webfile/index/index_zkxx/"

# 科类: 项目内部名 -> 官网标题关键字
CATEGORY_KW = {
    "物理类": "物理",
    "历史类": "历史",
}

# 批次: 项目内部名 -> 官网标题关键字 + 层次
BATCH_KW = {
    "本科批次": ("本科批次", "benke"),
    "专科批次": ("专科批次", "zhuanke"),
}

# 院校、专业组（再选科目要求）-> 校名 + 专业组号 + 选科 + 备注(多个用空格连接)
# 格式1: "陆军工程大学09专业组(不限)" -> 校名=陆军工程大学 组=09 选科=不限 备注=None
# 格式2: "南京大学14专业组(化学)(中外合作办学)" -> 校名=南京大学 组=14 选科=化学 备注=中外合作办学
# 格式3: "江苏科技大学05专业组(不限)(中外合作办学)(镇江校区)" -> 校名=江苏科技大学 组=05 选科=不限 备注=中外合作办学 镇江校区
# 注: 校名本身可能含括号(如"中国人民大学(苏州校区)"), 专业组号前的最后一个括号是校名的一部分
_NAME_RE = re.compile(r'^(.+?)(\d{2,3})专业组\(([^)]+)\)(.+)?$')

# PDF 页眉污染前缀字符(单字, 来自 PDF 页眉"教育/省考/南"等)
_PREFIX_CHARS = set("育教省考北南江浙河湖山广云贵陕甘青藏新内重天上辽吉黑福江安山河")


def _parse_name(full: str) -> tuple[str, str, str, str | None]:
    """解析'院校、专业组（再选科目要求）'列 -> (校名, 专业组号, 选科, 备注)。

    '陆军工程大学09专业组(不限)' -> ('陆军工程大学', '09', '不限', None)
    '南京大学14专业组(化学)(中外合作办学)' -> ('南京大学', '14', '化学', '中外合作办学')
    '江苏科技大学05专业组(不限)(中外合作办学)(镇江校区)' -> ('江苏科技大学', '05', '不限', '中外合作办学 镇江校区')
    '中国人民大学(苏州校区)03专业组(不限)(中外合作办学)' -> ('中国人民大学(苏州校区)', '03', '不限', '中外合作办学')
    PDF 页眉污染前缀(如 '教南京大学08专业组(化学)') -> 去前缀 -> ('南京大学', '08', '化学', None)
    """
    s = re.sub(r"\s+", "", str(full or ""))
    m = _NAME_RE.match(s)
    if not m:
        return s, "", "", None
    school, group, subject, tail = m.groups()
    # tail 是选科括号后的所有内容, 如 "(中外合作办学)(镇江校区)"
    remark = None
    if tail:
        # 提取所有括号内容, 空格连接
        parts = re.findall(r"\(([^)]+)\)", tail)
        if parts:
            remark = " ".join(parts)
    return school, group, subject, remark


class Crawler(BaseCrawler):
    name = "jiangsu"

    def __init__(self, year: int = 2026, category: str = "物理类",
                 batch: str = "本科批次", max_pages: int = 50,
                 raw_dir: str | None = None, **_ignored):
        self.year = int(year)
        self.category = category
        self.batch = batch
        self.max_pages = int(max_pages)
        slug = CATEGORY_SLUG.get(category, "other")
        bslug = batch_slug(batch)
        self.raw_dir = raw_dir or os.path.join("raw", "jiangsu", f"{self.year}_{slug}_{bslug}")

    # ---------- 1. 列表页 -> 文章 ----------
    # 2024 本科一篇文章含物理+历史两个附件, 需分两次跑
    # 2025/2026 本科分物理/历史两篇文章
    # 标题匹配: 按科类关键字
    # 但 2024 本科标题"江苏省2024年普通类本科批次平行志愿投档线"(不分科类)
    # 需要从附件名区分科类
    def list_articles(self) -> list[dict]:
        r = requests.get(LIST_URL, timeout=30, headers={"User-Agent": "Mozilla/5.0"})
        r.encoding = "utf-8"
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(r.text, "html.parser")
        articles = []
        cat_kw = CATEGORY_KW.get(self.category, "")
        batch_kw = BATCH_KW.get(self.batch, (self.batch, ""))[0]
        for a in soup.find_all("a", href=True):
            txt = a.get_text(strip=True)
            if (str(self.year) in txt and batch_kw in txt
                    and "平行志愿投档线" in txt
                    and "征求" not in txt and "定向培养军士" not in txt
                    and "体育" not in txt and "艺术" not in txt):
                # 科类匹配: 2025/2026 标题含"物理/历史等科目类"
                # 2024 标题不含科类(一篇文章含两个附件)
                if cat_kw and cat_kw not in txt and "等科目类" in txt:
                    continue  # 标题有科类但不匹配
                href = a["href"].replace("//www.jseea.cn", "")
                if not href.startswith("http"):
                    href = "https://www.jseea.cn" + href
                articles.append({"title": txt, "url": href})
        # 如果当前页没找到, 翻页
        if not articles:
            for page in range(2, self.max_pages * 10 + 1):
                purl = f"{LIST_URL}index_{page}.html"
                try:
                    pr = requests.get(purl, timeout=20, headers={"User-Agent": "Mozilla/5.0"})
                    pr.encoding = "utf-8"
                    psoup = BeautifulSoup(pr.text, "html.parser")
                    for a in psoup.find_all("a", href=True):
                        txt = a.get_text(strip=True)
                        if (str(self.year) in txt and batch_kw in txt
                                and "平行志愿投档线" in txt
                                and "征求" not in txt and "定向培养军士" not in txt
                                and "体育" not in txt and "艺术" not in txt):
                            if cat_kw and cat_kw not in txt and "等科目类" in txt:
                                continue
                            href = a["href"].replace("//www.jseea.cn", "")
                            if not href.startswith("http"):
                                href = "https://www.jseea.cn" + href
                            articles.append({"title": txt, "url": href})
                    if articles:
                        break
                except:
                    pass
        return articles

    # ---------- 2. 文章页 -> PDF ----------
    def extract_file_url(self, article_url: str) -> str | None:
        """文章页提取 xls/PDF 下载链接。"""
        r = requests.get(article_url, timeout=60, headers={"User-Agent": "Mozilla/5.0"})
        r.encoding = "utf-8"
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(r.text, "html.parser")
        cat_kw = CATEGORY_KW.get(self.category, "")
        for a in soup.find_all("a", href=True):
            href = a["href"]
            txt = a.get_text(strip=True)
            if ".xls" not in href.lower() and ".pdf" not in href.lower():
                continue
            # 如果附件名含科类关键字(物理/历史), 必须匹配
            if cat_kw and ("物理" in txt or "历史" in txt):
                if cat_kw not in txt:
                    continue
            href = href.replace("//www.jseea.cn", "")
            if not href.startswith("http"):
                href = "https://www.jseea.cn" + href
            return href
        return None

    def download_file(self, file_url: str) -> str:
        """下载 PDF 或 xls"""
        ext = ".pdf" if ".pdf" in file_url.lower() else ".xls"
        path = os.path.join(self.raw_dir, f"file{ext}")
        os.makedirs(self.raw_dir, exist_ok=True)
        if os.path.exists(path) and os.path.getsize(path) > 0:
            return path
        r = requests.get(file_url, timeout=120, headers={"User-Agent": "Mozilla/5.0"})
        with open(path, "wb") as f:
            f.write(r.content)
        return path

    # ---------- 3. 文件 -> 行 ----------
    def parse_file(self, file_path: str) -> list[list]:
        """pdfplumber 或 xlrd 解析 -> 行"""
        set_year(self.year)
        rows: list[list] = []
        if file_path.endswith(".xls"):
            import xlrd
            sh = xlrd.open_workbook(file_path).sheet_by_index(0)
            # 跳前2行(标题+空行), 从第3行(表头)开始
            for r in range(2, sh.nrows):
                rows.append([sh.cell_value(r, c) for c in range(sh.ncols)])
        else:
            import pdfplumber
            with pdfplumber.open(file_path) as pdf:
                for page in pdf.pages:
                    for table in page.extract_tables():
                        rows.extend(table)
        return rows

    # ---------- 4. 行 -> Record ----------
    def _is_header(self, row) -> bool:
        j = "".join(str(c or "") for c in row)
        return "院校" in j and ("专业组" in j or "代号" in j)

    def rows_to_records(self, rows: list[list]) -> list[Record]:
        """江苏列结构:
        本科: 院校代号(0)/院校专业组名称(1)/投档最低分(2)/同分排序项(3-8)
        专科: 院校代号(0)/院校专业组名称(1)/定向地区(2)/投档最低分(3)/同分排序项(4-9)
        通过检测列2是否为"投档最低分"或"定向地区"来区分。"""
        records: list[Record] = []
        for r in rows:
            if not r or self._is_header(r):
                continue
            code = str(r[0] or "").strip() if len(r) > 0 else ""
            full = str(r[1] or "").strip() if len(r) > 1 else ""
            if not full:
                continue
            # 解析名称: 校名 + 专业组号 + 选科 + 备注(可选)
            school_raw, group, subject, remark = _parse_name(full)
            if not school_raw:
                continue
            # 检测列结构: 本科(列2=分数) vs 专科(列2=定向地区, 列3=分数)
            score_col = 2  # 默认本科
            if len(r) > 3:
                col2 = str(r[2] or "").strip()
                # 专科的列2是"定向地区"(空或地区名), 列3是分数
                # 本科的列2是分数(数字)
                if col2 and not col2.replace(".", "").isdigit():
                    score_col = 3  # 专科: 分数在列3
                elif not col2 and len(r) > 3:
                    # 列2空, 看列3
                    if str(r[3] or "").strip().replace(".", "").isdigit():
                        score_col = 3  # 专科
            score = to_int(re.sub(r"\s+", "", str(r[score_col])) if len(r) > score_col else "")
            # 投档最低分为空 = 无出档考生(缺额, 未投出; 专科批多为定向专业未投满)。
            # 保留记录, min_score=null, 前端显示 "-"(同福建/广东/湖南/广西/贵州/
            # 山西/河北/北京/湖北口径)。
            if score is not None and not (150 <= score <= 800):
                continue   # 非法分数(解析残余)跳过; None 是缺额, 保留

            # 页眉污染前缀处理: 尝试去首字, 用 resolve_school 验证
            name = school_raw
            info = resolve_school(name)
            if info["match_type"] == "none" and len(name) > 2 and name[0] in _PREFIX_CHARS:
                # 去首字重试
                name = name[1:]
                info = resolve_school(name)

            # 专业组 = 组号 + 选科(始终显示, 包括"不限")
            major_group = f"{group} {subject}" if subject else group
            note = remark or None  # 第二括号内容(中外合作办学/校区等) -> 备注

            origin, fixes = "pdf", []
            if info["match_type"] in ("fixed", "fuzzy", "branch"):
                origin = "cleaned"; fixes.append(f"school_name:{info['match_type']}")
            if school_raw != name:
                fixes.append("prefix_pollution_removed")

            records.append(Record(
                school_code=ensure_code(info["matched"] or name, info["code"]),
                school_name=info["matched"] or name,
                school_province=info["province"],
                year=self.year, province="江苏", category=self.category,
                batch=self.batch,
                min_score=score, min_rank=None,   # 江苏无位次(只有同分排序项)
                tags=info["tags"], major_group=major_group or None,
                note=note, origin=origin, fixes=fixes,
            ))
        # 去重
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
                f"[js] 未找到 {self.year} 年 {self.category} {self.batch} 平行志愿投档线文章"
            )
        article = articles[0]
        print(f"[js] 选中: {article['title']}")

        file_url = self.extract_file_url(article["url"])
        if not file_url:
            raise SystemExit("[js] 文章页未找到 xls/PDF 下载链接")
        print(f"[js] 文件: {file_url[:80]}...")

        file_path = self.download_file(file_url)
        print(f"[js] 下载: {file_path}")

        rows = self.parse_file(file_path)
        print(f"[js] 解析 {len(rows)} 行")

        save_source_meta({
            "province": "江苏", "year": self.year, "category": self.category,
            "batch": self.batch, "title": article["title"], "url": article["url"],
            "file": file_url, "row_count": len(rows),
        }, os.path.join(self.raw_dir, "source.json"))

        records = self.rows_to_records(rows)
        print(f"[js] 解析得到 {len(records)} 条 Record")
        return records


# --------------------------- 命令行(独立运行) ---------------------------
def _main(argv=None):
    p = argparse.ArgumentParser(prog="jiangsu", description="江苏省投档线爬虫")
    p.add_argument("--year", type=int, default=2026)
    p.add_argument("--category", default="物理类", choices=list(CATEGORY_KW))
    p.add_argument("--batch", default="本科批次", choices=list(BATCH_KW))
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
