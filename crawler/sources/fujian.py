"""福建省教育考试院(eeafj.cn)投档线爬虫。

发布形态: 「公示公告」栏目(/gkptgkgsgg/)文章正文里挂一个 **zip 附件**, 解压得到
**图片型 PDF**(扫描页, 无文本层), 需 OCR 还原。本质同安徽(图片 OCR), 只是源头从
网页 JPG 变成 zip 里的 PDF。

流程:
    1. 列表页 /gkptgkgsgg/index_N.html (静态分页, UTF-8) 解析文章标题/链接/日期
    2. 按年份/科类/批次 匹配目标文章(普通类本科批常规志愿·物理/历史科目组)
    3. 文章页 <div id="Info_Content"> 取 zip 附件链接(相对路径 ../../../u/cms/...)
    4. 下载 zip -> 解压得 PDF (缓存)
    5. PDF 每页渲染成图片 (crawler/utils/pdf.py, pymupdf)
    6. OCR -> 行; 清洗跨页重复表头; 存 table.csv
    7. 解析为 Record(国标码由学校库补全; 专业组+选科; 福建无位次)

福建 3+1+2: 科类 物理科目组/历史科目组(标题叫法), Record.category 存项目标准的
「物理类/历史类」。按「院校专业组」投档。无位次(只有投档最低分)。

独立运行:
    python -m crawler.sources.fujian --year 2026 --category 物理类
    python -m crawler.sources.fujian --year 2026 --category 物理类 --list
通过注册表:
    python -m crawler.cli run-province fujian --kwargs year=2026 category=物理类
"""

from __future__ import annotations

import argparse
import csv
import os
import re
import zipfile

from ..base import BaseCrawler, Record
from ..constants import CATEGORY_SLUG, batch_slug
from ..normalizer import (resolve_school, ensure_code, set_year,
                          rebuild_major_group, normalize_note, normalize_school_name)
from ..utils.http import Site
from ..utils.io import save_table_csv, save_source_meta
from ..utils.ocr import make_backend
from ..utils.table_parse import clean_rows
from ..utils import pdf as pdfutil

PROVINCE = "fujian"

SITE = "https://www.eeafj.cn"
LIST_DIR = "https://www.eeafj.cn/gkptgkgsgg/"          # 第 1 页(目录页)
LIST_PAGE = "https://www.eeafj.cn/gkptgkgsgg/index_{page}.html"  # 第 2 页起
ENCODING = "utf-8"

# 项目科类 -> 官网标题里的科类叫法
CATEGORY_KW = {
    "物理类": "物理科目组",
    "历史类": "历史科目组",
}

# 普通类本科批 主表: 标题须含 INCLUDE, 且不含任一 EXCLUDE
BATCH_INCLUDE = {"本科批": ["本科批"], "高职（专科）批": ["专科"]}
BATCH_EXCLUDE = ["征求", "提前", "艺术", "体育", "预科", "特殊", "免费", "定向"]

LINK_RE = re.compile(r'<a[^>]*href=["\']([^"\']+)["\'][^>]*>(.*?)</a>', re.S)
DATE_PREFIX_RE = re.compile(r"^\[\d{2}-\d{2}\]\s*")
ZIP_RE = re.compile(r'href=["\']([^"\']+\.zip)["\']', re.I)
IMG_RE = re.compile(r'<img[^>]+src=["\']([^"\']+\.jpg)["\']', re.I)
SCORE_SANITY = (100, 800)

# 福建本科批表列(给 LLM 视觉后端当 schema; umi 后端按内容扫描, 不依赖列号):
#   院校代号 | 院校名称 | 院校专业组 | 投档最低分 | 批次 | 科类 | 备注
COLUMNS = ["院校代号", "院校名称", "院校专业组", "投档最低分", "批次", "科类", "备注"]


