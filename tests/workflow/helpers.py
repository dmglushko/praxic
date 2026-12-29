import os
import subprocess
import sys
import time
from pathlib import Path
from unittest import mock

from tests.helpers import StudyCase

SOURCE = Path(__file__).resolve().parents[2]


class EngineCase(StudyCase):
    def commands(self, script, count, **resources):
        """Independent operations that differ in ``n``."""
        self.study.template("work", ["sh", "-c", script], outputs=["o"],
                            inputs=None if "{n:value}" in script else {"n": None}, resources=resources)
        for n in range(count):
            self.study.use("work", inputs={"n": n}, outputs={"o": f"o{n}"}, name=f"w{n}")

    def batch(self):
        return self.study._batch(self.study._plan())

    def worker(self, batch, *options):
        return subprocess.Popen(
            [sys.executable, "-m", "praxic.workflow", str(batch), *options],
            env={**os.environ, "PYTHONPATH": str(SOURCE)},
        )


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
  state=$(ps -o stat= -p $(cat $f)) && case $state in Z*) ;; *) echo "${{f%.pid}} RUNNING";; esac
done
true
"""
SCANCEL = """#!/bin/sh
cd {home}
for j in "$@"; do kill $(cat $j.pid); done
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
                           ("sacct", "#!/bin/sh\n")):
            path = self.home / name
            path.write_text(text.format(home=str(self.home), python=sys.executable))
            path.chmod(0o755)
        (self.home / "srun").write_text(SRUN)
        (self.home / "srun").chmod(0o755)
        path = mock.patch.dict(os.environ, PATH=f"{self.home}:{os.environ['PATH']}")
        path.start()
        self.addCleanup(path.stop)

    def finish(self, batch):
        for _ in range(2000):
            report = self.study.collect(batch)[batch]
            if not report["running"]:
                return report
            time.sleep(0.01)
        self.fail("The jobs did not end")
