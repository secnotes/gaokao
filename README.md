# 高考投档线查询

收集各省历年高考**普通批**最低投档线，并提供一个纯静态查询页面：
- **按省份查学校**：选 省份 / 年份 / 科类，列出所有高校的最低投档线与位次。
- **按学校查分数**：搜索学校名，查看其在各省各年的投档线 / 位次。

> 技术选型：**纯静态站点 + JSON 数据**（无后端、无构建步骤）。爬虫用 Python。
## 背景

高考，距离我已经很遥远了，但有时也感觉很近。每年有一些亲戚朋友家的孩子高考，填报志愿，发现官方提供的投档线数据较难查询，有些省份是图片，有些省份是PDF。纵然也有各种教育机构，自己整理成表格，但原始数据往往没有免费对外公开。虽然有些省份已不再对外公开最低录取分数线（投档线），但是投档线仍然是学生填报志愿的一个重要参考。为此，我们设计了这样一个项目，自动化获取、更新并清洗全国各个省份的高考投档线数据，用户可以通过[在线网页](https://secnotes.github.io/gaokao/)轻松筛选和查询高校投档线。这是一个信息爆炸且志愿容错率较高的时代，愿不再有考生因信息不对称而填错志愿。

## 快速开始

```bash
python3 -m http.server 8000    # 在项目根起本地服务
# 浏览器打开 http://localhost:8000
```

> 必须通过 HTTP 服务打开（直接双击 index.html 会因 `file://` 跨域而无法读取 JSON）。

## 爬虫框架

各省考试院发布形态各异（图片 / Excel / PDF / HTML 表格），因此**每省一个独立模块**，各写各的采集逻辑，共享同一套导出管线。

新增省份：在 `crawler/sources/<拼音代码>.py` 中定义 `PROVINCE` 常量 + `class Crawler(BaseCrawler)`，实现 `fetch() -> list[Record]` 即可被自动发现。

```bash
python -m crawler.cli provinces                              # 查看已注册省份
python -m crawler.cli run-province anhui --kwargs year=2026 category=物理类  # 运行某省
python -m crawler.cli index                                 # 重建索引
python -m crawler.cli rebuild-schools                       # 从 by_province 重建 by_school
```

### Record 字段

| 字段 | 含义 |
|---|---|
| `school_code` / `school_name` / `school_province` | 院校国标码 / 名称 / 所在地 |
| `year` / `province` / `category` / `batch` | 录取年份 / 录取省份 / 科类 / 批次 |
| `min_score` / `min_rank` | 最低投档分 / 最低位次 |
| `tags` | 985 / 211 / 双一流 / 民办 |
| `major_group` | 专业组（新高考，可选） |
| `note` | 备注（如中外合作办学，可选） |
| `origin` / `fixes` | 数据溯源（ocr/cleaned/llm/unrepaired）+ 具体修复项 |

### 科类 slug 对照（前后端必须一致）

| 中文 | slug | 中文 | slug |
|---|---|---|---|
| 物理类 | `physics` | 理科 | `science` |
| 历史类 | `history` | 文科 | `arts` |
| 综合 | `comprehensive` | | |

## 教育部高校名单

按年份使用对应名单（`data_ref/schools_<year>.csv`），由 `scripts/build_schools_ref.py` 从教育部 xls 生成。名单外补充（`data_ref/extra_schools.csv`）为军队院校。

```bash
python scripts/build_schools_ref.py    # 重新生成(交互选择年份)
```
## 已收录省份

| 省份 | 模式 | 数据形态 | 数据量 |
|---|---|---|---|
| 安徽 | 3+1+2 | 图片 OCR | 21879 条 |
| 湖北 | 3+1+2 | PDF | 18608 条 |
| 浙江 | 3+3 | xls | 74997 条 |
| 江苏 | 3+1+2 | PDF + xls | 16726 条 |
| 山东 | 3+3 | xls | 83572 条 |
| 河南 | 3+1+2 | 接口（JSON，字体反爬） | 6506 条 |
| 福建 | 3+1+2 | 图片 / 图片型 PDF | 28903 条 |
| 广东 | 3+1+2 | 文本型 PDF（2024 zip / 2025-2026 PDF 附件） | 22359 条 |
| 湖南 | 3+1+2 | xlsx（2026 zip / 2024-2025 直接附件） | 23122 条 |
| 广西 | 3+1+2 | 文章内嵌 HTML 表格 | 21716 条 |
| 海南 | 3+3 | xls 附件 / 内嵌 HTML 表格 | 9201 条 |
| 重庆 | 3+1+2 | 文本型 PDF 附件 | 65658 条 |
| 贵州 | 3+1+2 | 文本型 PDF 附件 | 110446 条 |
| 新疆 | 传统高考 | 文本型 PDF 附件（2026；2024-2025 图片待 OCR） | 1537 条 |
| 内蒙古 | 3+1+2 | AJAX 加载 td.json | 5136 条 |
| 山西 | 3+1+2 | 文本型 PDF 附件 | 16026 条 |
| 辽宁 | 3+1+2 | xlsx 附件（OLE2 经 LibreOffice 转） | 60808 条 |
| 黑龙江 | 3+1+2 | xlsx 附件（download.jsp 需 Referer） | 15052 条 |
| 河北 | 3+1+2 | xlsx 附件（tzgg 当年 + wnsj 往年） | 140776 条 |
| 北京 | 3+3 | PDF / 内嵌 HTML 表格 | 6003 条 |
| 上海 | 3+3 | PDF 附件（cdn/www 直链） | 4376 条 |


## 未收录省份

全国 31 个高考省份中，目前收录 21 个（上表），其余 10 个因以下原因暂未收录：

- **官方不公布院校投档线**（仅省控线/一分段表/按考生查询，无按校投档线清单）：**陕西、四川、西藏、吉林**。
- **官方宣布停止公布投档线**（2025/2026 起，改为考生本人查询，"破除五唯"）：**甘肃、云南、青海、江西、宁夏**。
- **数据在志愿辅助系统（非公开文章/PDF）**：**天津**（院校录取最低分在志愿辅助系统查询，仅志愿填报期开放）。

## 文档

| 文件 | 说明 |
|---|---|
| [docs/data_sources.md](docs/data_sources.md) | 各省数据来源、采集方式、记录数统计、未收录省份说明 |
| [docs/anhui_crawler.md](docs/anhui_crawler.md) | 安徽爬虫技术细节（图片 + Umi-OCR + LLM 兜底） |
| [docs/ocr-benchmark.md](docs/ocr-benchmark.md) | OCR 后端基准测试（Umi-OCR / PaddleOCR / LLM 视觉） |
