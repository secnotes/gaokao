#!/usr/bin/env bash
# 生成示例数据(若 data/ 为空)并启动本地静态服务。
set -e
cd "$(dirname "$0")"

if [ ! -d data ] || [ -z "$(ls -A data 2>/dev/null)" ]; then
  echo "data/ 为空, 先生成示例数据…"
  python3 scripts/generate_sample_data.py
fi

echo "启动服务: http://localhost:8000  (Ctrl+C 退出)"
python3 -m http.server 8000
