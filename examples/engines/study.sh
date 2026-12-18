#!/usr/bin/env bash
# Run the five-mesh Poisson study with Snakemake, then correct and extend its handoff.
set -euo pipefail
if [[ $# != 1 ]]; then
    echo "Usage: study.sh OUTPUT" >&2
    exit 2
fi
out=$(realpath -m "$1")
cd "$(dirname "$0")/../.."
repo=$PWD
lab=${PRAXIC_LAB:-"$HOME/praxic-lab"}
prefix=${PRAXIC_FIELDTRIAL:-"$HOME/.cache/praxic/fieldtrial"}
export PRAXIC_MANAGER_PYTHON=${PRAXIC_MANAGER_PYTHON:-"$prefix/snakemake/venv/bin/python"}
py=${POISSON_PYTHON:-"$HOME/.venvs/poisson-praxic/bin/python"}
lean=${PRAXIC_LEAN_TOOLCHAIN:-"$prefix/lean/lean-4.37.0-linux"}
cpu=${PRAXIC_CPU:-$("$py" -c 'import os; print(min(os.sched_getaffinity(0)))')}
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1
mkdir -p "$(dirname "$out")"
mkdir -m 700 "$out"

project="$lab/poisson"
PYTHONPATH="$repo:$project/python" taskset -c "$cpu" "$py" -B \
    "$project/scripts/praxic_trial/matrix.py" --engine snakemake --five-mesh \
    --profile adiak+hwloc+spack --prefix "$prefix" --cpu "$cpu" --output "$out/evidence"
table=$(cat "$out/evidence/measurements.id")
"$py" -B examples/science/demo.py "$out/evidence" --table "$table" --toolchain "$lean" \
    > "$out/evidence/report.json"
"$py" -B - "$out/evidence" <<'PY'
import json
import sys
from pathlib import Path

root = Path(sys.argv[1])
report = json.loads((root / "report.json").read_bytes())
(root / "conclusion.id").write_text(report["downstream"] + "\n")
(root / "inventory.sha256").write_text(report["trace"]["snapshot"] + "\n")
PY
key=$(cat "$out/evidence/conclusion.id")
pin=$(cat "$out/evidence/inventory.sha256")
"$py" -B examples/science/handoff.py "$out/evidence" "$key" "$out/handoff" --snapshot "$pin"
"$py" -B -m praxic_evidence.poisson_check --root "$out/handoff" "$table" > "$out/meshes.json"
"$py" -B -m praxic_evidence --root "$out/handoff" --json science replay "$key" \
    --snapshot "$pin" --toolchain "$lean" --require-supported > "$out/replay.json"
"$py" -B examples/science/correct_slab.py "$out" --output "$out/revised" \
    --cpu "$cpu" --toolchain "$lean" > "$out/correction.json"
"$py" -B examples/science/correct_slab.py "$out/revised" --toolchain "$lean" \
    --verify "$(cat "$out/revised/inventory.sha256")" > "$out/revised/replay.json"
echo "Revised result $out/revised/report.json"
echo "Revised record inventory $(cat "$out/revised/inventory.sha256")"
source_study="$out/revised"
if [[ ${PRAXIC_WITNESS:-0} == 1 ]]; then
    "$py" -B -m examples.science.external_bounds "$source_study" "$out/corroborated" \
        --snapshot "$(cat "$source_study/inventory.sha256")" --toolchain "$lean" \
        > "$out/corroborated.json"
    source_study="$out/corroborated"
fi
taskset -c "$cpu" "$py" -B -m examples.science.extend "$source_study/handoff" "$out/extended" \
    --snapshot "$(cat "$source_study/inventory.sha256")" --toolchain "$lean" --cpu "$cpu"
echo "Extended result $out/extended/report.json"
