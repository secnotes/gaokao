"""山西省招生考试网(sxkszx.cn)投档线爬虫。

山西属第三批新高考改革(2022 启动, 2025 首考):
  - 2025/2026: 新高考 3+1+2, 物理类/历史类, 院校专业组, 普通本科批/普通专科批
  - 2024:      传统高考, 文史/理工, 一本(A1/B)/二本(A/B/C) —— 批次模型不同, 本爬虫
               只处理新高考(2025+); 传 year=2024 会因标题不匹配而报错退出(见 _match)。

数据源: /news/ptgk/ 栏目「山西省YYYY年普通高校招生普通本科批/普通专科批院校专业组
投档最低分」文章, 挂两份**文本型 PDF**(物理类/历史类)。pymupdf find_tables 直读, 无需 OCR。

PDF 列: 院校代号 | 院校名称 | 科类名称 | 专业组 | 最低分 (无位次列)
  - 院校代号多为国标码(1001 北京大学), 军校等为本省代号(0002/0015) -> 走 resolve_school
    统一到国标码(跨省一致, 与广东/安徽一致); 解析不到回退 name_slug。
  - 专业组 "第306组" / "第307组(高校专项计划组)" -> 组号补 3 位 + 括号内入 note。
    专项计划组同属官方普通批投档表, 保留并用 note 标注, 不丢弃。
  - 最低分 "590.225113117": 整数部分=投档总分, 小数=同分排序单科(山西新高考特征),
    to_int 取 int(float) = 590(与项目整数分制一致, 小数位次排序信息不保留)。

独立运行:
    python -m crawler.sources.shanxi --year 2026 --category 物理类
    python -m crawler.sources.shanxi --list             # 仅列出匹配的文章
通过注册表:
    python -m crawler.cli run-province shanxi --kwargs year=2026 category=物理类
"""

from __future__ import annotations

import argparse
import os
import re

from ..base import BaseCrawler, Record, to_int
from ..constants import CATEGORY_SLUG, batch_slug
from ..normalizer import resolve_school, ensure_code, set_year
from ..utils.io import save_source_meta

PROVINCE = "shanxi"

LIST_DIR = "http://www.sxkszx.cn/news/ptgk/index.html"          # 第 1 页
LIST_PAGE = "http://www.sxkszx.cn/news/ptgk/index_{page}.html"  # 第 2 页起

# 科类中文名 -> PDF 文件名关键字
CAT_KW = {"物理类": "物理", "历史类": "历史"}

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"}


def _get_text(url: str, timeout: int = 30) -> str:
    """取页面文本, 强制 UTF-8 解码。

    本站 HTTP 响应不带 charset 头, requests 默认按 ISO-8859-1 解码会让中文乱码;
    页面 meta 声明 utf-8, 这里显式覆盖。(列表页/文章页都是 utf-8。)
    """
    import requests
    r = requests.get(url, timeout=timeout, headers=UA)
    r.raise_for_status()
    r.encoding = "utf-8"
    return r.text

# 列表页每条: <a ... href=/news/.../nXXX.html><span...>标题</span></a> ... [YYYY年M月D日]
# 直接锚定 <a href=/news/....html> 起算, 避开页眉导航链接(如 href=/ 的"首页"): 旧版用
# <tr>.*?<a> 会让导航 <tr> 的懒匹配吞掉首个新闻行的 <a>, 丢最顶上一条(如 2026 专科批)。
# href 在本站是**无引号**的(href=/news/...), 故 [^>\s]+ 取到 > 或空白为止。
ROW_RE = re.compile(
    r'<a[^>]*?href=(/news/[^>\s]+\.html)[^>]*>(.*?)</a>.*?\[(\d{4}年\d+月\d+日)\]',
    re.S,
)
TAG_RE = re.compile(r"<[^>]+>")
PDF_HREF_RE = re.compile(r'href=["\']?([^"\'>\s]+\.pdf)', re.I)

# 不收的非普通批 / 非普通类文章(标题出现即排除)
_EXCLUDE = ("提前", "体育", "艺术", "音乐", "舞蹈", "美术", "书法",
            "播音", "导演", "征集", "保送", "分数线", "分段", "咨询",
            "优秀运动员", "运动训练", "单独招生")

_MG_NUM_RE = re.compile(r"(\d+)")
_MG_PAREN_RE = re.compile(r"[（(]([^）()]*)[)）]")


