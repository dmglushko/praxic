"""Cross-process observations of the batch lifecycle, using only temporary studies."""

from praxic import Error
from praxic.workflow import engine
from tests.workflow.helpers import SlurmCase


class Lifecycle(SlurmCase):
    def script(self, name, body):
        path = self.home / name
        path.write_text("#!/bin/sh\nset -e\n" + body + "\n")
        path.chmod(0o755)

    def test_changed_input_stays_reserved_and_an_older_poll_cannot_undo_newer_reuse(self):
        self.commands("echo {n:value} > {o}", 2)
        self.script("sbatch", "echo 11")
        self.script("squeue", "echo 11 RUNNING")
        name = self.study.submit("o0")["batch"]
        batch, = engine.batches(self.study.home)
        engine.work(batch)
        self.study.collect(name)
        self.study.value("w0.n", 1)
        with self.assertRaisesRegex(Error, "still working"):
            self.study.run("o0")
        self.study.run("o1")
        self.assertEqual(self.study.run("o0")["reused"], ["o0"])
        newer = self.study.run_of("o0")["id"]
        self.study.value("w0.n", 2)
        self.study.collect(name)
        self.assertEqual(self.study.run_of("o0")["id"], newer)
