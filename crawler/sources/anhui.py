"""安徽省教育招生考试院(ahzsks.cn)投档线爬虫。

发布形态: 文章正文里直接内嵌"投档线表"的**图片**, 需 OCR 还原。
流程:
    1. 列表页 search2.jsp?c=97&pn=N (gb2312) 解析文章标题/链接
    2. 按年份/科类/批次 匹配到目标文章(普通本科批·物理/历史科目组合)
    3. 文章页提取 /pic/image/.../*.jpg 图片
    4. 下载到 raw/anhui/<年>_<科类>/img/ (带缓存)
    5. OCR -> 行; 清洗跨页重复表头; 存 table.csv
    6. 解析为 Record(国标码由 schools.csv 补全, 缺则用校名 slug)

独立运行:
    python -m crawler.sources.anhui --year 2026 --category 物理类
    python -m crawler.sources.anhui --list                 # 仅列出可匹配的文章
通过注册表:
    python -m crawler.cli run-province anhui --year 2026 --category 物理类
"""

from __future__ import annotations

import argparse
import os
import re
import sys

from ..base import BaseCrawler, Record, to_int
from ..constants import CATEGORY_SLUG
from ..normalizer import (resolve_school, ensure_code,
                          rebuild_major_group, split_major_group, fix_category, set_year)
from ..utils.http import Site
from ..utils.ocr import make_backend
from ..utils.table_parse import clean_rows
from ..utils.io import save_table_csv, save_source_meta, img_path

PROVINCE = "anhui"

SITE = "https://www.ahzsks.cn"
LIST_URL = "https://www.ahzsks.cn/search2.jsp?c=97&pn={page}"
ENCODING = "gb18030"
IMG_RE = re.compile(r"/pic/image/[\w/]+\.[A-Za-z]{3,4}")

# 科类中文名 -> 标题里出现的关键词
CATEGORY_KW = {
    "物理类": "物理",
    "历史类": "历史",
    "理科": "理科",
    "文科": "文科",
}

# 普通本科批 主表: 标题须全部包含 INCLUDE, 且不含任一 EXCLUDE
BATCH_INCLUDE = ["普通本科批"]   # 2024 标题"投档分数", 2025/2026"投档最低分", 统一只要求"普通本科批"
BATCH_EXCLUDE = ["专项", "征集", "提前", "艺术", "体育", "定向"]   # 不含"专科"(专科批要匹配)

# 安徽表列(用于: 给 LLM 后端当输出 schema, 不依赖 OCR/模型 给的表头, 避免列名幻觉)。
# 实际取值不按固定列号, 由 _align_row_cells 按内容对齐(2026 专科批少"投档人数"列):
#   院校代号 | 院校名称 | 科类 | 院校专业组 | [投档人数] | 投档最低分 | 投档最低分名次
COLUMNS = ["院校代号", "院校名称", "科类", "院校专业组", "投档人数", "投档最低分", "投档最低分名次"]
# 院校代号(本省)正则, 用于过滤标题/合并等脏行
LOCAL_CODE_RE = re.compile(r"^\d{3,5}$")

LINK_RE = re.compile(r'<a[^>]*href=["\']([^"\']+)["\'][^>]*>(.*?)</a>', re.S)
DATE_RE = re.compile(r"(\d{4}-\d{2}-\d{2})\s*$")


CATEGORY_ALLOWED = ["物理科目组合", "历史科目组合", "物理类", "历史类", "理科", "文科", "综合"]

_MG_CLEAN_RE = re.compile(r"^\d{3}专业组（[^（）]*）$|^\d{3}专业组$")

# 科类列的 OCR 变体(本科布局 col2=科类, 专科布局 col2=校名; 按内容区分)。
# 前缀形式: "物理科目组合1002专业组化学）"是科类+专业组合并进一个单元格,
# 校名已丢失(挤进 col0), 同样不能当校名。
_CAT_VALUES = ("物理科目组合", "历史科目组合",
               "物理科自组合", "物理科组合", "历史科自组合", "历史科组合", "历史科月组合")
_CAT_PREFIXES = ("物理科", "历史科")


_GROUP_CELL_RE = re.compile(r"\d\s*专")   # 数字+专 (专业/专比组/专组… OCR 变体; 分数列不含"专")


