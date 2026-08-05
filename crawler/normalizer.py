"""校名清洗、学校库解析与标签推断。

学校库: data_ref/schools.csv  (code, name, province)
  - 由 scripts/build_schools_ref.py 从教育部《全国普通高等学校名单》xls 生成(1308 所本科)。
  - code:     国标码(学校标识码末5位), 跨省稳定, 用作 by_school 主键。
  - province: 学校所在省份。

OCR 常把校名识错一两个字(如 安康学院 -> 安庚学院), 这里用学校库做模糊纠错:
  精确命中 -> 直接用; 否则 difflib 找最接近的官方校名(相似度>=0.8) -> 纠正。
标签(985)由内置 SCHOOL_985 集合推断(名单不含标签)。
"""

from __future__ import annotations

import csv
import difflib
import hashlib
import os
import re
import unicodedata

# 985/211/双一流 标签表: 从 data_ref/school_tags.csv 加载 (name, tag)
# 该 CSV 可手动编辑增删; tags: 985 / 211 / 双一流 (世界一流大学/一流学科)
_SCHOOLS_BY_YEAR: dict = {}   # year -> {校名: {code,province,minban}}
_CURRENT_YEAR: int | None = None
_SCHOOL_TAGS: dict[str, set[str]] | None = None


def set_year(year: int | None):
    """设置当前年份(爬虫按年份用对应教育部名单 2024/2025/2026)。"""
    global _CURRENT_YEAR
    _CURRENT_YEAR = year


