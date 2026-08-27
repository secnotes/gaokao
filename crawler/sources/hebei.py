"""河北省教育考试院(www.hebeea.edu.cn)投档线爬虫。

第三批新高考(**2021 首考**): 3+1+2, 物理类/历史类, **按「专业」投档**(一行=一校一专业,
同辽宁/重庆/贵州/山东; 河北用「物理/历史科目组合」措辞)。

数据源: 「YYYY年河北省普通高校招生本科批/专科批平行志愿投档情况统计」文章, 分布在两个栏目:
  - **当年**: /ptgk/tzgg/(通知公告, 含最新 2026)
  - **往年**: /ptgk/wnsj/(往年数据, 含 2023-2025)
  两栏目标文章同标题、同格式; 爬虫依次扫两栏找目标年份。
挂两份明文 .xlsx(物理科目组合/历史科目组合), **直链 file.hebeea.edu.cn**(无 Referer 需求)。
科类按 **文件内容 row2**(物理/历史科目组合)识别, **不靠链接顺序**(实测链接顺序与科类相反)。

xlsx 14 列: 院校代号 | 院校名称(校名(城市)[公办/民办…]) | 专业代号 | 专业名称 | 投档最低分 |
            +7 投档最低分同分考生排序项(不收) | 备注
  - 院校代号 = 本省代号(0005); 院校名称剥「(城市)」括号 +「[标签]」后用 resolve_school 解国标码。
  - [民办]/[独立学院] -> 民办 tag(补充 resolve 推断)。
  - major_group = 专业代号; note = 专业名称(+备注); min_score = 投档最低分(593.0->593); **无位次**。

一篇文章含物理+历史两份 xlsx, 一次出两科(category=""=两科)。

独立运行(一次出物理+历史两科):
    python -m crawler.sources.hebei --year 2026 --batch 本科批
通过注册表:
    python -m crawler.cli run-province hebei --kwargs year=2026 batch=本科批
"""

from __future__ import annotations

import argparse
import os
import re
from urllib.parse import urljoin

import requests

from ..base import BaseCrawler, Record, to_int
from ..constants import batch_slug
from ..normalizer import resolve_school, ensure_code, set_year, infer_tags
from ..utils.io import save_source_meta

PROVINCE = "hebei"

LIST_P1 = "https://www.hebeea.edu.cn/ptgk/tzgg/"
LIST_PN = "https://www.hebeea.edu.cn/ptgk/tzgg/index_{page}.html"
# 当年(tzgg) + 往年(wnsj) 两个栏目, 都含「YYYY年本科批/专科批平行志愿投档情况统计」
LIST_SECTIONS = [
    "https://www.hebeea.edu.cn/ptgk/tzgg/",   # 通知公告: 最新(2026)
    "https://www.hebeea.edu.cn/ptgk/wnsj/",   # 往年数据: 2023-2025
]

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"}

# 列表页文章: <a href="/c/YYYY-MM-DD/NNNNNN.html">标题</a>
LINK_RE = re.compile(r'<a[^>]+href="(/c/\d{4}-\d{2}-\d{2}/\d+\.html)"[^>]*>(.*?)</a>', re.S)
TAG_RE = re.compile(r"<[^>]+>")
XLSX_RE = re.compile(r'href="(https?://[^"]+\.xlsx)"', re.I)

# 院校代号(本省, 4-5 位数字)
CODE_RE = re.compile(r"^\d{4,5}$")
# 院校名称里的方括号标签 + 城市括号
_BRACKET_TAG_RE = re.compile(r"[【\[]([^】\]]*)[】\]]")
_CITY_PAREN_RE = re.compile(r"[（(][^）()]*?(?:市|省|自治区|地区|州|盟)[)）]")

# 标题含这些词的文章不收
_EXCLUDE = ("征集", "提前", "对口", "军检", "军士", "控制分数", "分数线", "保送",
            "面试", "政审", "公安", "体育", "艺术", "单招")


def _get_html(url: str, retries: int = 3) -> str:
    import time
    last = None
    for _ in range(retries):
        try:
            r = requests.get(url, timeout=30, headers=UA)
            if r.status_code == 404:
                return ""                       # 越界页, 视为空(列表到底)
            r.raise_for_status()
            return r.content.decode("utf-8", "replace")
        except Exception as e:
            last = e
            time.sleep(0.8)
    raise last


