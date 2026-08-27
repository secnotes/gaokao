"""重庆招考信息网(www.cqzk.com.cn)投档线爬虫。

数据源: 「资讯公告 | 普通高考」栏目(/PTGK/PTGK_news/list.html)文章列表里直接挂 **PDF 附件**
「YYYY年重庆市普通高校招生信息表本科批/高职专科批-物理/历史-平行志愿」(物理/历史各一份)。

流程:
    1. 列表页 list.html(第1页) / list_{N}.html(第2页起, 即 list_1=page2) 翻页找目标 PDF
       (排除征集/艺术/体育/提前/公安; 正式平行志愿 PDF 无"征集"字样)
    2. 物理/历史各一份 PDF, 一次 fetch 两份 -> 出两科 Record
    3. pymupdf(fitz) find_tables 解析全 PDF -> 行
    4. 行 -> Record

重庆 3+1+2: 物理类/历史类, **按「专业」投档**(非院校专业组, 同浙江/山东), 一行=一校一专业。
PDF 9 列: 院校代号/院校名称/专业代号/专业名称/投档最低分/同分排序项(语数之和/语数最高/
外语/首选科目, 不收)。**院校代号是重庆本地码**(1101=北京大学, 非国标码10001), school_code
用 resolve_school(校名) 解析国标码; **无位次列**, min_rank=None; major_group=专业代号(如 548/5H3);
note=专业名称(如 理科试验班类(...)); 投档最低分为空=无出档, 跳过。

独立运行(一次出物理+历史两科):
    python -m crawler.sources.chongqing --year 2026 --batch 本科批
通过注册表:
    python -m crawler.cli run-province chongqing --kwargs year=2026 batch=本科批
"""

from __future__ import annotations

import argparse
import os
import re
from urllib.parse import urljoin

import requests

from ..base import BaseCrawler, Record, to_int
from ..constants import CATEGORY_SLUG, batch_slug
from ..normalizer import (resolve_school, ensure_code, set_year,
                          clean_school_name, infer_tags)
from ..utils.io import save_source_meta

PROVINCE = "chongqing"

LIST_P1 = "https://www.cqzk.com.cn/PTGK/PTGK_news/list.html"
LIST_PN = "https://www.cqzk.com.cn/PTGK/PTGK_news/list_{n}.html"
UA = {"User-Agent": "Mozilla/5.0"}

LINK_RE = re.compile(r'<a[^>]*href=["\']([^"\']+)["\'][^>]*>(.*?)</a>', re.S)
_CODE_RE = re.compile(r"^\d{4,5}$")          # 院校代号(本地码, 4-5位数字)
_WATERMARK = "重庆市教育考试院"                 # PDF 页面水印, 渗入单元格(校名/专业代号/专业名称)
_ZHONGWAI = re.compile(r"（中外合作办学|中外合作）$")
# 校名末尾备注型括号关键词(招生类型, 与 note 专业名称重复, 应剥); 地名/校区/分校括号保留
_REMARK_KW = ("合作", "专项", "预科", "民族班", "定藏", "定向")
_TRAIL_PAREN = re.compile(r"[（(]([^（）()]*)[)）]$")


def _strip_remark_suffix(name: str) -> str:
    """剥校名末尾的备注型括号(含 合作/专项/预科/民族班/定藏/定向), 保留地名/校区/分校括号。

    反复剥末尾括号, 遇到非备注括号(地名/校区, 如 (北京)/(宣城校区))即停。
        '同济大学（中外合作）'            -> '同济大学'
        '哈尔滨工业大学（深圳）（中外合作）'  -> '哈尔滨工业大学（深圳）'
        '华北电力大学（北京）'            -> '华北电力大学（北京）'  (地名保留)
    备注 info 无损: 中外合作/民族班/地方专项/预科/定藏 均已在 note(专业名称) 里。
    """
    s = name
    while s.endswith(("）", ")")):
        m = _TRAIL_PAREN.search(s)
        if not m:
            break
        inner = m.group(1).strip()
        if not inner or not any(kw in inner for kw in _REMARK_KW):
            break                  # 地名/校区/分校括号, 保留
        s = s[:m.start()].strip()
    return s


def _clean_note(note: str | None) -> str | None:
    """专业名称清洗: 去水印前缀(重/庆/教/育 + 换行) + 去单元格内折行换行。

    注意"教育学类"是合法专业名(教育后无换行), 不能误剥。
    """
    if not note:
        return note
    n = re.sub(rf"^[{re.escape(_WATERMARK)}]+\n", "", note)   # 前导水印字+换行
    n = n.replace("\n", "")                                    # 单元格内折行
    return n.strip() or None


