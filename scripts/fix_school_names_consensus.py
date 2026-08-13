"""用广东+重庆+贵州的干净数据做共识校名参照，修正安徽 OCR 校名变体。

v3: 年份感知(2024 安徽只用 2024 三省共识) + 剥合作办学后缀 + 修括号残缺 campus_key。

只修正"OCR 写法变体"(缺括号/错括号), 不修正"改名"(跨年时间差异)。
用法：
    python scripts/fix_school_names_consensus.py          # 执行修正
    python scripts/fix_school_names_consensus.py --dry    # 仅预览
"""

import json
import os
import re
import sys
from collections import defaultdict, Counter

CONSENSUS_PROVINCES = {"广东", "重庆", "贵州"}
ANHUI_DIR = "data/by_province/anhui"

# 从校名中剥掉的备注后缀(不应出现在 school_name 的"身份"里)
_STRIP_SUFFIX = re.compile(r"[（(](?:中外合作[^）()]*|合作办学|高校专项[^）()]*|国家专项[^）()]*|地方专项[^）()]*|民族班[^）()]*|预科[^）()]*|定向[^）()]*|组\d+)[)）]")


def _clean_identity(name):
    """剥掉合作办学/专项/组号等备注后缀, 只留"校名+校区"身份。"""
    return _STRIP_SUFFIX.sub("", name).strip()


def _campus_key(name):
    """从校名提取校区/分校标识。

    先剥备注后缀, 再提取括号内容(排除备注词), 再找无括号的校区/分校/医学部后缀。
    括号残缺(如"沙河校区)"缺前括号)也能靠后缀模式识别。
    """
    s = _clean_identity(name)
    # 去尾部孤立闭括号(OCR 残缺"沙河校区)" 等), 但不动配对的括号
    if s.count("）") > s.count("（"):
        s = s[:-1]  # 只去一个多余的右括号
    parens = re.findall(r"[（(]([^）()]*)[)）]", s)
    campus_parts = []
    # 备注词: 这些是招生类型备注, 不是校区/地名身份
    REMARK_KW = ("中外合作", "合作办学", "专项", "高校专项", "国家专项", "地方专项",
                 "民族班", "预科", "定向", "原佛山", "原顺德", "原广州")
    for p in parens:
        p = p.strip()
        if not p or re.fullmatch(r"\d+", p):
            continue
        if any(kw in p for kw in REMARK_KW):
            continue
        # 保留地名/校区名(深圳/威海/保定/珠海校区/宣城校区/沙河校区...)
        campus_parts.append(p)
    # 无括号的校区/分校后缀(如"东北大学秦皇岛分校"/"电子科技大学沙河校区")
    for kw in ("分校", "校区"):
        m = re.search(rf"([一-鿿]{{2,8}}{kw})$", s.rstrip("）)】"))
        if m:
            campus_parts.append(m.group(1))
    # 医学部/医学院后缀
    for kw in ("医学部", "医学院"):
        if kw in s and kw not in str(campus_parts):
            campus_parts.append(kw)
            break
    return tuple(sorted(set(campus_parts))) if campus_parts else ()


def build_consensus_by_year():
    """按年份+code+campus_key 分组取多数票校名(剥备注后)。"""
    # year -> (code, campus_key) -> Counter({name: count})
    by_year = defaultdict(lambda: defaultdict(Counter))

    for prov_dir in sorted(os.listdir("data/by_province")):
        d = os.path.join("data/by_province", prov_dir)
        if not os.path.isdir(d):
            continue
        for fn in sorted(os.listdir(d)):
            if not fn.endswith(".json"):
                continue
            try:
                data = json.load(open(os.path.join(d, fn), encoding="utf-8"))
            except Exception:
                continue
            prov = data.get("province")
            year = data.get("year")
            if prov not in CONSENSUS_PROVINCES or not year:
                continue
            for r in data["records"]:
                code = r.get("school_code", "")
                name = r.get("school_name", "")
                if not code or code.startswith("s_") or not name:
                    continue
                identity = _clean_identity(name)   # 剥备注后存纯身份
                ck = _campus_key(name)
                by_year[year][(code, ck)][identity] += 1

    # 取每组多数票
    consensus = {}  # year -> (code, campus_key) -> standard_identity
    for year, groups in by_year.items():
        consensus[year] = {}
        for key, counter in groups.items():
            consensus[year][key] = counter.most_common(1)[0][0]
        print(f"  {year} 年共识: {len(consensus[year])} 个标准校名")

    return consensus


def fix_anhui(consensus_by_year, dry_run=False):
    total_fixed = 0
    total_checked = 0
    diff_samples = []

    for fn in sorted(os.listdir(ANHUI_DIR)):
        if not fn.endswith(".json"):
            continue
        path = os.path.join(ANHUI_DIR, fn)
        d = json.load(open(path, encoding="utf-8"))
        year = d.get("year")
        cons = consensus_by_year.get(year, {})
        if not cons:
            print(f"  [skip] {fn}: {year} 年无共识数据")
            continue
        changed = False

        for r in d["records"]:
            total_checked += 1
            code = r.get("school_code", "")
            name = r.get("school_name", "")
            if not code or code.startswith("s_"):
                continue
            ck = _campus_key(name)
            std = cons.get((code, ck))
            if not std:
                continue
            old_identity = _clean_identity(name)
            if old_identity != std:
                # 修正: 只改 school_name 的身份部分, 保留原备注后缀(如有)
                # 从原 name 里提取备注(非身份括号)
                old_suffix = name[len(_clean_identity(name).rstrip()):].strip() if old_identity in name else ""
                new_name = std + (f"（{old_suffix}）" if old_suffix else "")
                # 简化: 如果原 name 含备注(中外合作等), 保留; 否则直接用 std
                # 实际上 school_name 里不应有备注(已归 note), 所以直接用 std
                new_name = std
                if len(diff_samples) < 40:
                    diff_samples.append((fn[:28], code, name, new_name))
                r["school_name"] = new_name
                total_fixed += 1
                changed = True

        if changed and not dry_run:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(d, f, ensure_ascii=False, indent=2)

    print(f"\n{'文件':<30} {'代号':<8} {'原校名':<28} → {'标准校名'}")
    print("-" * 100)
    for fn, code, old, new in diff_samples:
        print(f"  {fn:<28} {code:<8} {old:<28} → {new}")

    print(f"\n[结果] 检查 {total_checked} 条, 修正 {total_fixed} 条")
    if dry_run:
        print("[dry-run] 未写入文件")
    return total_fixed


def main():
    dry = "--dry" in sys.argv
    print("[共识] 按年份构建(2024 安徽只用 2024 三省共识, 避免跨年改名):")
    consensus = build_consensus_by_year()
    fix_anhui(consensus, dry_run=dry)
    if not dry:
        print("\n[提示] 建议重跑: python -m crawler.cli rebuild-schools")


if __name__ == "__main__":
    main()