def _is_group_cell(v: str) -> bool:
    """单元格是否为"专业组"列: 含"专业组"、纯数字、或 OCR 形近变体(专比组/0专业组…)。"""
    v = (v or "").strip()
    if not v:
        return False
    return ("专业组" in v or v.isdigit() or bool(_GROUP_CELL_RE.search(v)))


def _find_group_idx(r: list[str]) -> int | None:
    """专业组单元格列号(col3/col4)。纯数字候选仅当后面仍有数字列(否则是分数)。"""
    for i in (3, 4):
        v = r[i].strip() if len(r) > i else ""
        if not v:
            continue
        if "专业组" in v or _GROUP_CELL_RE.search(v):
            return i
        if v.isdigit() and any(to_int(c) is not None for c in r[i + 1:]):
            return i
    return None


def _align_row_cells(r: list[str]) -> tuple[str, str]:
    """一行 -> (校名, 专业组原文)。在候选列里按内容特征取第一个命中:

    - 校名 = col1/col2 里第一个 非科类/非纯数字/长度>=4 的文本
    - 专业组 = col3/col4 里第一个 专业组单元格(见 _find_group_idx)

    背景: 2026 起专科批表比本科批少"投档人数"列(6 列), 而 Umi 列聚类固定
    按 7 列切, 校名会落在 col1(本科布局) 或 col2(专科布局), 专业组相应落在
    col3/col4, 且逐行抖动(不同图片聚类边界不同)。按内容对齐, 不写死列号。
    """
    name = ""
    for i in (1, 2):
        v = r[i].strip() if len(r) > i else ""
        if (v and v not in _CAT_VALUES and not v.isdigit() and len(v) >= 4
                and not v.startswith(_CAT_PREFIXES)):
            name = v
            break
    gi = _find_group_idx(r)
    group = r[gi].strip() if gi is not None else ""
    return name, group


def _scan_score_rank(r: list[str]) -> tuple:
    """从「专业组」单元格起按内容扫描 (分数, 名次)。

    分数/名次列同样抖动(历史类出现过 分数@4|空@5|名次@6 与 分数@5|名次@6 两种
    行形), 固定列号必丢其一。规则: 找到专业组单元格(col3/col4)后, 取其后所有
    整数, 按个数定含义:
      3 个 → (投档人数, 分数, 名次)   本科批布局
      2 个 → (4,5)位且第二个≤800 是 (人数,分数)(本科批名次缺); 否则 (分数, 名次)
      1 个 → col≥5 为分数, 否则视为人数(不可靠) 返回 None
    """
    gi = _find_group_idx(r)
    if gi is None:
        nums = [(i, to_int(c)) for i, c in enumerate(r)
                if i >= 4 and to_int(c) is not None]
    else:
        nums = [(i, to_int(c)) for i, c in enumerate(r)
                if i > gi and to_int(c) is not None]
    if not nums:
        return None, None
    if len(nums) >= 3:
        score, rank = nums[1][1], nums[2][1]
    elif len(nums) == 2:
        if nums[0][0] == 4 and nums[1][0] == 5 and nums[1][1] <= 800:
            score, rank = nums[1][1], None      # (人数@4, 分数@5), 名次缺失(本科批)
        else:
            score, rank = nums[0][1], nums[1][1]   # (分数, 名次); 名次>800 与上分支区分
    else:
        i, v = nums[0]
        score, rank = (v, None) if i >= 5 else (None, None)
    if score is not None and not (100 <= score <= 800):
        return None, None   # 人数/名次被误认成分数, 宁缺勿错(专科线也有 200, 不会误伤)
    return score, rank


def _is_clean_major(text) -> bool:
    """专业组单元格是否已规整(无需重建): NNN专业组（选科）/ NNN专业组。"""
    return bool(_MG_CLEAN_RE.match(str(text or "").strip()))


def _dedupe_records(recs: list) -> list:
    """全局去重(替代只去连续的 _dedup_consecutive): 按 (校码, 专业组, 校名) 唯一,
    保留信息最完整(有位次)的一条。解决切块重叠区的非连续重复。

    key 含 school_name: 区分同国标码的多招生单位(本部/校区/分校), 它们专业组
    编号会重复(如山东大学 003 vs 山东大学威海分校 003), 不加 school_name 会丢后者。"""
    best: dict = {}
    for r in recs:
        key = (r.school_code, r.major_group or "", r.school_name)
        cur = best.get(key)
        if cur is None or (r.min_rank and not cur.min_rank):
            best[key] = r
    return list(best.values())


