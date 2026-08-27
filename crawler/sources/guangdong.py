"""广东省教育考试院(eea.gd.gov.cn)投档线爬虫。

数据源: 「普通高考」栏目(/ptgk/)「我省YYYY年普通高考本科/专科批次正式投档」文章,
文章挂多份**文本型 PDF** 附件: 普通类(历史/物理)各一份, 另有体育/艺术类(本项目不收)。

流程:
    1. 列表页 /ptgk/index[_N].html (静态分页) 按年/批次匹配「正式投档」文章(排除征集/提前/艺体)
    2. 文章页取 class=nfw-cms-attachment 的 PDF, 按 alt 含「普通类」+「历史/物理」筛选
    3. 下载 PDF (缓存 raw/guangdong/<年>_<科类>_<层次>/file.pdf)
    4. pymupdf(fitz) find_tables() 解析 -> 行
    5. 行 -> Record

广东 3+1+2: 物理类/历史类, 按「院校专业组」投档。文本型 PDF 无需 OCR, 且 PDF 直接给
**国标码**(院校代码)+ **真实专业组号**(专业组代码)+ **分数与位次**, 是本项目数据最干净的
省份: school_code 直接用 PDF 国标码; 校名去括号核心名经 resolve_school 取省/tags;
括号备注(高校专项计划/中外合作办学/校区…)入 note。

独立运行:
    python -m crawler.sources.guangdong --year 2026 --category 物理类
通过注册表:
    python -m crawler.cli run-province guangdong --kwargs year=2026 category=物理类
"""

from __future__ import annotations

import argparse
import os
import re

from ..base import BaseCrawler, Record, to_int
from ..constants import CATEGORY_SLUG, batch_slug
from ..normalizer import (resolve_school, set_year,
                          normalize_school_name, infer_tags)
from ..utils.io import save_source_meta

PROVINCE = "guangdong"

LIST_DIR = "https://eea.gd.gov.cn/ptgk/index.html"            # 第 1 页
LIST_PAGE = "https://eea.gd.gov.cn/ptgk/index_{page}.html"    # 第 2 页起

# 科类 -> 附件 alt 关键字
CAT_KW = {"物理类": "物理", "历史类": "历史"}

UA = {"User-Agent": "Mozilla/5.0"}
LINK_RE = re.compile(r'<a[^>]*href=["\']([^"\']+)["\'][^>]*>(.*?)</a>', re.S)
ATTACH_BLOCK = re.compile(r'<a[^>]*class="nfw-cms-attachment"[^>]*>.*?</a>', re.I | re.S)
HREF_RE = re.compile(r'href="([^"]+)"')
ALT_RE = re.compile(r'alt="([^"]*)"')

# 排除的非普通批/非普通类文章
_EXCLUDE = ("征集", "提前", "体育", "艺术", "音乐", "舞蹈", "美术",
            "书法", "播音", "导演", "军士", "农村卫生", "定向培养")
# 末尾括号内容含这些关键词 -> 是"备注"(合作办学/专项/培养/班…), 入 note;
# 否则视为地名/校区(深圳/珠海/北京/苏州校区/马来西亚分校/…), 保留在校名里。
_NOTE_KEYWORDS = ("办学", "培养", "专项", "班", "学分", "学位", "交流")
_TRAIL_PAREN = re.compile(r"[（(]([^（）()]*)[)）]$")


def _split_name_note(full: str) -> tuple[str, list[str], str]:
    """院校名称 -> (核心名, 地名/校区列表, note)。

    从右向左剥连续的末尾括号, 逐个分类:
      - 北京大学(高校专项计划)        -> ('北京大学', [],                '高校专项计划')
      - 哈尔滨工业大学(深圳)          -> ('哈尔滨工业大学', ['深圳'],    '')
      - 某大学(中外合作办学)(深圳)     -> ('某大学', ['深圳'],            '中外合作办学')
    含备注关键词(办学/培养/专项/班/…)的括号 -> note; 其余(地名/校区) -> 保留, 由调用方
    拼回校名(用 resolve 出的干净名 + 地名括号, 顺带去掉 PDF 水印前缀如"东"/"教")。
    """
    s = re.sub(r"\s+", "", (full or "").strip())      # PDF 偶发换行/空格
    core = s
    kept: list[str] = []        # 地名/校区 -> 重新挂回校名
    notes: list[str] = []       # 备注关键词 -> note
    while core.endswith(("）", ")")):
        m = _TRAIL_PAREN.search(core)
        if not m:
            break
        inner = m.group(1).strip()
        core = core[:m.start()].strip()
        if not inner:
            continue
        if any(kw in inner for kw in _NOTE_KEYWORDS):
            notes.insert(0, inner)
        else:
            kept.insert(0, inner)
    return core, kept, " ".join(notes)