def _load_school_tags(path: str = "data_ref/school_tags.csv") -> dict[str, set[str]]:
    """加载 data_ref/school_tags.csv → {校名: {tag, ...}}"""
    table: dict[str, set[str]] = {}
    if not os.path.exists(path):
        return table
    with open(path, encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            n = clean_school_name(row.get("name", ""))
            t = (row.get("tag") or "").strip()
            if n and t:
                table.setdefault(n, set()).add(t)
    return table


# "（中外合作办学）" 块(可选); LLM/OCR 常丢/多括号, 这里规整
_HAS_SINO = re.compile(r"中外合作办")                # 含 "中外合作办" (可能被截断到 "学" 之前)
# "）（  （中外合作办学"   ← 块内空隙 (如 "（化学） （中外合作办学")
_GAP_INSIDE = re.compile(r"）\s+（")
# "） 中外合作办学）"   ← 块外空隙 (如 "化学） 中外合作办学）"); 尾 ） 可选(Step 4 才补)
_GAP_BEFORE_SINO = re.compile(r"）\s+(?=中外合作办学）?)")
# 行尾的 "（中外合作办学" (LLM 截断了 "）") → 补 )
_MISSING_TAIL_SINO = re.compile(r"（中外合作办学$")
# 补前括号 (行首: 裸学科 + ） + 中外合作办学)) — 加 (
_MISSING_LEAD_SINO = re.compile(r"^(?![（(])([一-鿿]+?)）（中外合作办学）")
# "） N" / "） 店" / "） 全" / "） 1 2"   ← 尾巴 OCR 噪声(字母/数字/单字)
_TAIL_NOISE = re.compile(r"）\s*[一-鿿A-Za-z0-9\s]{1,4}$")


def clean_note(text) -> str:
    """规范化 note 字段(选科要求 + 中外合作办学等标签)。

    处理典型 OCR/LLM 边界错误:
      - "化学）（中外合作办学"           → "（化学）（中外合作办学）"   (补前括号 + 补尾括号)
      - "（化学）（中外合作办学"          → "（化学）（中外合作办学）"   (补尾括号)
      - "化学） （中外合作办学"          → "（化学）（中外合作办学）"   (补前括号 + 收紧空格)
      - "（不限）（中外合作办学） N"      → "（不限）（中外合作办学）"   (截断尾巴孤立 OCR 噪声)
      - "（不限） 店"                   → "（不限）"                  (截断尾巴孤立 OCR 噪声)
    对正常 note("化学"、"不限") 不做改动。
    """
    if not text:
        return ""
    s = str(text).strip()
    if not s:
        return s

    # 0a. OCR 字符错识: Umi-OCR / PaddleOCR 经常把 【 / 】 误识成 （ / ） (形近)
    s = s.replace("【", "（").replace("】", "）")
    # 0a2. 字符错识: "中外合作力学" → "中外合作办学" (Umi-OCR 把 "学" 误识成 "力")
    s = s.replace("中外合作力学", "中外合作办学")
    # 0b. LLM 输出的 ASCII 半角括号统一为全角
    s = s.replace("(", "（").replace(")", "）")
    # 0c. 合并连续重复括号: "（化学））" → "（化学）" (Umi-OCR 替 】 后留下双 ))
    s = re.sub(r"（{2,}", "（", s)
    s = re.sub(r"）{2,}", "）", s)

    # Step 1: 字符误识 "中处" → "中外" (Umi-OCR 形近错; 无条件做, 不依赖 HAS_SINO)
    s = s.replace("中处合作办学", "中外合作办学")

    if _HAS_SINO.search(s):
        # Step 1c: 把 LLM 截断的 "中外合作办" (后不跟 学) 补全为 "中外合作办学"
        #   (?![学]) 防止把已完整的 "中外合作办学" 里的 "办" 重复替换
        s = re.sub(r"中外合作办(?![学])", "中外合作办学", s)
        # Step 2: 收紧 中外合作办学块 内空隙: "） （" → "）（"
        s = _GAP_INSIDE.sub("）（", s)
        # Step 3: 收紧 ） 与 中外合作办学 之间的空隙 (尾 ） 可选, 因为 Step 4 才补)
        s = _GAP_BEFORE_SINO.sub("）（", s)
        # Step 4: 补尾括号: 行尾是 "中外合作办学" (无尾 ）) → 补 ）
        if s.endswith("中外合作办学"):
            s = s + "）"
        # Step 5: 补前括号: 行首是 裸学科 + ） + 中外合作办学) → 加 (
        #   "化学）（中外合作办学）" → "（化学）（中外合作办学）"
        #   "(化学）（中外合作办学）" → 不动 (已有前括号)
        s = _MISSING_LEAD_SINO.sub(r"（\1）（中外合作办学）", s)
        # Step 5b: 整行完全无 （ + 含 中外合作办学) → 整行加括号
        #   "化学中外合作办学）" → "（化学）（中外合作办学）"
        if s.count("（") == 0:
            s = re.sub(r"^([一-鿿]+)(?=中外合作办学）?)",
                       r"（\1）（", s)

    # Step 6: 截断尾巴孤立 OCR 噪声: "） <1-4 字符>" → "）"
    s = _TAIL_NOISE.sub("）", s)
    # Step 7: 兜底补单边括号 (Umi-OCR 漏识):
    #   "化学）"          -> "（化学）"   (缺前 )
    #   "（化学"          -> "（化学）"   (缺后 )
    if not s.startswith("（") and s.endswith("）") and re.match(r"^[一-鿿]+[）)]$", s):
        s = "（" + s
    elif s.startswith("（") and not s.endswith("）"):
        s = s + "）"
    # Step 8: 字符误识: 括号内 "十" → "+" (Umi-OCR 形近错)
    #   "（化学十建交类）" → "（化学+建交类）"
    s = re.sub(r"（([^）]*?)十([^）]*?)）", r"（\1+\2）", s)
    # Step 9: 缺前括号 + 拼接错: "X）（..." 但不是中外合作办学) → 加 ( 并补 )
    #   "化学）（地球科学与资源环境类" → "（化学）（地球科学与资源环境类）"
    if "中外合作办学" not in s and re.match(r"^[一-鿿]+?）（", s):
        s = re.sub(r"^([一-鿿]+?)）（", r"（\1）（", s, count=1)
        if not s.endswith("）"):
            s = s + "）"
    # Step 10: 整行恰好是 (纯学科) 时去外层括号
    #   "（化学）" → "化学"     "（不限）" → "不限"     "（化学+生物学）" → "化学+生物学"
    #   但 "(中外合作办学)" 这种带说明的标签保留括号 (用空格不直观)
    m = re.match(r"^（([^）（]*?)）$", s)
    if m and "中外合作办学" not in m.group(1):
        s = m.group(1)
    # Step 11: 行尾孤立 ASCII/全角标点 (Umi-OCR 误识): "化学!" "化学！" "不限." → 去掉
    s = re.sub(r"[!,.?;。,，;；!?:：！？]+$", "", s)
    # Step 12: 纯学科尾巴的孤立 字母/数字 (Umi-OCR 把 "）" 误识成 "1" 或 "Y"):
    #   "化学1" → "化学"     "化学Y" → "化学"     "化学+生物学1" → "化学+生物学"
    s = re.sub(r"^([一-鿿]+(?:[+＋][一-鿿]+)*)[A-Za-z0-9]+$", r"\1", s)
    # Step 13: 学科 + 中外合作办学复合: 学科外层括号去掉
    #   "（化学）（中外合作办学）" → "化学（中外合作办学）"
    #   "（不限）（中外合作办学）" → "不限（中外合作办学）"
    #   "（化学+生物学）（中外合作办学）" → "化学+生物学（中外合作办学）"
    s = re.sub(r"^（([^）（]+?)）（中外合作办学）$", r"\1（中外合作办学）", s)
    return s


# 名单外补充学校(教育部《普通高校名单》不含, 但投档表会出现)。
# code = 国标码(学校标识码末5位); 军队院校走 91xxxx 军校序列(待核实可改)。
EXTRA_SCHOOLS: dict[str, dict] = {
    "国防科技大学": {"code": "91001", "province": "湖南"},
    "海军军医大学": {"code": "91020", "province": "上海"},   # 原第二军医大学
    "空军军医大学": {"code": "91030", "province": "陕西"},   # 原第四军医大学
}


def load_schools(year: int | None = None, path: str | None = None) -> dict[str, dict]:
    """加载学校库: 校名 -> {code, province}。按年份用对应教育部名单。

    year=None 时用 set_year 设置的当前年份, 默认 2026。
    合并 extra_schools.csv(军队院校等名单外补充)。"""
    global _SCHOOLS_BY_YEAR
    if year is None:
        year = _CURRENT_YEAR or 2026
    if year in _SCHOOLS_BY_YEAR:
        return _SCHOOLS_BY_YEAR[year]
    if path is None:
        path = f"data_ref/schools_{year}.csv"
    table: dict[str, dict] = {}
    if os.path.exists(path):
        with open(path, encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                name = clean_school_name(row.get("name", ""))
                if not name:
                    continue
                table[name] = {
                    "code": (row.get("code") or "").strip(),
                    "province": (row.get("province") or "").strip(),
                    "minban": "民办" in (row.get("remark") or ""),
                }
    # 名单外补充(军校/新校/港澳台), 从 data_ref/extra_schools.csv 加载(单独文件维护)
    extra_path = "data_ref/extra_schools.csv"
    if os.path.exists(extra_path):
        with open(extra_path, encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                name = clean_school_name(row.get("name", ""))
                if name:
                    table.setdefault(name, {
                        "code": (row.get("code") or "").strip(),
                        "province": (row.get("province") or "").strip(),
                        "minban": "民办" in (row.get("remark") or ""),
                    })
    _SCHOOLS_BY_YEAR[year] = table
    return table


_KNOWN_OCR_FIXUPS = [
    # 高频 OCR 字符错: "太学" -> "大学" (形近), 及其它基于真实样例的固定替换
    ("太学", "大学"),
    # "复日" -> "复旦" (形近: 日/旦), 如 OCR 把"复旦大学医学院"识成"复日大学医学院"
    ("复日", "复旦"),
    # "吉赫" / "榆棘" 字符严重切碎, fuzzy 也救不回来 — 留给人工
]


# 已知多名称校区的标准名统一(白名单): 变体 -> 标准名。
# 这些校区在 OCR/LLM/各地称谓中校名不一, 统一到标准名(标准名再走正常 resolve)。
# 新增变体直接加表即可(无需改逻辑)。
SCHOOL_ALIAS: dict[str, str] = {
    # 山东大学威海分校: 各地多称此名, LLM 偶输出括号/校区变体
    "山东大学（威海）": "山东大学威海分校",
    "山东大学威海校区": "山东大学威海分校",
    "山东大学（威海校区）": "山东大学威海分校",
    # 合肥工业大学(宣城校区): OCR 偶漏左括号或漏字 -> "宣城校区)"/"城校区"
    "合肥工业大学宣城校区）": "合肥工业大学（宣城校区）",
    "合肥工业大学宣城校区": "合肥工业大学（宣城校区）",
    "合肥工业大学城校区": "合肥工业大学（宣城校区）",
    # 安徽新华学院: OCR 偶多"工"字
    "安徽新华学院工": "安徽新华学院",
}


def resolve_school(name: str, fuzzy: bool = True, fuzzy_cutoff: float = 0.6) -> dict:
    """返回 {code, province, tags, matched}。

    精确命中学校库 -> 用之; 否则模糊匹配(纠错); 都不行则 code 为空(调用方降级)。
    matched 为最终匹配到的官方校名(便于排查 OCR 误识)。

    fuzzy_cutoff:
      - 0.8: 严格的字符相似度, 只纠 1-2 字错 (e.g. "鞍师"→"鞍山师范")
      - 0.6: 较宽松, 也能纠 1-3 字错 + 同音字 (e.g. "东北太学"→"东北大学")
      - 0.5: 更宽松, 可能误匹配同名相近的学校

    优先做高频 OCR 字符替换 ("太学"→"大学"), 再 fuzzy.
    """
    name = clean_school_name(name)
    name = SCHOOL_ALIAS.get(name, name)   # 白名单: 已知多名称校区统一到标准名
    # 高频 OCR 字符归一化(如 "太学"->"大学")
    fixed = False
    for bad, good in _KNOWN_OCR_FIXUPS:
        if bad in name:
            name = name.replace(bad, good); fixed = True
    table = load_schools()
    names = list(table.keys())
    info = table.get(name)
    if info:
        return {"code": info["code"], "province": info["province"],
                "tags": _tags_for(name), "matched": name,
                "match_type": "fixed" if fixed else "exact"}
    # 校区后缀 -> 借本部(校区是本部一部分, 用本部代码; 区别于"分校"=独立校, 库里精确命中)
    # 避免 fuzzy 把"北京师范大学（珠海校区）"误配到"北京师范大学珠海分校"(13177, 民办)
    # 从长到短找最长的在库本部前缀, 剩余后缀含"校区" -> branch(兼容 (珠海校区)/珠海校区 两种 OCR 形式)
    if "校区" in name:
        for i in range(len(name) - 1, 1, -1):
            base = name[:i]
            if base in table and "校区" in name[i:]:
                binfo = table[base]
                return {"code": binfo["code"], "province": binfo["province"],
                        "tags": _tags_for(base), "matched": name, "match_type": "branch"}
    if fuzzy and names:
        cand = difflib.get_close_matches(name, names, n=1, cutoff=fuzzy_cutoff)
        if cand:
            m = cand[0]
            # 前缀校验: 前2字 0 字相同 → 跨省/跨校错配(如 安徽/新疆), 不 fuzzy 进 LLM
            # (前缀差1字 = OCR 字错如 厦闻/厦门, 仍走 fuzzy 纠正)
            if len(set(name[:2]) & set(m[:2])) == 0:
                return {"code": "", "province": "", "tags": _tags_for(name),
                        "matched": None, "match_type": "none"}
            info = table[m]
            # matched 是原名前缀:
            #   - 有意义后缀(医学部/医学院/校区/分校/学院/学部/括号) → branch 保留原名
            #   - 噪声/截断尾(如"烟台大学艺") → 不直接 fuzzy(会丢尾), 进 LLM 兜底判
            if name.startswith(m) and len(name) > len(m):
                if re.search(r"(医学部|医学院|校区|分校|学院|学部|中外合作|合作办学|（[^（）]+）)$", name):
                    return {"code": info["code"], "province": info["province"],
                            "tags": _tags_for(m), "matched": name, "match_type": "branch"}
                return {"code": "", "province": "", "tags": _tags_for(name),
                        "matched": None, "match_type": "none"}   # 截断/噪声尾, 进 LLM
            return {"code": info["code"], "province": info["province"],
                    "tags": _tags_for(m), "matched": m, "match_type": "fuzzy"}
    return {"code": "", "province": "", "tags": _tags_for(name), "matched": None,
            "match_type": "none"}


def _tags_for(name: str) -> list:
    order = {"985": 0, "211": 1, "双一流": 2, "民办": 3}
    if _SCHOOL_TAGS is None:
        load_school_tags()  # lazy load
    tags = set((_SCHOOL_TAGS or {}).get(name, set()))
    # 民办标记: 来自 schools.csv 的备注列(load_schools 已解析)
    info = load_schools().get(name)
    if info and info.get("minban"):
        tags.add("民办")
    return sorted(tags, key=lambda t: (order.get(t, 9), t))


def load_school_tags(path: str = "data_ref/school_tags.csv") -> dict[str, set[str]]:
    """显式加载学校标签表; 可被外部调用刷新缓存."""
    global _SCHOOL_TAGS
    _SCHOOL_TAGS = _load_school_tags(path)
    return _SCHOOL_TAGS


def name_slug(name: str) -> str:
    name = clean_school_name(name)
    h = hashlib.md5(name.encode("utf-8")).hexdigest()[:8]
    ascii_part = re.sub(r"[^A-Za-z0-9]", "", unicodedata.normalize("NFKD", name))
    return (ascii_part.lower()[:16] + "_" + h) if ascii_part else ("s_" + h)


def ensure_code(name: str, code: str = "") -> str:
    if code:
        return code
    return resolve_school(name)["code"] or name_slug(name)


_MG_NUM_RE = re.compile(r"\d+")


def clean_school_name(text) -> str:
    """校名规整: 去空格 + 括号统一(全角) + 去尾部 OCR 标点噪声。

        "华北电力大学（保定】"  → "华北电力大学（保定）"
        "北方民族大学，"        → "北方民族大学"
    """
    if not text:
        return ""
    s = str(text).strip()
    if not s:
        return s
    s = re.sub(r"\s+", "", s)                       # 去空格(OCR 常把校名拆开)
    s = s.replace("【", "（").replace("】", "）")
    s = s.replace("(", "（").replace(")", "）")
    s = re.sub(r"[，,。.；;！!？?]+$", "", s)         # 去尾部标点噪声
    # 补齐残缺备注括号(缺左, OCR 漏识左括号): 让备注回到括号内, 而非裸露
    #   "吉林建筑大学中外合作）" -> "吉林建筑大学（中外合作）"
    # 正常配对的"（中外合作办学）"前面已有"（", 负向后查找排除, 不重复补
    s = re.sub(r"(?<![(（])(中外合作办学|中外合作)([)）])", r"（\1\2", s)
    # 删除内容为空的孤立括号(OCR 噪声字符, 非备注括号):
    #   "太原工业学院（组1）（" -> "太原工业学院（组1）"  (尾部孤立左括号, 无内容)
    # 正常配对括号(如 "香港中文大学（深圳）")不受影响。
    while s.endswith("（") and s.count("（") > s.count("）"):
        s = s[:-1].rstrip()
    while s.endswith("）") and s.count("）") > s.count("（"):
        s = s[:-1].rstrip()
    # 去掉"）"后的英文 OCR 噪声(如"四川大学（中外合作）TION" -> "四川大学（中外合作）")
    s = re.sub(r"）[A-Za-z]{1,8}$", "）", s)
    if "（" in s and "）" not in s:                  # 括号配对: 有左无右 → 补右(OCR 常漏)
        s += "）"
    return s


def normalize_school_name(text) -> str:
    """校名规整(供爬虫存 school_name 前清洗 OCR 原名): clean_school_name + 高频 OCR 形近字修复。

    与 resolve_school 内部第一步一致, 保留括号备注(组号/中外合作/校区等), 只修字符级错误:
        "复日大学医学院（组1）"   -> "复旦大学医学院（组1）"   (修形近字, 保留(组1)备注)
        "太原工业学院（组1）（"   -> "太原工业学院（组1）"    (清尾部孤立括号, 保留(组1)备注)
    """
    s = clean_school_name(text)
    for bad, good in _KNOWN_OCR_FIXUPS:
        if bad in s:
            s = s.replace(bad, good)
    return s


def clean_major_group(text) -> str:
    """规范化专业组代码 (院校专业组, 标准 3 位数字 001~999).

    只保留**可靠的 3 位数字**; 其它所有情况 (1-2 位 / 4+ 位 / 000 / 无数字 / 字符错)
    一律用 "—" 占位, 避免把 OCR 误识的 "0001" / "01" 强补成 "000" / "001".

      "004"              → "004"   (标准 3 位, 保留)
      "000" / "0001"     → "—"    (000 几乎都是 OCR 把 4 位 "0001" 误截)
      "01" / "04" / "1"  → "—"    (1-2 位: 不知道是 01 还是 001, 不强行补)
      "1234" / "9abc"    → "—"    (4+ 位 / 字符错)
      "专业组化学"        → "—"    (无数字)
      "" / None          → "—"
    """
    if not text:
        return "—"
    s = str(text).strip()
    if not s:
        return "—"
    m = _MG_NUM_RE.search(s)
    if not m:
        return "—"
    code = m.group(0)
    # 原始数字串不在 001~999: 都视为不可靠, 用 —  (包括 000, 1-2 位, 4+ 位)
    if len(code) != 3 or code == "000":
        return "—"
    return code


def infer_tags(name: str) -> list:
    return resolve_school(name)["tags"]


# ============ 新清洗: 按列类型结构化重建(替代 clean_note 打地鼠正则) ============
# 选科要求标准词字典: 从 OCR 出的乱序/形近/含噪声文本里识别标准选科词
_SELECT_SUBJECTS = ["思想政治", "物理", "化学", "生物", "历史", "地理",
                    "技术", "通用技术", "不限"]
_MG_NUM_RE = re.compile(r"\d+")


def rebuild_major_group(text) -> tuple[str, str]:
    """专业组单元格 -> (group_3位, 选科原文)。

    提第一个数字补成 3 位作专业组代码; 去掉数字与"专业组"前后缀的剩余文本
    作为选科要求原文(交给 normalize_note 规整)。
        "加6专业组思想政治"         -> ("006", "思想政治")
        "03专业组（化学中外合作办学)" -> ("003", "化学中外合作办学")
        "001专业组（化学）"         -> ("001", "化学")
        "专业组化学"               -> ("",   "化学")   # 提不出数字
    """
    s = str(text or "").strip()
    m = _MG_NUM_RE.search(s)
    group = f"{int(m.group()):03d}"[-3:] if m else ""
    if group == "000":
        group = ""   # 000 不是有效专业组号(001-999), 置空
    rest = s[m.end():] if m else s
    rest = re.sub(r"^专业组", "", rest).strip()
    rest = rest.strip("（）()【】[]·,，。 ")
    return group, rest


def normalize_note(text) -> str:
    """选科要求原文 -> 标准 note(字典匹配, 替代 clean_note 的逐错正则)。

    用 _SELECT_SUBJECTS 字典从乱序/含噪声/形近字的文本里识别标准选科词,
    组合成"物理+化学"形式; 单独识别"中外合作办学"标签。
        "化学中外合作办学"      -> "化学（中外合作办学）"
        "不限道中外合作办学)"   -> "不限（中外合作办学）"
        "化学】"               -> "化学"
    """
    if not text:
        return ""
    s = str(text)
    s = s.replace("中外合作力学", "中外合作办学")          # 形近字
    if "中外合作办" in s and "中外合作办学" not in s:
        s = s.replace("中外合作办", "中外合作办学")        # 截断补全
    has_sino = "中外合作办学" in s
    found = [sub for sub in _SELECT_SUBJECTS if sub and sub in s]
    # "不限" 与具体科互斥: 有具体科则去掉不限
    concrete = [x for x in found if x != "不限"]
    parts = concrete if concrete else (["不限"] if "不限" in found else [])
    note = "+".join(parts)
    if has_sino:
        note = f"{note}（中外合作办学）" if note else "中外合作办学"
    return note


def split_major_group(text) -> tuple[str, str, str]:
    """专业组单元格 -> (组号3位, 选科, 备注)。选科与备注**分离**。

    与 rebuild_major_group+normalize_note 的区别: 后者把选科和备注揉进一个 note 字符串;
    本函数分开返回, 供 major_group 放"组号 选科"、note 放备注(数据模型统一)。
        "03专业组（化学中外合作办学)" -> ("003", "化学", "中外合作办学")
        "500选考化学"               -> ("500", "化学", "")
        "001专业组（化学）"          -> ("001", "化学", "")
        "专业组不限"                -> ("",    "不限", "")
    """
    group, rest = rebuild_major_group(text)
    s = rest or ""
    s = s.replace("中外合作力学", "中外合作办学")
    if "中外合作办" in s and "中外合作办学" not in s:
        s = s.replace("中外合作办", "中外合作办学")
    found = [sub for sub in _SELECT_SUBJECTS if sub and sub in s]
    concrete = [x for x in found if x != "不限"]
    parts = concrete if concrete else (["不限"] if "不限" in found else [])
    subj = "+".join(parts)
    beizhu = "中外合作办学" if "中外合作办学" in s else ""
    return group, subj, beizhu


def fix_category(text, allowed) -> str:
    """科类列固定值校正: OCR 出的形近/残缺值校正到 allowed 里的标准值。

        allowed = ["物理科目组合", "历史科目组合"]
        "物理科具组合" -> "物理科目组合"
    """
    s = str(text or "").strip()
    if s in allowed:
        return s
    for a in allowed:
        if a and (a in s or s in a):
            return a
    return s
