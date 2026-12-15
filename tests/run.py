"""Run discovery in a separate process with an empty data root before any imports."""

import os
import subprocess
import sys
import tempfile
from pathlib import Path

root = Path(__file__).resolve().parents[1]
(root / ".tmp").mkdir(exist_ok=True)
with tempfile.TemporaryDirectory(dir=root / ".tmp") as directory:
    result = subprocess.run(
        [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-v"],
        cwd=root,
        env={**os.environ, "SPF_DATA": directory, "PYTHONUTF8": "1"},
        check=False,
    )
    if any(Path(directory).iterdir()):
        raise SystemExit(
            "A test escaped its individual fixture into the guard directory"
        )
    sys.exit(result.returncode)