def _resolve_strip_watermark(core: str):
    """查学校库解析核心校名; 若未命中, 逐字去掉前缀水印(广东省教育考试院/教育部 渗入校名列)
    再查, 最多去 3 字。返回 resolve_school 的结果 dict(可能仍 none)。"""
    from ..normalizer import resolve_school
    info = resolve_school(core)
    if info["match_type"] != "none":
        return info
    for n in (1, 2, 3):
        if len(core) - n < 2:
            break
        cand = resolve_school(core[n:])
        if cand["match_type"] != "none":
            return cand
    return info


def _resolve_name(core: str, kept: list[str]):
    """解析校名 -> (resolve info, 展示校名)。

    两类带地名括号的学校要分清:
      - 名字本身就含地名(中国地质大学(武汉)/中国石油大学(华东)): 括号是名字一部分,
        resolve 带 kept 括号的候选能命中;
      - 括号是校区(哈尔滨工业大学(深圳)/人大(苏州校区)): ref 只有主校, resolve 纯核心命中。
    故先试 core+kept, 再试 core; 展示校名 = matched + 「未已含在 matched 里」的 kept 括号
    (避免 中国地质大学（武汉）（武汉） 重复)。fuzzy/strip 顺带去水印前缀。
    """
    cands = []
    if kept:
        cands.append(core + "".join(f"（{k}）" for k in kept))
    cands.append(core)
    for cand in cands:
        info = _resolve_strip_watermark(cand)
        if info["match_type"] != "none":
            name = info["matched"]
            extra = [k for k in kept
                     if f"（{k}）" not in name and f"({k})" not in name]
            return info, name + "".join(f"（{k}）" for k in extra)
    info = _resolve_strip_watermark(core)
    return info, core + "".join(f"（{k}）" for k in kept)


