"""Recorded scheduler diagnostics, with stand-ins for transport failures."""

from praxic import Error
from tests.workflow.helpers import SlurmCase

PREFIX = "sbatch: error: Batch job submission failed: "
MEMORY = PREFIX + "Memory required by task is not available"
DETAIL = (
    "sbatch: error: This job submission requests the 'gpu-v100' partition, but the requested memory "
    "per CPU (8400 MB) exceeds the available memory per CPU (5333 MB) for this partition. Either "
    "request a partition that matches the requested memory per CPU, or request at most 5333 MB "
    "memory per CPU (and when needed, increase the requested number of CPUs to increase the total memory)."
)
PARTITION = (
    "sbatch: error: This job submission specifies an invalid partition: 'nosuch'. For a list of "
    "partitions, run 'sinfo --summarize'.\n" + PREFIX + "Invalid partition name specified"
)
TIME = PREFIX + "Requested time limit is invalid (missing or exceeds some limit)"
TIMEOUT = PREFIX + "Socket timed out on send/recv operation"
CONNECT = PREFIX + "Unable to contact slurm controller (connect failure)"


class Refusal(SlurmCase):
    def setUp(self):
        super().setUp()
        self.commands("echo ok > {o}", 1)
        self.script("squeue", "")
        self.script("sacct", "")

    def test_controller_refusal_is_final_and_keeps_the_reason(self):
        for reply in (DETAIL + "\n" + MEMORY, MEMORY, PARTITION, TIME):
            with self.subTest(reply=reply):
                self.script("sbatch", f'echo "{reply}" >&2; exit 1')
                with self.assertRaises(Error) as error:
                    self.study.submit(memory=8400, jobs=2)
                self.assertIn(reply, str(error.exception))
                self.assertNotIn("uncertain", str(error.exception))
                self.assertFalse(self.study.batches.active())
                self.assertFalse(self.study.batches.unreported())
                pool, = [p.name for p in self.study.batches.history.iterdir() if p.name in str(error.exception)]
                report = self.study.collect(pool)[pool]
                self.assertIn(reply, report["submission_error"])
                self.assertEqual(report["unfinished"], ["w0"])
                self.assertEqual([w["lifetime"] for w in report["workers"]], ["ended", "ended"])
                self.assertIn("refused", report["workers"][0]["state"])
                self.assertEqual(report["workers"][1]["state"], "not submitted")
                self.assertFalse(report["succeeded"])

    def test_transport_failure_or_conflict_keeps_the_reservation_and_reply(self):
        for reply, stdout in ((TIMEOUT, ""), (CONNECT, ""), (DETAIL, ""), (TIMEOUT + "\n" + MEMORY, ""),
                              (MEMORY, "echo 42"), (PREFIX + "Unknown error", "")):
            with self.subTest(reply=reply, stdout=stdout):
                self.script("sbatch", f'{stdout}\necho "{reply}" >&2; exit 1')
                with self.assertRaisesRegex(Error, "uncertain"):
                    self.study.submit(memory=8400)
                batch, = self.study.batches.active()
                active = self.study.collect(batch.name)[batch.name]
                self.assertTrue(active["running"])
                self.assertIn("unconfirmed", active)
                ended = self.study.collect(batch.name, confirm_ended=True)[batch.name]
                self.assertIn(reply, ended["submission_error"])
                if stdout:
                    self.assertEqual(ended["sbatch_stdout"], "42\n")
