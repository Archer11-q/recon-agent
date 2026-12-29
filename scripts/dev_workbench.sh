#!/usr/bin/env bash
# 一键启动 recon-agent v2.0 Web Workbench（FastAPI 8000 + Vite 5173）
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

trap 'kill 0' EXIT

echo "[workbench] 启动 FastAPI 后端：http://127.0.0.1:8000"
.venv/bin/uvicorn api.app:app --host 127.0.0.1 --port 8000 --reload &

echo "[workbench] 启动 Vite 前端：http://127.0.0.1:5173"
(cd web && npm run dev) &

wait
