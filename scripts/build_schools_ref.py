"""从教育部《全国普通高等学校名单》xls 生成 data_ref/schools.csv。

用途: 作为 OCR 时的"学校字典"参考 —— 把 OCR 出的校名解析成国标码(跨省稳定主键),
并支持模糊纠错(如 安庚学院 -> 安康学院)。只保留本科(投档表为本科批)。

数据来源: data_ref/W020240621412769813275.xls (教育部, 截至 2024-06-20)
输出: data_ref/schools.csv  列 = code,name,province
  code = 国标码(学校标识码末5位), name = 学校名称, province = 所在省份
"""
import csv
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import xlrd  # type: ignore

SRC = os.path.join("data_ref", "W020260618416094865984.xls")  # 教育部 2026-06 名单
DST = os.path.join("data_ref", "schools.csv")

# 省份名规整: 去掉括号 + 行政区划后缀
SUFFIX = re.compile(r"（.*?$|\s*$")
PROV_TAIL = re.compile(r"(壮族自治区|维吾尔自治区|回族自治区|自治区|省|市)$")


def norm_province(header: str) -> str:
    name = SUFFIX.sub("", header).strip()
    return PROV_TAIL.sub("", name).strip()


def to_code(raw) -> str:
    s = str(int(raw)) if isinstance(raw, float) else str(raw).strip()
    return s[-5:]


def main():
    sh = xlrd.open_workbook(SRC).sheet_by_index(0)
    province = ""
    rows = []
    for r in range(sh.nrows):
        c0 = sh.cell_value(r, 0)
        # 分区表头行: "XX省（N所）"
        if isinstance(c0, str) and re.search(r"[省市自治区]\s*（\d+所）", c0):
            province = norm_province(c0)
            continue
        # 数据行: 序号为数字
        try:
            int(float(c0))
        except (ValueError, TypeError):
            continue
        name = str(sh.cell_value(r, 1)).strip()
        code = to_code(sh.cell_value(r, 2))
        level = str(sh.cell_value(r, 5)).strip() or "本科"   # 本/专科都保留
        remark = str(sh.cell_value(r, 6)).strip()             # 备注: 民办/中外合作办学...
        if name and code:
            rows.append((code, name, province, level, remark))

    with open(DST, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["code", "name", "province", "level", "remark"])
        w.writerows(rows)
    n_bk = sum(1 for r in rows if r[3] == "本科")
    n_zk = sum(1 for r in rows if r[3] == "专科")
    n_mb = sum(1 for r in rows if "民办" in r[4])
    print(f"写出 {len(rows)} 所高校 (本科 {n_bk} + 专科 {n_zk}, 民办 {n_mb}) -> {DST}")
    # 抽样
    for code, name, prov, lv, rk in rows[:3] + rows[-3:]:
        print(f"  {code}  {name}  {prov}  {lv}  {rk}")


if __name__ == "__main__":
    main()
