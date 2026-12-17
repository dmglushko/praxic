# Submit and recover one local Slurm job

The [fixture](../../examples/engines/slurm/local.py) runs a real `slurmctld`,
`slurmd` and `slurmstepd` on one host. Use it to put a command, such as a
solver or an entire local manager plan, inside one batch allocation. Slurm
provides placement and job status. The manager still owns the workflow.

## Prepare the private installation

Tested as an ordinary user on Ubuntu 26.04 amd64 under WSL2 with Python 3.14,
Bubblewrap 0.11.1, `unshare`, `ip` and unprivileged user namespaces. This
example uses Ubuntu's executable names, library layout and Slurm 25.11 JSON.
From the Praxic checkout, extract the packages without installing services.

```bash
cache="$HOME/.cache/praxic/fieldtrial/slurm"
export PRAXIC_SLURM_ROOT="$cache/root"
(
  set -eu
  umask 077
  mkdir -p "$PRAXIC_SLURM_ROOT"
  cd "$(mktemp -d "$cache/packages.XXXXXXXX")"
  v=25.11.2-1ubuntu2
  apt-get download "slurm-client=$v" "slurmctld=$v" "slurmd=$v" \
    "slurm-wlm-basic-plugins=$v" libb64-0d libjwt2 liblua5.1-0 libhttp-parser2.9
  for package in ./*.deb; do dpkg-deb -x "$package" "$PRAXIC_SLURM_ROOT"; done
)
python3 -B -m unittest discover -s tests -p test_local_slurm.py -v
```

The other runtime libraries, including hwloc, are already on the test host.
On a different installation, use `apt-get -s --no-install-recommends install
slurmctld slurmd` to identify additional dependencies to download and extract.
Only the integration tests require `PRAXIC_SLURM_ROOT` to be set explicitly.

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

```bash
timeout 45s python3 -B "$fixture" --session "$work/recovery" -- /bin/sh -eu <<'CLIENT'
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
slurm-job wait
CLIENT
cat "$work/recovery/started" "$work/recovery/answer"
```

Expect one job ID in `started`, the same `sluid` for `RUNNING` and `COMPLETED`,
and `recovered` in `answer`. The client reads the saved ID and checks the
cluster, job ID and name against `scontrol --json show job`. It never infers
success from an empty queue. Recover after `submit` has saved the ID.
`MinJobAge=0` keeps the job record until the session ends. The fixture
refuses a second submission even if the first was interrupted before saving
its ID.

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