def _record_from_llm(d: dict, year: int, category: str, batch: str):
    """LLM 清洗后的 dict -> Record(origin=llm); 字段不可靠返回 None。"""
    name = str(d.get("院校名称") or d.get("name") or "").strip()
    score = d.get("投档最低分") if "投档最低分" in d else d.get("score")
    if not name or not isinstance(score, int):
        return None
    info = resolve_school(name)
    group, subj, beizhu = split_major_group(str(d.get("院校专业组") or d.get("group") or ""))
    _rank = to_int(d.get("投档最低分名次") or d.get("rank"))
    if _rank is not None and _rank > 500000:   # LLM 编造的大位次置 None(安徽位次上限~20万)
        _rank = None
    mg = f"{group} {subj}".strip() or None
    return Record(
        school_code=ensure_code(info["matched"] or name, info["code"]),
        school_name=info["matched"] or name, school_province=info["province"],
        year=year, province="安徽", category=category, batch=batch or "普通本科批",
        min_score=score, min_rank=_rank,
        tags=info["tags"], major_group=mg,
        note=beizhu or None, origin="llm", fixes=["llm"],
    )


def _record_from_row(r, year, category, batch):
    """可疑但未修复的行 -> Record(origin=unrepaired), 保留原值供人工复核。

    列对齐同 _align_row_cells + _scan_score_rank(按内容, 不写死列号)。
    """
    name, mg_raw = _align_row_cells(r)
    score, rank = _scan_score_rank(r)
    group, subj, beizhu = split_major_group(mg_raw)
    mg = f"{group} {subj}".strip() or None
    return Record(
        school_code=name or "—", school_name=name, school_province="",
        year=year, province="安徽", category=category, batch=batch or "普通本科批",
        min_score=score, min_rank=rank,
        tags=[], major_group=mg, note=beizhu or None,
        origin="unrepaired", fixes=[],
    )


