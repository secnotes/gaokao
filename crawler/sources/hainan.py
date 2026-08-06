"""海南省考试局(ea.hainan.gov.cn)投档线爬虫。

数据源: 「普通高考 研究生 专升本」栏目(/ywdt/ptgkyjszsb/)「YYYY年海南省普通高校招生
录取本科普通批/高职(专科)批...平行志愿院校专业组投档最低分」文章, 文章挂一个 **xls 附件**。

流程:
    1. 列表页 /ywdt/ptgkyjszsb/(第1页) / index_{N}.html(第2页起) 翻页找「平行志愿
       院校专业组投档最低分」文章(排除征集/预科/提前/专项/艺术/体育; 正式投档无"征集"字样)
    2. 文章页取 .xls 附件链接(P020260723....xls)
    3. 下载 xls(缓存 raw/hainan/<年>_<层次>/file.xls) -> xlrd 解析
    4. 行 -> Record

海南 3+3: **科类=综合**(普通批普通类, 不分文理), 按「院校专业组」投档。
xls 4 列: 院校专业组代码(6位=院校码4+组号2, 如 000103) / 院校专业组名称(如 北京大学(03)) /
投档最低分 / 科目要求(代码)。**院校码是海南本地码**(0001=北京大学, 非国标码10001),
school_code 用 resolve_school(校名) 解析出国标码; **分数为 900 分制标准分**(海南转换分,
479~879, 与他省 750 分制不同, 原样存); **无位次列**, min_rank=None。
**科目要求代码可解码**(xls 内附说明: 4物理/5化学/6生物/7政治/8历史/9地理, 000不限,
升序如45=任选一门, 降序如54=均须选考) -> major_group = "组号 选科"(同广东统一模型)。
校名可能含校区括号(华北电力大学(北京)(03)) -> 只剥末尾组号(NN), 保留校区括号。

独立运行:
    python -m crawler.sources.hainan --year 2026
通过注册表:
    python -m crawler.cli run-province hainan --kwargs year=2026 batch=本科普通批
"""

from __future__ import annotations

import argparse
import os
import re
from urllib.parse import urljoin

import requests

from ..base import BaseCrawler, Record, to_int
from ..constants import batch_slug
from ..normalizer import (resolve_school, ensure_code, set_year,
                          clean_school_name, infer_tags)
from ..utils.io import save_source_meta

PROVINCE = "hainan"

LIST_P1 = "https://ea.hainan.gov.cn/ywdt/ptgkyjszsb/"
LIST_PN = "https://ea.hainan.gov.cn/ywdt/ptgkyjszsb/index_{n}.html"
UA = {"User-Agent": "Mozilla/5.0"}

LINK_RE = re.compile(r'<a[^>]*href=["\']([^"\']+)["\'][^>]*>(.*?)</a>', re.S)
_GRP_PAREN = re.compile(r"[（(]\d{2}[)）]$")           # 末尾组号括号 (03)
_CODE_RE = re.compile(r"^\d{6}$")                      # 6位院校专业组代码

# 科目要求代码 -> 科目(海南 3+3: 4物理/5化学/6生物/7政治/8历史/9地理)
_SUBJ = {"4": "物理", "5": "化学", "6": "生物",
         "7": "政治", "8": "历史", "9": "地理"}


def decode_subject_req(code: str) -> str:
    """海南科目要求代码 -> 可读选科。

    000=不限; 单数字=该科目; 升序(45)=任选一门; 降序(54)=均须选考。
    """
    code = (code or "").strip()
    if not code or code == "000":
        return "不限"
    if not code.isdigit() or any(d not in _SUBJ for d in code):
        return ""                                  # 未知代码, 留空
    digits = list(code)
    if len(digits) == 1:
        return _SUBJ[digits[0]]
    asc = digits == sorted(digits)
    desc = digits == sorted(digits, reverse=True)
    subjects = [_SUBJ[d] for d in sorted(digits)]  # 规范顺序: 按数字升序
    if asc:
        return "或".join(subjects)                 # 任选一门
    if desc:
        return "".join(subjects)                   # 均须选考
    return "".join(subjects)                       # 混合(罕见), 拼接