def _dedupe_records(recs: list, score_in_key: bool = False) -> list:
    """去重, 保留信息最完整的一条。

    score_in_key=False(专科批): 按 (校码, 专业组, 校名) 唯一。专科 major_group 是
        专业代号(每专业唯一), 三键已能区分不同专业, 同键即重扫, 合并。
    score_in_key=True(本科批): 按 (校码, 专业组, 校名, 分数) 唯一。本科 major_group 是
        选考要求代号(非唯一: 同校多个同要求专业组撞键), 三键会把"校名 OCR 相同但
        分数不同"的多个专业组合并、丢掉其余分数; 分数进键后, 这些不同专业组各保留
        一条(仅同分才视为同一组合并)。
    """
    best: dict = {}
    for r in recs:
        if score_in_key:
            key = (r.school_code, r.major_group or "", r.school_name, r.min_score)
        else:
            key = (r.school_code, r.major_group or "", r.school_name)
        cur = best.get(key)
        if cur is None or (r.min_score and not cur.min_score):
            best[key] = r
    return list(best.values())


_PAREN = re.compile(r"[（(][^（）()]*[)）]")


def _core_name(name: str) -> str:
    """去掉括号备注(地方专项/面向XX/闽台合作/中外合作/临床医学…), 留核心校名。

    先 normalize_school_name 规整(补齐缺右括号等), 再去配对括号备注;
    否则 OCR 截断的"（定向...，"(缺右括号)无法被 _PAREN 匹配去掉。"""
    s = normalize_school_name(name)
    s = _PAREN.sub("", s).strip()
    return s or name


def _resolve(name: str) -> dict:
    """先按完整校名解析, 命中失败再退到去括号核心名(保国标码/省份/标签)。"""
    info = resolve_school(name)
    if info["match_type"] != "none":
        return info
    core = _core_name(name)
    if core and core != name:
        info2 = resolve_school(core)
        if info2["match_type"] != "none":
            return info2
    return info


