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
QOS = PREFIX + "Invalid qos specification"


class Refusal(SlurmCase):
    def setUp(self):
        super().setUp()
        self.commands("echo ok > {o}", 1)
        self.script("squeue", "")
        self.script("sacct", "")

    def test_controller_refusal_is_final_and_keeps_the_reason(self):
        for reply in (DETAIL + "\n" + MEMORY, MEMORY, PARTITION, TIME, QOS,
                      PREFIX + "Invalid wckey specification", PREFIX + "Invalid license specification",
                      PREFIX + "Invalid generic resource (gres) specification",
                      PREFIX + "Task count specification invalid", PREFIX + "Requested reservation is invalid"):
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
                for message in (str(error.exception), " ".join(report["warnings"])):
                    self.assertEqual("Revising a memory request" in message, MEMORY in reply)
                    if reply == QOS:
                        self.assertIn("--qos", message)
                        self.assertNotIn("memory", message.lower())

    def test_refusal_after_a_claim_is_not_permission_to_retry(self):
        self.script("sbatch", f"""
for script do :; done
mkdir "$(dirname "$script")/started-0"
echo "{QOS}" >&2
exit 1""")
        with self.assertRaisesRegex(Error, "worker reached"):
            self.study.submit()
        batch, = self.study.batches.active()
        self.assertIn("unconfirmed", self.study.collect(batch.name)[batch.name])

    def test_a_rejected_later_request_leaves_the_first_job_live(self):
        self.script("sbatch", f"""
if test -f {self.root}/submitted; then
    echo "{QOS}" >&2
    exit 1
fi
touch {self.root}/submitted
echo 42""")
        self.script("squeue", "echo 42 PENDING")
        with self.assertRaisesRegex(Error, "Already submitted 42") as raised:
            self.study.submit(jobs=3)
        self.assertNotIn("uncertain", str(raised.exception))
        batch, = self.study.batches.active()
        report = self.study.collect(batch.name)[batch.name]
        self.assertEqual(report["job_ids"], ["42"])
        self.assertEqual([w["lifetime"] for w in report["workers"]], ["alive", "ended", "ended"])
        self.assertIn(QOS, report["submission_error"])

    def test_transport_failure_or_conflict_keeps_the_reservation_and_reply(self):
        for reply, stdout in ((TIMEOUT, ""), (CONNECT, ""), (DETAIL, ""), (TIMEOUT + "\n" + MEMORY, ""),
                              (MEMORY, "echo 42"), (PREFIX + "Unknown error", ""),
                              (QOS, "echo 42"), (QOS + "\n" + CONNECT, ""),
                              (QOS + "\nSubmitted batch job 42", ""), (QOS + "\n  " + TIMEOUT, ""),
                              ("sbatch: info: Submitted batch job 42\n" + QOS, ""),
                              (QOS + " after accepting job", ""), (PREFIX + "Invalid job id specified", ""),
                              (PREFIX + "Invalid response specification", ""), ("Invalid qos specification", "")):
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
