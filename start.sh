#!/bin/bash
set -eu
cd "$(dirname "$0")"
umask 077
export PYTHONDONTWRITEBYTECODE=1
if [[ -z "${SPF_DATA:-}" && "${SPF_V2:-auto}" != 0 && ( -d .local-v2 || "${SPF_V2:-auto}" = 1 ) ]]; then
    export SPF_V2=1
    export TMPDIR="$PWD/.local-v2/data/cache/temp"
    mkdir -p "$TMPDIR"
fi
exec .venv/bin/python -m uvicorn spfinder.app:app --host 127.0.0.1 --port "${SPF_PORT:-8765}" --no-access-log
