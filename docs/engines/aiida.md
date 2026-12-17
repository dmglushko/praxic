# Local AiiDA adapter

Run a trusted plan on Linux with a fresh AiiDA profile per submission. This
adapter uses one local command slot for any positive `jobs` limit. It needs no
broker, daemon, database server or preconfigured AiiDA installation.

## Try it

From the Praxic checkout, use a dedicated environment. The trial used Python
3.11.18 and `aiida-core` 2.9.4. Skip the first two Python commands if the
environment already exists with that version installed.

```bash
venv="$HOME/.cache/praxic/fieldtrial/aiida/venv"
python3.11 -m venv "$venv"
"$venv/bin/python" -m pip install aiida-core==2.9.4

run=$(mktemp -d)
cat > "$run/plan.json" <<EOF
{"version":1,"jobs":4,"run_dir":"$run","nodes":[
  {"id":"join","argv":["/usr/bin/true"],"deps":["right","left"]},
  {"id":"left","argv":["/usr/bin/true"],"deps":["seed"]},
  {"id":"right","argv":["/usr/bin/true"],"deps":["seed"]},
  {"id":"seed","argv":["/usr/bin/true"],"deps":[]}
]}
EOF
PYTHONPATH="$PWD" "$venv/bin/python" -B -m praxic_evidence.engines.aiida "$run/plan.json"
```

Create a fresh absolute `run_dir` before each submission. The adapter passes the
exact argument list and inherited environment to each worker. Keep secrets
out of arguments. The profile and archive contain the arguments and adapter
source. The adapter leaves standard output and error attached to the caller.

## Inspect the evidence

On success, `engine.json` maps each plan ID to its calculation UUID and local
primary key, command UUID and receipt UUID. Use UUIDs across exports.
Inspect the workflow call tree and the two parent receipts consumed by the
join in a subshell so the profile selection stays local.

```bash
(
  cd "$run" || exit 1
  export AIIDA_PATH=.
  root=$("$venv/bin/python" -c 'import json; print(json.load(open("engine.json"))["workflow"]["uuid"])')
  join=$("$venv/bin/python" -c 'import json; print(json.load(open("engine.json"))["nodes"]["join"]["uuid"])')
  "$venv/bin/verdi" process status --call-link-label "$root"
  "$venv/bin/verdi" process show "$join"
  "$venv/bin/verdi" archive info provenance.aiida
)
```

The [AiiDA workflow](https://aiida.readthedocs.io/projects/aiida-core/en/stable/topics/processes/functions.html)
takes one `Dict` per command and calls one calculation function per step.
Each function consumes its command and its parents' successful receipts.
It creates a receipt with the plan node ID and return code. The workflow returns
all receipts. The diamond therefore has 13 nodes and 24 links, including
four `CALL_CALC` links and four receipt-to-child `INPUT_CALC` links.
The worker owns scientific files, recording and reuse decisions. A successful
receipt alone cannot establish that the solver ran fresh or justify a claim.

A failed launch or nonzero worker exit fails the calculation and workflow,
stops further calls and returns a nonzero adapter status. Inspect the failed
processes with `AIIDA_PATH=. "$venv/bin/verdi" process list --all` from the run directory.
Normal worker failures also produce `provenance.aiida`. This [portable archive](https://aiida.readthedocs.io/projects/aiida-core/en/stable/howto/archive_profile.html)
can be opened independently of the original profile. The live `.aiida` profile
uses absolute paths and `core.sqlite_dos`. When SQLite URL parsing would change
the path (e.g. `?`), execution uses `core.sqlite_temp` and the saved profile opens
the archive read-only. In that case an interruption before export loses the
graph. The manifest reports the backend used during execution.

## Cost and scope

Three fresh launches per case on shared WSL storage under the Linux home
directory took a median 5.18 seconds for one `/usr/bin/true` command and 8.13
seconds for the diamond. These wall times include Python startup, profile
creation, execution and export. The diamond profile occupied about 228 KiB
of file contents and its archive about 12 KiB. Filesystem and competing load
matter for small jobs. These are local observations, separate from solver timings.

The adapter disables [AiiDA caching](https://aiida.readthedocs.io/projects/aiida-core/en/stable/topics/provenance/caching.html)
and never retries a worker. The integration tests demonstrate a native cache
hit with caching enabled, then verify the adapter executes the same command.
They also reopen the profile and archive and check native links after exit.
A deployment with checkpointed [WorkChains and scheduled CalcJobs](https://aiida.readthedocs.io/projects/aiida-core/en/stable/topics/provenance/implementation.html)
would require a different execution path. This trial measures synchronous
process functions on one host.

```bash
PRAXIC_TEST_AIIDA=1 "$venv/bin/python" -B -m unittest discover -s tests -p test_engine_aiida.py
```
