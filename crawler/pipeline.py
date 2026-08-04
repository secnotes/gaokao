"""导出管线: Record 列表 -> JSON 数据集 + 目录索引。

产出布局(data_dir 默认为项目根的 data/):
    data/
      index.json                                  # 省份/年份/科类/层次目录(前端加载)
      schools_index.json                          # 全部学校清单(搜索联想用)
      by_province/<省slug>/<年>_<科类slug>_<层次slug>.json
      by_school/<学校代码>.json
"""

from __future__ import annotations

import json
import os
import shutil
from collections import defaultdict

from .base import Record
from .constants import (
    PROVINCE_CODE, PROVINCE_MODEL, PROVINCE_NAME, PROVINCE_ORDER,
    CATEGORY_SLUG, BATCH_ORDER, BATCH_NAME, batch_slug,
)


def _dedupe(records: list[Record]) -> list[Record]:
    """同(年/省/科类/批次/校/专业组/校名/分数)只保留信息最完整的一条。

    key 含 school_name: 区分同国标码的多招生单位(本部/校区/分校), 它们专业组
    编号会重复(如山东大学 003 vs 山东大学威海分校 003), 不加 school_name 会丢后者。
    key 含 min_score: 福建(等)major_group 存的是选考要求代号而非唯一组号, 同校多个
    同要求专业组会撞 (校/组/校名) 三键被合并丢分; 加分数后, 分数不同的不同专业组
    各保留一条(仅同分才视为同一组合并)。其它省 major_group 为唯一组号/专业代号,
    (校,组,校名) 已全省唯一, 加分数为纯 no-op。"""
    best: dict[tuple, Record] = {}

    def completeness(r: Record) -> int:
        return (r.min_score is not None) + (r.min_rank is not None)

    for r in records:
        key = (r.year, r.province, r.category, r.batch,
               r.school_code, r.major_group or "", r.school_name, r.min_score)
        cur = best.get(key)
        if cur is None or completeness(r) > completeness(cur):
            best[key] = r
    return list(best.values())


def _prov_code(name: str) -> str:
    code = PROVINCE_CODE.get(name)
    if not code:
        print(f"[warn] 未知省份「{name}」, 暂存为 'other'; 请在 constants.PROVINCES 登记")
        return "other"
    return code


def _by_province_record(r: Record) -> dict:
    """按省文件里单条记录的精简结构。"""
    return {
        "school_code": r.school_code,
        "school_name": r.school_name,
        "school_province": r.school_province,
        "min_score": r.min_score,
        "min_rank": r.min_rank,
        "major_group": r.major_group,
        "tags": r.tags,
        "note": r.note,
        "origin": r.origin,                 # 数据溯源: ocr/cleaned/llm/unrepaired
        "fixes": r.fixes,                   # 具体修复项
    }


def _by_school_record(r: Record) -> dict:
    """按校文件里单条记录的结构(去掉学校自身冗余字段)。

    保留 school_name: 同国标码的多招生单位(本部/校区/分校)需靠校名区分,
    否则同 code 同 mg 的本部与校区会被去重丢失。"""
    return {
        "school_name": r.school_name,
        "year": r.year,
        "province": r.province,
        "category": r.category,
        "batch": r.batch,
        "min_score": r.min_score,
        "min_rank": r.min_rank,
        "major_group": r.major_group,
        "note": r.note,
        "origin": r.origin,
        "fixes": r.fixes,
    }


