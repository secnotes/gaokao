"""省 / 科类常量与 slug 映射。

slug 同时被 Python(生成文件名) 与 前端(拼请求路径) 使用,
**两侧必须保持一致**。前端对应文件: js/constants.js
"""

# 高考模式(仅作参考标注, 不强制约束科类)
MODEL_3_3 = "3+3"
MODEL_3_1_2 = "3+1+2"
MODEL_OLD = "传统高考"

# 省份: (code 拼音 slug, 名称, 当前高考模式)
# code 必须是 URL 安全的 ASCII, 用作目录名与请求路径。
PROVINCES = [
    ("beijing",      "北京",   MODEL_3_3),
    ("tianjin",      "天津",   MODEL_3_3),
    ("shanghai",     "上海",   MODEL_3_3),
    ("zhejiang",     "浙江",   MODEL_3_3),
    ("shandong",     "山东",   MODEL_3_3),
    ("hainan",       "海南",   MODEL_3_3),
    ("hebei",        "河北",   MODEL_3_1_2),
    ("liaoning",     "辽宁",   MODEL_3_1_2),
    ("jiangsu",      "江苏",   MODEL_3_1_2),
    ("fujian",       "福建",   MODEL_3_1_2),
    ("hubei",        "湖北",   MODEL_3_1_2),
    ("hunan",        "湖南",   MODEL_3_1_2),
    ("guangdong",    "广东",   MODEL_3_1_2),
    ("chongqing",    "重庆",   MODEL_3_1_2),
    ("anhui",        "安徽",   MODEL_3_1_2),
    ("gansu",        "甘肃",   MODEL_3_1_2),
    ("jilin",        "吉林",   MODEL_3_1_2),
    ("heilongjiang", "黑龙江", MODEL_3_1_2),
    ("jiangxi",      "江西",   MODEL_3_1_2),
    ("guizhou",      "贵州",   MODEL_3_1_2),
    ("guangxi",      "广西",   MODEL_3_1_2),
    ("yunnan",       "云南",   MODEL_3_1_2),
    ("sichuan",      "四川",   MODEL_3_1_2),
    ("shanxi",       "山西",   MODEL_3_1_2),   # 第三批新高考(2022启动, 2025首考): 2025+ 为 3+1+2; 2024 仍为传统高考(文/理, 一本A1/B、二本A/B/C)
    ("shaanxi",      "陕西",   MODEL_3_1_2),   # 陕西
    ("neimenggu",    "内蒙古", MODEL_3_1_2),
    ("qinghai",      "青海",   MODEL_3_1_2),
    ("ningxia",      "宁夏",   MODEL_3_1_2),
    ("xinjiang",     "新疆",   MODEL_OLD),
    ("henan",        "河南",   MODEL_3_1_2),
    ("xizang",       "西藏",   MODEL_3_1_2),
]

PROVINCE_CODE = {name: code for code, name, _ in PROVINCES}   # 名称 -> slug
PROVINCE_NAME = {code: name for code, name, _ in PROVINCES}   # slug -> 名称
PROVINCE_MODEL = {code: model for code, _, model in PROVINCES}
PROVINCE_ORDER = {code: i for i, (code, _, _) in enumerate(PROVINCES)}

# 科类: (slug, 中文名)
CATEGORIES = [
    ("physics",       "物理类"),
    ("history",       "历史类"),
    ("science",       "理科"),
    ("arts",          "文科"),
    ("comprehensive", "综合"),
]
CATEGORY_SLUG = {name: slug for slug, name in CATEGORIES}   # 中文名 -> slug
CATEGORY_NAME = {slug: name for slug, name in CATEGORIES}   # slug -> 中文名

# 批次: 本项目聚焦"普通批"。新高考多为"本科批", 老高考为"本科一批"等。
# 各省/年份/科类下可能并存多个批次, 但本项目按"本科 / 专科"二分。
# 具体名称随数据写入 Record.batch, slug 推断见 batch_slug().
BATCH_LEVELS = [
    # (level slug, 中文标签, 匹配关键字)
    # 老高考本科分一批/二批(新疆等)作独立层次, 便于前端按批筛选; 须在 benke 前
    # (本科一批/二批 关键字比 本科批 更具体, 先匹配)
    ("benke1",  "本科一批", ["本科一批次", "本科一批"]),
    ("benke2",  "本科二批", ["本科二批次", "本科二批"]),
    ("benke",   "本科", ["普通本科批", "本科批", "本科批次",
                         "本科提前批", "普通批", "第一段", "第1次"]),
    ("zhuanke", "专科", ["普通高职（专科）批", "普通专科批", "专科批",
                         "高职专科批", "专科批次", "普通高职批", "专科", "高职高专", "第二段", "第2次"]),
]


def batch_slug(batch: str) -> str:
    """把 Record.batch(原始中文批次名) 归一到 本科/专科 二分 slug。
    先检查专科(避免"普通批"等宽泛词误匹配本科), 再检查本科。"""
    if not batch:
        return "benke"
    # 先专科(高职高专/专科 等), 再本科(避免"普通批"误匹配)
    for slug, _label, kws in BATCH_LEVELS:
        if slug == "zhuanke":
            for kw in kws:
                if kw in batch:
                    return slug
    for slug, _label, kws in BATCH_LEVELS:
        for kw in kws:
            if kw in batch:
                return slug
    # 默认按"普通批"算本科
    return "benke"


# 前端常量(与 js/constants.js 保持一致):
BATCH_NAME = {slug: label for slug, label, _kws in BATCH_LEVELS}   # slug -> 中文
BATCH_SLUG = {label: slug for slug, label, _kws in BATCH_LEVELS}   # 中文 -> slug
BATCH_ORDER = ["benke", "benke1", "benke2", "zhuanke"]     # 默认显示顺序
