"""PDF -> 图片渲染(供图片型 PDF 走 OCR 用)。

福建等省把投档线以「图片型 PDF」(扫描/图片页, 无文本层)发布, 需先把每页渲染成
图片, 再喂给 OCR 后端(``crawler/utils/ocr.py``)。

依赖 pymupdf(``fitz``), 纯 wheel: pip install pymupdf
"""

from __future__ import annotations

import os


def render_pdf(pdf_path: str, out_dir: str, dpi: int = 150,
               fmt: str = "png", force: bool = False) -> list[str]:
    """把 PDF 每页渲染成图片, 存 out_dir/0001.<fmt> …, 返回路径列表(按页序)。

    已存在且非空的图片跳过(force=True 强制重渲)。dpi=150 对密集表格够清晰且
    图片体积适中(OCR 快); A4 页无需切块(交给 OCR 后端决定)。
    """
    import fitz  # pymupdf

    os.makedirs(out_dir, exist_ok=True)
    doc = fitz.open(pdf_path)
    mat = fitz.Matrix(dpi / 72, dpi / 72)
    paths: list[str] = []
    for i in range(doc.page_count):
        p = os.path.join(out_dir, f"{i + 1:04d}.{fmt}")
        if not force and os.path.exists(p) and os.path.getsize(p) > 0:
            paths.append(p)
            continue
        doc[i].get_pixmap(matrix=mat).save(p)
        paths.append(p)
    return paths


def pdf_page_count(pdf_path: str) -> int:
    import fitz
    return fitz.open(pdf_path).page_count
