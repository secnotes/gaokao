"""OCR 后端抽象。

各省考试院常把投档线表以"图片"发布, 需 OCR 还原成表格。
统一接口 image_to_rows(path) -> list[list[str]], 实现三种后端:

  1. umi     Umi-OCR v2 本地 HTTP 服务(默认 http://127.0.0.1:1224), 最快最稳(实测主力)
  2. llm     多模态大模型视觉(OpenAI 兼容接口), 直接读表格, 对密集/脏表稳
             配置: .env 里 OCR_API_BASE / OCR_API_KEY / OCR_MODEL (视觉模型)
  3. paddle  PaddleOCR 3.x 的 TableRecognitionPipelineV2, 表格结构识别 -> HTML -> 行
             安装: pip install paddlepaddle paddleocr "paddlex[ocr]"

auto 选择: umi(本地服务在跑) > llm(配了视觉 key) > paddle(已装)。
"""

from __future__ import annotations

import base64
import json
import os
import re
from typing import Optional


def _load_dotenv(path: str = ".env") -> None:
    """读取项目根 .env, 把未设置的环境变量补上(不覆盖已有)。"""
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


class OCRBackend:
    """所有后端的基类。"""
    name = "base"

    def image_to_rows(self, image_path: str) -> list[list[str]]:
        raise NotImplementedError


# --------------------------- HTML 表格 -> 行(Paddle 用) ---------------------------
def html_to_rows(html: str) -> list[list[str]]:
    """把表格 HTML 解析为二维数组(处理跨行/列 rowspan/colspan)。"""
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html or "", "html.parser")
    table = soup.find("table")
    if table is None:
        return []
    rows = table.find_all("tr")
    grid: list[list[str]] = []
    occupied: dict[tuple[int, int], bool] = {}

    def cell_text(c):
        return re.sub(r"\s+", " ", c.get_text(" ", strip=True))

    for r_i, tr in enumerate(rows):
        while len(grid) <= r_i:
            grid.append([])
        cells = tr.find_all(["td", "th"])
        c_i = 0
        for cell in cells:
            while occupied.get((r_i, c_i)):
                c_i += 1
            colspan = max(1, int(cell.get("colspan", 1) or 1))
            rowspan = max(1, int(cell.get("rowspan", 1) or 1))
            text = cell_text(cell)
            for dx in range(colspan):
                while len(grid[r_i]) <= c_i + dx:
                    grid[r_i].append("")
                grid[r_i][c_i + dx] = text
                for dy in range(rowspan):
                    occupied[(r_i + dy, c_i + dx)] = True
            c_i += colspan
    width = max((len(r) for r in grid), default=0)
    for r in grid:
        while len(r) < width:
            r.append("")
    return grid


def _dedup_consecutive(rows: list[list[str]]) -> list[list[str]]:
    out: list[list[str]] = []
    for r in rows:
        norm = [c.strip() for c in r]
        if out and out[-1] == norm:
            continue
        out.append(norm)
    return out


def _split_vertical(image_path: str, chunk_h: int, overlap: int) -> list[str]:
    """把超长竖图切成重叠的临时块(不放大), 返回块文件路径。"""
    import tempfile
    from PIL import Image

    im = Image.open(image_path).convert("RGB")
    w, h = im.size
    if h <= chunk_h:
        return [image_path]
    step = max(1, chunk_h - overlap)
    tmpdir = os.path.join(tempfile.gettempdir(), "gaokao_chunks")
    os.makedirs(tmpdir, exist_ok=True)
    base = os.path.splitext(os.path.basename(image_path))[0]
    chunks, top, idx = [], 0, 0
    while top < h:
        bottom = min(top + chunk_h, h)
        p = os.path.join(tmpdir, f"{base}_l{idx}.png")
        im.crop((0, top, w, bottom)).save(p)
        chunks.append(p)
        idx += 1
        if bottom >= h:
            break
        top += step
    return chunks


