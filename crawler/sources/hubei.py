"""湖北省投档线爬虫(草料二维码 PDF 合集)。

数据源: 草料二维码"普通类投档线合集" https://qr71.cn/oxtvgJ/q7S8cJM
    含 2024-2026 湖北本科/专科平行志愿投档线 PDF。
流程:
    1. 从草料 markdown(?format=md) 获取 PDF 列表
    2. 按年份/科类/批次匹配 PDF
    3. 下载到 raw/hubei/<年>_<科类>_<层次>/file.pdf (缓存)
    4. pdfplumber 解析表格 -> 行
    5. 行 -> Record(校名从"院校专业组名称"提取, 专业组代号后2位, 无位次)

独立运行:
    python -m crawler.sources.hubei --year 2026 --category 历史类
通过注册表:
    python -m crawler.cli run-province hubei --kwargs year=2026 category=历史类
"""

from __future__ import annotations

import argparse
import os
import re

from ..base import BaseCrawler, Record, to_int
from ..constants import CATEGORY_SLUG, batch_slug
from ..normalizer import resolve_school, ensure_code, set_year
from ..utils.io import save_source_meta

PROVINCE = "hubei"

# 草料二维码: 普通类投档线合集(2024-2026 湖北 PDF)
CLEWM_URL = "https://qr71.cn/oxtvgJ/q7S8cJM?format=md"
# 湖北省教育厅"招生资料-招生服务"列表(草料未及时更新时的官方兜底源)
OFFICIAL_LIST_URL = ("http://jyt.hubei.gov.cn/bmdt/ztzl/gxzs/"
                     "zszy/zsfw/index.shtml")

CATEGORY_KW = {
    "历史类": "首选历史",
    "物理类": "首选物理",
}

# 院校专业组名称 -> 校名(去尾部"第NN组")
_GROUP_SUFFIX = re.compile(r"第\d+组$")
# 院校专业组代号(A00104) -> 专业组号(后2位)
_CODE_RE = re.compile(r"^[A-Z]\d{4,}$")


def _school_name(full: str) -> str:
    """北京大学第04组 -> 北京大学; 清洗 PDF 页眉/边框污染(页眉单字+换行)"""
    s = (full or "").strip()
    if "\n" in s:
        lines = [ln.strip() for ln in s.split("\n") if ln.strip()]
        s = lines[-1] if lines else s
    s = _GROUP_SUFFIX.sub("", s).strip()
    s = re.sub(r"^[【】（）()\[\]]+", "", s)
    return s.strip()


def _major_group(code: str) -> str:
    """A00104 -> 04"""
    return code[-2:]


SUBJECT_ABBR = {"化": "化学", "生": "生物", "地": "地理", "政": "思想政治",
                "史": "历史", "物": "物理", "技": "技术"}


def _clean_subject(s: str) -> str:
    s = (s or "").replace("\n", "").strip()
    return re.sub(r"^[北省厅\d]+", "", s)


def _expand_subject(s: str) -> str:
    if not s or s == "不限":
        return s
    parts = []
    for abbr, full in SUBJECT_ABBR.items():
        if abbr in s:
            parts.append(full)
            s = s.replace(abbr, "")
    return "+".join(parts) if parts else s