def _get_html(url: str, retries: int = 3) -> str:
    """带重试的 GET(站点偶发限流); 返回 utf-8 解码文本。"""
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
    name = "hainan"

    def __init__(self, year: int = 2026, batch: str = "本科普通批",
                 max_pages: int = 25, raw_dir: str | None = None, **_ignored):
        self.year = int(year)
        self.batch = batch
        self.max_pages = int(max_pages)
        bslug = batch_slug(self.batch)
        self.raw_dir = raw_dir or os.path.join(
            "raw", "hainan", f"{self.year}_{bslug}")

    # ---------- 1. 列表页 -> 目标文章 ----------
    def _iter_articles(self):
        # 分页: 第1页 index.html, 第N页 index_{N-1}.html (CMS createPageHTML)
        for page in range(1, self.max_pages + 1):
            url = LIST_P1 if page == 1 else LIST_PN.format(n=page - 1)
            try:
                html = _get_html(url)
            except Exception:
                continue
            for href, txt in LINK_RE.findall(html):
                if not re.search(r"t\d+_\d+\.html$", href):
                    continue
                title = re.sub(r"<[^>]+>", "", txt).strip().lstrip("•").strip()
                if title:
                    yield title, urljoin(url, href)

    def _match_article(self, title: str) -> bool:
        if f"{self.year}年" not in title:
            return False
        # 2026 标题用"投档最低分", 2024/2025 用"投档分数线" -> 统一匹配"平行志愿+院校专业组+投档"
        if not ("平行志愿" in title and "院校专业组" in title and "投档" in title):
            return False
        if any(x in title for x in ("征集", "预科", "提前", "专项",
                                     "艺术", "体育", "控制分数线",
                                     "公告", "分布表", "填报")):
            return False
        want = "专科" if "专科" in self.batch else "本科"
        if want == "本科" and "本科普通批" not in title:
            return False
        if want == "专科" and ("高职" not in title or "专科" not in title):
            return False
        return True

    def find_article(self) -> tuple[str, str] | None:
        for title, href in self._iter_articles():
            if self._match_article(title):
                return title, href
        return None

    # ---------- 2. 文章页 -> xls 附件(2026) 或内嵌表格(2024/2025) ----------
    def extract_xls_url(self, article_url: str, html: str) -> str | None:
        """2026 文章挂 .xls 附件; 2024/2025 无附件(内嵌表格)。返回 xls 绝对 URL 或 None。"""
        for href, _txt in LINK_RE.findall(html):
            if href.lower().split("?")[0].endswith(".xls"):
                return urljoin(article_url, href)
        m = re.search(r'href=["\']([^"\']+\.xls)["\']', html, re.I)
        return urljoin(article_url, m.group(1)) if m else None

    def parse_table_html(self, html: str) -> list[list]:
        """2024/2025 文章内嵌 <table>(数据表) -> 行列表。

        靠解析后的单元格文本识别数据表(部分页面表头"院校专业组代码"是 HTML 实体编码,
        raw 字面量里不存在, 故不能 in tbl 判断)。
        """
        import html as _h
        rows: list[list] = []
        for tbl in re.findall(r"<table.*?</table>", html, re.S | re.I):
            tbl_rows: list[list] = []
            for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", tbl, re.S | re.I):
                cells = [_h.unescape(re.sub(r"<[^>]+>", "", c)).strip()
                         for c in re.findall(r"<t[hd][^>]*>(.*?)</t[hd]",
                                             tr, re.S | re.I)]
                if cells:
                    tbl_rows.append(cells)
            if any("院校专业组代码" in re.sub(r"\s+", "", c)
                   for r in tbl_rows for c in r):
                rows = tbl_rows
                break
        return rows

    # ---------- 3. 下载 xls ----------
    def download_xls(self, xls_url: str) -> str:
        os.makedirs(self.raw_dir, exist_ok=True)
        path = os.path.join(self.raw_dir, "file.xls")
        if os.path.exists(path) and os.path.getsize(path) > 0:
            return path
        r = requests.get(xls_url, timeout=180, headers=UA)
        with open(path, "wb") as f:
            f.write(r.content)
        return path

    # ---------- 4. xls -> 行 ----------
    def parse_xls(self, path: str) -> list[list]:
        import xlrd
        wb = xlrd.open_workbook(path)
        sh = wb.sheet_by_index(0)
        rows = [[sh.cell_value(i, j) for j in range(sh.ncols)]
                for i in range(sh.nrows)]
        return rows

    # ---------- 5. 行 -> Record(格式无关: xls/表格两种列顺序均可) ----------
    def rows_to_records(self, rows: list[list]) -> list[Record]:
        set_year(self.year)
        def _norm(c):
            return re.sub(r"\s+", "", str(c))
        # 表头行: 含"院校专业组代码" + 某列含"投档"(兼容"投档最低分"2026/"投档线"2024)
        hdr_idx = next((i for i, r in enumerate(rows)
                        if any("院校专业组代码" in _norm(c) for c in r)
                        and any("投档" in _norm(c) for c in r)), None)
        if hdr_idx is None:
            print("[hainan] 未找到表头行(院校专业组代码/投档)")
            return []
        hdr = [_norm(c) for c in rows[hdr_idx]]
        # 按列名映射(两种列顺序均适用): code/name/score/subj
        col: dict[str, int] = {}
        for i, name in enumerate(hdr):
            if "院校专业组代码" in name:
                col["code"] = i
            elif "院校专业组名称" in name:
                col["name"] = i
            elif "科目要求" in name:
                col["subj"] = i
            elif "投档" in name:            # 投档最低分 / 投档线
                col["score"] = i
        if not all(k in col for k in ("code", "name", "score")):
            print(f"[hainan] 表头缺列: {hdr}")
            return []

        def g(r, key):
            i = col.get(key)
            return str(r[i]).strip() if i is not None and i < len(r) else ""

        records: list[Record] = []
        for r in rows[hdr_idx + 1:]:
            code = g(r, "code")
            if not _CODE_RE.fullmatch(code):          # 跳过说明/空行(非6位代码)
                continue
            name_full = g(r, "name")
            score = to_int(g(r, "score"))
            if score is None:                          # 无出档, 跳过
                continue
            subj_code = g(r, "subj")
            # 组号 = 代码末2位; 校名 = 剥末尾(NN)括号(保留校区括号)
            mg_num = code[-2:]
            school_name = _GRP_PAREN.sub("", name_full).strip() or name_full
            school_name = clean_school_name(school_name)
            subj = decode_subject_req(subj_code)
            major_group = f"{mg_num} {subj}".strip() if subj else mg_num

            info = resolve_school(school_name)
            if info["match_type"] == "none":
                records.append(Record(
                    school_code=ensure_code(school_name),
                    school_name=school_name, school_province="",
                    year=self.year, province="海南", category="综合",
                    batch=self.batch or "本科普通批",
                    min_score=score, min_rank=None,
                    tags=infer_tags(school_name), major_group=major_group,
                    note=None, origin="unrepaired", fixes=[],
                ))
                continue
            origin, fixes = "xls", []
            if info["match_type"] in ("fuzzy", "branch", "fixed"):
                origin = "cleaned"
                fixes.append(f"school_name:{info['match_type']}")
            records.append(Record(
                school_code=ensure_code(info["matched"] or school_name,
                                        info["code"]),
                school_name=info["matched"] or school_name,
                school_province=info["province"],
                year=self.year, province="海南", category="综合",
                batch=self.batch or "本科普通批",
                min_score=score, min_rank=None,
                tags=info["tags"], major_group=major_group,
                note=None, origin=origin, fixes=fixes,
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
                f"[hainan] 列表页未找到 {self.year} 年 {self.batch} 平行投档文章。"
                f"可调大 --max-pages。")
        title, url = art
        print(f"[hainan] 文章: {title}\n  {url}")
        os.makedirs(self.raw_dir, exist_ok=True)
        art_html_path = os.path.join(self.raw_dir, "article.html")
        if os.path.exists(art_html_path) and os.path.getsize(art_html_path) > 0:
            with open(art_html_path, encoding="utf-8") as f:
                html = f.read()
        else:
            html = _get_html(url)
            with open(art_html_path, "w", encoding="utf-8") as f:
                f.write(html)
        # 2026: .xls 附件; 2024/2025: 内嵌 HTML 表格
        xls_url = self.extract_xls_url(url, html)
        if xls_url:
            print(f"[hainan] xls: {xls_url}")
            xls_path = self.download_xls(xls_url)
            rows = self.parse_xls(xls_path)
            form = "xls 附件"
        else:
            print(f"[hainan] 无 xls 附件, 解析内嵌表格")
            rows = self.parse_table_html(html)
            form = "内嵌 HTML 表格"
        print(f"[hainan] 解析 {len(rows)} 行 ({form})")
        records = self.rows_to_records(rows)
        print(f"[hainan] 得 {len(records)} 条 Record (综合)")
        save_source_meta({
            "province": "海南", "year": self.year, "category": "综合",
            "batch": self.batch, "article": url, "title": title,
            "xls": xls_url, "form": form, "row_count": len(rows),
            "record_count": len(records),
            "source": "海南省考试局 https://ea.hainan.gov.cn/ywdt/ptgkyjszsb/",
            "form_detail": "2026=xls附件 / 2024-2025=内嵌表格; 院校本地码->国标码; 900分制标准分; 无位次; 科目要求代码解码",
        }, os.path.join(self.raw_dir, "source.json"))
        return records


# --------------------------- 命令行 ---------------------------
def _main(argv=None):
    p = argparse.ArgumentParser(prog="hainan", description="海南省投档线爬虫")
    p.add_argument("--year", type=int, default=2026)
    p.add_argument("--batch", default="本科普通批", help="本科普通批 / 高职专科批")
    p.add_argument("--max-pages", type=int, default=25, help="列表页翻页上限")
    p.add_argument("--raw-dir", default=None)
    p.add_argument("--data-dir", default="data")
    args = p.parse_args(argv)

    c = Crawler(year=args.year, batch=args.batch,
                max_pages=args.max_pages, raw_dir=args.raw_dir)
    records = c.fetch()
    from ..pipeline import write_dataset
    write_dataset(records, args.data_dir)


if __name__ == "__main__":
    _main()
