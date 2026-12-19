#!/usr/bin/env bash
# Run the suite with the field trial instruments, then optional checks of saved trial data.
set -euo pipefail
cd "$(dirname "$0")/../.."
cache=${PRAXIC_FIELDTRIAL:-"$HOME/.cache/praxic/fieldtrial"}
build=${POISSON_BUILD_DIR:-"$HOME/praxic-lab/poisson/build"}
py=${POISSON_PYTHON:-"$HOME/.venvs/poisson-praxic/bin/python"}
export PRAXIC_ADIAK_PROBLEM="${1:?Supply the path of a P1 assembled problem HDF5 file}"
export PRAXIC_ADIAK_SOLVER="$build/poisson_reference_solve"
export PRAXIC_ADIAK_MPIEXEC=/usr/bin/mpiexec
export PRAXIC_ADIAK_PROBE="$cache/adiak/lib/libpraxic_adiak.so"
export PRAXIC_SPACK_MANIFEST="$cache/spack/manifest.json"
export PRAXIC_SPACK_EXECUTABLE="$PRAXIC_ADIAK_SOLVER"
export PRAXIC_REFRAME_PYTHON="$cache/reframe/venv/bin/python"
export PRAXIC_LEAN_TOOLCHAIN="$cache/lean/lean-4.37.0-linux"
unset PRAXIC_POISSON_HANDOFF PRAXIC_GROUPED
unset PRAXIC_CUDA_HANDOFF
python3 -B -m unittest discover -s tests -v
[[ -n ${PRAXIC_TRIAL_DATA:-} ]] || exit 0

# Read-only checks of a saved study recorded by the local runner.
export PRAXIC_POISSON_HANDOFF="$PRAXIC_TRIAL_DATA/handoff"
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1
if [[ ${PRAXIC_TEST_CUDA:-} == 1 ]]; then
    export PRAXIC_CUDA_HANDOFF="$PRAXIC_TRIAL_DATA/corroborated/handoff"
    "$py" -B -m unittest discover -s tests -p test_instrument_cuda.py -v
fi
for suite in poisson_check performance comparison_table slab_integral; do
    "$py" -B -m unittest discover -s tests -p "test_$suite.py" -v
done
if [[ -d "$PRAXIC_TRIAL_DATA/grouped/round-1/local/jobs-4" ]]; then
    export PRAXIC_GROUPED="$PRAXIC_TRIAL_DATA/grouped/round-1/local/jobs-4"
    "$py" -B -m unittest discover -s tests -p test_campaign.py -v
fi