class Crawler(BaseCrawler):
    name = "anhui"

    def __init__(self, year: int = 2026, category: str = "物理类",
                 batch: str = "普通本科批", ocr: str = "auto",
                 max_pages: int = 30, max_images: int = 0,   # 历史年份文章在深页(2024 在 p25)
                 scale: int = 2, raw_dir: str | None = None,
                 lang: str | None = None, base_url: str = "http://127.0.0.1:1224",
                 **_ignored):
        self.year = int(year)
        self.category = category
        self.batch = batch
        self.ocr = ocr
        self.max_pages = max_pages
        self.max_images = int(max_images)   # >0 时仅处理前 N 张图(调试/分批用)
        self.scale = int(scale)
        self.lang = lang
        self.base_url = base_url   # umi 后端地址(无头/容器部署时端口可能非 1224)
        # raw_dir 带批次后缀: 本科/专科的图与 table.csv 分开存, 避免缓存串(专科误用本科图)
        from ..constants import batch_slug
        bslug = batch_slug(self.batch)
        self.raw_dir = raw_dir or os.path.join(
            "raw", "anhui", f"{self.year}_{CATEGORY_SLUG.get(category, 'other')}_{bslug}"
        )

    # ---------- 1. 列表页 -> 文章清单 ----------
    def _site(self) -> Site:
        return Site(SITE, encoding=ENCODING, cache_dir=self.raw_dir)

    def _iter_list_links(self, site: Site):
        for page in range(1, self.max_pages + 1):
            html = site.get_html(LIST_URL.format(page=page))
            for href, txt in LINK_RE.findall(html):
                title = re.sub(r"<[^>]+>", "", txt).strip()
                if not title:
                    continue
                mdate = DATE_RE.search(title)
                if mdate:
                    title = title[: mdate.start()].strip()
                # 只保留公告栏里的文章链接(ggl/xxxx.htm)
                if re.search(r"ggl/\w+\.htm", href):
                    yield {"title": title, "url": site.abs(href),
                           "date": mdate.group(1) if mdate else ""}

    def _match(self, title: str, year: int, category: str) -> bool:
        if str(year) not in title:
            return False
        if CATEGORY_KW.get(category) not in title:
            return False
        # batch 关键词: 本科批认"普通本科批"; 专科批认"专科"(标题"普通高职（专科）批")
        if self.batch == "普通高职（专科）批":
            if "专科" not in title:
                return False
        else:
            if not all(k in title for k in BATCH_INCLUDE):
                return False
        if any(k in title for k in BATCH_EXCLUDE):
            return False
        return True

    def list_articles(self, year: int | None = None,
                      category: str | None = None) -> list[dict]:
        year = self.year if year is None else year
        category = self.category if category is None else category
        site = self._site()
        hits = [a for a in self._iter_list_links(site)
                if self._match(a["title"], year, category)]
        # 日期降序
        hits.sort(key=lambda a: a["date"], reverse=True)
        return hits

    # ---------- 2. 文章页 -> 图片 ----------
    def extract_images(self, url: str) -> list[str]:
        site = self._site()
        html = site.get_html(url)
        imgs = IMG_RE.findall(html)
        # 去重保序
        seen, out = set(), []
        for u in imgs:
            if u not in seen:
                seen.add(u)
                out.append(site.abs(u))
        return out

    # ---------- 3/4/5. 下载 + OCR + 清洗 ----------
    def ocr_images(self, image_urls: list[str],
                   start_index: int = 1) -> list[list[str]]:
        site = self._site()
        backend = make_backend(self.ocr, lang=self.lang, scale=self.scale,
                               columns=COLUMNS, base_url=self.base_url)
        urls = image_urls[:self.max_images] if self.max_images else image_urls
        all_rows: list[list[str]] = []
        for i, u in enumerate(urls, start_index):
            path = site.download(u, img_path(self.raw_dir, i))
            print(f"[anhui] OCR {i}/{len(urls)}: {os.path.basename(path)}", flush=True)
            rows = backend.image_to_rows(path)
            all_rows.extend(rows)
        return all_rows

    # ---------- 6. 行 -> Record ----------
    def _align_cells(self, r: list[str]) -> tuple[str, str]:
        """一行 -> (校名, 专业组原文); 模块级 _align_row_cells 的方法别名。"""
        return _align_row_cells(r)

    def rows_to_records(self, rows: list[list[str]]) -> list[Record]:
        """二维行 -> Record(按列类型结构化重建 + origin 溯源 + LLM 兜底 + 全局去重)。

        每条 Record 带 origin(ocr/cleaned/llm/unrepaired) + fixes(修了哪些)。
        """
        from ..utils import llm_text
        set_year(self.year)  # 按年份用对应教育部名单
        data_rows = clean_rows(rows)   # 去表头/空行 + 统一列宽

        # 预去重: 切块重叠的同(本省代号, 专业组号)保留1条, 避免 llm+unrepaired 重复
        # 代号空(OCR 漏识/列错位)不参与预去重, 交由 _dedupe 按 code+mg+name 处理, 避免误删真实数据
        seen, deduped = set(), []
        for r in data_rows:
            code = r[0].strip() if r else ""
            if not code:
                deduped.append(r)
                continue
            _, mg_raw = self._align_cells(r)
            mg_num, _ = rebuild_major_group(mg_raw)
            key = (code, mg_num)
            if key in seen:
                continue
            seen.add(key)
            deduped.append(r)
        data_rows = deduped

        direct: list[Record] = []
        suspect: list[list[str]] = []   # 校名未命中/专业组提不出 -> 进 LLM 兜底
        for r in data_rows:
            name, mg_raw = self._align_cells(r)
            score, rank_scan = _scan_score_rank(r)
            if not name or len(name) < 2:
                continue
            if name.isdigit():   # 纯数字=院校代号混入校名列(Umi 列错位/脏行), 丢弃
                continue
            if score is None:   # 脏行(含行号混入); 分数列已按内容扫描
                continue

            info = resolve_school(name)
            group, subj, beizhu = split_major_group(mg_raw)

            # 校名未命中 -> 进 LLM 兜底(校名是身份主键, 错了整条没意义)
            # 专业组提不出数字 -> 不丢, 保留(major_group=None), 标缺失
            if info["match_type"] == "none":
                suspect.append(r)
                continue

            mg = f"{group} {subj}".strip() or None
            note = beizhu or None

            origin, fixes = "ocr", []
            if info["match_type"] in ("fixed", "fuzzy", "branch"):
                origin = "cleaned"; fixes.append(f"school_name:{info['match_type']}")
            if not group:
                origin = "cleaned"; fixes.append("major_group:missing")
            elif not _is_clean_major(mg_raw):
                origin = "cleaned"; fixes.append("major_group")

            sp = ""   # 安徽表无院校所在地列, 用学校库的省份
            _rank = rank_scan
            if _rank is not None and _rank > 500000:   # OCR 列错位的大位次置 None(安徽位次上限~20万)
                _rank = None
            direct.append(Record(
                school_code=ensure_code(info["matched"] or name, info["code"]),
                school_name=info["matched"] or name,
                school_province=sp or info["province"],
                year=self.year, province="安徽", category=self.category,
                batch=self.batch or "普通本科批",
                min_score=score, min_rank=_rank,
                tags=info["tags"], major_group=mg,
                note=note, origin=origin, fixes=fixes,
            ))

        direct = _dedupe_records(direct)

        # LLM 兜底: 把可疑行分批(每批3条)交给文本模型清洗; 1:1 返回, None=未救回
        llm_fixed, unrepaired = [], []
        if suspect:
            cleaned = llm_text.clean_rows(suspect, COLUMNS) or [None] * len(suspect)
            for i, d in enumerate(cleaned):
                if d is None:
                    unrepaired.append(_record_from_row(
                        suspect[i], self.year, self.category, self.batch))
                    continue
                rec = _record_from_llm(d, self.year, self.category, self.batch)
                if rec:
                    llm_fixed.append(rec)
                else:
                    unrepaired.append(_record_from_row(
                        suspect[i], self.year, self.category, self.batch))

        out = direct + llm_fixed + unrepaired
        print(f"[anhui] 解析 {len(out)} 条: 直出/规则 {len(direct)}, "
              f"LLM {len(llm_fixed)}, 未修复 {len(unrepaired)}", flush=True)
        return out

    # ---------- 主入口 ----------
    def fetch(self) -> list[Record]:
        articles = self.list_articles()
        if not articles:
            raise SystemExit(
                f"[anhui] 未在列表页找到 {self.year} 年 {self.category} "
                f"{self.batch} 的文章。可先用 --list 查看。"
            )
        article = articles[0]
        print(f"[anhui] 选中文章: {article['title']} ({article['date']})")
        print(f"[anhui]   URL: {article['url']}")

        image_urls = self.extract_images(article["url"])
        print(f"[anhui] 文章图片: {len(image_urls)} 张")
        if not image_urls:
            raise SystemExit("[anhui] 文章页未提取到图片")

        rows = self.ocr_images(image_urls)
        print(f"[anhui] OCR 合计 {len(rows)} 行")

        save_table_csv(rows, os.path.join(self.raw_dir, "table.csv"))
        save_source_meta({
            "province": "安徽", "year": self.year, "category": self.category,
            "batch": self.batch, "title": article["title"],
            "url": article["url"], "date": article["date"],
            "images": image_urls, "row_count": len(rows),
        }, os.path.join(self.raw_dir, "source.json"))

        records = self.rows_to_records(rows)
        print(f"[anhui] 解析得到 {len(records)} 条 Record")
        return records


