# Run a command graph with redun

Use a separate Linux environment for the scheduler. The commands below start
in the Praxic checkout and were tested with redun 0.51.1 on Python 3.11.18.

```bash
venv="$HOME/.cache/praxic/fieldtrial/redun/venv"
python3.11 -m venv "$venv"
"$venv/bin/python" -m pip install --no-cache-dir redun==0.51.1
```

Give each submission a fresh, existing, absolute `run_dir` on local storage.
Only submit trusted plans. Each node launches its exact argument vector
without a shell and inherits the environment and standard streams. Workers
run in `run_dir` and should use absolute paths for their data.

```bash
work=$(mktemp -d)
mkdir "$work/run"
cat > "$work/plan.json" <<EOF
{"version":1,"run_dir":"$work/run","jobs":2,"nodes":[
  {"id":"join","argv":["/usr/bin/echo","done"],"deps":["left","right"]},
  {"id":"left","argv":["/usr/bin/echo","replica"],"deps":["source"]},
  {"id":"right","argv":["/usr/bin/echo","replica"],"deps":["source"]},
  {"id":"source","argv":["/usr/bin/echo","start"],"deps":[]}
]}
EOF
PYTHONPATH="$PWD" "$venv/bin/python" -B -m praxic_evidence.engines.redun "$work/plan.json"
cat "$work/run/engine.json"
"$venv/bin/redun" -c "$work/run" log --exec
job=$("$venv/bin/python" -c 'import json,sys
print(json.load(open(sys.argv[1]))["nodes"]["join"]["job_id"])' "$work/run/engine.json")
"$venv/bin/redun" -c "$work/run" log "$job"
```

The source runs once, both replicas run, then the join runs. Redun resolves
the dependency expressions to a tuple of upstream node IDs before launching
each consumer. The worker handles artifact transfer and scientific reuse.
Distinct node IDs keep equal commands independent. Worker tasks use
[`CacheScope.NONE`](https://insitro.github.io/redun/tasks.html#cache-scope)
to disable native hits both within and across executions. Redun can normally
reuse prior calls from a persistent backend. It still records evaluation
values in this submission's SQLite database.

The [local executor](https://insitro.github.io/redun/config.html#local-executor)
uses at most `jobs` threads to launch commands. The command lookup lives in
the scheduler process, so this adapter requires the local thread executor.
Redun also supports process and remote executors. A launch error or nonzero
exit fails the run and blocks descendants. Independent work already submitted
can finish. There are no worker retries or automatic recovery after a crash.

The run directory holds `redun.ini`, `redun.db` (SQLite with write-ahead
logging) and, on success, `engine.json`. Use the execution and job IDs to
identify attempts. Call hashes can repeat. The report's UTC job timestamps
include scheduling overhead. The argument fingerprint is SHA-256 of
`json.dumps(argv).encode("utf-8")`. It identifies the command text only.
Keep the plan and worker output private. The adapter passes the fingerprint
to redun and keeps raw arguments out of its report and database.

Run the integration tests from the checkout with

```bash
PRAXIC_REDUN_PYTHON="$venv/bin/python" python3 -B -m unittest discover -s tests -p test_engine_redun.py
```
