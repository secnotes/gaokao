"""黑龙江省招生考试院(www.hljea.org.cn)投档线爬虫。

第四批新高考(**2024 首考**): 3+1+2, 物理类/历史类, **按「院校专业组」投档**(同山西/安徽)。

数据源: 招考资讯栏目 /ksxm/ptgk/ptgk1/zkzx/<page>.htm
  - 列表页 page 升序 = 时间升序(p1≈2020, p51≈2026); 每页 ~20 篇
    `<a href="../../../../info/1122/NNNNN.htm">标题</a>`
  - 目标文章「YYYY年普通高校招生普通本科批/普通高职（专科）批平行志愿投档分数线发布公告」
  - 文章挂两份 **.xlsx**(物理类/历史类), 经
    `/system/_content/download.jsp?urltype=news.DownloadAttachUrl&owner=...&wbfileid=...` 下载。
    **必须带 Referer=文章页**, 否则返回验证码 HTML 页(非 xlsx)。普通明文 xlsx, openpyxl 直读。

xlsx 12 列: 科类 | 院校代号 | 院校名称 | 专业组代号 | 专业组名称 | 投档分数 | +6 同分排序项(不收)
  - 院校代号 = 国标码(1001=北京大学, 全纯数字), 直接用作 school_code; resolve(校名) 取 province/tags。
  - 专业组代号(008) + 专业组名称(含选科「化学/不限/化学和生物」+ 校区「深圳/威海」+ 尾部备注
    「国家/高校/地方专项计划/中外合作办学/民族班/振兴龙江计划」)
    -> major_group="008 化学", note="国家专项计划" 等。
  - min_score=投档分数(整数); **无位次**。

一篇文章含物理+历史两份 xlsx, 一次出两科(category=""=两科; 传 物理类/历史类 单出)。

独立运行(一次出物理+历史两科):
    python -m crawler.sources.heilongjiang --year 2026 --batch 本科批
通过注册表:
    python -m crawler.cli run-province heilongjiang --kwargs year=2026 batch=本科批
"""

from __future__ import annotations

import argparse
import os
import re
from urllib.parse import urljoin

import requests

from ..base import BaseCrawler, Record, to_int
from ..constants import batch_slug
from ..normalizer import resolve_school, set_year, clean_school_name
from ..utils.io import save_source_meta

PROVINCE = "heilongjiang"

SITE = "https://www.hljea.org.cn"
LIST_URL = "https://www.hljea.org.cn/ksxm/ptgk/ptgk1/zkzx/{page}.htm"

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"}

# 列表页文章链接: <a href="../../../../info/1122/NNNNN.htm">标题</a>
LINK_RE = re.compile(r'<a[^>]+href=["\']?((?:\.\./)+info/\d+/\d+\.htm)["\']?[^>]*>(.*?)</a>', re.S)
TAG_RE = re.compile(r"<[^>]+>")
# 附件: <a href="/system/_content/download.jsp?...&wbfileid=...">...（物理类）.xlsx</a>
ATTACH_RE = re.compile(r'<a[^>]+href="([^"]*download\.jsp[^"]*)"[^>]*>(.*?)</a>', re.S)

# 院校代号(国标码, 4-5 位数字)
CODE_RE = re.compile(r"^\d{4,5}$")

# 标题含这些词的文章不收
_EXCLUDE = ("征集", "提前", "体育", "艺术", "音乐", "舞蹈", "美术", "书法",
            "播音", "导演", "录取结束", "控制分数", "分数段", "保送")


def _get_html(url: str, referer: str | None = None, retries: int = 3) -> str:
    """取页面文本(站点 UTF-8)。下载附件时务必传 referer=文章页, 否则命中验证码页。"""
    import time
    headers = dict(UA)
    if referer:
        headers["Referer"] = referer
    last = None
    for _ in range(retries):
        try:
            r = requests.get(url, timeout=30, headers=headers)
            r.raise_for_status()
            return r.content.decode("utf-8", "replace")
        except Exception as e:
            last = e
            time.sleep(0.8)
    raise last


