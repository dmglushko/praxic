# Submit and recover one local Slurm job

The [fixture](../../examples/engines/slurm/local.py) runs a real `slurmctld`,
`slurmd` and `slurmstepd` on one host. Use it to put a command, such as a
solver or an entire local manager plan, inside one batch allocation. Slurm
provides placement and job status. The manager still owns the workflow.

## Prepare the private installation

Tested as an ordinary user on Ubuntu 26.04 amd64 under WSL2 with Python 3.14,
Bubblewrap 0.11.1, `unshare`, `ip` and unprivileged user namespaces.
Run these commands from the Praxic checkout. Setup requires `curl`,
`sha256sum`, `dpkg-deb` and `ldd`. The cluster itself runs offline.

```bash
cache="$HOME/.cache/praxic/fieldtrial/slurm"
export PRAXIC_SLURM_ROOT="$cache/root-25.11.4"
if [ ! -e "$PRAXIC_SLURM_ROOT" ]; then bash examples/engines/slurm/prepare.sh; fi
cat "$PRAXIC_SLURM_ROOT/packages.tsv"
python3 -B -m unittest discover -s tests -p test_local_slurm.py -v
```

[prepare.sh](../../examples/engines/slurm/prepare.sh) verifies each package's
SHA256 before extraction into a fresh directory. It uses Debian's 2026-03-25
snapshot for all Slurm 25.11.4-1 binaries and plugins, plus four Ubuntu
libraries. It records the packages and checks for missing shared libraries.
Other dependencies such as hwloc are already on this host. This combination
was tested locally. Compatibility on other installations can vary.

The launcher defaults to the path above. Set `PRAXIC_SLURM_ROOT` explicitly
to enable the integration tests or select another extraction. The old
`$cache/root` remains separate. [Slurm 25.11.2][old-mask] can miscount
a single allowed CPU with a nonzero index, causing `CONMGR_THREADS=0`
errors. [25.11.4 counts the full mask][new-mask]. The fixture uses the
lowest CPU in the caller's affinity mask and leaves daemon diagnostics intact.

## Run a command

Pass a **new absolute output directory** and an absolute executable. Arguments
are passed separately through `sbatch` to a script that runs `exec "$@"`.
The output directory becomes the job's working directory.

```bash
fixture="$PWD/examples/engines/slurm/local.py"
work=$(mktemp -d "$cache/run.XXXXXXXX")
PYTHONPATH="$PWD" python3 -B "$fixture" "$work/batch" -- \
  /usr/bin/python3 -B "$PWD/examples/calibration/demo.py" "$work/batch/project"
cat "$work/batch/slurm/result.json"
```

For Poisson, replace the command after `--` with
`"$solver" --in "$problem" --out "$work/batch/result.h5" --info-out "$work/batch/info.json"`
using absolute paths to the binary and assembled problem. For an existing
manager plan, add `--writable "$scratch"` before the output directory for
each private directory the manager and its workers need to update.

`slurm/submission.json` records the job ID, a unique name and the exact argv.
Keep secrets out of arguments. The wrapper prints the terminal result, also
saved as `slurm/result.json`. Check the native job state, Slurm unique ID
(`sluid`), allocation, timestamps, exit code and signal there. Job streams are
in `slurm/stdout` and `slurm/stderr`, alongside both daemon logs. A failed
job yields a nonzero wrapper exit. Validate scientific outputs separately.

## Disconnect and query the same job

`--session` runs a client program in the cluster namespace. Each invocation of
[slurm-job](../../examples/engines/slurm/client.py) is a new process. Here the
job waits for a file so the first waiter can be killed while the job is live.
The replacement waits until 15 seconds after Slurm reports completion.

```bash
timeout 60s python3 -B "$fixture" --session "$work/recovery" -- /bin/sh -eu <<'CLIENT'
slurm-job submit /bin/sh -eu -c '
  echo "$SLURM_JOB_ID" >> started
  until test -e release; do sleep 0.1; done
  echo recovered > answer'
slurm-job wait &
waiter=$!
until test -s started; do sleep 0.1; done
kill -KILL "$waiter"
wait "$waiter" || test "$?" -eq 137
slurm-job status
touch release
until test "$(squeue --noheader --states=COMPLETED --format=%T)" = COMPLETED; do sleep 0.25; done
sleep 15
test ! -e slurm/result.json
slurm-job wait
CLIENT
cat "$work/recovery/slurm/controller.conf"
cat "$work/recovery/started" "$work/recovery/answer"
```

Expect one job ID in `started`, the same `sluid` for `RUNNING` and `COMPLETED`,
and `recovered` in `answer`. The client reads the saved ID and checks the
cluster, job ID and name against `scontrol --json show job`. It never infers
success from an empty queue. The fixture refuses a second submission even
if the first was interrupted before saving its ID.

**Recovery window.** After `submit` saves the ID, keep the session alive.
The controller retains a completed job in memory for at least 3,600 seconds
from its recorded end time. After that it can purge the record. Ending the
session discards controller state immediately. Before accepting a job the
launcher checks the effective `MinJobAge` from `scontrol show config` and
records it with the version and plugin directory in `slurm/controller.conf`.
The [25.11 configuration parser][config] resets values below two seconds to
two, including zero.

## Limits

- One trusted user, one node, one CPU, a ten-minute job limit and no requeue.
  The fixture sets CPU affinity and single-threaded BLAS/OpenMP defaults.
  [Cgroup enforcement](https://slurm.schedmd.com/cgroup.conf.html) is disabled.
  This smoke test covers neither distributed execution nor production isolation.
- `unshare` maps the invoking user to root only inside a new user namespace
  to configure private loopback. Bubblewrap restores the caller's UID and
  drops capabilities before launching Slurm. Only `lo` exists. Its extra
  `192.0.2.1/32` address lets the resolver recognize IPv4. A temporary
  [auth/slurm](https://slurm.schedmd.com/authentication.html) key stays in memory.
- The host tree is readable. Writes persist only in the output directory
  and explicit writable mounts. The session has private `/tmp`, `/run` and
  `HOME`, so keep inputs elsewhere. The job inherits `PYTHONPATH`, uses
  `PATH=/usr/bin:/bin` and starts without the launcher's `LD_LIBRARY_PATH`.
  Use an absolute virtualenv interpreter or `/usr/bin/env` for extra settings.
- Exiting or killing the session owner tears down the whole PID namespace.
  Only files survive. There is no accounting database, controller restart
  recovery, automatic retry or connection to an external cluster.

[old-mask]: https://github.com/SchedMD/slurm/blob/slurm-25-11-2-1/src/common/xsched.c#L172-L187
[new-mask]: https://github.com/SchedMD/slurm/blob/slurm-25-11-4-1/src/common/xsched.c#L172-L178
[config]: https://github.com/SchedMD/slurm/blob/slurm-25-11-4-1/src/common/read_config.c#L4314-L4319
