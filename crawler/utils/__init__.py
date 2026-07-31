"""爬虫公共工具层: 各省爬虫复用。

- http:        带编码处理/缓存/下载的站点会话
- ocr:         OCR 后端抽象(paddle / tesseract / LLM 视觉, 自动选择)
- table_parse: OCR 行 -> 字段化数据(表头别名匹配, 跨页去重, 专业组拆分)
- io:          保存原始图片与原始表格 CSV
"""