def _parse_mg_name(mg_name: str, category: str) -> tuple[str, str, str | None]:
    """专业组名称 -> (选科, 校区, note)。

    结构: ``<校名>(<校区>)<科类>第NNN组(<选科>)<尾部备注>``。校区括号在科类**之前**(校名
    一部分, 如 苏州校区/珠海校区/威海校区); 选科括号在「第NNN组」**之后**(化学/不限/化学和
    生物); 尾部在最后一个括号之后(国家专项计划/中外合作办学/民族班/振兴龙江计划…)。
    按科类关键词(物理类/历史类)切位置区分两类括号。
    """
    s = (mg_name or "").strip()
    cat_kw = "物理类" if category.startswith("物理") else "历史类"
    idx = s.find(cat_kw)
    head = s[:idx] if idx >= 0 else ""          # 校名 + 校区括号
    rest = s[idx:] if idx >= 0 else s           # 科类第NNN组(选科)尾

    # 校区: head 里的括号
    campus = ""
    for p in re.findall(r"[（(]([^）()]*)[)）]", head):
        p = p.strip()
        if p:
            campus = p
            break
    # 选科: rest 里「第NNN组」之后的第一个括号; 规整 和/及 -> +
    subj = ""
    m = re.search(r"第\d+组\s*[（(]([^）()]*)[)）]", rest)
    if m:
        subj = re.sub(r"[和及]", "+", m.group(1).strip()).replace("，", "+").replace(",", "+")
    # 尾部备注: 最后一个括号之后
    tail = re.split(r"[)）]", rest)[-1].strip()
    return subj, campus, (tail or None)