def _resolve_cq(name: str) -> tuple[dict, str]:
    """重庆校名解析(容错: 水印前缀 + 中外合作后缀)。

    返回 (resolve info, 展示校名)。依次试: 原名 -> 剥末尾(中外合作) -> 去前导水印字(1-3)
    -> 去前导水印字+剥中外合作。展示校名: 水印被剥则用干净名; 中外合作保留全称。
    """
    info = resolve_school(name)
    if info["match_type"] != "none":
        return info, name
    # 剥末尾(中外合作) -> 用本部国标码, 校名保留全称
    core = _ZHONGWAI.sub("", name)
    if core != name:
        info = resolve_school(core)
        if info["match_type"] != "none":
            return info, name
    # 去前导水印字(重/庆/教/育…), 逐字去最多3字
    for n in (1, 2, 3):
        if len(name) - n < 2:
            break
        cand = name[n:]
        info = resolve_school(cand)
        if info["match_type"] != "none":
            return info, cand
        core2 = _ZHONGWAI.sub("", cand)
        if core2 != cand:
            info = resolve_school(core2)
            if info["match_type"] != "none":
                return info, cand
    return resolve_school(name), name      # none

# 标题里这些词的 PDF 不收
_EXCLUDE = ("征集", "艺术", "体育", "提前", "公安", "特殊", "预科", "定向",
            "中职", "保送", "降分")


def _get_html(url: str, retries: int = 3) -> str:
    import time
    last = None
    for _ in range(retries):
        try:
            r = requests.get(url, timeout=30, headers=UA)
            r.raise_for_status()
            return r.content.decode("utf-8", "replace")      # 站点 utf-8
        except Exception as e:
            last = e
            time.sleep(0.8)
    raise last


