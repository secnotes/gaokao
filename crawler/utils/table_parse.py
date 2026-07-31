"""把 OCR 得到的二维行解析成字段化记录。

核心思路: 不写死列顺序, 而是用"表头别名"把识别到的表头文字匹配到字段,
这样不同省份/年份/科类只要表头文字沾边即可命中。
"""

from __future__ import annotations

import re

# 字段 -> 可能的表头文字(子串匹配, 顺序即优先级)
FIELD_ALIASES: dict[str, list[str]] = {
    "school_code":      ["院校代码", "学校代码", "院校代号", "代码"],
    "school_name":      ["院校名称", "学校名称", "院校", "学校"],
    "school_province":  ["所在地", "院校所在地", "省份"],
    "major_group":      ["院校专业组", "专业组"],
    "min_score":        ["投档最低分", "最低投档", "投档分", "最低分", "分数"],
    "min_rank":         ["投档最低分排名", "最低位次", "排名", "位次", "名次"],
    "batch":            ["批次"],
}

# 被识别为"表头行"的特征(跨页重复表头时丢弃)
HEADER_MARKERS = ("院校", "学校", "科类", "专业组", "批次", "名次", "位次", "分数")


def match_columns(header: list[str]) -> dict[str, int]:
    """根据表头行匹配字段 -> 列索引。未命中的字段不出现。"""
    mapping: dict[str, int] = {}
    used: set[int] = set()
    # 表头单元格去空白后再子串匹配(OCR 常把 "投档 最低分" 拆开)
    norm = [re.sub(r"\s+", "", c or "") for c in header]
    # 按字段优先级匹配(先匹配最具体的, 避免被通用词抢走)
    for field in ["school_code", "school_province", "batch",
                  "major_group", "min_score", "min_rank", "school_name"]:
        for alias in FIELD_ALIASES[field]:
            for i, cell in enumerate(norm):
                if i in used:
                    continue
                if alias in cell:
                    mapping[field] = i
                    used.add(i)
                    break
            if field in mapping:
                break
    return mapping


def _is_header_row(row: list[str]) -> bool:
    joined = "".join(row)
    if not joined.strip():
        return False
    hits = sum(1 for m in HEADER_MARKERS if m in joined)
    # 同时出现 >=2 个表头标志, 且不含数字, 视为表头
    return hits >= 2 and not re.search(r"\d", joined)


def clean_rows(rows: list[list[str]]) -> list[list[str]]:
    """统一列宽; 丢弃空行与重复表头行。"""
    if not rows:
        return []
    width = max(len(r) for r in rows)
    norm = []
    for r in rows:
        r = (r + [""] * width)[:width]
        cells = [c.strip() for c in r]
        if not any(cells):
            continue
        if _is_header_row(cells):
            continue
        norm.append(cells)
    return norm


def split_padded_cells(rows: list[list[str]]) -> list[list[str]]:
    """tesseract 等可能把整行输出成单格; 尝试按多空格切回多列。"""
    out = []
    for r in rows:
        if len(r) == 1:
            parts = re.split(r"\s{2,}|\t", r[0])
            parts = [p.strip() for p in parts if p.strip()]
            if len(parts) >= 2:
                out.append(parts)
                continue
        out.append(r)
    return out


def find_header(rows: list[list[str]]) -> list[str] | None:
    """返回第一行"像表头"的行(用于列映射); 找不到返回 None。"""
    for r in rows:
        if _is_header_row(r):
            return r
    return None


_LOCAL_CODE_RE = re.compile(r"^\d{3,5}$")


def _align_row(r: list[str], col_map: dict[str, int]) -> list[str]:
    """LLM/OCR 偶发列错位: 比如输出多一列空、整行右移 1。

    检测: col 0 (院校代号位) 非 3-5 位数字, 但 col 1 是 → 整行左移 1。
    """
    if len(r) < 2:
        return r
    c0 = (r[0] or "").strip()
    c1 = (r[1] or "").strip()
    code_col = col_map.get("school_code", 0)
    # 院校代号位在 r[code_col], 校名在 r[code_col+1]
    if 0 <= code_col < len(r) - 1:
        cell_at_code = (r[code_col] or "").strip()
        cell_next = (r[code_col + 1] or "").strip()
        # 错位特征: 代号位非 3-5 位数字, 下一位是 3-5 位数字
        if not _LOCAL_CODE_RE.match(cell_at_code) and _LOCAL_CODE_RE.match(cell_next):
            return r[1:]
    return r


def parse_rows(data_rows: list[list[str]], col_map: dict[str, int]) -> list[dict]:
    """对已清洗(无表头)的数据行按 col_map 字段化。

    - 院校名称跨行留空时向下填充(新高考一校多专业组常见)。
    - 院校专业组形如 "101 物理类(不限)" -> 拆为 major_group=101, note=后缀。
    - 列错位自动对齐: LLM/OCR 偶发整行右移 1 (开头多一列空), 自动左移。
    """
    data_rows = split_padded_cells(data_rows)
    records: list[dict] = []
    last_name = ""
    for r in data_rows:
        r = _align_row(r, col_map)
        def get(field):
            i = col_map.get(field)
            return r[i] if i is not None and i < len(r) else ""

        name = get("school_name")
        if name:
            last_name = name
        else:
            name = last_name  # 填充

        rec: dict = {
            "school_code": get("school_code"),
            "school_name": name,
            "school_province": get("school_province"),
            "min_score": _to_int(get("min_score")),
            "min_rank": _to_int(get("min_rank")),
            "batch": get("batch"),
            "major_group": None,
            "note": None,
        }
        mg = get("major_group")
        if mg:
            code, note = _split_major_group(mg)
            rec["major_group"] = code
            if note:
                rec["note"] = note
        if rec["school_name"] or rec["school_code"]:
            records.append(rec)
    return records


def parse_table(rows: list[list[str]],
                col_map: dict[str, int] | None = None) -> list[dict]:
    """便捷封装: 自动找表头 -> 列映射 -> 清洗 -> 解析。

    传入 col_map 则跳过表头探测, 直接按指定列映射解析全部行。
    """
    rows = split_padded_cells(rows)
    if not rows:
        return []
    if col_map is None:
        header = find_header(rows)
        col_map = match_columns(header) if header else {}
    return parse_rows(clean_rows(rows), col_map)


def _split_major_group(text: str) -> tuple[str | None, str | None]:
    """拆专业组单元格。
    '001专业组（化学）' -> ('001', '化学')
    '101 物理类(不限)' -> ('101', '物理类(不限)')
    '001'              -> ('001', None)
    """
    m = re.match(r"\s*([A-Za-z0-9]+)\s*(.*)$", text or "")
    if not m:
        return text or None, None
    code, rest = m.group(1), m.group(2).strip()
    rest = re.sub(r"^专业组\s*", "", rest)               # 去掉紧随的"专业组"前缀
    mm = re.match(r"^[（(]\s*(.+?)\s*[)）]$", rest)       # 仅当整体被括号包裹时去括号
    if mm:
        rest = mm.group(1).strip()
    return code, (rest or None)


def _to_int(v: str):
    if v is None:
        return None
    s = re.sub(r"[^\d]", "", str(v))
    if not s:
        return None
    try:
        return int(s)
    except ValueError:
        return None