class Crawler(BaseCrawler):
    name = "heilongjiang"

    def __init__(self, year: int = 2026, category: str = "",
                 batch: str = "本科批", max_pages: int = 60,
                 raw_dir: str | None = None, **_ignored):
        self.year = int(year)
        self.category = category or ""        # 空 = 一次出物理+历史两科
        self.batch = batch
        self.max_pages = int(max_pages)
        bslug = batch_slug(self.batch)
        self.raw_dir = raw_dir or os.path.join("raw", "heilongjiang", f"{self.year}_{bslug}")

    # ---------- 1. 列表页 -> 目标文章 ----------
    def _iter_articles(self):
        """页码降序(新->旧), 逐页 yield (标题, 文章url)。"""
        for page in range(self.max_pages, 0, -1):
            try:
                html = _get_html(LIST_URL.format(page=page))
            except Exception:
                continue
            for href, inner in LINK_RE.findall(html):
                title = TAG_RE.sub("", inner).strip()
                if title:
                    yield title, urljoin(LIST_URL.format(page=page), href)

    def _match(self, title: str) -> bool:
        """普通批平行志愿投档分数线文章(一篇文章含物理+历史两 xlsx)。

        标题后缀跨年不同: 2024/2025「…投档分数线现予公布」, 2026「…投档分数线发布公告」;
        统一只要求「{year}年 + 投档分数线 + 本科批/专科」, 不依赖后缀。
        """
        if f"{self.year}年" not in title:
            return False
        if "投档分数线" not in title:
            return False
        if any(k in title for k in _EXCLUDE):
            return False
        if "本科" in self.batch:
            return "本科批" in title and "提前" not in title
        return "专科" in title          # 普通类高职（专科）批; 提前批已被 _EXCLUDE 排除

    def find_article(self) -> tuple[str, str] | None:
        """降序扫, 首条匹配即返回(每年每批次文章唯一)。"""
        for title, url in self._iter_articles():
            if self._match(title):
                return title, url
        return None

    # ---------- 2. 文章页 -> 物理类/历史类 xlsx 下载链接 ----------
    def extract_attachments(self, article_url: str) -> list[tuple[str, str]]:
        """返回 [(科类, download.jsp 绝对 url)], 按链接文本（物理类/历史类）定科类。"""
        html = _get_html(article_url)
        out: list[tuple[str, str]] = []
        for href, inner in ATTACH_RE.findall(html):
            txt = TAG_RE.sub("", inner)
            cat = ""
            if "物理类" in txt:
                cat = "物理类"
            elif "历史类" in txt:
                cat = "历史类"
            if cat:
                out.append((cat, urljoin(SITE + "/", href)))
        return out

    # ---------- 3. 下载 xlsx (必须带 Referer) ----------
    def download_xlsx(self, download_url: str, cat: str, article_url: str) -> str:
        import time
        slug = {"物理类": "physics", "历史类": "history"}.get(cat, cat)
        os.makedirs(self.raw_dir, exist_ok=True)
        path = os.path.join(self.raw_dir, f"{slug}.xlsx")
        if os.path.exists(path) and os.path.getsize(path) > 0:
            with open(path, "rb") as f:
                if f.read(4) == b"PK\x03\x04":      # 已是明文 xlsx 缓存
                    return path
        last = None
        for _ in range(3):
            try:
                r = requests.get(download_url, timeout=120,
                                 headers={**UA, "Referer": article_url})
                r.raise_for_status()
                if r.content[:4] != b"PK\x03\x04":
                    # 命中验证码 HTML 页: 等待重试(偶发)
                    last = "返回非 xlsx(可能验证码页)"
                    time.sleep(1.5)
                    continue
                with open(path, "wb") as f:
                    f.write(r.content)
                return path
            except Exception as e:
                last = e
                time.sleep(1.5)
        raise RuntimeError(f"下载失败(Referer={article_url}): {last}")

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
            if not r or len(r) < 6:
                continue
            # 列: 科类(0) 院校代号(1) 院校名称(2) 专业组代号(3) 专业组名称(4) 投档分数(5) ...
            code = str(r[1]).strip() if r[1] is not None else ""
            if not CODE_RE.fullmatch(code):        # 跳过标题/说明行
                continue
            name = clean_school_name(str(r[2]).strip() if r[2] is not None else "")
            if not name or len(name) < 2 or name.isdigit():
                continue
            group_code = str(r[3]).strip() if r[3] is not None else ""
            mg_name = str(r[4]).strip() if r[4] is not None else ""
            score = to_int(r[5])
            if score is None:                       # 无出档, 跳过
                continue

            subj, campus, note = _parse_mg_name(mg_name, cat)
            major_group = f"{group_code} {subj}".strip() if subj else (group_code or None)
            # 校区拼回校名(中国人民大学（苏州校区）); 但 col2 院校名称常已含校区(电子科技大学（沙河校区）),
            # 已含则不重复追加。resolve 走校区分支解析本部国标码。
            full_name = f"{name}（{campus}）" if (campus and campus not in name) else name
            info = resolve_school(full_name)
            origin, fixes = "xls", []
            if info["match_type"] in ("fixed", "fuzzy", "branch"):
                origin = "cleaned"
                fixes.append(f"school_name:{info['match_type']}")

            records.append(Record(
                school_code=info["code"] or code,          # 院校代号即国标码; 兜底用原值
                school_name=info["matched"] or full_name,
                school_province=info["province"],
                year=self.year, province="黑龙江", category=cat,
                batch=self.batch or "本科批",
                min_score=score, min_rank=None,            # 黑龙江投档表无位次列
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
                f"[heilongjiang] 列表页未找到 {self.year} 年 {self.batch} 投档分数线发布文章。"
                f"可用 --list 核对, 或调大 --max-pages。")
        title, url = art
        print(f"[heilongjiang] 文章: {title}\n  {url}")

        attachments = self.extract_attachments(url)
        if not attachments:
            raise SystemExit(f"[heilongjiang] 文章页未找到 xlsx 附件: {url}")
        print(f"[heilongjiang] 附件: {len(attachments)} 份")

        all_records: list[Record] = []
        meta = []
        for cat, dl in attachments:
            if self.category and cat != self.category:
                continue
            path = self.download_xlsx(dl, cat, url)
            rows = self.parse_xlsx(path)
            recs = self.rows_to_records(rows, cat)
            print(f"[heilongjiang]   [{cat}] {len(rows)} 行 -> {len(recs)} 条 Record")
            all_records.extend(recs)
            meta.append({"category": cat, "url": dl, "rows": len(rows), "records": len(recs)})

        from collections import Counter
        cc = Counter(r.category for r in all_records)
        print(f"[heilongjiang] 合计 {len(all_records)} 条 Record ({dict(cc)})")
        save_source_meta({
            "province": "黑龙江", "year": self.year,
            "category": self.category or "物理类+历史类",
            "batch": self.batch, "article": url, "title": title,
            "attachments": meta, "record_count": len(all_records), "per_category": dict(cc),
            "source": "黑龙江省招生考试院 https://www.hljea.org.cn/",
            "form": "xlsx 附件(download.jsp, 需 Referer); 按院校专业组投档; 院校代号=国标码; 无位次; 物理/历史各一份",
        }, os.path.join(self.raw_dir, "source.json"))
        return all_records


# --------------------------- 命令行 ---------------------------
def _main(argv=None):
    p = argparse.ArgumentParser(prog="heilongjiang", description="黑龙江省投档线爬虫")
    p.add_argument("--year", type=int, default=2026)
    p.add_argument("--category", default="",
                   help="留空=一次出物理+历史两科; 或 物理类/历史类 单独出")
    p.add_argument("--batch", default="本科批", help="本科批 / 专科批")
    p.add_argument("--max-pages", type=int, default=60, help="列表页翻页上限(页码降序扫描)")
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
