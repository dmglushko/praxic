import os
import shlex
import subprocess
import sys
import time
from pathlib import Path
from unittest import mock

from praxic.workflow import slurm
from tests.helpers import StudyCase, stranded

SOURCE = Path(__file__).resolve().parents[2]


class EngineCase(StudyCase):
    def commands(self, script, count, **resources):
        """Independent operations that differ in ``n``."""
        self.study.template("work", ["sh", "-c", script], outputs=["o"],
                            inputs=None if "{n:value}" in script else {"n": None}, resources=resources)
        for n in range(count):
            self.study.use("work", inputs={"n": n}, outputs={"o": f"o{n}"}, name=f"w{n}")

    def batch(self):
        return stranded(self.study)

    def worker(self, batch, *options):
        return subprocess.Popen(
            [sys.executable, "-m", "praxic.workflow", str(batch), *options],
            env={**os.environ, "PYTHONPATH": str(SOURCE)},
        )

    def start(self, *args):
        """Run the CLI in another process."""
        process = subprocess.Popen([sys.executable, "-m", "praxic", "--json", *args], cwd=self.root, text=True,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   env={**os.environ, "PYTHONPATH": str(SOURCE)})
        self.addCleanup(process.communicate)
        self.addCleanup(process.kill)
        return process

    def wait_for(self, condition):
        limit = time.monotonic() + 10
        while not (value := condition()):
            self.assertLess(time.monotonic(), limit)
            time.sleep(0.005)
        return value


SBATCH = """#!{python}
import pathlib, subprocess, sys
home = pathlib.Path({home!r})
number = len(list(home.glob("*.pid"))) + 1
(home / f"{{number}}.args").write_text("\\n".join(sys.argv[1:]))
job = subprocess.Popen(["sh", sys.argv[-1]], stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, start_new_session=True)
(home / f"{{number}}.pid").write_text(str(job.pid))
print(f"{{number}};cluster")
"""
SQUEUE = """#!/bin/sh
cd {home}
for f in *.pid; do
  [ -e "$f" ] || continue
  state=$(ps -o stat= -p $(cat $f)) && case $state in Z*) ;; *) echo "${{f%.pid}} RUNNING";; esac
done
true
"""
SCANCEL = """#!/bin/sh
cd {home}
for j in "$@"; do
  # The worker may have seen the cancellation marker and left since squeue.
  pid=$(cat "$j.pid") || exit 1
  kill "$pid" 2>/dev/null || [ ! -e "/proc/$pid" ] || exit 1
done
"""
SRUN = """#!/bin/sh
printf '%s\\n' "$@" > "$(dirname "$0")/srun.args"
while [ "${1#--}" != "$1" ]; do shift; done
"$@"
"""


class SlurmCase(EngineCase):
    def setUp(self):
        super().setUp()
        self.home = self.root / "slurm"
        self.home.mkdir()
        for name, text in (("sbatch", SBATCH), ("squeue", SQUEUE), ("scancel", SCANCEL),
                           ("sacct", "#!/bin/sh\n"), ("scontrol", "#!/bin/sh\necho ClusterName = cluster\n")):
            path = self.home / name
            path.write_text(text.format(home=str(self.home), python=sys.executable))
            path.chmod(0o755)
        (self.home / "srun").write_text(SRUN)
        (self.home / "srun").chmod(0o755)
        path = mock.patch.dict(os.environ, PATH=f"{self.home}:{os.environ['PATH']}")
        path.start()
        self.addCleanup(path.stop)
        slurm._cluster = None
        self.addCleanup(setattr, slurm, "_cluster", None)

    def script(self, name, body):
        """Replace a Slurm command."""
        (self.home / name).write_text("#!/bin/sh\nset -e\n" + body + "\n")
        (self.home / name).chmod(0o755)

    def finish(self, batch):
        for _ in range(2000):
            report = self.study.collect(batch)[batch]
            if not report["running"]:
                return report
            time.sleep(0.01)
        self.fail("The jobs did not end")


CPU = dict(cores=1, memory=4096, partition="cpu", extra=["--exclusive"])
GPU = dict(cores=1, memory=2048, gpus=1, minutes=5, partition="gpu", account="lab")


class MixedCase(SlurmCase):
    """A private Slurm queue whose CPU and GPU jobs each test starts by hand."""

    def setUp(self):
        super().setUp()
        self.script("sbatch", f"""
cd {self.home}
n=$(($(ls *.args 2>/dev/null | wc -l)+1))
printf '%s\\n' "$@" > "$n.args"
echo "$n PENDING" >> queue
echo "$n"
""")
        self.script("squeue", f"cat {self.home}/queue")
        env = mock.patch.dict(os.environ, CUDA_VISIBLE_DEVICES="7")
        env.start()
        self.addCleanup(env.stop)

    def script(self, name, body):
        (self.home / name).write_text("#!/bin/sh\n" + body)

    def chain(self):
        for name, parent, resources in [
            ("mesh", None, {"memory": 3000}), ("solve", "mesh", {"gpus": 1}),
            ("post", "solve", {"memory": 3000}),
        ]:
            cmd = ("cat {src:path} > {out}" if parent else "echo mesh > {out}")
            self.study.template(name, ["sh", "-c", cmd + "; echo $CUDA_VISIBLE_DEVICES >> {out}"],
                                outputs=["out"], resources=resources)
            self.study.use(name, name="do-" + name, inputs={"src": parent} if parent else {}, outputs={"out": name})

    def start(self, n, *, pause=False):
        args = (self.home / f"{n}.args").read_text().splitlines()
        command = ["sh", args[-1]]
        if pause:
            command = [sys.executable, "-c", """
import sys
from praxic.workflow import engine
publish = engine._publish
def hold(path, value, **kw):
    if path.parent.name == 'entries':
        print('leaving', flush=True)
        input()
    return publish(path, value, **kw)
engine._publish = hold
engine.main()
""", *shlex.split(Path(args[-1]).read_text().split("praxic.workflow ")[1])]
        p = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             env={**os.environ, "PYTHONPATH": str(SOURCE), "SLURM_JOB_ID": str(n)})
        self.addCleanup(p.stdin.close)
        self.addCleanup(p.stdout.close)
        self.addCleanup(p.wait, 10)
        self.addCleanup(p.kill)
        return p

    def wait_for(self, condition):
        until = time.monotonic() + 10
        while not condition():
            self.assertLess(time.monotonic(), until)
            time.sleep(0.005)

    def end(self, pool):
        (self.home / "queue").write_text("")
        # Every job needs a terminal state. Keep those accounting already gave.
        earlier = self.home / "sacct.earlier"
        if not earlier.exists():
            (self.home / "sacct").rename(earlier)
            self.script("sacct", f"""
for f in {self.home}/*.args; do
    id=${{f##*/}}
    id=${{id%.args}}
    name=$(sed -n 's/^--job-name=//p' "$f")
    {earlier} | grep "^$id|" || echo "$id|$name|COMPLETED"
done""")
            (self.home / "sacct").chmod(0o755)
        return self.study.collect(pool)[pool]
