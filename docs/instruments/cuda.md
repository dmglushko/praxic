# Observe and select a CUDA GPU

The optional [CUDA instrument](../../praxic_evidence/instruments/cuda.py)
uses Python's standard library and the installed Linux NVIDIA driver
(`libcuda.so.1`, including WSL). CPU plans need neither CUDA nor a GPU.
Run from the checkout to see what the current allocation exposes.

```sh
python3 -B -S - <<'PY'
import json
from praxic_evidence.instruments.cuda import collect
print(json.dumps(collect(), indent=2))
PY
```

Each `collect()` starts a fresh interpreter with the inherited environment.
This lets the driver interpret
[`CUDA_VISIBLE_DEVICES`](https://docs.nvidia.com/cuda/cuda-programming-guide/05-appendices/environment-variables.html#cuda-visible-devices)
even if the caller initialized CUDA under a different mask. Collection creates
no CUDA context. The strict JSON record describes the visible devices and driver.

- `visible_uuids` in CUDA ordinal order and a matching `devices` list. Each
  device has a full `uuid`, `model`, total `memory_bytes` and
  `compute_capability` as two integers, major then minor. UUIDs can identify
  hardware across studies. Consider this before sharing a project.
- `driver_version` from
  [`cuDriverGetVersion`](https://docs.nvidia.com/cuda/cuda-driver-api/group__CUDA__VERSION.html).
  This encodes the CUDA API version supported by the driver. For example,
  `13030` means CUDA 13.3. The NVIDIA driver package release is unrecorded.

A driver reporting no visible device yields two empty lists. Missing libraries
or symbols raise `store.Error` with code `cuda_unavailable`. Other probe
failures raise `cuda_failed`. This instrument supports whole GPUs only. It
requires `cuDeviceGetUuid_v2` and rejects explicit MIG masks and differing
instance and physical device UUIDs.

## Bind a staged program

Use the full, lowercase-hex `GPU-…` identifier from the allocation. The
[policy](../../praxic_evidence/policy.py) accepts placement and recording
independently. Here `uuid` is the chosen string.

```python
from praxic_evidence.instruments.cuda import select
from praxic_evidence.policy import Policy

selected = select(uuid)
policy = Policy(placement={"cuda_device": selected}, record=["affinity", "cuda"])
```

`select()` checks visibility and returns the UUID without changing the
environment. An ordinal, abbreviated request or unavailable device raises
`cuda_placement`. The placement policy checks the worker's allocation and
sets the final program's mask to the selected UUID. An observation can list
several GPUs even when the program receives just one. Visibility does not
reserve a GPU or establish that a kernel ran. For a CUDA program, enable
placement or recording so the worker carries the allocation into Praxic's
otherwise fixed command environment.

## Run a stored Poisson field through CUDA

The [local experiment](../../examples/instruments/cuda/demo.py) names
`p2_build_solution/out.h5` from a saved manager run as a file Result.
Its [staged program](../../examples/instruments/cuda/field.py) needs a
Python with h5py and a driver able to
[load PTX](https://docs.nvidia.com/cuda/cuda-driver-api/group__CUDA__MODULE.html)
6.0 targeting `sm_70`. No CUDA toolkit, solver build or new solve is needed.
It accepts a self-contained, unfiltered Solution v3 P2 vector of up to
65,536 finite binary64 values with finite squares.

Set `handoff` to the corroborated handoff directory and `POISSON_PYTHON`
to the absolute interpreter path. This example uses one visible GPU, CPUs
8 and 9, and the original mesh-1 run ID. For another project, choose an
allowed CPU mask, one visible UUID and the corresponding source run ID.

```sh
base="$HOME/.cache/praxic/fieldtrial/cuda"
mkdir -p "$base"
work=$(mktemp -d "$base/check.XXXXXXXX")
cp -a "$handoff" "$work/input"
cp -a "$work/input" "$work/project"
source_run=3ef90fbe8ad3cf7d118043180a6728d4f8fd5c98d3c67b5ca7561af9fe1410a6
gpu=$(taskset -c 8,9 python3 -B -S - <<'PY'
from praxic_evidence.instruments.cuda import collect
(gpu,) = collect()["visible_uuids"]
print(gpu)
PY
)
taskset -c 8,9 "$POISSON_PYTHON" -B examples/instruments/cuda/demo.py \
    "$work/project" --source-run "$source_run" --uuid "$gpu" --run-id square-1
```

The program checks singleton visibility, obtains the current context's UUID
with `cuCtxGetDevice` and the driver UUID query, launches one binary64
multiplication per value, synchronizes and copies the squares back. It
releases both buffers, the module and the context. A byte mismatch against
CPU multiplication fails the stage. `check.json` records the mask, device,
input digest, counts and both output hashes. `squares.f64` preserves the
little-endian GPU bytes. The plan selects `nonzero_squares` as an integer
Result. Reusing the submission name recovers the original execution.

To build another `Science.plan`, use `cwd=demo.ROOT`, the policy above and
`stages=[demo.stage(field_result, selected, python=interpreter)]` from
`examples.instruments.cuda.demo`. The explicit argument cross-checks the
placement. Omitting it uses the single full UUID in `CUDA_VISIBLE_DEVICES`.
The program rejects a missing mask, including after a change to a CPU-only policy.

On the WSL RTX 3050 Ti Laptop GPU (compute capability 8.6), 2,136 values
produced 1,983 nonzero squares. The 17,088 bytes matched on CPU and GPU.
This checks one postprocessing operation under the trusted program and
driver. It makes no claim about GPU use by the original solver, field
accuracy, independent hardware attestation or performance.

## Tests

The default tests work without CUDA. To exercise the driver, set
`PRAXIC_TEST_CUDA=1`. The handoff test makes a disposable copy, rejects a
wrong program UUID and a one-bit output error, checks resumption and follows
withdrawal of the input to the derived Result.

```sh
python3 -B -S -m unittest discover -s tests -p test_instrument_cuda.py -v
PRAXIC_TEST_CUDA=1 PRAXIC_CUDA_HANDOFF="$work/input" TMPDIR="$work" \
    taskset -c 8,9 "$POISSON_PYTHON" -B -m unittest discover -s tests -p test_instrument_cuda.py -v
PRAXIC_TEST_CUDA=1 taskset -c 8,9 python3 -B -S -m unittest discover \
    -s tests -p test_device_placement.py -v
```