def _clean_name(full: str) -> tuple[str, str]:
    """院校名称 -> (核心校名, 标签)。

        '安徽财经大学(蚌埠市)[公办]' -> ('安徽财经大学', '公办')
        '安顺学院[公办]'            -> ('安顺学院', '公办')
    剥方括号标签(公办/民办/独立学院/中外合作办学…) + 城市/地区括号(XX市/省…);
    保留校区/分校括号(如 (珠海校区), 不含「市/省」)。
    """
    s = (full or "").strip()
    tag = ""
    m = _BRACKET_TAG_RE.search(s)
    if m:
        tag = m.group(1).strip()
    s = _BRACKET_TAG_RE.sub("", s).strip()       # 去方括号标签
    s = _CITY_PAREN_RE.sub("", s).strip()        # 去城市/地区括号
    s = s.replace("(", "（").replace(")", "）")   # 半角括号归一化为全角(与其它省一致; 河北原始数据全用半角)
    return s, tag


def _detect_category(rows: list) -> str | None:
    """xlsx row2(非定向 + 物理/历史科目组合) -> 物理类/历史类。"""
    for r in rows[:3]:
        for c in (r or ()):
            if c and "物理" in str(c) and "科目组合" in str(c):
                return "物理类"
            if c and "历史" in str(c) and "科目组合" in str(c):
                return "历史类"
    return None


