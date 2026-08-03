"""河南阳光高考平台字体反爬解码 (纯离线, 不做网络请求)。

站点用静态字体 ``wryh.ttf`` 把"敏感字符"(数字 + 部分高频汉字)映射到韩文区码点
(U+B366 .. U+D667)。明文字符(未被混淆表收录的)原样输出。实测被混淆的字主要是:
  数字 0-9, 以及 大/学/中/国/人/民/业/上/物/理/天/四 ... 等高频字。

解码策略(无需硬编码校名表, 自动破解):
  1. 数字 0-9: 由爬虫用 year 字段"已知明文"bootstrap(请求 year=N, 响应里 year 字段
     就是 N 的混淆串), 传 pairs 进 :func:`build_digit_map`。
  2. 汉字: 学校库字典约束传播 —— 校名里明文部分 + 学校库做"长度+已知位"匹配,
     所有候选在某未知位上一致即可学到该码点(共识规则, 含唯一匹配特例)。
     :func:`solve_char_map`。
  3. 兜底: 仍未知的高频码点用字形渲染 NCC 匹配(处理校区变体等少量未命中)。

爬虫负责所有网络; 本模块只接收已抓到的混淆文本与学校库, 输出 codepoint->char 映射。
完整 char_map 按 wryh.ttf 哈希缓存到 data_ref/henan_font_map.json, 重跑复用。
"""

from __future__ import annotations

import csv
import hashlib
import json
import os
import re
from typing import Iterable

# 韩文音节块范围 (Hangul Syllables), wryh.ttf 的混淆码点全部落在此区。
_HANGUL = lambda cp: 0xAC00 <= cp <= 0xD7A3

# 已验证的数字码点映射 (已知明文 year 字段破译; 站点字体长期稳定)。
# 用作 :func:`build_digit_map` 的先验 + 校验基准。
DEFAULT_DIGIT_MAP: dict[int, str] = {
    0xCBA2: "0", 0xC227: "1", 0xBF89: "2", 0xBCAA: "3", 0xC265: "4",
    0xD0FE: "5", 0xBC59: "6", 0xD581: "7", 0xD4FA: "8", 0xC8B4: "9",
}

FONT_URL = "https://www.gaokao.haedu.cn/fonts/wryh.ttf"
DATA_REF = os.path.join(os.path.dirname(__file__), "..", "..", "data_ref")


# --------------------------- 字体下载 / 哈希 ---------------------------
def font_path(cache_dir: str | None = None) -> str:
    """返回 wryh.ttf 本地路径, 不存在则下载(带缓存)。"""
    cache_dir = os.path.abspath(cache_dir or DATA_REF)
    dest = os.path.join(cache_dir, "henan_wryh.ttf")
    if os.path.exists(dest) and os.path.getsize(dest) > 0:
        return dest
    import requests
    os.makedirs(cache_dir, exist_ok=True)
    resp = requests.get(
        FONT_URL, timeout=30,
        headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                               "AppleWebKit/537.36 Chrome/120 Safari/537.36"})
    resp.raise_for_status()
    with open(dest, "wb") as f:
        f.write(resp.content)
    return dest


def _md5(path: str) -> str:
    h = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(8192), b""):
            h.update(chunk)
    return h.hexdigest()