class Crawler(BaseCrawler):
    name = "fujian"

    def __init__(self, year: int = 2026, category: str = "物理类",
                 batch: str = "本科批", ocr: str = "auto",
                 max_pages: int = 30, max_images: int = 0,
                 dpi: int = 150, umi_url: str | None = None,
                 raw_dir: str | None = None, **_ignored):
        self.year = int(year)
        self.category = category
        self.batch = batch
        self.ocr = ocr
        self.max_pages = int(max_pages)
        self.max_images = int(max_images)  # >0 时仅处理前 N 页(调试/分批)
        self.dpi = int(dpi)
        self.umi_url = umi_url  # umi-OCR 服务地址(默认 1224; 重启后端口可能变)
        slug = CATEGORY_SLUG.get(category, "other")
        bslug = batch_slug(self.batch)
        self.raw_dir = raw_dir or os.path.join(
            "raw", "fujian", f"{self.year}_{slug}_{bslug}")

    # ---------- 1. 列表页 -> 文章清单 ----------
    def _site(self) -> Site:
        return Site(SITE, encoding=ENCODING, cache_dir=self.raw_dir)

    def _iter_list_links(self, site: Site):
        for page in range(1, self.max_pages + 1):
            url = LIST_DIR if page == 1 else LIST_PAGE.format(page=page)
            html = site.get_html(url)
            for href, txt in LINK_RE.findall(html):
                title = DATE_PREFIX_RE.sub("", re.sub(r"<[^>]+>", "", txt).strip())
                if not title:
                    continue
                # 只保留公示公告栏目的文章(gkptgkgsgg/YYYYMMDD/NNNNN.html)
                if not re.search(r"gkptgkgsgg/\d{8}/\w+\.html", href):
                    continue
                yield {"title": title, "url": site.abs(href)}

    def _match(self, title: str) -> bool:
        if str(self.year) not in title:
            return False
        if CATEGORY_KW.get(self.category) not in title:
            return False
        kws = BATCH_INCLUDE.get(self.batch)
        if kws is None:
            kws = BATCH_INCLUDE.get("本科批")
        if not all(k in title for k in (kws or [self.batch])):
            return False
        if any(k in title for k in BATCH_EXCLUDE):
            return False
        return True

    def list_articles(self) -> list[dict]:
        site = self._site()
        hits = [a for a in self._iter_list_links(site) if self._match(a["title"])]
        return hits

    # ---------- 2. 文章页 -> zip 链接 ----------
    def extract_zip_url(self, url: str) -> str | None:
        site = self._site()
        html = site.get_html(url)
        m = ZIP_RE.search(html)
        return site.abs(m.group(1)) if m else None

    # ---------- 3/4/5. 下载 zip -> PDF -> 渲染图片 ----------
    def fetch_pdf_images(self, zip_url: str) -> list[str]:
        site = self._site()
        zip_path = os.path.join(self.raw_dir, "attach.zip")
        site.download(zip_url, zip_path)
        # 解压(缓存: 已解压则跳过)
        pdf_path = self._extract_pdf(zip_path)
        # 渲染每页为图片(缓存)
        imgs = pdfutil.render_pdf(pdf_path, os.path.join(self.raw_dir, "img"),
                                  dpi=self.dpi)
        if self.max_images:
            imgs = imgs[:self.max_images]
        return imgs

    # ---------- 3'. 文章页直接 JPG 形态(2024/2025, 无 zip/PDF) ----------
    def extract_image_urls(self, url: str) -> list[str]:
        """文章页直接挂 JPG 投档线图片: 提取图片 URL(排除站点装饰 /r/cms/images/)。"""
        site = self._site()
        html = site.get_html(url)
        urls = []
        for src in IMG_RE.findall(html):
            if "/r/cms/images/" in src or src.startswith("data:"):
                continue
            urls.append(site.abs(src))
        return urls

    def fetch_article_images(self, article_url: str) -> list[str]:
        """下载文章页投档线图片到 raw_dir/img/ (缓存: 已存在跳过)。"""
        site = self._site()
        img_urls = self.extract_image_urls(article_url)
        img_dir = os.path.join(self.raw_dir, "img")
        os.makedirs(img_dir, exist_ok=True)
        paths = []
        for i, u in enumerate(img_urls, 1):
            p = os.path.join(img_dir, f"{i:04d}.jpg")
            site.download(u, p)
            paths.append(p)
        if self.max_images:
            paths = paths[:self.max_images]
        return paths

    def _extract_pdf(self, zip_path: str) -> str:
        pdf_path = os.path.join(self.raw_dir, "source.pdf")
        if os.path.exists(pdf_path) and os.path.getsize(pdf_path) > 0:
            return pdf_path
        with zipfile.ZipFile(zip_path) as zf:
            pdfs = [n for n in zf.namelist() if n.lower().endswith(".pdf")]
            if not pdfs:
                raise RuntimeError(f"zip 内无 PDF: {zip_path}")
            with zf.open(pdfs[0]) as src, open(pdf_path, "wb") as dst:
                dst.write(src.read())
        return pdf_path

    # ---------- 6. OCR ----------
    def ocr_images(self, images: list[str]) -> list[list[str]]:
        # A4 页不切块(scale=1 整页一次, 体积适中 OCR 快); 密集小字可调 --dpi 200
        # 专科批表左侧装饰列(批次/科类)x 频次压过数据列, 7-列直方图会把校名列挤出
        # 列中心而整列丢失 -> 用 flat 平铺重构(按 y 分行不聚类), 校名稳定回表,
        # 下游 _scan_row 按内容模式识别。本科批列结构恰好 7 列, 保持原聚类。
        is_zhuanke = "专科" in (self.batch or "")
        if self.umi_url:
            backend = make_backend("umi", base_url=self.umi_url,
                                   scale=1, chunk_h=99999, overlap=0,
                                   columns=COLUMNS, flat=is_zhuanke)
        else:
            backend = make_backend(self.ocr, scale=1, chunk_h=99999, overlap=0,
                                   columns=COLUMNS, flat=is_zhuanke)
        all_rows: list[list[str]] = []
        for i, p in enumerate(images, 1):
            print(f"[fujian] OCR {i}/{len(images)}: {os.path.basename(p)}", flush=True)
            all_rows.extend(backend.image_to_rows(p))
        return all_rows

    # ---------- 7. 行 -> Record ----------
    _DECOR_RE = re.compile(r"普通类高职|（专科）批|专科批|科目组|科类|批次名称")

    def _merge_side_rows(self, rows: list[list[str]]) -> list[list[str]]:
        """2026 专科批: flat 平铺 OCR 会把分数/整条记录前缀拆进左侧装饰行
        (批次"普通类高职（专科）批"/科类"物理科目组"的溢出行)。

        两种形态(共 ~1500 行/科类):
          a. ['普通类高职', '物理', '432']              -> 分数给下一数据行
          b. ['普通类高职', '物理', '2729', '020', '402'] -> 代号+专业代号+分数,
             下一行是 ['桂林理工大学', '工程造价']       -> 两行合成一条
        处理: 装饰词剥掉, 剩余单元格挂起, 并入下一个非装饰行; 纯装饰行丢弃。
        仅专科批调用(本科批列聚类无此问题)。"""
        out: list[list[str]] = []
        pending: list[str] = []
        for r in rows:
            cells = [c.strip() for c in r if c and c.strip()]
            if not cells:
                continue
            if any(self._DECOR_RE.search(c) for c in cells):
                pending.extend(c for c in cells if not self._DECOR_RE.search(c))
                continue
            if pending:
                cells = cells + pending
                pending = []
            out.append(cells)
        if pending:
            out.append(pending)
        return out

    def _code_name_map(self) -> dict:
        """福建院校代号(4-5位本省代号) -> 校名 映射(按年份, 从同年份 table.csv 汇总)。

        专科批表格(2025)无校名列, 只有院校代号; 用同年份本科批映射反查校名。
        注: 福建代号跨年份会变(同代号不同年份是不同校, 如 2819: 2024济南/2025华中/
        2026哈尔滨), 必须按年份建映射, 不能跨年份混。"""
        cache = getattr(Crawler, "_code_name_map_cache", None)
        if isinstance(cache, dict) and self.year in cache:
            return cache[self.year]
        import glob
        m: dict[str, str] = {}
        for csv_path in glob.glob(f"raw/fujian/{self.year}_*/table.csv"):
            try:
                with open(csv_path, encoding="utf-8-sig") as f:
                    rows = list(csv.reader(f))
            except OSError:
                continue
            for r in rows:
                cells = [c.strip() for c in r if c and c.strip()]
                code = next((c for c in cells if re.fullmatch(r"\d{4,5}", c)), None)
                if code:
                    sn = [n for n in cells if re.search(r"大学|学院|学校|分校", n)]
                    if sn:
                        m.setdefault(code, _core_name(max(sn, key=len)))
        if not isinstance(cache, dict):
            cache = {}
        cache[self.year] = m
        Crawler._code_name_map_cache = cache
        return m

    def _scan_row(self, r: list[str]) -> tuple[str, int, str, str] | None:
        """从一行里按内容扫描提 (校名, 投档分, 专业组原文)。

        umi 对 A4 表格的解析会把一条记录拆成多行(主数据行 + 批次/科类溢出行),
        且列位不固定。因此不靠列号, 而是按模式识别:
          - 院校代号: ^\\d{4,5}$ (福建 4 位, 如 1001)
          - 代号+校名粘连: ^\\d{4,5}<校名>$ (2025/2026 OCR 常把代号与校名粘成
            一个单元格, 如 "3043南京理工大学"/"1098福州大学（闽台合作）"), 须拆开,
            否则无纯数字代号 -> 整行被当非数据行丢弃(可丢 7%+ 含名校)
          - 投档分:   ^\\d{3}$ 且 100~800 (如 626)
          - 专业组:   含数字 + "选考"/"不限" (如 500选考化学)
          - 校名:     其余单元格里最长者
        只有同时出现 代号+分数 的行才算数据行(过滤表头/批次溢出/空行)。
        """
        cells = [c.strip() for c in r if c and c.strip()]
        code = group = None
        score_candidates: list[int] = []
        names: list[str] = []
        for c in cells:
            m = re.match(r"^(\d{4,5})([一-龥（(].+)$", c)
            if m and re.search(r"大学|学院|学校|分校", m.group(2)):
                # 代号+校名粘连(2025/2026 OCR): 拆成 代号 + 校名
                if code is None:
                    code = m.group(1)
                names.append(m.group(2))
            elif re.fullmatch(r"\d{4,5}", c):
                if code is None:
                    code = c
            elif re.fullmatch(r"\d{3}", c) and 100 <= int(c) <= 800:
                # 纯3位100-800: 可能是专业组号(如本科"500")或分数, 先收集
                score_candidates.append(int(c))
            elif re.fullmatch(r"\d{3}", c) and int(c) < 100:
                # 专科批专业代号(011/012, 3位<100)
                if group is None:
                    group = c
            elif ("选考" in c or "不限" in c) and re.search(r"\d", c):
                if group is None:
                    group = c
            else:
                names.append(c)
        # 纯3位100-800数字: 2+个时第一个是专业组号(如"500"无选科后缀), 第二个是分数;
        # 仅1个时是分数(专业组走"500选考化学"含选科分支, 不进 score_candidates)
        if len(score_candidates) >= 2 and group is None:
            group = str(score_candidates[0])
            score = score_candidates[1]
        elif score_candidates:
            score = score_candidates[0]
        else:
            score = None
        # 缺额行: 含"无生源"/"线上"(生源不足未投出), 无分数。有代号即保留, score=None
        shortfall = any(k in "".join(cells) for k in ("无生源", "线上"))
        if code is None:
            return None  # 非数据行
        if score is None and not shortfall:
            return None  # 无代号无缺额标记 -> 非数据行
        # 选校名: 优先含"大学/学院/学校"(专科批专业名可能更长但不含这些词,
        # 如"汽车检测与维修技术"9字 vs"桂林航天工业学院"8字, max 会误选专业名)
        school_names = [n for n in names if re.search(r"大学|学院|学校|分校", n)]
        if not school_names:
            school_names = [n for n in names
                            if not re.search(r"普通类|科目组|本科批|高职|专科批|科类|批次|代号|投档|院校", n)]
        name = max(school_names, key=len) if school_names else (max(names, key=len) if names else "")
        return name, score, group or "", code or ""

    def rows_to_records(self, rows: list[list[str]]) -> list[Record]:
        set_year(self.year)
        if "专科" in (self.batch or ""):
            rows = self._merge_side_rows(rows)   # 分数/记录前缀拆在装饰行 -> 并回
        data_rows = clean_rows(rows)  # 去表头/空行 + 统一列宽

        direct: list[Record] = []
        unrepaired = 0
        for r in data_rows:
            scanned = self._scan_row(r)
            if scanned is None:
                continue
            name, score, mg_raw, local_code = scanned
            # 专科批表格无校名列(2025): name 是专业名时, 用院校代号反查校名
            if name and not re.search(r"大学|学院|学校|分校", name) and local_code:
                mapped = self._code_name_map().get(local_code)
                if mapped:
                    name = mapped
            if not name or len(name) < 2 or name.isdigit():
                continue
            # 过滤表头/标题溢出行(校名不可能是这些词)
            if re.search(r"普通类|科目组|院校代号|投档最低分|院校名称|院校专业组", name):
                continue
            # name 仍不含"大学/学院/学校"(专业名, 代号反查失败): 不 _resolve,
            # 避免专业名误匹配校名(如"中医学"->中国医科大学), 直接 unrepaired
            if not re.search(r"大学|学院|学校|分校", name):
                info = {"code": "", "province": "", "tags": [],
                        "matched": None, "match_type": "none"}
            else:
                info = _resolve(name)
            group, note_raw = rebuild_major_group(mg_raw)
            note = normalize_note(note_raw)
            if info["match_type"] == "none":
                # 校名未命中: 保留 OCR 原名 + hash 兜底码, 标 unrepaired 供复核
                unrepaired += 1
                direct.append(Record(
                    school_code=ensure_code(name, ""),
                    school_name=normalize_school_name(name), school_province="",
                    year=self.year, province="福建", category=self.category,
                    batch=self.batch or "本科批",
                    min_score=score, min_rank=None, tags=[],
                    major_group=group or None, note=note or None,
                    origin="unrepaired", fixes=[],
                ))
                continue
            origin, fixes = "ocr", []
            if info["match_type"] in ("fixed", "fuzzy", "branch"):
                origin = "cleaned"; fixes.append(f"school_name:{info['match_type']}")
            if info["matched"] and info["matched"] != name:
                # 用核心名兜底解析到国标码(地方专项/合作办学/面向XX 等备注场景)
                origin = "cleaned"; fixes.append("school_name:core")
            if not group:
                origin = "cleaned"; fixes.append("major_group:missing")
            if note and note != note_raw:
                origin = "cleaned"; fixes.append("note")
            direct.append(Record(
                school_code=ensure_code(info["matched"] or name, info["code"]),
                school_name=normalize_school_name(name),  # 保留完整校名(含专项/合作备注)
                school_province=info["province"],
                year=self.year, province="福建", category=self.category,
                batch=self.batch or "本科批",
                min_score=score, min_rank=None,
                tags=info["tags"], major_group=group or None,
                note=note or None, origin=origin, fixes=fixes,
            ))

        # 本科 major_group 是选考要求代号(非唯一): 同校多个同要求专业组撞键, 分数进键
        # 避免合并丢组; 专科 major_group 是专业代号(唯一), 三键即可。
        out = _dedupe_records(direct, score_in_key=("专科" not in (self.batch or "")))
        matched = len(out) - unrepaired
        print(f"[fujian] 解析 {len(out)} 条: 命中学校库 {matched}, "
              f"未修复(校名未命中) {unrepaired}", flush=True)
        return out

    # ---------- 主入口 ----------
    def fetch(self) -> list[Record]:
        articles = self.list_articles()
        if not articles:
            raise SystemExit(
                f"[fujian] 未在列表页找到 {self.year} 年 {self.category} "
                f"{self.batch} 的文章。可先用 --list 查看。")
        article = articles[0]
        print(f"[fujian] 选中文章: {article['title']}\n[fujian]   {article['url']}")

        zip_url = self.extract_zip_url(article["url"])
        if zip_url:
            # 2026: zip 附件 -> 图片型 PDF -> 渲染
            print(f"[fujian] zip 附件: {zip_url}")
            images = self.fetch_pdf_images(zip_url)
            print(f"[fujian] PDF 渲染 {len(images)} 页")
            form = "图片型 PDF (zip 附件), OCR 还原; 无位次"
        else:
            # 2024/2025: 文章页直接挂 JPG 投档线图片(无 zip/PDF)
            images = self.fetch_article_images(article["url"])
            if not images:
                raise SystemExit("[fujian] 文章页无 zip 附件也无投档线图片")
            print(f"[fujian] 下载 {len(images)} 张投档线图片")
            form = "网页 JPG 图片, OCR 还原; 无位次"

        rows = self.ocr_images(images)
        print(f"[fujian] OCR 合计 {len(rows)} 行")

        save_table_csv(rows, os.path.join(self.raw_dir, "table.csv"))
        records = self.rows_to_records(rows)

        save_source_meta({
            "province": "福建", "year": self.year, "category": self.category,
            "batch": self.batch, "title": article["title"], "url": article["url"],
            "zip": zip_url or "", "pages": len(images),
            "row_count": len(rows), "record_count": len(records),
            "source": "福建省教育考试院 https://www.eeafj.cn/gkptgkgsgg/",
            "form": form,
        }, os.path.join(self.raw_dir, "source.json"))
        return records


