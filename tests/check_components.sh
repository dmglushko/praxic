#!/usr/bin/env bash
# Run from the unpacked full sdist with the corresponding wheel as argument.
set -euo pipefail

wheel=$(realpath "$1")
root=$PWD
work=$(mktemp -d)
export XDG_CONFIG_HOME="$work/xdg"
unset PRAXIC_MACHINE_CONFIG PRAXIC_CONFIG PRAXIC_NO_CONFIG
trap 'rm -rf -- "$work"' EXIT
python -m build --outdir "$work/dist" packages/resident
python -m build --outdir "$work/dist" packages/cache
python -m build --outdir "$work/dist" packages/review
python -m venv "$work/env"
source "$work/env/bin/activate"
cd "$work"
python -m pip install --no-index --no-deps dist/praxic_resident-*.whl
python -I - <<'PY'
from importlib.metadata import distribution
from importlib.util import find_spec

dist = distribution("praxic-resident")
assert not dist.requires and not dist.entry_points
for name in ("blake3", "praxic", "praxic_cache", "praxic_review", "PySide6"):
    assert find_spec(name) is None, name

from praxic_resident import Handle, ResidentGraph, ResidentSession, ResidentStream

assert {str(path) for path in dist.files if path.suffix == ".py"} == {
    "praxic_resident/resident_graph.py",
    "praxic_resident/resident_stream.py",
    "praxic_resident/__init__.py", "praxic_resident/resident.py", "praxic_resident/memory.py",
}
with ResidentSession({"cpu": "1K", "cuda:0": "1K"}) as session:
    data = bytearray(b"abc")
    source = session.put(data, nbytes=len)
    assert isinstance(source, Handle) and session.get(source) is data
    result = session.call(bytearray.upper, source, nbytes=len)
    assert session.get(result) == b"ABC"
    graph = ResidentGraph(session)
    graph.input("sample", source)
    graph.stage("upper", bytearray.upper, "sample", device="cpu", nbytes=3)
    with graph.run("upper") as computed:
        assert session.get(computed.outputs["upper"]) == b"ABC"

    def add(total, block):
        total[0] += sum(block)

    stream = ResidentStream(
        device="cpu", items=5, block_items=2, item_bytes=1, accumulator_bytes=1,
        initialize=lambda: bytearray(1), generate=lambda a, b: bytes(range(a, b)), update=add,
    )
    total, metrics = stream(session)
    with total:
        assert session.get(total)[0] == 10 and metrics["blocks"] == 3
    opaque = object()
    gpu = session.put(opaque, device="cuda:0", nbytes=32)
    assert session.get(gpu) is opaque and session.usage("cuda:0") == 32
PY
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
praxic-cache config set machine.max_cores 1 --scope machine
praxic-cache module validate "$root/examples/modules/smooth"
praxic-cache conformance run "$root/examples/contributions/decay/checks/suite.json" --json
praxic-cache catalog add library "$root/examples/modules/smooth"
praxic-cache catalog lock library smooth@1.0.0 -o pinned.json
praxic-cache catalog pack library pinned.json lab.zip
praxic-cache catalog inspect-pack lab.zip
praxic-cache catalog unpack lab.zip lab --sha256 "$(sha256sum lab.zip | cut -d " " -f 1)"
praxic-cache catalog restore lab/catalog lab/modules.lock.json transferred
praxic-cache catalog verify lab/modules.lock.json transferred
praxic-cache catalog restore library pinned.json modules
praxic-cache catalog verify pinned.json modules
praxic-cache module run modules/smooth --input "signal=$root/examples/modules/data/signal.csv" --cache-dir original
praxic-cache exchange export exported --all --cache-dir original
praxic-cache exchange verify exported
praxic-cache exchange import exported --cache-dir destination
praxic-cache module run modules/smooth --input "signal=$root/examples/modules/data/signal.csv" --cache-dir destination --require-cached
printf 'pear\napple\n' > fruit.txt
args=(exec sort --positional fruit.txt --output output=.txt --env LC_ALL=C --json)
praxic-cache "${args[@]}" > first.json
python -m pip install "$wheel"
praxic "${args[@]}" --require-cached > second.json
python - <<'PY'
from importlib.metadata import version
import json
from pathlib import Path

assert version("praxic") == version("praxic-cache") == version("praxic-review") == version("praxic-resident")
first, second = [json.loads(Path(name).read_text()) for name in ("first.json", "second.json")]
assert first["status"] == "MISS"
assert second == {**first, "status": "HIT"}
assert Path(second["outputs"]["output"]["path"]).read_text() == "apple\npear\n"

import praxic
import praxic_cache

for local, other in ((praxic, praxic_cache), (praxic_cache, praxic)):
    cache = local.Cache("shared")
    stage = local.Stage.from_cli("copy", binary="cp", input_flags={"source": ""}, output_flags={"out": ""})
    handle = other.Cache("shared").raw_file("fruit.txt")
    try:
        cache.run(stage, inputs={"source": handle})
    except TypeError as exc:
        assert "artifact.path" in str(exc) and local.__name__ + ".cache.Artifact" in str(exc)
    else:
        raise AssertionError("foreign Artifact accepted without an explicit file handoff")
    result = cache.run(stage, inputs={"source": handle.path})
    assert result.path.read_bytes() == handle.path.read_bytes()
    assert result.cached == (local is praxic_cache)
PY
python "$root/examples/quadrature.py" --json --out study
praxic-review review study --protocol "$root/examples/quadrature-review.json"
praxic new forecast --preset time-series
(cd forecast && praxic workflow run workflow.json --out run)
python -m pip uninstall -y praxic
praxic-review review forecast/run --protocol forecast/review.json --html forecast/review.html
praxic-review inspect study
praxic-review cite create study --branch 0 --output absolute_error --out point.json
praxic-review cite check study point.json
praxic-review study create notebook.json --title "Quadrature"
praxic-review study add notebook.json observed observation "Observed errors" --file run study/report.json
praxic-review study pack notebook.json trial.pack --include study/report.json
praxic-review study inspect-pack trial.pack
praxic-review study restore trial.pack companion
praxic-review study status companion/study.json
praxic-review study add companion/study.json note claim "Review the point" --depends-on observed
praxic-review study merge notebook.json companion/study.json --dry-run --json > preview.json
token=$(python -c 'import json; print(json.load(open("preview.json"))["token"])')
praxic-review study merge notebook.json companion/study.json --out merged.json --expect-preview "$token"
praxic-review study status merged.json
praxic-cache "${args[@]}" --require-cached
python -m pip check