class Crawler(BaseCrawler):
    name = "hubei"

    def __init__(self, year: int = 2026, category: str = "历史类",
                 batch: str = "本科普通批", raw_dir: str | None = None, **_ignored):
        self.year = int(year)
        self.category = category
        self.batch = batch
        slug = CATEGORY_SLUG.get(category, "other")
        bslug = batch_slug(batch)
        self.raw_dir = raw_dir or os.path.join("raw", "hubei", f"{self.year}_{slug}_{bslug}")

    # ---------- 1. 草料 markdown -> PDF URL ----------
    def _match_pdf_from_md(self, md: str) -> str | None:
        """从草料 markdown 匹配 PDF URL。
        md 格式: 文件:[湖北省<year>年<batch>（首选<cat>）平行志愿投档...pdf](URL)
        """
        cat_kw = CATEGORY_KW.get(self.category, "")
        year_str = str(self.year)
        batch_kw = "高职高专" if ("专科" in self.batch or "高职" in self.batch) else "本科普通批"
        for title, url in re.findall(r'文件:\[([^\]]+\.pdf)\]\(([^)]+)\)', md):
            if (year_str in title and cat_kw in title and batch_kw in title
                    and "平行志愿" in title
                    and "征集" not in title and "提前" not in title
                    and "单设" not in title):
                return url
        return None

    def _match_title(self, title: str) -> bool:
        """公告标题是否命中(年份/科类/批次/平行志愿, 排除征集/提前/单设)。"""
        cat_kw = CATEGORY_KW.get(self.category, "")
        batch_kw = "高职高专" if ("专科" in self.batch or "高职" in self.batch) else "本科普通批"
        return (str(self.year) in title and cat_kw in title and batch_kw in title
                and "平行志愿" in title
                and "征集" not in title and "提前" not in title
                and "单设" not in title)

    def _match_pdf_from_official(self) -> str | None:
        """湖北省教育厅"招生服务"列表 -> 公告页 -> PDF 附件 URL。

        草料合集由维护者手工更新, 专科普通批等文件可能滞后(2026 年滞后 12+ 天),
        官网当天即挂公告; 草料未收录时走这里。技能高考/艺术/体育类公告标题不含
        "首选物理/历史", 天然被科类关键词排除。
        """
        import requests
        from urllib.parse import urljoin
        hdr = {"User-Agent": "Mozilla/5.0"}
        r = requests.get(OFFICIAL_LIST_URL, timeout=30, headers=hdr)
        r.encoding = r.apparent_encoding or "utf-8"
        for href, title in re.findall(
                r'<a[^>]+href="([^"]+)"[^>]*>([^<]*投档[^<]*)</a>', r.text):
            if not self._match_title(title.strip()):
                continue
            art = requests.get(urljoin(OFFICIAL_LIST_URL, href),
                               timeout=30, headers=hdr)
            art.encoding = art.apparent_encoding or "utf-8"
            m = re.search(r'href="([^"]+\.pdf)"', art.text, re.I)
            if m:
                return urljoin(art.url, m.group(1))
        return None

    # ---------- 2. 下载 PDF ----------
    def download_pdf(self, pdf_url: str) -> str:
        import requests
        path = os.path.join(self.raw_dir, "file.pdf")
        os.makedirs(self.raw_dir, exist_ok=True)
        if os.path.exists(path) and os.path.getsize(path) > 0:
            return path
        r = requests.get(pdf_url, timeout=120, headers={"User-Agent": "Mozilla/5.0"})
        with open(path, "wb") as f:
            f.write(r.content)
        return path

    # ---------- 3. PDF -> 行 ----------
    def parse_pdf(self, pdf_path: str) -> list[list]:
        import pdfplumber
        set_year(self.year)
        rows: list[list] = []
        with pdfplumber.open(pdf_path) as pdf:
            for page in pdf.pages:
                for table in page.extract_tables():
                    rows.extend(table)
        return rows

    # ---------- 4. 行 -> Record ----------
    def _is_header(self, row) -> bool:
        j = "".join(str(c or "") for c in row)
        return "院校专业组" in j

    def rows_to_records(self, rows: list[list]) -> list[Record]:
        """二维行 -> Record(校名从名称提取, 专业组代号后2位, 无位次)。"""
        records: list[Record] = []
        for r in rows:
            if not r or self._is_header(r):
                continue
            code = (r[0] or "").strip() if len(r) > 0 else ""
            full = (r[1] or "").strip() if len(r) > 1 else ""
            if not code or not _CODE_RE.match(code) or not full:
                continue
            score = to_int(r[3]) if len(r) > 3 else None
            # 投档最低分为空 = 无出档考生(缺额, 未投出)。保留记录, min_score=null,
            # 前端显示 "-"(同福建/广东/湖南/广西/贵州/山西/河北/北京口径)。
            # (湖北 PDF 空=真空字符串, 非水印污染)
            if score is not None and not (150 <= score <= 800):
                continue   # 非法分数(解析残余)跳过; None 是缺额, 保留
            name = _school_name(full)
            group = _major_group(code)
            subject = _expand_subject(_clean_subject(r[2] if len(r) > 2 else ""))
            note_extra = (r[11] or "").strip() if len(r) > 11 else ""
            note_extra = note_extra.replace("】", "").replace("【", "").strip()
            major_group = f"{group} {subject}" if subject else group
            note = note_extra or None

            info = resolve_school(name)
            if info["match_type"] == "fuzzy":
                from ..normalizer import name_slug
                records.append(Record(
                    school_code=name_slug(name), school_name=name, school_province="",
                    year=self.year, province="湖北", category=self.category,
                    batch=self.batch or "本科普通批",
                    min_score=score, min_rank=None, tags=[],
                    major_group=major_group or None, note=note,
                    origin="unrepaired", fixes=["school_name:fuzzy_misfire"],
                ))
                continue
            origin, fixes = "pdf", []
            if info["match_type"] in ("fixed", "branch"):
                origin = "cleaned"; fixes.append(f"school_name:{info['match_type']}")
            records.append(Record(
                school_code=ensure_code(info["matched"] or name, info["code"]),
                school_name=info["matched"] or name,
                school_province=info["province"],
                year=self.year, province="湖北", category=self.category,
                batch=self.batch or "本科普通批",
                min_score=score, min_rank=None,
                tags=info["tags"], major_group=major_group or None,
                note=note, origin=origin, fixes=fixes,
            ))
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
        import requests
        pdf_url = None
        try:
            r = requests.get(CLEWM_URL, timeout=30, headers={"User-Agent": "Mozilla/5.0"})
            pdf_url = self._match_pdf_from_md(r.text)
        except requests.RequestException as e:
            print(f"[hubei] 草料访问失败({e}), 改用教育厅官网")
        if not pdf_url:
            print("[hubei] 草料未收录该文件, 改用教育厅官网匹配")
            pdf_url = self._match_pdf_from_official()
        if not pdf_url:
            # 缓存兜底: 草料/官网都未匹配(如 2024 专科官方发图片, 早期用 bendibao
            # PDF 补的), 若本地已有缓存 file.pdf, 直接复用重解析(支持口径升级重跑)
            cache = os.path.join(self.raw_dir, "file.pdf")
            if os.path.exists(cache) and os.path.getsize(cache) > 0:
                print(f"[hubei] 草料/官网未匹配, 复用缓存 {cache}")
                pdf_url = "(cached) " + cache
                pdf_path = cache
            else:
                raise SystemExit(
                    f"[hubei] 草料与教育厅官网均未匹配到 {self.year} 年 {self.category} {self.batch} PDF"
                )
        else:
            print(f"[hubei] PDF: {pdf_url}")
            pdf_path = self.download_pdf(pdf_url)
        print(f"[hubei] 下载: {pdf_path}")
        rows = self.parse_pdf(pdf_path)
        print(f"[hubei] PDF 解析 {len(rows)} 行")
        save_source_meta({
            "province": "湖北", "year": self.year, "category": self.category,
            "batch": self.batch, "pdf": pdf_url, "row_count": len(rows),
        }, os.path.join(self.raw_dir, "source.json"))
        records = self.rows_to_records(rows)
        print(f"[hubei] 解析得到 {len(records)} 条 Record")
        return records


# --------------------------- 命令行(独立运行) ---------------------------
def _main(argv=None):
    p = argparse.ArgumentParser(prog="hubei", description="湖北省投档线爬虫")
    p.add_argument("--year", type=int, default=2026)
    p.add_argument("--category", default="历史类", choices=list(CATEGORY_KW))
    p.add_argument("--batch", default="本科普通批")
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
