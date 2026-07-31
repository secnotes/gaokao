"""文本 LLM 调用(非视觉): 对 OCR 出的可疑表格行做语义级清洗。

和 crawler/utils/ocr.py 的 LLMVisionBackend 区别:
  - 视觉版: 读图(图片 OCR), 用 OCR_API_* 配置(视觉模型)
  - 本模块: 读文本(把 OCR 已出的二维行文本交给 LLM 纠错/规整),
    用 LLM_TEXT_API_* 配置(文本/推理模型如 MiniMax-M3 / qwen-max),
    回退到 OCR_API_*(向后兼容旧 .env)

走 OpenAI 兼容接口。退避重试 + 围栏剥除模式同 ocr.py。
"""
from __future__ import annotations

import json
import os
import re
import time

import requests

_FENCE = re.compile(r"^```[a-zA-Z]*|```$", re.M)


def _load_dotenv(path: str = ".env") -> None:
    """读 .env, 未设的环境变量补上(不覆盖已有)。与 ocr.py 同款。"""
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, _, v = line.partition("=")
            k, v = k.strip(), v.strip().strip('"').strip("'")
            if k and k not in os.environ:
                os.environ[k] = v


def _post(api_base: str, key: str, model: str, prompt: str) -> str | None:
    """发一次文本 chat 请求, 退避重试 4 次(429/5xx/超时/解析)。返回去围栏后的 content。"""
    payload = {"model": model, "temperature": 0, "max_tokens": 32000,
               "messages": [{"role": "user", "content": prompt}]}
    last = None
    for attempt in range(1):   # 推理模型(M3 等)慢但稳: 单次长 timeout, 不重试
        try:
            r = requests.post(api_base + "/chat/completions",
                              headers={"Authorization": f"Bearer {key}"},
                              json=payload, timeout=600)
            if r.status_code in (429, 500, 502, 503, 504):
                last = f"HTTP {r.status_code}"; time.sleep(3 * (attempt + 1)); continue
            r.raise_for_status()
            content = r.json()["choices"][0]["message"]["content"].strip()
            return _FENCE.sub("", content).strip()
        except requests.RequestException as e:
            last = str(e); time.sleep(3 * (attempt + 1))
    print(f"  [llm_text] 多次重试仍失败: {last}", flush=True)
    return None


def clean_rows(rows: list[list[str]], columns: list[str], batch: int = 100) -> list[dict] | None:
    """把可疑的二维行(已按列对齐, 但单元格脏)交给 LLM 文本清洗。

    分批(默认 3 条/批)调用, 避免推理模型(思考+JSON)超出 max_tokens 导致 <think>
    未闭合。返回规整后的 dict 列表(可能少于输入行数——失败批由调用方判 unrepaired)。
    """
    _load_dotenv()
    base = (os.getenv("LLM_TEXT_API_BASE") or os.getenv("OCR_API_BASE") or "").rstrip("/")
    key = os.getenv("LLM_TEXT_API_KEY") or os.getenv("OCR_API_KEY") or ""
    model = os.getenv("LLM_TEXT_MODEL") or os.getenv("OCR_MODEL") or ""
    if not (base and key and model):
        print("  [llm_text] 未配置 LLM_TEXT_API_BASE/KEY/MODEL(也无 OCR_API_* 回退), 跳过 LLM 兜底", flush=True)
        return None
    header = "\t".join(columns)
    prompt_tpl = (
        "下面是 OCR 识别出的高考投档线表格行(TSV), 列顺序为:\n"
        f"  {header}\n"
        "但单元格里有 OCR 错误(形近字/括号错配/噪声字/数字位数不对)。请逐行清洗, "
        "严格输出为 JSON 数组, 每个元素是一个对象, 字段名与上面列顺序一一对应。要求:\n"
        "  - 校名修正为标准官方校名;\n"
        "  - 院校专业组: 提取数字补成3位整数;\n"
        "  - 选科要求: 规整成 化学 / 物理+化学 / 不限 这类标准写法, 中外合作办学单独标注;\n"
        "  - 投档最低分 / 名次: 只输出纯整数, 无法识别用 null;\n"
        "只输出 JSON 数组本身, 不要任何解释、markdown、代码围栏或思考过程。\n\n"
        "{body}"
    )
    # 固定 batch, JSON/网络失败重试3次(不回退 batch, 避免慢)
    results: list = [None] * len(rows)
    for i in range(0, len(rows), batch):
        chunk = rows[i:i + batch]
        body = "\n".join("\t".join((c or "").strip() for c in r) for r in chunk)
        for attempt in range(3):
            content = _post(base, key, model, prompt_tpl.format(body=body))
            if not content:
                print(f"  [llm_text] 批 {i//batch+1} attempt{attempt+1} 请求失败, 重试", flush=True); continue
            content = re.sub(r"<think>.*?</think>\s*", "", content, flags=re.S)
            try:
                obj = json.loads(content)
            except Exception as e:
                print(f"  [llm_text] 批 {i//batch+1} attempt{attempt+1} JSON失败: {e}, 重试", flush=True); continue
            if isinstance(obj, list):
                for j, d in enumerate(obj):
                    if i + j < len(rows) and isinstance(d, dict):
                        results[i + j] = d
                print(f"  [llm_text] 批 {i//batch+1}: 清洗 {len(obj)} 条", flush=True)
                break
            else:
                print(f"  [llm_text] 批 {i//batch+1} attempt{attempt+1} 非数组, 重试", flush=True); continue
        else:
            print(f"  [llm_text] 批 {i//batch+1} 3次重试仍失败, 留空", flush=True)
    return results
