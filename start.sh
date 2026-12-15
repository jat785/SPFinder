#!/bin/bash
set -eu
cd "$(dirname "$0")"
umask 077
export PYTHONDONTWRITEBYTECODE=1
exec .venv/bin/python -m uvicorn spfinder.app:app --host 127.0.0.1 --port "${SPF_PORT:-8765}" --no-access-log