# --------------------------- 命令行(独立运行) ---------------------------
def _main(argv=None):
    p = argparse.ArgumentParser(prog="anhui", description="安徽省投档线爬虫")
    p.add_argument("--year", type=int, default=2026)
    p.add_argument("--category", default="物理类", choices=list(CATEGORY_KW))
    p.add_argument("--batch", default="普通本科批",
                   help='普通本科批 / 普通高职（专科）批 (专科批须显式传)')
    p.add_argument("--ocr", default="auto", help="auto/paddle/umi/tesseract/llm")
    p.add_argument("--scale", type=int, default=2, help="OCR 前放大倍数(提升密集表准确率)")
    p.add_argument("--max-images", type=int, default=0, help=">0 时仅处理前 N 张图(调试/分批)")
    p.add_argument("--raw-dir", default=None)
    p.add_argument("--data-dir", default="data")
    p.add_argument("--list", action="store_true", help="仅列出匹配的文章后退出")
    args = p.parse_args(argv)

    c = Crawler(year=args.year, category=args.category, batch=args.batch,
                ocr=args.ocr, scale=args.scale, max_images=args.max_images,
                raw_dir=args.raw_dir)
    if args.list:
        for a in c.list_articles():
            print(f"  {a['date']}  {a['title']}\n      {a['url']}")
        return
    records = c.fetch()
    from ..pipeline import write_dataset
    write_dataset(records, args.data_dir)


if __name__ == "__main__":
    _main()