class Crawler(BaseCrawler):
    name = "chongqing"

    def __init__(self, year: int = 2026, category: str = "",
                 batch: str = "本科批", max_pages: int = 40,
                 raw_dir: str | None = None, **_ignored):
        self.year = int(year)
        self.category = category or ""        # 空 = 一次出物理+历史两科
        self.batch = batch
        self.max_pages = int(max_pages)
        bslug = batch_slug(self.batch)
        # 一份 PDF 一科, 两科共用 raw 按 (年, 层次) 存
        self.raw_dir = raw_dir or os.path.join(
            "raw", "chongqing", f"{self.year}_{bslug}")

    # ---------- 1. 列表页 -> 目标 PDF(物理+历史各一份) ----------
    def _iter_pdf_links(self):
        for page in range(1, self.max_pages + 1):
            url = LIST_P1 if page == 1 else LIST_PN.format(n=page - 1)
            try:
                html = _get_html(url)
            except Exception:
                continue
            for href, txt in LINK_RE.findall(html):
                if not href.lower().endswith(".pdf"):
                    continue
                title = re.sub(r"<[^>]+>", "", txt).strip()
                if title:
                    yield title, urljoin(url, href)

    def _match_pdf(self, title: str) -> str | None:
        """匹配则返回科类(物理类/历史类), 否则 None。"""
        if f"{self.year}年" not in title:
            return None
        if "信息表" not in title or "平行志愿" not in title:
            return None
        if any(x in title for x in _EXCLUDE):
            return None
        want = "专科" if "专科" in self.batch else "本科"
        if want == "本科":
            if "本科批" not in title:          # 排除 本科提前批/艺术本科批/体育本科批
                return None
        else:
            if "专科批" not in title:          # 排除 艺术专科批/体育专科批(已被 _EXCLUDE)
                return None
        if "物理" in title:
            return "物理类"
        if "历史" in title:
            return "历史类"
        return None

    def find_pdfs(self) -> list[tuple[str, str, str]]:
        """返回 [(科类, 标题, url)] -- 物理+历史两份。"""
        out: dict[str, tuple[str, str]] = {}
        for title, href in self._iter_pdf_links():
            cat = self._match_pdf(title)
            if cat and cat not in out:
                out[cat] = (title, href)
            if len(out) == 2:
                break
        return [(c, t, u) for c, (t, u) in out.items()]

    # ---------- 2. 下载 PDF ----------
    def download_pdf(self, pdf_url: str, cat: str) -> str:
        slug = {"物理类": "physics", "历史类": "history"}.get(cat, cat)
        path = os.path.join(self.raw_dir, f"{slug}.pdf")
        if os.path.exists(path) and os.path.getsize(path) > 0:
            return path
        os.makedirs(self.raw_dir, exist_ok=True)
        r = requests.get(pdf_url, timeout=180, headers=UA)
        with open(path, "wb") as f:
            f.write(r.content)
        return path

    # ---------- 3. PDF -> 行 ----------
    def parse_pdf(self, path: str) -> list[list]:
        import fitz
        rows: list[list] = []
        with fitz.open(path) as doc:
            for pg in doc:
                for tab in pg.find_tables().tables:
                    rows.extend(tab.extract())
        return rows

    # ---------- 4. 行 -> Record ----------
    def rows_to_records(self, rows: list[list], cat: str) -> list[Record]:
        set_year(self.year)
        records: list[Record] = []
        for r in rows:
            if len(r) < 5:
                continue
            code = str(r[0]).strip() if r[0] is not None else ""
            if not _CODE_RE.fullmatch(code):     # 跳过表头/续行/说明(非4-5位代号)
                continue
            name = clean_school_name(str(r[1]).strip() if r[1] is not None else "")
            if not name or len(name) < 2:
                continue
            name = _strip_remark_suffix(name)   # 剥校名末尾备注型括号, 保留地名/校区
            mg = str(r[2]).strip() if r[2] is not None else ""
            mg = re.sub(r"[^A-Za-z0-9]", "", mg)   # 去水印(市\n等), 只留字母数字专业代号
            major_name = _clean_note(str(r[3]).strip() if r[3] is not None else "")
            # 分数列去水印污染: PDF 页眉"试/教育/重庆市考试院"等汉字渗入分数列
            # (如 "试\n430"), to_int 失败丢行; 去非数字字符还原(同广东)。
            # 去完仍空 = 真空缺额(无出档), 保留 min_score=null(同福建/广东/湖南口径)。
            score = to_int(re.sub(r"\D", "", str(r[4]) if r[4] is not None else ""))
            if score is not None and not (100 <= score <= 800):
                continue   # 非法分数(解析残余)跳过; None 是缺额, 保留

            info, disp_name = _resolve_cq(name)
            if info["match_type"] == "none":
                records.append(Record(
                    school_code=ensure_code(name),
                    school_name=name, school_province="",
                    year=self.year, province="重庆", category=cat,
                    batch=self.batch or "本科批",
                    min_score=score, min_rank=None,
                    tags=infer_tags(name), major_group=mg or None,
                    note=major_name, origin="unrepaired", fixes=[],
                ))
                continue
            origin, fixes = "pdf", []
            if info["match_type"] in ("fuzzy", "branch", "fixed"):
                origin = "cleaned"
                fixes.append(f"school_name:{info['match_type']}")
            if disp_name != name:                 # 剥了水印/中外合作才命中
                origin = "cleaned"
                fixes.append("school_name:watermark_or_zhongwai")
            records.append(Record(
                school_code=ensure_code(disp_name, info["code"]),
                school_name=info["matched"] or disp_name,
                school_province=info["province"],
                year=self.year, province="重庆", category=cat,
                batch=self.batch or "本科批",
                min_score=score, min_rank=None,
                tags=info["tags"], major_group=mg or None,
                note=major_name, origin=origin, fixes=fixes,
            ))

        # 去重: 同(国标码, 科类, 专业代号)只留一条(科类进键)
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
        pdfs = self.find_pdfs()
        if not pdfs:
            raise SystemExit(
                f"[chongqing] 列表页未找到 {self.year} 年 {self.batch} 平行志愿 PDF。"
                f"可调大 --max-pages。")
        all_records: list[Record] = []
        meta = []
        for cat, title, url in pdfs:
            if self.category and cat != self.category:
                continue
            print(f"[chongqing] PDF[{cat}]: {title}\n  {url}")
            pdf_path = self.download_pdf(url, cat)
            rows = self.parse_pdf(pdf_path)
            recs = self.rows_to_records(rows, cat)
            print(f"[chongqing] [{cat}] {len(rows)} 行 -> {len(recs)} 条 Record")
            all_records.extend(recs)
            meta.append({"category": cat, "title": title, "url": url,
                         "rows": len(rows), "records": len(recs)})
        from collections import Counter
        cc = Counter(r.category for r in all_records)
        print(f"[chongqing] 合计 {len(all_records)} 条 Record ({dict(cc)})")
        save_source_meta({
            "province": "重庆", "year": self.year,
            "category": self.category or "物理类+历史类",
            "batch": self.batch, "pdfs": meta,
            "record_count": len(all_records), "per_category": dict(cc),
            "source": "重庆招考信息网 https://www.cqzk.com.cn/PTGK/PTGK_news/",
            "form": "文本型 PDF; 按专业投档; 本地院校码->国标码; 无位次; 物理/历史各一份",
        }, os.path.join(self.raw_dir, "source.json"))
        return all_records


# --------------------------- 命令行 ---------------------------
def _main(argv=None):
    p = argparse.ArgumentParser(prog="chongqing", description="重庆市投档线爬虫")
    p.add_argument("--year", type=int, default=2026)
    p.add_argument("--category", default="",
                   help="留空=一次出物理+历史两科; 或 物理类/历史类 单独出")
    p.add_argument("--batch", default="本科批", help="本科批 / 高职专科批")
    p.add_argument("--max-pages", type=int, default=40, help="列表页翻页上限")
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