def write_dataset(records: list[Record], data_dir: str = "data") -> int:
    """写出全部 JSON 文件并重建索引, 返回(去重后)记录数。"""
    records = _dedupe(records)
    os.makedirs(data_dir, exist_ok=True)

    prov_groups: dict[tuple, list[Record]] = defaultdict(list)
    school_groups: dict[str, list[Record]] = defaultdict(list)
    for r in records:
        bslug = batch_slug(r.batch)
        prov_groups[(r.province, r.year, r.category, bslug)].append(r)
        school_groups[r.school_code].append(r)

    # —— 按省/年/科类/层次 写出 ——
    prov_dir = os.path.join(data_dir, "by_province")
    for (prov, year, cat, bslug), recs in prov_groups.items():
        code = _prov_code(prov)
        cslug = CATEGORY_SLUG.get(cat, "other")
        out_dir = os.path.join(prov_dir, code)
        os.makedirs(out_dir, exist_ok=True)
        recs_sorted = sorted(
            recs,
            key=lambda x: (-(x.min_score or 0), x.school_name),
        )
        payload = {
            "province": prov,
            "year": year,
            "category": cat,
            "batch": recs_sorted[0].batch,        # 原始中文批次名
            "level": bslug,                        # 本科/专科 slug
            "level_name": BATCH_NAME.get(bslug, "本科"),
            "count": len(recs_sorted),
            "records": [_by_province_record(r) for r in recs_sorted],
        }
        path = os.path.join(out_dir, f"{year}_{cslug}_{bslug}.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)

    # —— 按校 写出(与已有文件合并, 支持增量/跨省爬取) + 学校索引 ——
    sch_dir = os.path.join(data_dir, "by_school")
    os.makedirs(sch_dir, exist_ok=True)
    for code, recs in school_groups.items():
        new_recs = [_by_school_record(r) for r in recs]
        path = os.path.join(sch_dir, f"{code}.json")
        # 读取该学校已有记录(其它省份/年份), 与本次合并
        existing_recs = []
        if os.path.exists(path):
            try:
                with open(path, encoding="utf-8") as f:
                    existing_recs = json.load(f).get("records", [])
            except (OSError, ValueError):
                existing_recs = []
        # 同键以"本次新数据"为准(覆盖刷新)
        merged = _merge_school_records(existing_recs, new_recs)
        merged.sort(key=lambda x: (x["year"], x["province"], x["category"]))
        first = recs[0]
        payload = {
            "school_code": code,
            "school_name": first.school_name,
            "school_province": first.school_province,
            "tags": first.tags,
            "count": len(merged),
            "records": merged,
        }
        with open(path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)

    _rebuild_schools_index(data_dir)
    build_index(data_dir)
    print(f"[done] 写出 {len(records)} 条记录, "
          f"{len(prov_groups)} 个省/年/科类文件, "
          f"{len(school_groups)} 所学校")
    return len(records)


def _school_record_key(r: dict) -> tuple:
    # 含 min_score: 与 _dedupe 一致, 防福建(要求代号型 major_group)同校多组在
    # by_school 合并时被压成一条。其它省 (校,组,校名) 唯一, 不受影响。
    return (r.get("year"), r.get("province"), r.get("category"),
            r.get("batch"), r.get("major_group") or "", r.get("school_name"),
            r.get("min_score"))


def _dim_key(r: dict) -> tuple:
    """by_school 记录 -> (省, 年, 科类, 层次 slug) 维度键。

    与 by_province 的文件粒度一一对应(一个 by_province 文件 = 一个维度)。
    用于"维度替换"合并: 同维度重爬时整体清旧, 而非逐键叠加。
    """
    return (r.get("province"), r.get("year"), r.get("category"),
            batch_slug(r.get("batch", "")))


def _merge_school_records(existing: list[dict], new: list[dict]) -> list[dict]:
    """合并 by_school 记录: 本次产出的(省/年/科类/层次)维度整体替换,
    其它维度(跨省/年/科类/层次)的旧记录保留; 同键以新数据为准。

    用"维度替换"而非"逐键合并": 重爬同一维度时, 该维度的旧记录会被整体清除,
    避免 by_school 累积 by_province 已不再产出的脏记录(如重跑后专业组变更、
    早期 bug 误挂的批次)。其余维度的旧记录原样保留(支持增量/跨省爬取)。
    """
    new_dims = {_dim_key(r) for r in new}
    by_key: dict[tuple, dict] = {}
    for r in existing:
        if _dim_key(r) in new_dims:
            continue                  # 本次会重写该维度, 丢弃旧记录
        by_key[_school_record_key(r)] = r
    for r in new:                     # 新数据覆盖同键
        by_key[_school_record_key(r)] = r
    return list(by_key.values())


def _rebuild_schools_index(data_dir: str) -> None:
    """扫描 by_school/*.json 重建 schools_index.json(含所有省份的学校)。

    同一 code 下若有多个招生单位(本部/校区/分校, school_name 不同), 各校名都
    进索引, 便于搜索"威海分校"也能命中山东大学(10422)。"""
    sch_dir = os.path.join(data_dir, "by_school")
    index = []
    if os.path.isdir(sch_dir):
        for fn in os.listdir(sch_dir):
            if not fn.endswith(".json"):
                continue
            try:
                with open(os.path.join(sch_dir, fn), encoding="utf-8") as f:
                    d = json.load(f)
            except (OSError, ValueError):
                continue
            code = d.get("school_code", fn[:-5])
            prov = d.get("school_province", "")
            tags = d.get("tags", [])
            names = {d.get("school_name", "")}
            for r in d.get("records", []):
                if r.get("school_name"):
                    names.add(r["school_name"])
            for nm in names:
                if nm:
                    index.append({
                        "school_code": code,
                        "school_name": nm,
                        "school_province": prov,
                        "tags": tags,
                    })
    index.sort(key=lambda s: s["school_name"])
    with open(os.path.join(data_dir, "schools_index.json"), "w", encoding="utf-8") as f:
        json.dump(index, f, ensure_ascii=False, indent=2)


def rebuild_by_school(data_dir: str = "data") -> int:
    """从 by_province 完全重建 by_school/ + schools_index.json。

    by_province 是 source of truth; by_school 历史累积的脏记录(重爬后未清理、
    早期 bug 误挂的批次等)会被清空。用于一次性清理, 或怀疑 by_school 与
    by_province 不一致时手动跑:
        python -m crawler.cli rebuild-schools
    返回重建的学校数。
    """
    base = os.path.join(data_dir, "by_province")
    sch_dir = os.path.join(data_dir, "by_school")

    groups: dict[str, list[dict]] = defaultdict(list)
    meta: dict[str, dict] = {}
    if os.path.isdir(base):
        for code in sorted(os.listdir(base)):           # 排序保证确定性
            d = os.path.join(base, code)
            if not os.path.isdir(d):
                continue
            for fn in sorted(os.listdir(d)):
                if not fn.endswith(".json"):
                    continue
                with open(os.path.join(d, fn), encoding="utf-8") as f:
                    p = json.load(f)
                prov, year, cat, batch = (p["province"], p["year"],
                                          p["category"], p["batch"])
                for r in p["records"]:
                    sc = r["school_code"]
                    groups[sc].append({
                        "school_name": r["school_name"],
                        "year": year, "province": prov,
                        "category": cat, "batch": batch,
                        "min_score": r["min_score"], "min_rank": r["min_rank"],
                        "major_group": r.get("major_group"),
                        "note": r.get("note"),
                        "origin": r.get("origin", "ocr"),
                        "fixes": r.get("fixes", []),
                    })
                    meta.setdefault(sc, {                # 取该 code 首次出现的元信息
                        "school_name": r["school_name"],
                        "school_province": r.get("school_province", ""),
                        "tags": r.get("tags", []),
                    })

    # 清空旧 by_school 再重写(丢弃纯脏数据的孤儿文件)
    if os.path.isdir(sch_dir):
        shutil.rmtree(sch_dir)
    os.makedirs(sch_dir, exist_ok=True)
    for code, recs in groups.items():
        recs.sort(key=lambda x: (x["year"], x["province"], x["category"]))
        m = meta[code]
        payload = {
            "school_code": code,
            "school_name": m["school_name"],
            "school_province": m["school_province"],
            "tags": m["tags"],
            "count": len(recs),
            "records": recs,
        }
        with open(os.path.join(sch_dir, f"{code}.json"), "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)

    _rebuild_schools_index(data_dir)
    n_recs = sum(len(v) for v in groups.values())
    print(f"[done] 重建 by_school: {len(groups)} 所学校, {n_recs} 条记录 (<- by_province)")
    return len(groups)


def build_index(data_dir: str = "data") -> None:
    """扫描 by_province/ 目录, 重建 index.json(供前端填充下拉)。

    新版结构: 每个省份下按 (year, category) 聚合可用批次, 前端用来填
    "层次(本科/专科)"下拉。
        {
          "code": "anhui", "name": "安徽", "model": "3+1+2",
          "years": {
            "2026": {
              "物理类": ["本科", "专科"],
              "历史类": ["本科", "专科"]
            },
            ...
          }
        }
    """
    base = os.path.join(data_dir, "by_province")
    if not os.path.isdir(base):
        # 没有数据时也写一个空索引, 保证前端不报错
        with open(os.path.join(data_dir, "index.json"), "w", encoding="utf-8") as f:
            json.dump({"provinces": []}, f, ensure_ascii=False, indent=2)
        return

    # code -> year -> category -> set(level_name)
    prov_tree: dict = defaultdict(lambda: defaultdict(lambda: defaultdict(set)))
    prov_name: dict[str, str] = {}

    for code in os.listdir(base):
        d = os.path.join(base, code)
        if not os.path.isdir(d):
            continue
        for fn in os.listdir(d):
            if not fn.endswith(".json"):
                continue
            with open(os.path.join(d, fn), encoding="utf-8") as f:
                payload = json.load(f)
            year = int(payload["year"])
            cat = payload["category"]
            level_name = payload.get("level_name") or BATCH_NAME.get(batch_slug(payload.get("batch", "")), "本科")
            prov_name[code] = payload["province"]
            prov_tree[code][year][cat].add(level_name)

    provinces = []
    for code, years in prov_tree.items():
        year_map = {}
        for y, cats in sorted(years.items(), reverse=True):
            cat_map = {}
            for cat, lvl_set in sorted(cats.items()):
                # 按 BATCH_ORDER 固定显示顺序
                ordered = [lvl for lvl in (
                    BATCH_NAME.get(b, b) for b in BATCH_ORDER
                ) if lvl in lvl_set]
                # 补漏(未来加新层次时仍能展示)
                for extra in lvl_set:
                    if extra not in ordered:
                        ordered.append(extra)
                cat_map[cat] = ordered
            year_map[str(y)] = cat_map
        provinces.append({
            "code": code,
            "name": prov_name.get(code, PROVINCE_NAME.get(code, code)),
            "model": PROVINCE_MODEL.get(code, ""),
            "years": year_map,
        })
    provinces.sort(key=lambda p: p["code"])  # 按拼音(code)排序

    with open(os.path.join(data_dir, "index.json"), "w", encoding="utf-8") as f:
        json.dump({"provinces": provinces}, f, ensure_ascii=False, indent=2)
