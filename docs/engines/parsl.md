# Parsl

Run trusted version 1 command graphs on one Linux host. From the Praxic checkout,
create the optional environment once (tested with Python 3.14.4).

```sh
parsl_home="$HOME/.cache/praxic/fieldtrial/parsl"
python3 -m venv "$parsl_home/venv"
PIP_CACHE_DIR="$parsl_home/pip-cache" "$parsl_home/venv/bin/python" -m pip install parsl==2026.12.14
```

Give each submission a fresh absolute `run_dir` for engine files. The plan may
list nodes in any order. For example, run a small graph and the integration tests
from the same shell.

```sh
work=$(mktemp -d)
mkdir "$work/engine"
cat > "$work/plan.json" <<EOF
{"version":1,"jobs":2,"run_dir":"$work/engine","nodes":[
  {"id":"finish","argv":["/usr/bin/true"],"deps":["start"]},
  {"id":"start","argv":["/usr/bin/echo","hello world"],"deps":[]}
]}
EOF
PYTHONPATH="$PWD" "$parsl_home/venv/bin/python" -B -m praxic_evidence.engines.parsl "$work/plan.json"
PRAXIC_PARSL_PYTHON="$parsl_home/venv/bin/python" \
  python3 -B -m unittest discover -s tests -p test_engine_parsl.py
```

Parsl's dataflow kernel submits one Python app per node. Direct parent
`AppFuture` arguments express the edges. Its local thread pool runs at most
`jobs` worker commands at once. Each worker runs in a separate process with
the original argument vector, inherited environment and standard streams.
Use absolute paths. The limit covers worker commands, so set any solver
thread limits separately.

On success, `engine.json` maps node names to native task IDs and states.
Use its run ID and relative `log` path to inspect dependency edges and launches.
A failed worker or launch makes the CLI exit nonzero without a success receipt.
Parsl marks descendants `dep_fail` and allows independent branches to finish.
Its numbered run directory retains the log on failure.

This adapter disables Parsl memoization, retries and usage tracking. Only the
worker decides scientific reuse. In a separate Parsl 2026.12.14 test with
`cache=True`, reading a file by the same string path after an edit returned
the old value (`memo_done`). Adding its content digest as an argument caused
a new execution. Parsl also supports other executors and checkpointing.
This local setup assumes shared paths and provides no remote staging or
restart service.
