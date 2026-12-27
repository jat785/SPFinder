"""Keep optional local-edition packages separate from the original virtual environment."""

import sys
from pathlib import Path

deps = Path(__file__).resolve().parents[1] / ".local-v2/deps"
if deps.is_dir():
    sys.path.insert(0, str(deps))