# --------------------------- 命令行 ---------------------------
def _main(argv=None):
    p = argparse.ArgumentParser(prog="fujian", description="福建省投档线爬虫")
    p.add_argument("--year", type=int, default=2026)
    p.add_argument("--category", default="物理类", choices=list(CATEGORY_KW))
    p.add_argument("--batch", default="本科批",
                   help="本科批 / 高职（专科）批")
    p.add_argument("--ocr", default="auto", help="auto/umi/paddle/llm")
    p.add_argument("--dpi", type=int, default=150, help="PDF 渲染分辨率")
    p.add_argument("--max-pages", type=int, default=30, help="列表页翻页上限")
    p.add_argument("--max-images", type=int, default=0,
                   help=">0 时仅 OCR 前 N 页(调试/分批)")
    p.add_argument("--raw-dir", default=None)
    p.add_argument("--data-dir", default="data")
    p.add_argument("--list", action="store_true", help="仅列出匹配的文章后退出")
    args = p.parse_args(argv)

    c = Crawler(year=args.year, category=args.category, batch=args.batch,
                ocr=args.ocr, dpi=args.dpi, max_pages=args.max_pages,
                max_images=args.max_images, raw_dir=args.raw_dir)
    if args.list:
        articles = c.list_articles()
        for a in articles:
            print(f"  {a['title']}\n      {a['url']}")
        if articles:
            print(f"  zip: {c.extract_zip_url(articles[0]['url'])}")
        return

    records = c.fetch()
    from ..pipeline import write_dataset
    write_dataset(records, args.data_dir)


if __name__ == "__main__":
    _main()
