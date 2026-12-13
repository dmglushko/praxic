#!/usr/bin/env bash
# Run from the unpacked full sdist with the corresponding wheel as argument.
set -euo pipefail

wheel=$(realpath "$1")
root=$PWD
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
python -m build --outdir "$work/dist" packages/cache
python -m build --outdir "$work/dist" packages/review
python -m venv "$work/env"
source "$work/env/bin/activate"
cd "$work"
python -m pip install dist/praxic_review-*.whl
python -I "$root/tests/check_review_install.py"
python - <<'PY'
from importlib.util import find_spec
from importlib.metadata import requires
import sys

sys.modules["fcntl"] = None
from praxic_review import review_methods

assert all("extra ==" in dep for dep in requires("praxic-review") or [])
for name in ("blake3", "mcp", "pandas", "praxic", "praxic_cache", "praxic_review.cache"):
    assert find_spec(name) is None, name
PY
cat > observations.csv <<'CSV'
case,method,panels,absolute_error,evaluations
exp,midpoint,16,0.0003,16
exp,simpson,4,0.00004,5
x4,midpoint,16,0.0006,16
x4,simpson,4,0.0005,5
CSV
praxic-review review observations.csv --protocol "$root/examples/quadrature-review.json"
python -m pip install dist/praxic_cache-*.whl
python - <<'PY'
from importlib.util import find_spec
import praxic_cache

for name in ("praxic", "praxic_cache.driver", "praxic_cache.pool", "praxic_cache.review", "mcp", "pandas"):
    assert find_spec(name) is None, name
PY
printf 'pear\napple\n' > fruit.txt
args=(exec sort --positional fruit.txt --output output=.txt --env LC_ALL=C --json)
praxic-cache "${args[@]}" > first.json
python -m pip install "$wheel"
praxic "${args[@]}" --require-cached > second.json
python - <<'PY'
from importlib.metadata import version
import json
from pathlib import Path

assert version("praxic") == version("praxic-cache") == version("praxic-review")
first, second = [json.loads(Path(name).read_text()) for name in ("first.json", "second.json")]
assert first["status"] == "MISS"
assert second == {**first, "status": "HIT"}
assert Path(second["outputs"]["output"]["path"]).read_text() == "apple\npear\n"
PY
python "$root/examples/quadrature.py" --json --out study
praxic-review review study --protocol "$root/examples/quadrature-review.json"
python -m pip uninstall -y praxic
praxic-review inspect study
praxic-cache "${args[@]}" --require-cached
python -m pip check