class Crawler(BaseCrawler):
    name = "guangdong"

    def __init__(self, year: int = 2026, category: str = "物理类",
                 batch: str = "本科批", max_pages: int = 14,
                 raw_dir: str | None = None, **_ignored):
        self.year = int(year)
        self.category = category
        self.batch = batch
        self.max_pages = int(max_pages)
        slug = CATEGORY_SLUG.get(category, "other")
        bslug = batch_slug(self.batch)
        self.raw_dir = raw_dir or os.path.join(
            "raw", "guangdong", f"{self.year}_{slug}_{bslug}")

    # ---------- 1. 列表页 -> 目标文章 ----------
    def _iter_articles(self):
        import requests
        for page in range(1, self.max_pages + 1):
            url = LIST_DIR if page == 1 else LIST_PAGE.format(page=page)
            try:
                r = requests.get(url, timeout=30, headers=UA)
            except Exception:
                continue
            if r.status_code != 200:
                continue
            # 每条 <li> 含 <a href=title> + <span class="time">日期</span>
            for li in re.findall(r"<li>(.*?)</li>", r.text, re.S):
                am = LINK_RE.search(li)
                if not am:
                    continue
                href, txt = am.group(1), am.group(2)
                if not re.search(r"ptgk/content/post_\d+\.html", href):
                    continue
                title = re.sub(r"<[^>]+>", "", txt).strip()
                tm = re.search(r'<span class="time">([\d-]+)</span>', li)
                date = tm.group(1) if tm else ""
                if title:
                    yield title, href, date

    def _match_article(self, title: str, date: str) -> bool:
        # 2025 及以前标题为「…正式投档」, 2026 专科改为「…投档情况」;
        # 征集/提前/艺体等变体由 _EXCLUDE 过滤
        if "正式投档" not in title and "投档情况" not in title:
            return False
        if any(k in title for k in _EXCLUDE):
            return False
        want = "本科" if "本科" in self.batch else "专科"
        if want not in title:
            return False
        # 年份: 本科标题含年份; 专科标题可能不含年份("我省专科批次…正式投档"),
        # 用发布日期年份兜底
        ys = str(self.year)
        return ys in title or date.startswith(ys)

    def find_article(self) -> tuple[str, str] | None:
        for title, url, date in self._iter_articles():
            if self._match_article(title, date):
                return title, url
        return None

    # ---------- 2. 文章页 -> 普通类 PDF(按科类) ----------
    def extract_pdf_url(self, article_url: str) -> str | None:
        import requests
        r = requests.get(article_url, timeout=30, headers=UA)
        atts: list[tuple[str, str]] = []          # (alt, href)
        for block in ATTACH_BLOCK.findall(r.text):
            href = HREF_RE.search(block)
            alt = ALT_RE.search(block)
            if href and alt:
                pair = (alt.group(1), href.group(1))
                if pair not in atts:
                    atts.append(pair)
        cat_kw = CAT_KW.get(self.category, "")
        for alt, href in atts:
            if "普通类" in alt and cat_kw and cat_kw in alt:
                return href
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

    # ---------- 3'. zip 附件(2024): 下 zip -> 解压 -> 普通类 历史/物理 PDF ----------
    def extract_zip_url(self, article_url: str) -> str | None:
        """2024 文章挂单个 zip(内含各科类 PDF), 取其 URL。"""
        import requests
        r = requests.get(article_url, timeout=30, headers=UA)
        for block in ATTACH_BLOCK.findall(r.text):
            href = HREF_RE.search(block)
            if href and href.group(1).lower().endswith(".zip"):
                return href.group(1)
        m = re.search(r'href="([^"]+\.zip)"', r.text, re.I)   # 兜底: 非标准附件标签
        return m.group(1) if m else None

    def extract_pdf_from_zip(self, zip_url: str) -> str:
        """下载 zip(缓存), 解压出「普通类(历史/物理)」PDF 到 file.pdf。"""
        import zipfile
        import requests
        os.makedirs(self.raw_dir, exist_ok=True)
        zip_path = os.path.join(self.raw_dir, "attach.zip")
        if not (os.path.exists(zip_path) and os.path.getsize(zip_path) > 0):
            r = requests.get(zip_url, timeout=180, headers=UA)
            with open(zip_path, "wb") as f:
                f.write(r.content)
        cat_kw = CAT_KW.get(self.category, "")
        with zipfile.ZipFile(zip_path) as zf:
            target = next((n for n in zf.namelist()
                           if n.lower().endswith(".pdf")
                           and "普通类" in n and cat_kw in n), None)
            if not target:
                raise SystemExit(
                    f"[guangdong] zip 内无 {self.category} 普通类 PDF: {zip_path}")
            pdf_path = os.path.join(self.raw_dir, "file.pdf")
            with zf.open(target) as src, open(pdf_path, "wb") as dst:
                dst.write(src.read())
        return pdf_path

    # ---------- 4. PDF -> 行 (fitz find_tables) ----------
    def parse_pdf(self, pdf_path: str) -> list[list]:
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
        return "院校代码" in j or "院校名称" in j

    def rows_to_records(self, rows: list[list]) -> list[Record]:
        set_year(self.year)
        records: list[Record] = []
        for r in rows:
            if not r or self._is_header(r):
                continue
            cells = [str(c).strip() if c is not None else "" for c in r]
            if len(cells) < 7:
                continue
            code_pdf, full, group, _plan, _admitted, score_s, rank_s = cells[:7]
            if not re.fullmatch(r"\d{4,5}", code_pdf):
                continue
            # 分数列去水印污染: PDF 页眉"试/教育"等汉字会渗入分数列(如 "试\n464"),
            # 去掉非数字字符还原(同 major_group 处理); 位次列同理
            score = to_int(re.sub(r"\D", "", score_s))
            rank = to_int(re.sub(r"\D", "", rank_s))
            if score is not None and not (100 <= score <= 800):
                continue   # 非法分数(解析残余)跳过; score=None 是缺额(分数列"-"), 保留
            core, kept, note_raw = _split_name_note(full)
            if not core or len(core) < 2:
                continue
            note = note_raw or None
            # 专业组号去水印污染: PDF 页面有"教育"等水印, 偶尔渗进专业组列(如 "育\n204")
            # 去掉所有非数字字符即得纯组号(水印是汉字, 不含数字, 安全)
            major_group = re.sub(r"\D", "", group) or None
            info, school_name = _resolve_name(core, kept)
            school_name = school_name.replace("(", "（").replace(")", "）")   # 半角括号归一化为全角(PDF 偶发半角; matched 本就全角, 此处 no-op)
            if info["match_type"] == "none":
                # 校名未命中学校库: 用 PDF 国标码 + 名字推断标签, 标 unrepaired 供复核
                records.append(Record(
                    school_code=code_pdf,
                    school_name=school_name,
                    school_province="",
                    year=self.year, province="广东", category=self.category,
                    batch=self.batch or "本科批",
                    min_score=score, min_rank=rank,
                    tags=infer_tags(core), major_group=major_group, note=note,
                    origin="unrepaired", fixes=[],
                ))
                continue
            origin, fixes = "pdf", []
            if info["match_type"] in ("exact", "fuzzy", "branch"):
                origin = "cleaned"; fixes.append(f"school_name:{info['match_type']}")
            if info["matched"] and info["matched"] != core:
                origin = "cleaned"; fixes.append("school_name:watermark_or_core")
            records.append(Record(
                school_code=code_pdf,                 # PDF 国标码(权威, 直接用)
                school_name=school_name,              # 干净名 + 地名/校区括号
                school_province=info["province"],
                year=self.year, province="广东", category=self.category,
                batch=self.batch or "本科批",
                min_score=score, min_rank=rank,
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
        art = self.find_article()
        if not art:
            raise SystemExit(
                f"[guangdong] 列表页未找到 {self.year} 年 {self.batch} 正式投档文章。"
                f"可用 --list 查看, 或调大 --max-pages。")
        title, url = art
        print(f"[guangdong] 文章: {title}\n  {url}")
        # 先试独立 PDF 附件(2025/2026), 再试 zip 附件(2024 打包)
        pdf_url = self.extract_pdf_url(url)
        if pdf_url:
            print(f"[guangdong] PDF: {pdf_url}")
            pdf_path = self.download_pdf(pdf_url)
        else:
            zip_url = self.extract_zip_url(url)
            if not zip_url:
                raise SystemExit(f"[guangdong] 文章无 {self.category} 普通类 PDF 也无 zip 附件")
            print(f"[guangdong] zip: {zip_url}")
            pdf_path = self.extract_pdf_from_zip(zip_url)
        rows = self.parse_pdf(pdf_path)
        print(f"[guangdong] PDF 解析 {len(rows)} 行")
        records = self.rows_to_records(rows)
        print(f"[guangdong] 得 {len(records)} 条 Record")
        save_source_meta({
            "province": "广东", "year": self.year, "category": self.category,
            "batch": self.batch, "article": url, "title": title,
            "pdf": pdf_url, "row_count": len(rows), "record_count": len(records),
            "source": "广东省教育考试院 https://eea.gd.gov.cn/ptgk/",
            "form": "文本型 PDF 附件, pymupdf 直读; 国标码+专业组号+分数+位次",
        }, os.path.join(self.raw_dir, "source.json"))
        return records


# --------------------------- 命令行 ---------------------------
def _main(argv=None):
    p = argparse.ArgumentParser(prog="guangdong", description="广东省投档线爬虫")
    p.add_argument("--year", type=int, default=2026)
    p.add_argument("--category", default="物理类", choices=list(CAT_KW))
    p.add_argument("--batch", default="本科批", help="本科批 / 专科批")
    p.add_argument("--max-pages", type=int, default=14, help="列表页翻页上限")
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
