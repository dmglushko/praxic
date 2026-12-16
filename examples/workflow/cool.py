"""A toy cooling model with integer temperature differences."""

import json
import sys
from pathlib import Path

excess = json.loads(Path("state.json").read_bytes())["excess"]
half_lives = int(sys.argv[1])
Path("next.json").write_text(json.dumps({"excess": excess // 2**half_lives}), encoding="utf-8")
