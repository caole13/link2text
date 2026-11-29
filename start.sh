#!/usr/bin/env bash
# 链接转文字+音频 一键启动（macOS / Linux）
set -e
cd "$(dirname "$0")"

PY=${PYTHON:-python3}
command -v $PY >/dev/null || { echo "没有找到 python3，请先安装 Python 3.9+"; exit 1; }

if [ ! -x .venv/bin/python ]; then
  echo "[1/3] 创建虚拟环境 .venv ..."
  $PY -m venv .venv
fi

if [ ! -f .venv/.deps_ok ]; then
  echo "[2/3] 安装依赖（首次较慢）..."
  .venv/bin/python -m pip install --upgrade pip
  .venv/bin/python -m pip install -r requirements.txt
  touch .venv/.deps_ok
else
  echo "[2/3] 更新 yt-dlp ..."
  .venv/bin/python -m pip install -q -U "yt-dlp[default]" || true
fi

command -v ffmpeg >/dev/null || echo "[提示] 未找到系统 ffmpeg，将使用 imageio-ffmpeg 自带版本（建议 brew install ffmpeg / sudo apt install ffmpeg）"
[ -f .env ] || cp .env.example .env

echo "[3/3] 启动服务：http://127.0.0.1:8000"
( sleep 3; (command -v open >/dev/null && open http://127.0.0.1:8000) || (command -v xdg-open >/dev/null && xdg-open http://127.0.0.1:8000) || true ) &
exec .venv/bin/python backend/app.py