# --------------------------- Paddle 后端 ---------------------------
class PaddleStructureBackend(OCRBackend):
    """PaddleOCR 3.x TableRecognitionPipelineV2(关掉版面等重模块省内存),
    读 result["table_res_list"][i]["pred_html"]; 超长竖图切块再合并。
    """

    name = "paddle"

    def __init__(self, lang: str = "ch", chunk_h: int = 700,
                 overlap: int = 100, scale: int = 2, **_kw):
        self.lang = lang
        self.chunk_h = chunk_h
        self.overlap = overlap
        self.scale = scale
        self._engine = None

    def _engine_get(self):
        if self._engine is None:
            from paddleocr import TableRecognitionPipelineV2  # noqa
            self._engine = TableRecognitionPipelineV2(
                use_layout_detection=False,
                use_doc_orientation_classify=False,
                use_doc_unwarping=False,
            )
        return self._engine

    def image_to_rows(self, image_path: str) -> list[list[str]]:
        import cv2  # noqa
        from PIL import Image  # noqa

        engine = self._engine_get()
        im = Image.open(image_path).convert("RGB")
        w, h = im.size
        step = max(1, self.chunk_h - self.overlap)
        rows: list[list[str]] = []
        top = 0
        idx = 0
        while top < h:
            bottom = min(top + self.chunk_h, h)
            crop = im.crop((0, top, w, bottom))
            if self.scale and self.scale != 1:
                crop = crop.resize((crop.width * self.scale, crop.height * self.scale),
                                   Image.LANCZOS)
            res = engine.predict(input=cv2.cvtColor(__import__("numpy").asarray(crop), cv2.COLOR_RGB2BGR))
            for r in res:
                for item in (r.get("table_res_list") or []):
                    rows.extend(html_to_rows(item.get("pred_html", "")))
            idx += 1
            if bottom >= h:
                break
            top += step
        return _dedup_consecutive(rows)


# --------------------------- Umi-OCR 本地服务后端 ---------------------------
class UmiOCRBackend(OCRBackend):
    """Umi-OCR v2 本地 HTTP 服务 (默认 http://127.0.0.1:1224).

    用 dict 格式拿每个文本块的 box 坐标, 按 y 分行 + 按 x 聚类成 7 列,
    对密集表格比默认 multi_para 解析稳定得多。
    """

    name = "umi"

    def __init__(self, base_url: str = "http://127.0.0.1:1224",
                 scale: int = 2, chunk_h: int = 1000, overlap: int = 200,
                 y_tol: int = 8, n_cols: int = 7, flat: bool = False, **_kw):
        self.base_url = base_url.rstrip("/")
        self.scale = int(scale)
        self.chunk_h = int(chunk_h)
        self.overlap = int(overlap)
        self.y_tol = int(y_tol)
        self.n_cols = int(n_cols)
        self.flat = bool(flat)        # True: 不做 x 列聚类, 按 y 分行后平铺(见 _items_to_rows_flat)

    def _post(self, image_path: str) -> list[dict]:
        import requests
        with open(image_path, "rb") as f:
            b64 = base64.b64encode(f.read()).decode()
        payload = {
            "base64": b64,
            "options": {
                "tbpu.parser": "single_line",
                "ocr.limit_side_len": 4320,
                "data.format": "dict",
            },
        }
        r = requests.post(f"{self.base_url}/api/ocr", json=payload, timeout=180)
        r.raise_for_status()
        res = r.json()
        if res.get("code") != 100:
            return []
        return res.get("data", []) or []

    def image_to_rows(self, image_path: str) -> list[list[str]]:
        from PIL import Image
        import tempfile

        im = Image.open(image_path).convert("RGB")
        if self.scale and self.scale != 1:
            im = im.resize((im.width * self.scale, im.height * self.scale),
                           Image.LANCZOS)
        w, h = im.size

        # 切块 (放大后的图)
        tmpdir = os.path.join(tempfile.gettempdir(), "gaokao_umi_chunks")
        os.makedirs(tmpdir, exist_ok=True)
        base = os.path.splitext(os.path.basename(image_path))[0]
        chunks, y, idx = [], 0, 0
        step = max(1, self.chunk_h - self.overlap)
        while y < h:
            bot = min(y + self.chunk_h, h)
            p = os.path.join(tmpdir, f"{base}_l{idx}.png")
            im.crop((0, y, w, bot)).save(p)
            chunks.append(p)
            idx += 1
            if bot >= h:
                break
            y += step

        all_rows: list[list[str]] = []
        for cp in chunks:
            items = self._post(cp)
            if self.flat:
                rows = _items_to_rows_flat(items, y_tol=self.y_tol)
            else:
                rows = _items_to_rows(items, y_tol=self.y_tol, n_cols=self.n_cols)
            all_rows.extend(rows)
        return _dedup_consecutive(all_rows)


