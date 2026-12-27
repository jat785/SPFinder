#!/bin/bash
# Install the Linux personal edition without changing the existing SigLIP library.
set -eu
cd "$(dirname "$0")"
umask 077
python="${PYTHON:-python3}"
if ! "$python" -c 'import sys; sys.exit(sys.version_info < (3, 12))'; then
    echo '需要 Python 3.12 或更高版本。' >&2
    exit 1
fi
mkdir -p .tmp .local-v2
if [[ ! -x .venv/bin/python ]]; then
    "$python" -m venv .venv
fi
.venv/bin/python -m pip install -r requirements-base.txt
if [[ ! -x .local-v2/runtime/bin/python ]]; then
    "$python" -m venv .local-v2/runtime
fi
.local-v2/runtime/bin/python -m pip install -r requirements-pixai.txt
.venv/bin/python -m spfinder.install_pixai "$@"
echo '个人版已安装。运行 ./start.sh 启动。'
echo '无需千问四。可在「设置 → 偏好备注分析」下载 2B 模型，或直接用图像与评分学习。'
