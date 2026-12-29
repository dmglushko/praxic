"""Execution probes using private batches and real commands."""

import os
import signal

from tests.workflow.helpers import EngineCase


class Audit(EngineCase):
    def test_success_keeps_full_log_and_status(self):
        self.commands("echo hello; echo goodbye >&2; echo ok > {o}", 1)
        report = self.study.run()
        facts = self.study.show("o0")["run"]
        self.assertEqual((self.root / report["archive"] / facts["log_file"]).read_bytes(),
                         b"hello\ngoodbye\n")
        self.assertEqual(facts["returncode"], 0)

    def test_failures_have_usage_and_preserve_full_logs(self):
        self.commands("head -c 5000 /dev/zero; echo last >&2; exit 7", 1)
        report = self.study.run()
        facts = report["executions"]["w0"]
        self.assertEqual(facts["returncode"], 7)
        self.assertEqual(facts["host"], os.uname().nodename)
        self.assertGreater(facts["seconds"], 0)
        self.assertGreater(facts["max_process_rss_mib"], 0)
        self.assertEqual((self.root / report["archive"] / facts["log_file"]).stat().st_size, 5005)
        self.assertTrue(report["failed"]["w0"]["log"].endswith("last\n"))

    def test_timeout_keeps_usage(self):
        self.commands("exec sleep 30", 1, seconds=1)
        facts = self.study.run()["executions"]["w0"]
        self.assertEqual(facts["returncode"], -signal.SIGKILL)
        self.assertGreater(facts["max_process_rss_mib"], 0)
