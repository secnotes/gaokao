// 全局配置。与 crawler/constants.py 保持一致。
window.GK = window.GK || {};

// 数据目录(相对 index.html)。默认 data/, 由爬虫写出到该目录。
GK.DATA_DIR = "data";

// 科类中文名 -> slug, 用于拼请求路径。与 Python 侧 CATEGORY_SLUG 一致。
GK.CATEGORY_SLUG = {
  "物理类": "physics",
  "历史类": "history",
  "理科":   "science",
  "文科":   "arts",
  "综合":   "comprehensive",
};

// 层次(本科 / 专科)中文名 -> slug。与 Python 侧 BATCH_SLUG 一致。
// 老高考省份(新疆)本科分一批/二批, 作独立层次便于按批筛选。
GK.BATCH_SLUG = {
  "本科": "benke",
  "本科一批": "benke1",
  "本科二批": "benke2",
  "专科": "zhuanke",
};
GK.BATCH_NAME = { benke: "本科", benke1: "本科一批", benke2: "本科二批", zhuanke: "专科" };
GK.BATCH_ORDER = ["本科", "本科一批", "本科二批", "专科"];   // 默认显示顺序
GK.DEFAULT_BATCH = "本科";            // 首次进入视图一的默认层次