class Crawler(BaseCrawler):
    name = "hebei"

    def __init__(self, year: int = 2026, category: str = "",
                 batch: str = "本科批", max_pages: int = 12,
                 raw_dir: str | None = None, **_ignored):
        self.year = int(year)
        self.category = category or ""          # 空 = 一次出物理+历史两科
        self.batch = batch
        self.max_pages = int(max_pages)
        bslug = batch_slug(self.batch)
        self.raw_dir = raw_dir or os.path.join("raw", "hebei", f"{self.year}_{bslug}")

    # ---------- 1. 列表页(当年 tzgg + 往年 wnsj) -> 目标文章 ----------
    def _iter_articles(self):
        """依次扫两个栏目, 每栏页码升序(p1=最新), 逐页 yield (标题, 文章url)。"""
        for base in LIST_SECTIONS:
            for page in range(1, self.max_pages + 1):
                url = base if page == 1 else f"{base}index_{page}.html"
                try:
                    html = _get_html(url)
                except Exception:
                    continue
                if not html:
                    continue                    # 404 越界, 下一页
                for href, inner in LINK_RE.findall(html):
                    title = TAG_RE.sub("", inner).strip()
                    if title:
                        yield title, urljoin(base, href)

    def _match(self, title: str) -> bool:
        """普通批平行志愿投档情况统计文章(一篇文章含物理+历史两 xlsx)。"""
        if f"{self.year}年" not in title:
            return False
        if "投档情况统计" not in title:
            return False
        if any(k in title for k in _EXCLUDE):
            return False
        if "本科" in self.batch:
            return "本科批" in title
        return "专科批" in title          # 普通专科批; 提前批已被 _EXCLUDE 排除

    def find_article(self) -> tuple[str, str] | None:
        for title, url in self._iter_articles():
            if self._match(title):
                return title, url
        return None

    # ---------- 2. 文章页 -> 物理类/历史类 xlsx ----------
    def extract_xlsx_urls(self, article_url: str) -> list[str]:
        html = _get_html(article_url)
        seen, out = set(), []
        for href in XLSX_RE.findall(html):
            if href.lower().endswith(".xlsx") and href not in seen:
                seen.add(href)
                out.append(href)
        return out

    # ---------- 3. 下载 xlsx (直链, 无 Referer) ----------
    def download_xlsx(self, xlsx_url: str) -> str:
        os.makedirs(self.raw_dir, exist_ok=True)
        fname = xlsx_url.rsplit("/", 1)[-1].rsplit(".", 1)[0] + ".xlsx"
        path = os.path.join(self.raw_dir, fname)
        if os.path.exists(path) and os.path.getsize(path) > 0:
            return path
        r = requests.get(xlsx_url, timeout=180, headers=UA)
        with open(path, "wb") as f:
            f.write(r.content)
        return path

    # ---------- 4. xlsx -> 行 ----------
    @staticmethod
    def parse_xlsx(path: str) -> list[list]:
        import openpyxl
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        ws = wb.active
        rows = [list(r) for r in ws.iter_rows(values_only=True)]
        wb.close()
        return rows

    # ---------- 5. 行 -> Record ----------
    def rows_to_records(self, rows: list[list], cat: str) -> list[Record]:
        set_year(self.year)
        records: list[Record] = []
        for r in rows:
            if not r or len(r) < 5:
                continue
            # 列: 院校代号(0) 院校名称(1) 专业代号(2) 专业名称(3) 投档最低分(4) … 备注(12)
            code = str(r[0]).strip() if r[0] is not None else ""
            if not CODE_RE.fullmatch(code):        # 跳过标题/分段说明行
                continue
            full_name = str(r[1]).strip() if r[1] is not None else ""
            core_name, tag = _clean_name(full_name)
            if not core_name or len(core_name) < 2 or core_name.isdigit():
                continue
            mg = re.sub(r"[^A-Za-z0-9]", "", str(r[2]).strip() if r[2] is not None else "")
            major_name = str(r[3]).strip() if r[3] is not None else ""
            major_name = re.sub(r"\s+", "", major_name) or None
            score = to_int(r[4])
            # 投档最低分为空 = 无出档考生(缺额, 未投出)。保留记录, min_score=null,
            # 前端显示 "-"(同福建/广东/湖南/广西/贵州/山西口径); 河北专科批缺额量大。
            note_in_cell = str(r[12]).strip() if len(r) > 12 and r[12] is not None else ""
            note = (major_name + (" " + note_in_cell if note_in_cell else "")) if major_name else (note_in_cell or None)

            info = resolve_school(core_name)
            tags = list(info["tags"])
            if tag in ("民办", "独立学院") and "民办" not in tags:
                tags.append("民办")
            origin, fixes = "xls", []
            if info["match_type"] in ("fixed", "fuzzy", "branch"):
                origin = "cleaned"
                fixes.append(f"school_name:{info['match_type']}")

            records.append(Record(
                school_code=ensure_code(info["matched"] or core_name, info["code"]),
                school_name=info["matched"] or core_name,
                school_province=info["province"],
                year=self.year, province="河北", category=cat,
                batch=self.batch or "本科批",
                min_score=score, min_rank=None,    # 河北投档情况统计无位次列
                tags=tags, major_group=mg or None, note=note,
                origin=origin, fixes=fixes,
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
                f"[hebei] 列表页未找到 {self.year} 年 {self.batch} 平行志愿投档情况统计文章。"
                f"(河北 2024/2025 似未发此格式 xlsx; 用 --list 核对, 或调大 --max-pages。)")
        title, url = art
        print(f"[hebei] 文章: {title}\n  {url}")

        xlsx_urls = self.extract_xlsx_urls(url)
        if not xlsx_urls:
            raise SystemExit(f"[hebei] 文章页未找到 xlsx 附件: {url}")
        print(f"[hebei] xlsx 附件: {len(xlsx_urls)} 份")

        all_records: list[Record] = []
        meta = []
        for xu in xlsx_urls:
            path = self.download_xlsx(xu)
            rows = self.parse_xlsx(path)
            cat = _detect_category(rows)
            if not cat:
                print(f"[hebei]   ⚠ {os.path.basename(path)} 无法识别科类, 跳过")
                continue
            if self.category and cat != self.category:
                print(f"[hebei]   - {os.path.basename(path)} [{cat}] 与请求 {self.category} 不符, 跳过")
                continue
            recs = self.rows_to_records(rows, cat)
            print(f"[hebei]   {os.path.basename(path)} [{cat}]: {len(rows)} 行 -> {len(recs)} 条 Record")
            all_records.extend(recs)
            meta.append({"category": cat, "url": xu, "rows": len(rows), "records": len(recs)})

        from collections import Counter
        cc = Counter(r.category for r in all_records)
        print(f"[hebei] 合计 {len(all_records)} 条 Record ({dict(cc)})")
        save_source_meta({
            "province": "河北", "year": self.year,
            "category": self.category or "物理类+历史类",
            "batch": self.batch, "article": url, "title": title,
            "xlsx": meta, "record_count": len(all_records), "per_category": dict(cc),
            "source": "河北省教育考试院 https://www.hebeea.edu.cn/ptgk/tzgg/",
            "form": "xlsx 附件(直链); 按专业投档; 本省院校码->国标码; 院校名称剥城市+标签; 无位次; 物理/历史各一份(科类按文件内容识别)",
        }, os.path.join(self.raw_dir, "source.json"))
        return all_records


# --------------------------- 命令行 ---------------------------
def _main(argv=None):
    p = argparse.ArgumentParser(prog="hebei", description="河北省投档线爬虫")
    p.add_argument("--year", type=int, default=2026)
    p.add_argument("--category", default="",
                   help="留空=一次出物理+历史两科; 或 物理类/历史类 单独出")
    p.add_argument("--batch", default="本科批", help="本科批 / 专科批")
    p.add_argument("--max-pages", type=int, default=12, help="列表页翻页上限")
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