def _split_group(text: str) -> tuple[str | None, str | None]:
    """山西专业组单元格 -> (3 位组号, 备注)。

        "第306组"                  -> ("306", None)
        "第307组(高校专项计划组)"  -> ("307", "高校专项计划组")
        "第31组"                   -> ("031", None)        # 补 3 位
        "" / 无数字                 -> (None, None)
    括号内通常是专项计划组说明(高校专项/国家专项…), 入 note; 无选科要求信息。
    """
    s = (text or "").strip()
    m = _MG_NUM_RE.search(s)
    group = f"{int(m.group(1)):03d}"[-3:] if m else ""
    if group == "000":
        group = ""                      # 000 非有效组号
    pm = _MG_PAREN_RE.search(s)
    note = pm.group(1).strip() if pm else None
    return (group or None), note


class Crawler(BaseCrawler):
    name = "shanxi"

    def __init__(self, year: int = 2026, category: str = "物理类",
                 batch: str = "普通本科批", max_pages: int = 40,
                 raw_dir: str | None = None, **_ignored):
        self.year = int(year)
        self.category = category
        self.batch = batch
        self.max_pages = int(max_pages)
        slug = CATEGORY_SLUG.get(category, "other")
        bslug = batch_slug(self.batch)
        self.raw_dir = raw_dir or os.path.join(
            "raw", "shanxi", f"{self.year}_{slug}_{bslug}")

    # ---------- 1. 列表页 -> 文章清单 ----------
    def _iter_articles(self):
        for page in range(1, self.max_pages + 1):
            url = LIST_DIR if page == 1 else LIST_PAGE.format(page=page)
            try:
                html = _get_text(url)
            except Exception:
                continue
            if "投档" not in html:          # 越界空页 / 列表尾, 跳过
                continue
            for href, inner, date in ROW_RE.findall(html):
                href = href.strip().strip("\"'")
                title = TAG_RE.sub("", inner).strip()
                if title and href.startswith("/news/"):
                    yield {"title": title, "url": self._abs(href), "date": date}

    def _match(self, title: str) -> bool:
        if str(self.year) not in title:
            return False
        if "投档最低分" not in title:
            return False
        if any(k in title for k in _EXCLUDE):
            return False
        # "普通本科批" 子串不会误命中"普通本科提前批"(后者是 普-通-本-科-提, 无"普通本科批")
        if "本科" in self.batch:
            return "普通本科批" in title
        # 专科: 兼容"普通专科批"(2026)与"普通专科（高职）批"(2025)
        return "普通专科" in title

    def list_articles(self) -> list[dict]:
        hits = [a for a in self._iter_articles() if self._match(a["title"])]
        hits.sort(key=lambda a: a["date"], reverse=True)
        return hits

    # ---------- 2. 文章页 -> PDF(按科类) ----------
    @staticmethod
    def _abs(href: str) -> str:
        return href if href.startswith("http") else "http://www.sxkszx.cn" + href

    def extract_pdf_url(self, article_url: str) -> str | None:
        """文章页取本科/专科批 + 本科批 指定科类的 PDF 链接。

        2025/2026 各挂两份 PDF(物理类/历史类), 文件名命名略有差异:
          2026: ..._普通本科批_物理类.pdf
          2025: ..._1历史类.pdf / _5物理类.pdf
        统一按"文件名含科类关键字"抓取, 不依赖具体命名。
        """
        html = _get_text(article_url)
        hrefs = [h for h in PDF_HREF_RE.findall(html) if h.lower().endswith(".pdf")]
        kw = CAT_KW.get(self.category, "")
        if not kw:
            return None
        for h in hrefs:
            # 文件名解码比较: 物理类 href 含"物理"不含"历史"(反之亦然)
            if kw in h:
                return self._abs(h.strip().strip("\"'"))
        return None

    # ---------- 3. 下载 PDF ----------
    def download_pdf(self, pdf_url: str) -> str:
        import requests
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
    def parse_pdf(pdf_path: str) -> list[list]:
        import fitz
        rows: list[list] = []
        with fitz.open(pdf_path) as doc:
            for page in doc:
                for tab in page.find_tables().tables:
                    rows.extend(tab.extract())
        return rows

    # ---------- 5. 行 -> Record ----------
    @staticmethod
    def _is_header(row) -> bool:
        j = "".join(str(c or "") for c in row)
        return "院校名称" in j or "科类名称" in j

    def rows_to_records(self, rows: list[list]) -> list[Record]:
        """PDF 行 -> Record。

        兼容两种行布局:
          - 2026: 每行都重复 院校代号/院校名称(无合并单元格)。
          - 2025: **合并单元格** —— 一个学校多个专业组时, 代号/校名只在首组填写,
            续组这两格留空。靠"向下填充"(carry forward 上一个代号/校名)补回,
            否则会丢掉 ~2/3 的续组记录。
        """
        set_year(self.year)
        records: list[Record] = []
        last_code = ""        # 向下填充用: 最近一个带代号的学校
        last_name = ""
        last_info: dict | None = None
        for r in rows:
            if not r or self._is_header(r):
                continue
            cells = [str(c).strip() if c is not None else "" for c in r]
            if len(cells) < 5:
                continue
            code_pdf, name, _cat, group_raw, score_s = cells[:5]
            score = to_int(score_s)            # "590.225113117" -> 590
            major_group, note = _split_group(group_raw)
            # 先判定是不是一条有效记录: 必须有组号(过滤页眉/脏行/空行)。
            # 分数为空 = 无出档考生(缺额): 保留, min_score=null, 前端显示 "-"
            # (同福建/广东/湖南/广西/贵州口径); 非法分数(解析残余)跳过。
            if not major_group:
                continue
            if score is not None and not (100 <= score <= 800):
                continue

            if re.fullmatch(r"\d{4,5}", code_pdf) and name and len(name) >= 2 and not name.isdigit():
                # 带代号的首组(或 2026 每行重复): 解析校名, 更新锚点
                last_code = code_pdf
                last_name = name
                info = resolve_school(name)
                last_info = info
            elif last_code and last_info:
                # 2025 合并单元格: 续组代号/校名留空 -> 沿用上一个学校
                code_pdf = last_code
                name = last_name
                info = last_info
            else:
                continue                       # 还没出现带代号的锚点行, 丢弃

            origin, fixes = "pdf", []
            if info["match_type"] in ("fixed", "fuzzy", "branch"):
                origin = "cleaned"
                fixes.append(f"school_name:{info['match_type']}")

            records.append(Record(
                school_code=ensure_code(info["matched"] or name, info["code"]),
                school_name=(info["matched"] or name).replace("(", "（").replace(")", "）"),
                school_province=info["province"],
                year=self.year, province="山西", category=self.category,
                batch=self.batch or "普通本科批",
                min_score=score, min_rank=None,    # 山西投档表无位次列
                tags=info["tags"], major_group=major_group, note=note,
                origin=origin, fixes=fixes,
            ))

        # 去重: 同(国标码, 专业组)只留一条(PDF 内每专业组应唯一, 兜底防跨页重读)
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
        articles = self.list_articles()
        if not articles:
            raise SystemExit(
                f"[shanxi] 列表页未找到 {self.year} 年 {self.batch} 投档最低分文章。"
                f"(2024 为老高考, 批次模型不同, 本爬虫暂不支持; 用 --list 核对标题。)")
        article = articles[0]
        print(f"[shanxi] 文章: {article['title']} ({article['date']})\n  {article['url']}")

        pdf_url = self.extract_pdf_url(article["url"])
        if not pdf_url:
            raise SystemExit(f"[shanxi] 文章页未找到 {self.category} PDF: {article['url']}")
        print(f"[shanxi] PDF: {pdf_url}")

        pdf_path = self.download_pdf(pdf_url)
        rows = self.parse_pdf(pdf_path)
        print(f"[shanxi] PDF 解析 {len(rows)} 行(含重复页眉)")

        records = self.rows_to_records(rows)
        print(f"[shanxi] 得 {len(records)} 条 Record")
        save_source_meta({
            "province": "山西", "year": self.year, "category": self.category,
            "batch": self.batch, "article": article["url"], "title": article["title"],
            "date": article["date"], "pdf": pdf_url,
            "row_count": len(rows), "record_count": len(records),
            "source": "山西省招生考试网 http://www.sxkszx.cn/news/ptgk/",
            "form": "文本型 PDF 附件, pymupdf find_tables 直读; 代号+校名+科类+专业组+最低分(无位次)",
        }, os.path.join(self.raw_dir, "source.json"))
        return records


# --------------------------- 命令行 ---------------------------
def _main(argv=None):
    p = argparse.ArgumentParser(prog="shanxi", description="山西省投档线爬虫(新高考 2025+)")
    p.add_argument("--year", type=int, default=2026)
    p.add_argument("--category", default="物理类", choices=list(CAT_KW))
    p.add_argument("--batch", default="普通本科批",
                   help="普通本科批 / 普通专科批 (专科批须显式传; 2024 老高考不支持)")
    p.add_argument("--max-pages", type=int, default=40, help="列表页翻页上限(老年份在深页)")
    p.add_argument("--raw-dir", default=None)
    p.add_argument("--data-dir", default="data")
    p.add_argument("--list", action="store_true", help="仅列出匹配的文章后退出")
    args = p.parse_args(argv)

    c = Crawler(year=args.year, category=args.category, batch=args.batch,
                max_pages=args.max_pages, raw_dir=args.raw_dir)
    if args.list:
        for a in c.list_articles():
            print(f"  {a['date']}  {a['title']}\n      {a['url']}")
        return
    records = c.fetch()
    from ..pipeline import write_dataset
    write_dataset(records, args.data_dir)


if __name__ == "__main__":
    _main()