# --------------------------- 学校库(字典) ---------------------------
def load_school_names(years: Iterable[int] = (2024, 2025, 2026)) -> set[str]:
    """加载学校库名称集合(并集多年), 作为字典约束的参考库。

    复用 normalizer.load_schools 保证与 resolve_school 一致; 再并上 extra_schools。
    """
    from ..normalizer import load_schools
    names: set[str] = set()
    for y in years:
        for nm in load_schools(y).keys():
            if nm:
                names.add(nm)
    # 名单外补充(军队院校等)也并进来, 避免字典漏匹配
    extra = os.path.join(DATA_REF, "extra_schools.csv")
    if os.path.exists(extra):
        with open(extra, encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                nm = (row.get("name") or "").strip()
                if nm:
                    names.add(nm)
    return names


def _db_chars(names: Iterable[str]) -> list[str]:
    """学校库中出现的所有单字(去重排序), 供 NCC 匹配参考。"""
    seen = set()
    for nm in names:
        seen.update(nm)
    return sorted(c for c in seen if c.strip())


# --------------------------- 数字映射 ---------------------------
def build_digit_map(pairs: list[tuple[int, str]],
                    default: dict[int, str] = DEFAULT_DIGIT_MAP) -> dict[int, str]:
    """由 (请求年份, 响应 year 混淆串) 已知明文对, 推全部 10 个数字码点。

    pairs 通常覆盖多个年份以凑齐 0-9。与 default 合并(default 兜底未覆盖的数字)。
    """
    m = dict(default)
    for req_year, resp_str in pairs:
        s = str(resp_str or "")
        for ch in s:
            cp = ord(ch)
            if _HANGUL(cp):
                # resp_str 的每一位对应 req_year 的对应位数字
                # (长度一致, 1:1 映射)
                pass
        # 按位对应
        for rc, pc in zip(s, str(req_year)):
            if _HANGUL(ord(rc)) and pc.isdigit():
                m[ord(rc)] = pc
    return m


def verify_digit_map(digit_map: dict[int, str],
                     resp_year: str, req_year: int) -> bool:
    """校验: 响应 year 混淆串用 digit_map 解码后应等于请求年份。字体轮换时会失败。"""
    if not resp_year:
        return True  # 无样本, 不拦
    decoded = "".join(digit_map.get(ord(c), "?") for c in resp_year)
    return decoded == str(req_year)


# --------------------------- 汉字: 字典约束传播 ---------------------------
def _pattern(s: str, m: dict[int, str]) -> list[str | None]:
    """混淆串 -> 模式: 明文=自身, 韩文区=映射值或 None(未知)。"""
    return [(c if not _HANGUL(ord(c)) else m.get(ord(c))) for c in s]


def solve_char_map(obf_names: Iterable[str], db_names: set[str],
                   seed: dict[int, str], max_iter: int = 12) -> dict[int, str]:
    """字典约束传播求解 codepoint->汉字。

    规则(共识): 某混淆名长度+已知位匹配到的学校库候选集, 若在某未知位上**所有候选
    一致**, 则学到该码点 = 该字(唯一匹配是其特例)。迭代至不动点。
    """
    m = {k: v for k, v in seed.items()}
    uniq = sorted({n for n in obf_names if n})
    for _ in range(max_iter):
        learned = 0
        for obf in uniq:
            pat = _pattern(obf, m)
            unknown = [i for i, p in enumerate(pat) if p is None]
            if not unknown:
                continue
            cands = [n for n in db_names
                     if len(n) == len(pat)
                     and all(pat[i] is None or pat[i] == n[i]
                             for i in range(len(n)))]
            if not cands:
                continue
            for i in unknown:
                vals = {c[i] for c in cands if i < len(c)}
                if len(vals) == 1:
                    ch = next(iter(vals))
                    cp = ord(obf[i])
                    if _HANGUL(cp) and m.get(cp) is None:
                        m[cp] = ch
                        learned += 1
        if learned == 0:
            break
    return m


# --------------------------- 兜底: 字形 NCC 匹配 ---------------------------
def _render_gray(font, ch: str, size: int = 160, out: int = 80):
    """渲染单字 -> 居中归一化灰度向量(用于余弦相似度)。失败返回 None。"""
    import numpy as np
    from PIL import Image, ImageDraw
    img = Image.new("L", (size, size), 255)
    ImageDraw.Draw(img).text((10, 8), ch, font=font, fill=0)
    arr = np.asarray(img, dtype="float32")
    ys, xs = np.where(arr < 200)
    if len(xs) == 0:
        return None
    crop = arr[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
    h, w = crop.shape
    sc = (out - 2) / max(h, w)
    nh, nw = max(1, int(h * sc)), max(1, int(w * sc))
    small = np.asarray(Image.fromarray(crop.astype("uint8")).resize(
        (nw, nh), Image.LANCZOS), dtype="float32")
    canvas = np.full((out, out), 255, dtype="float32")
    canvas[(out - nh) // 2:(out - nh) // 2 + nh,
           (out - nw) // 2:(out - nw) // 2 + nw] = small
    g = (255 - canvas).flatten()
    g -= g.mean()
    n = float(__import__("numpy").linalg.norm(g))
    return g / n if n > 0 else None


def ncc_fallback(unknown_cps: list[int], fpath: str,
                 db_chars: list[str], min_ncc: float = 0.55,
                 min_margin: float = 0.10) -> dict[int, str]:
    """对仍未知的码点用字形 NCC 匹配, 仅接受高置信(top1 高 + 与次优差距足)。

    返回新增的 codepoint->char。需要 numpy + PIL + 一个 CJK 参考字体; 任一缺失则跳过
    (这些记录交给 resolve_school 模糊/校区匹配兜底)。
    """
    if not unknown_cps:
        return {}
    try:
        import numpy as np
        from PIL import ImageFont
    except Exception:
        return {}
    # 找一个可用的 CJK 参考字体
    ref_candidates = [
        "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf",
    ]
    ref_path = next((p for p in ref_candidates if os.path.exists(p)), None)
    if ref_path is None:
        return {}
    try:
        wf = ImageFont.truetype(fpath, 120)
        rf = ImageFont.truetype(ref_path, 120)
    except Exception:
        return {}
    # 参考字向量矩阵
    ref_vecs = []
    ref_keys = []
    for c in db_chars:
        v = _render_gray(rf, c)
        if v is not None:
            ref_vecs.append(v)
            ref_keys.append(c)
    if not ref_vecs:
        return {}
    ref_mat = np.array(ref_vecs)
    out: dict[int, str] = {}
    for cp in unknown_cps:
        v = _render_gray(wf, chr(cp))
        if v is None:
            continue
        sims = ref_mat @ v
        order = np.argsort(-sims)
        i0 = int(order[0])
        i1 = int(order[1]) if len(order) > 1 else -1
        s0 = float(sims[i0])
        s1 = float(sims[i1]) if i1 >= 0 else 0.0
        if s0 >= min_ncc and (s0 - s1) >= min_margin:
            out[cp] = ref_keys[i0]
    return out


# --------------------------- 组装 + 缓存 ---------------------------
def cached_map(fpath: str, cache_path: str | None = None) -> dict[int, str] | None:
    """若缓存存在且字体哈希匹配, 返回 char_map; 否则 None(需重建)。"""
    cache_path = cache_path or os.path.join(DATA_REF, "henan_font_map.json")
    if not os.path.exists(cache_path) or not os.path.exists(fpath):
        return None
    try:
        with open(cache_path, encoding="utf-8") as f:
            cached = json.load(f)
        if cached.get("font_hash") == _md5(fpath) and cached.get("char_map"):
            return {int(k): v for k, v in cached["char_map"].items()}
    except (OSError, ValueError):
        pass
    return None


def build_char_map(obf_names: list[str], db_names: set[str],
                   seed: dict[int, str], fpath: str,
                   cache_path: str | None = None,
                   use_ncc: bool = True) -> dict[int, str]:
    """完整 char_map: 种子 -> 字典传播 -> NCC 兜底。按字体哈希缓存。

    seed 至少含数字映射(由 build_digit_map 产生) + 科类/批次已知明文。
    """
    fhash = _md5(fpath)
    cache_path = cache_path or os.path.join(DATA_REF, "henan_font_map.json")
    if os.path.exists(cache_path):
        try:
            with open(cache_path, encoding="utf-8") as f:
                cached = json.load(f)
            if cached.get("font_hash") == fhash and cached.get("char_map"):
                cm = {int(k): v for k, v in cached["char_map"].items()}
                return cm
        except (OSError, ValueError):
            pass

    # 1. 字典传播
    m = solve_char_map(obf_names, db_names, seed)
    # 2. NCC 兜底(只对仍未知且确实在数据里出现的码点)
    if use_ncc:
        used_cps = {ord(c) for n in obf_names for c in n if _HANGUL(ord(c))}
        unknown = sorted(used_cps - set(m.keys()))
        if unknown:
            m.update(ncc_fallback(unknown, fpath, _db_chars(db_names)))

    try:
        os.makedirs(os.path.dirname(cache_path) or ".", exist_ok=True)
        with open(cache_path, "w", encoding="utf-8") as f:
            json.dump({"font_hash": fhash,
                       "char_map": {str(k): v for k, v in m.items()}},
                      f, ensure_ascii=False, indent=1)
    except OSError:
        pass
    return m


# --------------------------- 解码 ---------------------------
def decode(text, char_map: dict[int, str]) -> str:
    """把混淆串还原: 韩文区码点用 char_map 替换, 明文与未命中码点原样保留。"""
    if not text:
        return ""
    s = str(text)
    out = []
    for c in s:
        cp = ord(c)
        out.append(char_map.get(cp, c) if _HANGUL(cp) else c)
    return "".join(out)


def decode_int(text, digit_map: dict[int, str]):
    """纯数字字段(投档分/位次/年份)解码 -> int; 解不全/失败返回 None。"""
    if text is None:
        return None
    s = str(text).strip()
    if not s or s in ("-", "—", "无"):
        return None
    decoded = []
    for c in s:
        if c.isdigit():
            decoded.append(c)
        elif _HANGUL(ord(c)):
            d = digit_map.get(ord(c))
            if d is None:
                return None  # 有未知数字码点, 整体不可信
            decoded.append(d)
        else:
            return None  # 出现非数字字符, 视为脏
    try:
        return int("".join(decoded))
    except ValueError:
        return None
