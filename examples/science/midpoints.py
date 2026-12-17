"""One worker program with two independent sums and one reduction."""

import json
import sys
from pathlib import Path

if __name__ == "__main__":
    if len(sys.argv) == 3:
        start, stop = map(int, sys.argv[1:])
        total = sum((2 * i + 1) ** 2 for i in range(start, stop))
        Path("part").write_text(str(total))
    else:
        value = sum(int(Path(name).read_text()) for name in ("left", "right"))
        Path("reading.json").write_text(json.dumps({"case_id": "n50", "numerator": value}))
