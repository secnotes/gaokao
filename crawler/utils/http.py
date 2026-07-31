"""轻量站点会话: 处理非 UTF-8 编码(如 GB2312)、简单缓存与图片下载。

各省考试院编码不一(安徽用 gb2312), 故把编码处理集中在这里。
"""

from __future__ import annotations

import os
import time
from urllib.parse import urljoin

import requests

DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)


class Site:
    def __init__(self, base_url: str, encoding: str = "utf-8",
                 ua: str = DEFAULT_UA, delay: float = 0.4,
                 cache_dir: str | None = None, retries: int = 3,
                 timeout: float = 20.0):
        self.base_url = base_url.rstrip("/") + "/"
        self.encoding = encoding
        self.delay = delay
        self.cache_dir = cache_dir
        self.retries = retries
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": ua})

    def abs(self, url_or_path: str) -> str:
        if url_or_path.startswith("http"):
            return url_or_path
        return urljoin(self.base_url, url_or_path)

    def get_bytes(self, url_or_path: str) -> bytes:
        url = self.abs(url_or_path)
        last_err = None
        for _ in range(self.retries):
            try:
                time.sleep(self.delay)
                resp = self.session.get(url, timeout=self.timeout)
                resp.raise_for_status()
                return resp.content
            except requests.RequestException as e:
                last_err = e
                time.sleep(1.0)
        raise RuntimeError(f"请求失败 {url}: {last_err}")

    def get_html(self, url_or_path: str) -> str:
        """取页面并以指定编码解码; 若编码声明不符则回退探测。"""
        raw = self.get_bytes(url_or_path)
        try:
            return raw.decode(self.encoding)
        except (UnicodeDecodeError, LookupError):
            for enc in ("utf-8", "gb18030", "gb2312"):
                try:
                    return raw.decode(enc)
                except UnicodeDecodeError:
                    continue
            return raw.decode("utf-8", errors="replace")

    def download(self, url_or_path: str, dest: str, force: bool = False) -> str:
        """下载到 dest; 若文件已存在且非空则跳过(缓存)。返回本地路径。"""
        if os.path.exists(dest) and os.path.getsize(dest) > 0 and not force:
            return dest
        os.makedirs(os.path.dirname(dest) or ".", exist_ok=True)
        data = self.get_bytes(url_or_path)
        with open(dest, "wb") as f:
            f.write(data)
        return dest
