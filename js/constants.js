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
// 注: 项目聚焦"普通批", 因此简化为本科 / 专科 二分。
GK.BATCH_SLUG = {
  "本科": "benke",
  "专科": "zhuanke",
};
GK.BATCH_NAME = { benke: "本科", zhuanke: "专科" };
GK.BATCH_ORDER = ["本科", "专科"];   // 默认显示顺序
GK.DEFAULT_BATCH = "本科";            // 首次进入视图一的默认层次
