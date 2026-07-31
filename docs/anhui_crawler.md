# 安徽爬虫(图片 + OCR)

安徽把投档线表以**图片**内嵌在文章正文, 流程为列表页选文章 -> 下载图片 -> OCR -> 存表格与 JSON。

## 数据源

- **官网**：安徽省教育招生考试院 https://www.ahzsks.cn
- **列表页**：search2.jsp?c=97（GB2312 编码）
- **发布形态**：文章正文内嵌图片, 需 OCR 识别

## 运行

```bash
# 1) 先看列表里能匹配到哪些文章
python -m crawler.sources.anhui --list --year 2026 --category 物理类

# 2) 本科批(默认 batch=普通本科批)
python -m crawler.cli run-province anhui --kwargs year=2026 category=物理类 ocr=umi

# 3) 专科批(必须显式传 batch)
python -m crawler.cli run-province anhui \
    --kwargs year=2025 category=物理类 batch="普通高职（专科）批" ocr=umi
```

**入参要点**:
- `batch`: 本科批可省(默认); **专科批必须显式传** `普通高职（专科）批`。
- `ocr`: 推荐 `umi`(本地 Umi-OCR 服务); 也可 `auto/paddle/llm`。
- raw_dir **自动带批次后缀**: `raw/anhui/<年>_<科类>_<benke|zhuanke>/`, 本科/专科图分开存。

## 产物

raw_dir 如 `raw/anhui/2026_physics_benke/`:
- `img/*.jpg` - 下载的原图(带缓存, 重跑不重复下)
- `table.csv` - OCR 合并后的整表(人工校对用; 可单独读它重跑清洗, 不必再 OCR)
- `source.json` - 文章标题/URL/图片清单
- `data/by_province/anhui/<年>_<科类>_<benke|zhuanke>.json` - 前端读取

> **不重跑 OCR 只重清洗**: 读已有 `table.csv` -> `Crawler.rows_to_records(rows)` -> `write_dataset` 即可。

## OCR 后端

三种后端, `--ocr` 显式指定或 `auto` 自动选:

| 方式 | `--ocr` | 安装/配置 | 说明 |
|---|---|---|---|
| **Umi-OCR（实测主力/推荐）** | `umi` | 启动 [Umi-OCR v2](https://github.com/hiroi-sora/Umi-OCR) 本地服务（默认 `http://127.0.0.1:1224`） | 本地 PaddleOCR 引擎, 最快最稳, 密集表格字符错少; `auto` 会自动探活并优先选它 |
| LLM 视觉 | `llm` | `.env` 配 `OCR_API_*`（视觉模型, 如智谱 glm-4v-flash 免费） | 多模态直接读表, 对密集/脏表稳; 竖图自动分块 |
| PaddleOCR | `paddle` | `pip install paddlepaddle paddleocr "paddlex[ocr]"` | 本地表格结构识别, 不花钱但 CPU 慢、密集表易合并行 |

`--ocr auto` 优先级: **umi（本地服务在跑）> llm（配了视觉 key）> paddle（已装）**。

### `.env` 配置（已 gitignore, 不提交）

仓库提供 `.env.example` 模板: `cp .env.example .env` 后填入密钥。

视觉 OCR 与文本兜底是**两类任务, 用两组变量**:

```ini
# ---- 视觉 OCR 后端(图片->表格) ----
OCR_API_BASE=https://open.bigmodel.cn/api/paas/v4
OCR_API_KEY=你的智谱APIKey
OCR_MODEL=glm-4v-flash

# ---- 文本兜底(OCR 行清洗, 非视觉) ----
LLM_TEXT_API_BASE=https://api.minimaxi.com/v1
LLM_TEXT_API_KEY=你的MiniMaxKey
LLM_TEXT_MODEL=MiniMax-M3
```

> `LLM_TEXT_API_*` 缺省时回退到 `OCR_API_*`（向后兼容旧 .env）。

## 数据清洗与溯源

OCR 出的二维行先按**列类型结构化重建**, 再分四类标记 `origin`:

| origin | 含义 | 触发 |
|---|---|---|
| `ocr` | 直出可信 | 校名精确命中 + 各字段规范, 零修复 |
| `cleaned` | 规则修复 | 校名 fuzzy/字符纠错, 专业组重建, 选科规整, branch(医学部/校区) |
| `llm` | LLM 兜底修复 | 校名未命中 -> 文本 LLM 纠错 |
| `unrepaired` | 未修复 | LLM 也救不回, 保留原值待人工 |

- **校名解析** `resolve_school` 返回 `match_type`: `exact`/`fixed`/`fuzzy`/`branch`/`none`。
- **LLM 文本兜底** `crawler/utils/llm_text.py`: 拿 OCR 已出的文本行给文本模型清洗, 推理模型 `<think>` 自动剥离; 失败的行落 `unrepaired`。
- **按年份名单**: `normalizer.load_schools(year)` 按年份加载对应教育部名单(2024/2025/2026)。
- **民办标签**: `schools_<year>.csv` 的 `remark` 列标民办, 自动加 `民办` tag。
- `origin` + `fixes` 透传到 `by_province`/`by_school` JSON, 前端溯源列可视化。
