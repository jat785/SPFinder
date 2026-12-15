#!/bin/bash
set -eu
cd "$(dirname "$0")"
umask 077
python="${PYTHON:-python3}"
if ! "$python" -c 'import sys; sys.exit(sys.version_info < (3, 12))'; then
  echo 'SPFinder 需要 Python 3.12 或更高版本，可通过 PYTHON 指定解释器。' >&2
  exit 1
fi
mkdir -p .tmp
"$python" -m venv .venv
case "${SPF_RUNTIME:-gpu}" in
  cpu) req=requirements.txt; other=onnxruntime-gpu ;;
  gpu) req=requirements-gpu.txt; other=onnxruntime ;;
  *) echo "SPF_RUNTIME 应为 cpu 或 gpu" >&2; exit 1 ;;
esac
if .venv/bin/python -m pip show "$other" >/dev/null 2>&1; then
  echo "当前环境已包含 $other。切换推理组件前请另建虚拟环境。" >&2
  exit 1
fi
.venv/bin/python -m pip install -r "$req"
