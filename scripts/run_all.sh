#!/usr/bin/env bash
# 一条命令跑通项目数据链（D31 判据：build → prematch → inject 全挂进 CI）。
#
# 用法：
#   bash scripts/run_all.sh              # 全链：三账 → 自检 → 预匹配 → 抽查 → 注入 → 校验 → 测试
#   SKIP_INJECT=1 bash scripts/run_all.sh   # 只跑基线部分（改 pipeline 时用，省时间）
#
# 失败即停（set -e）：任何一步报错，后面的步骤都不跑，退出码 1。
set -euo pipefail

# 切到仓库根目录（脚本可能从任意目录被调用）
cd "$(dirname "$0")/.."

PY="${PY:-.venv/bin/python}"
SEED="${SEED:-42}"

step() {
  printf '\n\033[1m==== %s ====\033[0m\n' "$1"
}

step "1/7 构建三账 pipeline.build"
"$PY" -m pipeline.build

step "2/7 三账自检 pipeline.check"
"$PY" -m pipeline.check

step "3/7 预匹配 pipeline.prematch"
"$PY" -m pipeline.prematch

step "4/7 假对平抽查 pipeline.audit_matched"
"$PY" -m pipeline.audit_matched

if [ "${SKIP_INJECT:-0}" != "1" ]; then
  step "5/7 注入生成 injector.generate（seed=$SEED）"
  "$PY" -m injector.generate --seed "$SEED"

  step "6/7 注入校验 injector.verify"
  "$PY" -m injector.verify

  step "6.5/7 注入后预匹配（结果写 data/injected/）"
  "$PY" -m pipeline.prematch --data data/injected --out data/injected
else
  echo "（SKIP_INJECT=1，跳过注入与校验）"
fi

step "7/7 单元测试 pytest"
"$PY" -m pytest -q

printf '\n\033[1m全部通过\033[0m\n'
