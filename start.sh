#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT_DIR"

HOST="${TUBELENS_HOST:-127.0.0.1}"
PORT="${TUBELENS_PORT:-8787}"
PY="$ROOT_DIR/.venv/bin/python"

if [ ! -x "$PY" ]; then
  echo "▸ 首次运行：创建 Python 虚拟环境并安装依赖…"
  if command -v uv >/dev/null 2>&1; then
    uv venv -q "$ROOT_DIR/.venv"
    uv pip install -q --python "$PY" -r "$ROOT_DIR/requirements.txt"
  else
    python3 -m venv "$ROOT_DIR/.venv"
    "$ROOT_DIR/.venv/bin/pip" install -q -r "$ROOT_DIR/requirements.txt"
  fi
fi

if [ ! -f "$ROOT_DIR/frontend/dist/index.html" ]; then
  echo "▸ 首次运行：构建前端界面…"
  cd "$ROOT_DIR/frontend"
  if [ ! -d node_modules ]; then
    npm install --no-audit --no-fund --registry=https://registry.npmmirror.com || npm install --no-audit --no-fund
  fi
  npm run build
  cd "$ROOT_DIR"
fi

echo ""
echo "  TubeLens · 译制工作台"
echo "  ─────────────────────────────────────────────"
echo "  本地地址：http://${HOST}:${PORT}"
echo "  数据目录：${TUBELENS_DATA_DIR:-$ROOT_DIR/data}"
echo "  按 Ctrl+C 停止服务"
echo ""

cd "$ROOT_DIR/backend"
exec "$PY" -m uvicorn app.main:app --host "$HOST" --port "$PORT"
