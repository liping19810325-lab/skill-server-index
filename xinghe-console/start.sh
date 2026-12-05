#!/usr/bin/env bash
# 星核底座一键启动（Linux / macOS）
set -e
cd "$(dirname "$0")"

python3 -m pip install -q -r requirements.txt

echo "== 自检 =="
python3 scripts/smoke_test.py

echo ""
HOST="${HOST:-127.0.0.1}"
PORT="${PORT:-8100}"
echo "== 启动 API： http://$HOST:$PORT/docs =="
exec python3 -m uvicorn api.server:app --host "$HOST" --port "$PORT"