def _x_histogram_centers(xs: list[int], n_cols: int, bin: int = 15) -> list[float]:
    """1D 直方图聚类: 按 bin 宽聚合, 找 n_cols 个最高 bin 中心.

    比 KMeans 1D 稳定, 不会被紧密相邻的多值"撑出"多个中心.
    """
    if not xs:
        return []
    # 1. 直方图
    from collections import Counter
    hist: dict[int, int] = Counter()
    for x in xs:
        hist[(x // bin) * bin] += 1
    # 2. 取 n_cols 个最高 bin (允许相邻 bin 合并)
    sorted_bins = sorted(hist.items(), key=lambda kv: -kv[1])
    centers: list[int] = []
    used: set[int] = []
    for b, _ in sorted_bins:
        if b in used:
            continue
        if any(abs(b - c) < bin for c in centers):
            continue
        centers.append(b)
        used.append(b)
        if len(centers) >= n_cols:
            break
    return sorted(float(c) for c in centers)


def _items_to_rows(items: list[dict], y_tol: int = 8, n_cols: int = 7) -> list[list[str]]:
    """把 Umi-OCR 的 box 列表 (dict 格式) 重组为二维行.

    1. 按 y 聚类分行 (容差 y_tol)
    2. 对所有块的 x 坐标 1D KMeans 聚成 n_cols 列, 找列中心
    3. 每行: 每块 x 距最近列中心归到该列; 同一列内多块拼接
    """
    if not items:
        return []
    # 按 (y, x) 排序
    items = sorted(items, key=lambda it: (it["box"][0][1], it["box"][0][0]))

    # 分行
    groups: list[list[dict]] = []
    cur_y, cur = None, []
    for it in items:
        y = it["box"][0][1]
        if cur_y is None or abs(y - cur_y) <= y_tol:
            cur.append(it)
            cur_y = cur_y if cur_y is not None else y
        else:
            groups.append(cur)
            cur = [it]
            cur_y = y
    if cur:
        groups.append(cur)

    # x 直方图找 n_cols 列中心 (比 KMeans 1D 稳)
    xs = [it["box"][0][0] for it in items]
    centers = _x_histogram_centers(xs, n_cols)
    if not centers:
        return []

    # 每行按 x 归类; x_tol = "最小列间距的 1/2" — 避免相邻列块错位
    if len(centers) >= 2:
        gaps = [centers[i + 1] - centers[i] for i in range(len(centers) - 1)]
        min_gap = min(gaps)
        # 列宽 ≈ 块宽 (中文字符 ~30px). 容差 = max(块宽, min_gap/2)
        x_tol = max(35, min_gap / 2)
    else:
        x_tol = 35

    rows: list[list[str]] = []
    for g in groups:
        cols = [""] * len(centers)
        for it in g:
            x = it["box"][0][0]
            j = min(range(len(centers)), key=lambda i: abs(centers[i] - x))
            if abs(centers[j] - x) > x_tol:
                continue
            t = (it.get("text") or "").strip()
            if t:
                cols[j] = (cols[j] + t) if cols[j] else t
        if any(c for c in cols):
            rows.append(cols)
    return rows


def _items_to_rows_flat(items: list[dict], y_tol: int = 8) -> list[list[str]]:
    """按 y 分行后**平铺**(不做 x 列聚类): 每行所有文本块按 x 排序拼成一行。

    用于列聚类不可靠的表 —— 典型如福建专科批: 表左侧装饰列(批次名称/科类)的 x 频次
    压过右侧数据列, n_cols 直方图会把校名列(x 与院校代号列相近)挤出列中心而整列丢失。
    平铺后下游按"内容模式"识别的解析器(如 fujian._scan_row)不依赖列号, 自行认出
    代号/校名/专业代号/分数; 无"代号+分数"的装饰行/表头会被解析器过滤。

    与 _items_to_rows 共用按 y 聚类分行的逻辑, 区别仅是不做第 2/3 步列聚类。
    """
    if not items:
        return []
    items = sorted(items, key=lambda it: (it["box"][0][1], it["box"][0][0]))
    groups: list[list[dict]] = []
    cur_y, cur = None, []
    for it in items:
        y = it["box"][0][1]
        if cur_y is None or abs(y - cur_y) <= y_tol:
            cur.append(it)
            cur_y = cur_y if cur_y is not None else y
        else:
            groups.append(cur)
            cur = [it]
            cur_y = y
    if cur:
        groups.append(cur)
    rows: list[list[str]] = []
    for g in groups:
        cells = [(it["box"][0][0], (it.get("text") or "").strip()) for it in g]
        cells = [t for _, t in sorted(cells) if t]
        if cells:
            rows.append(cells)
    return rows


# --------------------------- LLM 视觉后端 ---------------------------
class LLMVisionBackend(OCRBackend):
    """多模态大模型视觉(OpenAI 兼容接口), 直接把表格图读成 TSV。

    配置来自 .env: OCR_API_BASE / OCR_API_KEY / OCR_MODEL。
    超长竖图分块分别识别再合并(避免单次输出过长被截断)。
    """

    name = "llm"

    def __init__(self, api_base: Optional[str] = None, api_key: Optional[str] = None,
                 model: Optional[str] = None, chunk_h: int = 700, overlap: int = 60,
                 columns: Optional[list[str]] = None, **_kw):
        _load_dotenv()
        self.api_base = (api_base or os.getenv("OCR_API_BASE") or "").rstrip("/")
        self.api_key = api_key or os.getenv("OCR_API_KEY") or ""
        self.model = model or os.getenv("OCR_MODEL") or "gpt-4o"
        self.chunk_h = int(chunk_h)
        self.overlap = int(overlap)
        self.columns = columns              # 已知列顺序(给省份爬虫用, 避免模型乱起列名)
        if not (self.api_base and self.api_key):
            raise RuntimeError(
                "LLM 视觉后端未配置: 请在 .env 设置 OCR_API_BASE / OCR_API_KEY / OCR_MODEL"
            )

    @property
    def PROMPT(self) -> str:
        if self.columns:
            fields = ", ".join(f'"{c}"' for c in self.columns)
            return (
                "这是一张高考投档线表格图片。识别其中所有数据行，严格输出为 JSON 数组，"
                "不要任何解释文字、markdown 或代码围栏。每个元素是一个 JSON 对象，"
                "字段名与顺序固定为：\n"
                f"  [{fields}]\n"
                "要求：数字列只输出纯整数，缺失值用 null；不要遗漏任何数据行；"
                "不要输出表头行；不要输出 JSON 以外的任何字符。"
            )
        return (
            "这是一张高考投档线表格图片。请逐行识别, 每行单元格之间用竖线 | 分隔, "
            "第一行输出表头, 之后每行一条数据, 不要遗漏任何一行。"
            "要求: 单元格内不含竖线或换行; 数字列只输出纯数字; 只输出表格本身, "
            "不要任何说明文字、markdown 或代码围栏。"
        )

    def _recognize(self, image_path: str) -> list[list[str]]:
        import requests  # noqa
        import time as _time

        with open(image_path, "rb") as f:
            b64 = base64.b64encode(f.read()).decode()
        payload = {
            "model": self.model,
            "temperature": 0,
            "max_tokens": 8000,
            "messages": [{
                "role": "user",
                "content": [
                    {"type": "text", "text": self.PROMPT},
                    {"type": "image_url",
                     "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
                ],
            }],
        }
        # 退避重试: 429 / 5xx / 超时 / 输出解析失败
        last_err = None
        for attempt in range(4):
            try:
                resp = requests.post(
                    self.api_base + "/chat/completions",
                    headers={"Authorization": f"Bearer {self.api_key}"},
                    json=payload, timeout=180,
                )
                if resp.status_code in (429, 500, 502, 503, 504):
                    last_err = f"HTTP {resp.status_code}"
                    wait = 5 * (attempt + 1)
                    print(f"  [llm] {last_err}, {wait}s 后重试..."); _time.sleep(wait)
                    continue
                resp.raise_for_status()
                content = resp.json()["choices"][0]["message"]["content"].strip()
                content = re.sub(r"^```[a-zA-Z]*|```$", "", content, flags=re.M).strip()
                rows = self._parse_rows(content)
                if rows is None:
                    last_err = "输出解析失败"
                    wait = 2 * (attempt + 1)
                    print(f"  [llm] {last_err}, {wait}s 后重试..."); _time.sleep(wait)
                    continue
                return rows
            except requests.RequestException as e:
                last_err = str(e)
                wait = 3 * (attempt + 1)
                print(f"  [llm] 请求异常 {e}, {wait}s 后重试..."); _time.sleep(wait)
        raise RuntimeError(f"LLM 视觉后端多次重试仍失败: {last_err}")

    def _parse_rows(self, content: str) -> list[list[str]] | None:
        """模型输出 -> 二维行。columns 给定时按 JSON 对象拍平成"按列顺序"的行
        (与下游 DEFAULT_COLMAP 对齐, 且根除列错位); 否则回退旧的竖线分隔解析。
        解析失败返回 None 以触发上层重试。"""
        if self.columns:
            try:
                obj = json.loads(content)
            except Exception:
                return None
            if not isinstance(obj, list):
                return None
            rows = []
            for item in obj:
                if not isinstance(item, dict):
                    continue
                rows.append(["" if item.get(c) is None else str(item.get(c, ""))
                             for c in self.columns])
            return rows
        rows = []
        for line in content.splitlines():
            line = line.strip().lstrip("0123456789.-) ").strip()  # 去可能的行首编号
            if not line or "|" not in line:
                continue
            rows.append([c.strip() for c in line.split("|")])
        return rows

    def image_to_rows(self, image_path: str) -> list[list[str]]:
        rows: list[list[str]] = []
        failed: list[str] = []
        for cp in _split_vertical(image_path, self.chunk_h, self.overlap):
            try:
                rows.extend(self._recognize(cp))
            except Exception as e:
                # 单块失败不拖垮整图: 记录后跳过, 全量后再针对失败块补跑
                print(f"  [llm] 块 {os.path.basename(cp)} 失败跳过: {e}", flush=True)
                failed.append(os.path.basename(cp))
        if failed:
            print(f"  [llm] ⚠ {os.path.basename(image_path)}: {len(failed)} 块失败 -> {failed}", flush=True)
        return _dedup_consecutive(rows)


# --------------------------- 工厂 ---------------------------
def make_backend(kind: str = "auto", **kw) -> OCRBackend:
    if kind == "auto":
        _load_dotenv()
        umi_url = _resolve_umi_url(kw.get("base_url"))
        if _umi_alive(umi_url):
            kind = "umi"                # 本地 Umi-OCR 在跑 -> 最快最稳(实测主力)
            kw["base_url"] = umi_url    # 把探测到的地址传下去, 避免后续再默认 1224
        elif os.getenv("OCR_API_KEY"):
            kind = "llm"                # 否则配了视觉 LLM key -> 走视觉后端
        elif _can("paddleocr"):
            kind = "paddle"             # 否则本地 paddle(慢, 但能离线)
        else:
            raise RuntimeError(
                "未找到可用 OCR 后端。请任选其一:\n"
                    "  - pip install paddlepaddle paddleocr \"paddlex[ocr]\"  (本地表格识别)\n"
                    "  - 在 .env 配置 OCR_API_BASE / OCR_API_KEY / OCR_MODEL  (LLM 视觉)\n"
                    "或显式指定 kind='umi'/'llm'/'paddle'。"
            )
    if kind == "paddle":
        return PaddleStructureBackend(
            lang=kw.get("lang", "ch"), scale=int(kw.get("scale", 2)),
            chunk_h=int(kw.get("chunk_h", 700)), overlap=int(kw.get("overlap", 100)),
        )
    if kind == "llm":
        return LLMVisionBackend(
            api_base=kw.get("api_base"), api_key=kw.get("api_key"),
            model=kw.get("model"), chunk_h=int(kw.get("chunk_h", 700)),
            columns=kw.get("columns"),
        )
    if kind == "umi":
        return UmiOCRBackend(
            base_url=kw.get("base_url", "http://127.0.0.1:1224"),
            scale=int(kw.get("scale", 2)),
            chunk_h=int(kw.get("chunk_h", 1000)),
            overlap=int(kw.get("overlap", 200)),
            n_cols=int(kw.get("n_cols", 7)),
            flat=kw.get("flat", False),
        )
    raise ValueError(f"未知 OCR 后端: {kind}")


def _can(mod: str) -> bool:
    try:
        __import__(mod)
        return True
    except Exception:
        return False


def _umi_alive(base_url: str, timeout: float = 0.4) -> bool:
    """探活 Umi-OCR 本地服务(默认 http://127.0.0.1:1224)。

    只做 TCP 端口连通性检测(不发 HTTP 请求, 无副作用), 用于 auto 路由判断
    "本地 Umi-OCR 服务是否在跑"。连得上即视为可用。
    """
    try:
        from urllib.parse import urlparse
        import socket
        u = urlparse(base_url)
        host = u.hostname or "127.0.0.1"
        port = u.port or 1224
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


# Umi-OCR 可能监听的端口(默认 1224; 容器/多实例/重启后端口漂移到 1225-1232)
_UMI_PORTS = (1224, 1225, 1226, 1227, 1228, 1229, 1230, 1231, 1232)


def _resolve_umi_url(explicit: str | None) -> str:
    """auto 路由用: 定位正在运行的 Umi-OCR 服务地址。

    优先级:
      1. 调用方显式传入的 base_url(如爬虫 __init__ 的 umi_url)
      2. .env 的 UMI_OCR_URL(完整地址) 或 UMI_OCR_PORT(只端口, 主机 127.0.0.1)
      3. 扫描本地常见端口 _UMI_PORTS, 取第一个连得上的
      4. 都没有 -> 回落默认 1224(保持原行为, _umi_alive 会判 False 走 llm/paddle)
    """
    if explicit:
        return explicit
    url = os.getenv("UMI_OCR_URL")
    if url:
        return url.rstrip("/")
    port = os.getenv("UMI_OCR_PORT")
    if port:
        return f"http://127.0.0.1:{port}"
    import socket
    for p in _UMI_PORTS:
        try:
            with socket.create_connection(("127.0.0.1", p), timeout=0.3):
                return f"http://127.0.0.1:{p}"
        except OSError:
            continue
    return "http://127.0.0.1:1224"
