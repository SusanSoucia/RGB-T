#!/usr/bin/env bash
# 在服务器上用 conda 复刻 Docker 镜像的版本口径（无需 Docker 权限）。
#
# 用法：
#   bash scripts/setup_conda_env.sh --profile training --cuda-index cu124
#   bash scripts/setup_conda_env.sh --profile inference --cuda-index cu126
#
# 参数：
#   --profile   inference | training        （默认 training）
#   --cuda-index cu126 | cu124 | cu121      （torch 官方索引；按 nvidia-smi 驱动版本选）
#   --env-name  自定义 conda 环境名（默认 uav-<profile>）
#   --dry-run   只打印命令，不执行
#
# 版本矩阵见 docs/server-conda-env.md；装完会自动跑 ml/check_env.py 校验。

set -euo pipefail

PROFILE="training"
CUDA_INDEX="cu124"
ENV_NAME=""
DRY_RUN=0
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --profile) PROFILE="$2"; shift 2 ;;
    --cuda-index) CUDA_INDEX="$2"; shift 2 ;;
    --env-name) ENV_NAME="$2"; shift 2 ;;
    --dry-run) DRY_RUN=1; shift ;;
    *) echo "未知参数: $1"; exit 2 ;;
  esac
done

if [[ -z "$ENV_NAME" ]]; then ENV_NAME="uav-${PROFILE}"; fi

# profile + cuda index -> torch/torchvision 版本
case "${PROFILE}-${CUDA_INDEX}" in
  inference-cu126) TORCH="2.14.1"; TV="0.29.1" ;;
  inference-cu124) TORCH="2.5.1";  TV="0.20.1" ;;   # 驱动不够时的降级，需在报告里注明偏差
  training-cu124)  TORCH="2.5.1";  TV="0.20.1" ;;
  training-cu121)  TORCH="2.5.1";  TV="0.20.1" ;;
  training-cu126)  TORCH="2.14.1"; TV="0.29.1" ;;  # 允许，但训练镜像本意是 cu124
  *) echo "不支持的组合: profile=$PROFILE cuda=$CUDA_INDEX"; exit 2 ;;
esac

run() {
  echo "  \$ $*"
  if [[ "$DRY_RUN" -eq 0 ]]; then eval "$@"; fi
}

echo "== 目标：profile=$PROFILE  env=$ENV_NAME  torch=$TORCH torchvision=$TV ($CUDA_INDEX) =="
echo "== 仓库：$REPO_ROOT =="
echo
echo "[1/5] 创建 conda 环境"
run "conda create -n '$ENV_NAME' python=3.11 -y"

# 非交互脚本里 `conda activate` 默认不可用，必须先 source conda.sh
if [[ "$DRY_RUN" -eq 0 ]]; then
  source "$(conda info --base)/etc/profile.d/conda.sh"
  conda activate "$ENV_NAME"
fi

echo "[2/5] 升级 pip"
run "python -m pip install --upgrade pip"

echo "[3/5] 安装 torch（必须用官方索引，默认 PyPI 是 CPU 版）"
run "python -m pip install torch==$TORCH torchvision==$TV --index-url https://download.pytorch.org/whl/$CUDA_INDEX"

echo "[4/5] 安装其余依赖"
if [[ "$PROFILE" == "inference" ]]; then
  run "python -m pip install -r '$REPO_ROOT/backend/requirements.txt'"
  run "python -m pip install ultralytics==8.4.216"
else
  run "python -m pip install -r '$REPO_ROOT/ml/requirements.txt'"
fi

echo "[5/5] 校验版本口径"
run "cd '$REPO_ROOT' && PYTHONPATH='$REPO_ROOT' python -m ml.check_env --profile '$PROFILE'"

echo
echo "完成。如果 check_env 报 MISMATCH，按 docs/server-conda-env.md 第 6 节排查。"
