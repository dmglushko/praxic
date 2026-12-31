"""Try machine-adapters in disposable studies. All allocation commands run locally."""

import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
from unittest.mock import patch

from praxic import Error, open_study, text
from praxic.graph.records import VERSION
from praxic.workflow import adapter_process, engine
from tests.helpers import downgrade
from tests.workflow.helpers import SOURCE, SlurmCase

EXAMPLES = SOURCE / "examples" / "machines"

# A service which hands out a ticket but delays the worker. Tests start it by hand.
DELAYED = '''
from pathlib import Path
from praxic.workflow.machines import Machine, Queue

home = Path(__file__).parent

class Adapter(Machine):
    def command(self, name, script, size):
        return ["sh", "-c", 'echo "$1" >> "$2"; cat "$3"', "request", name,
                str(home / "calls"), str(home / "reply")]

    def poll(self, requests, *, timeout):
        queue = Queue()
        for row in (home / "listing").read_text().splitlines():
            name, job, state = row.split()
            if state == "up":
                queue.active(name, job, "warming")
            elif state == "down":
                queue.ended(name, job)
        return queue

    def cancel(self, jobs):
        (home / "stopped").write_text(" ".join(jobs))
'''


class Adapters(SlurmCase):
    def setUp(self):
        super().setUp()
        self.installed = self.root / "installed machines"
        self.installed.mkdir()
        self.receipts = self.root / "receipts"
        self.receipts.mkdir()
        self.enterContext(patch.dict(os.environ, PRAXIC_MACHINES=str(self.installed), BENCH_HOME=str(self.receipts)))
        for file in ("bench.py", "workstation.py"):
            shutil.copyfile(EXAMPLES / file, self.installed / file)
        (self.installed / "delayed.py").write_text(DELAYED)
        (self.installed / "reply").write_text("11\n")
        self.listing = self.installed / "listing"
        self.listing.touch()
        self.commands("echo result-{n:value} > {o}", 2)

    def cli(self, *args):
        process = self.start(*args)
        out, err = process.communicate(timeout=10)
        self.assertEqual(process.returncode, 0, err)
        return json.loads(out)

    def test_one_installation_two_studies_cli_preview_and_archived_run(self):
        preview = self.cli("submit", "o0", "--machine", "bench", "--dry-run")
        self.assertIn("workstation.py", text.render("submit", preview))
        request, = preview["requests"]
        self.assertIn("praxic-<POOL>", request["command"])
        self.assertEqual(self.study.batches.active(), [])
        self.assertFalse(list(self.receipts.iterdir()))
        ref = {"name": "bench", "sha256": hashlib.sha256((self.installed / "bench.py").read_bytes()).hexdigest()}
        self.assertEqual(preview["machine"], ref)
        with patch.dict(os.environ, SLURM_JOB_ID="unrelated", SLURM_JOB_PARTITION="unrelated"):
            sent = self.cli("submit", "o0", "--machine", "bench")
        self.assertEqual(sent["machine"], ref)
        self.assertRegex(sent["jobs"][0], r"^pid\.\d+\.\d+$")
        report = self.finish(sent["pool"])
        self.assertTrue(report["succeeded"])
        self.assertEqual(report["machine"], ref)
        run = self.study.show("o0")["run"]
        self.assertEqual(run["machine"], ref)
        self.assertNotIn("job_id", run)
        self.assertNotIn("partition", run)
        self.assertEqual(report["job_ids"][run["slot"]], sent["jobs"][0])
        self.assertEqual(run["pool"], sent["pool"])
        self.assertEqual(self.study.read("o0"), b"result-0\n")
        self.assertFalse(self.study.run("o0")["ran"])
        with open_study(self.root / "other study", create=True) as other:
            other.template("make", "touch {out}", outputs=["out"])
            other.use("make", name="first")
            pool = other.submit("first.out", machine="bench")["pool"]
            self.wait_for(lambda: other.collect(pool)[pool]["succeeded"])
            self.assertEqual(other.read("first.out"), b"")
        (self.installed / "bench.py").unlink()
        self.assertEqual(self.cli("collect", sent["pool"])[sent["pool"]], report)
        self.assertFalse((self.home / "1.args").exists())

    def test_add_and_cancel_preserve_finished_results_on_the_workstation(self):
        s = self.study
        pool = s.submit("o0", machine="bench", idle_seconds=30)["pool"]
        added = s.add(pool, "o1")["batch"]
        self.wait_for(lambda: s.collect(pool)[pool]["additions"][added]["ran"])
        with self.assertRaisesRegex(Error, "active"):
            s.collect(pool, confirm_ended=True)
        s.cancel(pool)
        report = self.finish(pool)
        self.assertTrue(report["cancelled"])
        self.assertTrue(report["succeeded"])
        self.assertEqual(s.read("o1"), b"result-1\n")
        self.assertEqual(s.show("o1")["run"]["machine"], report["machine"])
        self.assertEqual(s.collect(added)[added]["machine"], report["machine"])

    def test_stop_a_running_command_and_keep_its_finished_input(self):
        started, gate = self.root / "started", self.root / "gate"
        os.mkfifo(gate)
        s = self.study
        s.template("slow", ["sh", "-c", f"cat {{x:path}} > {{out}}; touch {started}; read x < {gate}"],
                   outputs=["out"])
        s.use("slow", name="slow-copy", inputs={"x": "o0"})
        pool = s.submit("slow-copy.out", machine="bench")["pool"]
        self.wait_for(started.exists)
        s.cancel(pool)
        report = self.finish(pool)
        self.assertEqual(report["unfinished"], ["slow-copy"])
        self.assertFalse(report["succeeded"])
        self.assertEqual(s.read("o0"), b"result-0\n")
        self.assertIn(f"logs/worker-praxic-{pool}", report["worker_logs"])

    def test_lost_reply_is_recovered_by_name_even_after_the_worker_finished(self):
        with (self.installed / "bench.py").open("a") as source:
            source.write('''
    def submit(self, command):
        super().submit(command)
        raise TimeoutError("lost reply")
''')
        with self.assertRaisesRegex(Error, "lost reply.*uncertain"):
            self.study.submit("o0", machine="bench")
        batch, = self.study.batches.active()
        self.wait_for(lambda: (batch / "results/0").exists())
        with open_study(self.root) as client:
            report = self.wait_for(lambda: self._ended(client, batch.name))
            self.assertTrue(report["succeeded"])
            self.assertRegex(report["submission_error"], r"bench\.py:\d+: TimeoutError: lost reply$")
            self.assertEqual(report["job_ids"], [(self.receipts / f"praxic-{batch.name}").read_text()])
            self.assertEqual(client.read("o0"), b"result-0\n")
            self.assertFalse(client.submit("o0", machine="bench")["jobs"])
        self.assertEqual(len(list(self.receipts.iterdir())), 1)

    @staticmethod
    def _ended(study, pool):
        report = study.collect(pool)[pool]
        return not report["running"] and report

    def test_false_end_loses_the_race_for_an_unused_slot(self):
        (self.installed / "delayed.py").write_text(DELAYED + '''
    def submit(self, command):
        return "12" if command[4].endswith("-2") else "11"
''')
        s = self.study
        pool = s.submit("o0", machine="delayed", jobs=2)["pool"]
        batch = s.batches.path(pool)
        self.listing.write_text(f"praxic-{pool} 11 down\npraxic-{pool}-2 12 up\n")
        report = s.collect(pool)[pool]
        self.assertTrue(report["running"])
        self.assertEqual(report["workers"][0]["lifetime"], "ended")
        self.assertEqual(json.loads((batch / "started-0").read_bytes()), {"closed": True})
        self.assertNotEqual(subprocess.run([batch / "job.sh"], timeout=10).returncode, 0)
        self.assertFalse(any((batch / "workers").iterdir()))
        subprocess.run([batch / "job-1.sh"], check=True, timeout=10)
        self.listing.write_text("")
        self.assertTrue(s.collect(pool)[pool]["succeeded"])
        self.assertEqual(s.read("o0"), b"result-0\n")

    def test_empty_listing_and_fresh_remote_heartbeat_hold_work(self):
        s = self.study
        pool = s.submit("o0", machine="delayed")["pool"]
        batch = s.batches.path(pool)
        self.assertTrue(s.collect(pool)[pool]["running"])
        self.assertFalse((batch / "started-0").exists())
        with self.assertRaisesRegex(Error, "unknown"):
            s.submit("o0", machine="delayed")
        self.assertEqual((self.installed / "calls").read_text(), f"praxic-{pool}\n")
        self.listing.write_text(f"praxic-{pool} 11 down\n")
        beat = batch / "workers" / "remote"
        (batch / "started-0").mkdir()
        engine.save(beat, dict(id="remote", host="elsewhere", slot=0, beat=1))
        report = s.collect(pool)[pool]
        self.assertTrue(report["running"])
        self.assertIn("heartbeat", str(report["warnings"]))
        with self.assertRaisesRegex(Error, "active work"):
            s.collect(pool, confirm_ended=True)
        os.utime(beat, (0, 0))
        report = s.collect(pool)[pool]
        self.assertFalse(report["running"])
        self.assertIn("no verified worker exit", str(report["warnings"]))
        self.assertEqual(report, s.collect(pool)[pool])

    def test_add_delivers_an_unread_exit_warning_only_for_new_operations(self):
        s = self.study
        self.script("sbatch", "echo 52")
        self.script("squeue", "echo 52 RUNNING")
        destination = s.submit("o1")["pool"]
        pool = s.submit("o0", machine="delayed")["pool"]
        batch = s.batches.path(pool)
        (batch / "started-0").mkdir()
        beat = batch / "workers" / "remote"
        engine.save(beat, dict(id="remote", host="elsewhere", slot=0, beat=3))
        os.utime(beat, (0, 0))
        self.listing.write_text(f"praxic-{pool} 11 down")
        with patch.object(s.batches, "defer", True):
            s.collect(pool)
        self.assertEqual(s.add(destination, "o1")["state"], "already queued")
        self.assertEqual(s.batches.unreported(), [pool])
        with self.assertRaisesRegex(Error, "no verified worker exit.*w0.*No new work started"):
            s.add(destination, "o0")
        self.assertFalse(s.batches.unreported())
        self.assertEqual(s.add(destination, "o0")["state"], "added")

    def test_adapter_error_includes_the_file_line_and_exception_type(self):
        source = DELAYED.replace("queue = Queue()", "raise ValueError('bad format')")
        (self.installed / "bad.py").write_text(source)
        pool = self.study.submit("o0", machine="bad")["pool"]
        line = source[:source.index("raise ValueError")].count("\n") + 1
        with self.assertRaises(Error) as caught:
            self.study.collect(pool)
        self.assertIn(f"bad.py:{line}", str(caught.exception))
        self.assertIn("ValueError: bad format", str(caught.exception))

    def test_library_errors_point_to_the_adapter_and_praxic_errors_stay_plain(self):
        path = self.installed / "bad.py"
        source = "import json\nfrom praxic import Error\n" + DELAYED.replace("queue = Queue()", "self.read()") + '''
    def read(self):
        if not (home / "listing").exists():
            raise Error("No listing")
        json.loads("broken")
'''
        path.write_text(source)
        pool = self.study.submit("o0", machine="bad")["pool"]
        line = source[:source.index("json.loads")].count("\n") + 1
        with self.assertRaises(Error) as caught:
            self.study.collect(pool)
        self.assertIn(f"{path}:{line}: JSONDecodeError", str(caught.exception))
        self.listing.unlink()
        with self.assertRaisesRegex(Error, "Cannot check bad jobs: No listing"):
            self.study.collect(pool)

    def test_slow_option_checks_can_finish_and_a_timeout_never_reports_an_invalid_option(self):
        slow = self.installed / "slow.py"
        slow.write_text(DELAYED + """
    def check_options(self, options):
        import time
        with (home / "checked").open("a") as out:
            out.write("checked")
        time.sleep(2.2)  # Simulate loading the site configuration on a busy shared filesystem.
        super().check_options(options)
""")
        report = self.study.submit("o0", machine="slow", workers=[{}, {}], dry_run=True)
        self.assertEqual(len(report["requests"]), 2)
        self.assertEqual((self.installed / "checked").read_text(), "checked")
        with patch.object(adapter_process, "_TIMEOUT", 0.1), self.assertRaises(Error) as caught:
            self.study.submit("o0", machine="slow")
        self.assertNotIn("Invalid machine option", str(caught.exception))
        self.assertRegex(str(caught.exception), "slow check_options timed out.*did not answer.*No jobs.*--dry-run")
        self.assertFalse((self.installed / "calls").exists())
        self.assertFalse(self.study.batches.active())

    def test_a_process_exiting_during_timeout_cleanup_preserves_the_error(self):
        client = adapter_process.Client(self.installed / "delayed.py", {"name": "delayed"})
        with patch.object(subprocess, "Popen") as start, patch.object(os, "killpg", side_effect=ProcessLookupError):
            process = start.return_value.__enter__.return_value
            process.communicate.side_effect = subprocess.TimeoutExpired("observe", 1)
            with self.assertRaisesRegex(Error, "delayed observe timed out"):
                client.call("observe")

    def test_automatic_retry_delivers_the_doubt_before_acknowledging_the_operation(self):
        s = self.study
        pool = s.submit(machine="delayed")["pool"]
        batch = s.batches.path(pool)
        (batch / "started-0").mkdir()
        beat = batch / "workers" / "remote"
        engine.save(beat, dict(id="remote", host="elsewhere", slot=0, beat=3))
        os.utime(beat, (0, 0))
        self.listing.write_text(f"praxic-{pool} 11 down")
        # Simulate the client disappearing between collection and printing its error.
        with patch.object(s.batches, "defer", True), self.assertRaises(Error) as first:
            s.run("o0")
        self.assertIn("no verified worker exit", str(first.exception))
        self.assertEqual(s.batches.unreported(), [pool])
        for command, target, operation, other in (("submit", "o0", "w0", "w1"), ("run", "o1", "w1", "w0")):
            process = self.start(command, target)
            _, error = process.communicate(timeout=10)
            self.assertEqual(process.returncode, 2)
            message = json.loads(error)["error"]
            for phrase in (pool, operation, "delayed job 11", "no verified worker exit", "before retrying"):
                self.assertIn(phrase, message)
            self.assertNotIn(other, message)
            self.assertIsNone(s.run_of(target))
        self.assertFalse(s.batches.unreported())
        self.assertEqual((self.installed / "calls").read_text(), f"praxic-{pool}\n")

    def test_add_and_cancel_cannot_remember_an_end_and_leave_the_slot_open(self):
        s = self.study
        self.script("sbatch", "echo 48")
        self.script("squeue", "echo 48 FAILED")
        for action in ("add", "cancel"):
            with self.subTest(action=action):
                pool = s.submit("o0")["pool"]
                if action == "add":
                    with self.assertRaisesRegex(Error, "No live"):
                        s.add(pool, "o1")
                else:
                    s.cancel(pool)
                batch = s.batches.path(pool)
                self.assertTrue(engine.start_prevented(batch, 0))
                self.assertNotEqual(subprocess.run([batch / "job.sh"], timeout=10).returncode, 0)
                final = s.collect(pool)[pool]
                self.assertEqual(final["job_outcomes"], {"48": "FAILED"})
                self.assertNotIn("before all results", final["stopped"])
                self.assertIsNone(s.run_of("o0"))

    def test_crash_after_closing_a_slot_survives_an_active_or_unreachable_queue(self):
        s = self.study
        self.script("sbatch", "echo 48")
        pool = s.submit("o0")["pool"]
        batch = s.batches.path(pool)
        self.assertTrue(engine.prevent_start(batch, 0))  # crash before saving the outcome
        self.script("squeue", "echo 48 PENDING")
        with self.assertRaisesRegex(Error, "No live"):
            s.add(pool, "o1")
        self.assertEqual(s.status()["pools"][pool]["workers"][0]["lifetime"], "ended")
        self.script("squeue", "exit 1")
        report = s.collect(pool)[pool]
        self.assertFalse(report["running"])
        self.assertEqual(report["unfinished"], ["w0"])
        self.assertNotIn("job_outcomes", report)

    def test_stale_lookup_cannot_close_a_worker_that_just_won_the_start(self):
        s = self.study
        self.script("sbatch", "echo 48")
        pool = s.submit("o0")["pool"]
        batch = s.batches.path(pool)
        marker = batch / "started-0"
        marker.mkdir()
        self.script("squeue", "echo 48 CANCELLED")
        with patch.object(os.path, "samefile", side_effect=FileNotFoundError("stale lookup")):
            self.assertTrue(s.collect(pool)[pool]["running"])
        self.assertFalse(s.batches.state.active()[pool].outcomes)
        with self.assertRaisesRegex(Error, "claimed started-0"):
            s.collect(pool, confirm_ended=True)
        os.utime(marker, (0, 0))
        self.assertFalse(s.collect(pool, confirm_ended=True)[pool]["running"])

    def test_confirmed_accounting_recovers_the_ticket_without_a_terminal_state(self):
        self.script("sbatch", "exit 1")
        self.script("squeue", "")
        with self.assertRaisesRegex(Error, "uncertain"):
            self.study.submit("o0")
        batch, = self.study.batches.active()
        self.script("sacct", f"echo '48|praxic-{batch.name}|RUNNING'")
        report = self.study.collect(batch.name, confirm_ended=True)[batch.name]
        self.assertEqual(report["job_ids"], ["48"])
        self.assertNotIn("job_outcomes", report)
        self.assertEqual(report["workers"][0]["state"], "confirmed ended")

    def test_spooled_script_can_start_before_the_pool_directory_is_visible(self):
        self.script("sbatch", "echo 48")
        self.script("squeue", "")
        hidden = self.root / "hidden"
        # Restore the directory when the script reaches the interpreter.
        self.script("restore", f'mv {hidden} "$4"\nexec {sys.executable} "$@"')
        pool = self.study.submit("o0", python=str(self.home / "restore"))["pool"]
        batch = self.study.batches.path(pool)
        script = shutil.copy(batch / "job.sh", self.home)
        batch.rename(hidden)
        subprocess.run([script], timeout=10, check=True)
        self.assertTrue(self.study.collect(pool)[pool]["succeeded"])
        self.assertEqual(self.study.read("o0"), b"result-0\n")

    def test_cancel_passes_the_expected_name_and_can_import_a_neighbour(self):
        (self.installed / "save_request.py").write_text("""
import json

def save(home, jobs):
    (home / "stopped").write_text(json.dumps(jobs))
""")
        (self.installed / "delayed.py").write_text("from save_request import save\n" + DELAYED + '''
    def cancel(self, jobs):
        save(home, jobs)
''')
        pool = self.study.submit("o0", machine="delayed")["pool"]
        self.assertIn("Asked workers to stop through the study folder", str(self.study.cancel(pool)["warnings"]))
        self.listing.write_text(f"praxic-{pool} 11 up")
        self.study.cancel(pool)
        self.assertEqual(json.loads((self.installed / "stopped").read_text()), {"11": f"praxic-{pool}"})

    def test_installed_slurm_remote_supplier_and_queued_cancellation(self):
        (self.installed / "site.py").write_text("from praxic.workflow.delftblue import Adapter\n")
        self.script("sbatch", f"echo x >> {self.home}/jobs; wc -l < {self.home}/jobs")
        self.script("squeue", "echo 2 RUNNING")
        self.script("sacct", "")
        # Simulate another host and a lost final sign-off, running the real worker.
        node = self.home / "compute-node"
        node.write_text(f"""#!{sys.executable}
import os, sys
from praxic.workflow import engine
assert os.environ["PRAXIC_MACHINES"] == {str(self.installed)!r}
engine.platform.node = lambda: "compute-node"
beat = engine.Worker._beat
engine.Worker._beat = lambda w, n, **kw: None if kw.get("left") else beat(w, n, **kw)
sys.argv = sys.argv[3:]
engine.main()
""")
        node.chmod(0o700)
        s = self.study
        pool = s.submit("o0", machine="site", workers=[{"python": str(node)}, {"gpus": 1}])["pool"]
        batch = s.batches.path(pool)
        subprocess.run([batch / "job.sh"], env={}, check=True, timeout=10)
        beat, = (batch / "workers").iterdir()
        remote = json.loads(beat.read_bytes())
        self.assertEqual(remote["host"], "compute-node")
        os.utime(beat, (0, 0))
        with patch.dict(os.environ, CUDA_VISIBLE_DEVICES="0"):
            gpu = engine.Worker(batch, slot=1, cores=1, gpus=1)
        gpu.crew.beats[remote["id"]] = remote["beat"], -engine.LEASE
        gpu.crew.next_query = gpu.crew.next_look = 0
        self.assertEqual(len(gpu._suppliers()), 2)
        self.script("sacct", f"echo '1|praxic-{pool}|OUT_OF_MEMORY'")
        gpu.crew.next_query = gpu.crew.next_look = 0
        self.assertEqual(gpu._suppliers(), [gpu.capacity])
        self.assertTrue(s.collect(pool)[pool]["running"])
        self.assertIn("OUT_OF_MEMORY", str(s.status()["warnings"]))
        self.assertEqual(s.read("o0"), b"result-0\n")
        self.assertEqual(s.show("o0")["run"]["host"], "compute-node")
        self.script("squeue", "echo 2 CANCELLED")
        self.script("sacct", "")
        report = s.collect(pool)[pool]
        self.assertFalse(report["running"])
        self.assertEqual(report["job_outcomes"], {"1": "OUT_OF_MEMORY", "2": "CANCELLED"})
        self.assertIn("OUT_OF_MEMORY", str(report["warnings"]))
        self.assertTrue((self.root / report["archive"] / "started-1").is_file())

    def test_duplicate_ticket_is_neither_accepted_nor_recovered_nor_cancelled(self):
        s = self.study
        first = s.submit("o0", machine="delayed")["pool"]
        with self.assertRaisesRegex(Error, "Duplicate job ID 11.*uncertain"):
            s.submit("o1", machine="delayed")
        second, = [b.name for b in s.batches.active() if b.name != first]
        for label in (first, second):
            self.listing.write_text(f"praxic-{label} 11 up")
            self.assertEqual(s.collect(second)[second]["job_ids"], [])
            self.assertIn("unknown", str(s.cancel(second)["warnings"]))
            self.assertFalse((self.installed / "stopped").exists())
        # The service even contradicts a ticket already saved by the client.
        self.assertIn("conflicting ownership", str(s.cancel(first)["warnings"]))
        self.assertFalse((self.installed / "stopped").exists())
        self.listing.write_text(f"praxic-{first} 11 up")
        s.cancel(first)
        self.assertEqual((self.installed / "stopped").read_text(), "11")

    def test_accounting_cannot_cancel_another_praxic_request(self):
        self.script("sbatch", "echo 48")
        self.script("squeue", "")
        self.script("sacct", "echo '48|praxic-other|RUNNING'")
        self.script("scancel", f'touch {self.home}/stopped')
        pool = self.study.submit("o0")["pool"]
        self.assertIn("conflicting ownership", str(self.study.cancel(pool)["warnings"]))
        self.assertFalse((self.home / "stopped").exists())

    def test_an_installed_machine_remembers_name_conflicts_across_outages(self):
        source = DELAYED.replace("queue = Queue()", """queue = Queue()
        queue.cancel_by_receipt = True
        if not (home / "listing").exists():
            queue.error = "offline"
            return queue""")
        (self.installed / "site.py").write_text(source)
        pool = self.study.submit("o0", machine="site")["pool"]
        self.listing.write_text("other 11 up")
        self.assertIn("conflicting ownership", str(self.study.collect(pool)[pool]["warnings"]))
        self.listing.unlink()
        with self.assertRaisesRegex(Error, "offline.*conflicting ownership"):
            self.study.cancel(pool)
        self.assertFalse((self.installed / "stopped").exists())

    def test_an_installed_machine_accepts_worker_signoff_after_a_rename(self):
        pool = self.study.submit("o0", machine="delayed")["pool"]
        engine.work(self.study.batches.path(pool), slot=0, cores=1)
        self.listing.write_text("other 11 up")
        report = self.study.collect(pool)[pool]
        self.assertTrue(report["succeeded"])
        self.assertNotIn("job_outcomes", report)
        self.assertEqual(self.study.read("o0"), b"result-0\n")

    def test_installed_slurm_reports_a_renamed_job_and_preserves_the_reservation(self):
        (self.installed / "site.py").write_text("from praxic.workflow.delftblue import Adapter\n")
        self.script("sbatch", "echo 48")
        self.script("scancel", f'touch {self.home}/stopped')
        pool = self.study.submit("o0", machine="site")["pool"]
        self.script("squeue", "echo 48 RUNNING renamed")
        self.assertIn("another job", str(self.study.cancel(pool)["warnings"]))
        self.script("squeue", "")
        self.script("sacct", "echo '48|renamed|COMPLETED'")
        report = self.study.collect(pool)[pool]
        self.assertTrue(report["running"])
        self.assertIn("renamed", str(report["warnings"]))
        self.assertFalse((self.home / "stopped").exists())

    def test_installed_slurm_recovers_from_accounting_and_vetoes_a_live_job(self):
        (self.installed / "site.py").write_text("from praxic.workflow.delftblue import Adapter\n")
        self.script("sbatch", "exit 1")
        with self.assertRaisesRegex(Error, "uncertain"):
            self.study.submit("o0", machine="site")
        batch, = self.study.batches.active()
        self.script("squeue", "exit 1")
        self.script("sacct", f"echo '91|praxic-{batch.name}|RUNNING'")
        with self.assertRaisesRegex(Error, "still has active jobs: 91"):
            self.study.collect(batch.name, confirm_ended=True)
        self.script("squeue", "")
        self.script("sacct", f"echo '91|praxic-{batch.name}|CANCELLED'")
        report = self.study.collect(batch.name)[batch.name]
        self.assertEqual(report["job_ids"], ["91"])
        self.assertFalse(report["running"])

    def test_cancel_slurm_with_only_a_unique_name(self):
        self.script("sbatch", "echo 48")
        s = self.study
        pool = s.submit("o0")["pool"]
        s.batches.state.update(pool, jobs=None)
        self.script("squeue", f"echo 48 RUNNING praxic-{pool}")
        self.script("scancel", f'echo "$@" > {self.home}/stopped')
        s.cancel(pool)
        self.assertEqual((self.home / "stopped").read_text(), "48\n")

    def test_noisy_and_exiting_adapter_cannot_break_json_or_cancel(self):
        source = 'print("notice")\n' + DELAYED.replace("queue = Queue()", "raise SystemExit(9)")
        (self.installed / "bad.py").write_text(source)
        pool = self.cli("submit", "o0", "--machine", "bad")["pool"]
        process = self.start("cancel", pool)
        out, err = process.communicate(timeout=10)
        self.assertEqual(process.returncode, 2)
        self.assertEqual(out, "")
        self.assertIn("SystemExit", json.loads(err)["error"])
        self.assertTrue((self.study.batches.path(pool) / "cancel").exists())
        self.assertTrue(self.study.run("o1")["succeeded"])

    def test_stuck_poll_sees_stop_file_first_and_cannot_hold_study_lock(self):
        source = DELAYED.replace("queue = Queue()", """
        (home / "polling").touch()
        import signal
        signal.pause()""")
        (self.installed / "bad.py").write_text(source)
        pool = self.study.submit("o0", machine="bad")["pool"]
        process = self.start("cancel", pool)
        self.wait_for((self.installed / "polling").exists)
        self.assertTrue((self.study.batches.path(pool) / "cancel").exists())
        self.assertTrue(self.study.run("o1")["succeeded"])
        _, err = process.communicate(timeout=10)
        self.assertIn("timed out", json.loads(err)["error"])

    def test_failed_adapter_does_not_prevent_collecting_another_machine(self):
        s = self.study
        damaged = s.submit("o0", machine="delayed")["pool"]
        self.script("sbatch", 'for last do :; done; sh "$last"; echo 11')
        self.script("squeue", "echo 11 COMPLETED")
        good = s.submit("o1")["pool"]
        (self.installed / "delayed.py").unlink()
        with self.assertRaisesRegex(Error, damaged):
            s.collect()
        self.assertEqual(s.read("o1"), b"result-1\n")
        self.assertEqual(s.batches.active(), [s.batches.path(damaged)])
        self.assertTrue(s.collect(good)[good]["succeeded"])
        self.assertIsNone(s.run_of("o0"))

    def test_worker_boot_failure_has_a_log_with_no_adapter_help(self):
        pool = self.study.submit("o0", machine="delayed", python="/no-such-python")["pool"]
        script = self.study.batches.path(pool) / "job.sh"
        self.assertTrue(os.access(script, os.X_OK))
        self.assertNotEqual(subprocess.run([script], env={}, timeout=10).returncode, 0)
        self.listing.write_text(f"praxic-{pool} 11 down")
        report = self.study.collect(pool)[pool]
        log, = report["worker_logs"]
        self.assertIn("/no-such-python", (self.root / report["archive"] / log).read_text())

    def test_gpu_reuse_compares_machine_and_observed_partition(self):
        self.commands("echo ok > {o}", 1, gpus=1)
        (self.installed / "gpu.py").write_text(DELAYED.replace("script, size)", "script, size, partition)"))
        s = self.study
        with patch.dict(os.environ, SLURM_JOB_PARTITION="same", CUDA_VISIBLE_DEVICES="0"):
            self.finish(s.submit("o0", partition="same")["pool"])
        options = dict(machine="gpu", partition="same")
        warning, = s.submit("o0", **options)["warnings"]
        preview = s.submit("o0", **options, dry_run=True)
        self.assertEqual(preview["warnings"], [warning])
        self.assertIn(warning, text.render("submit", preview))
        s.use("work", inputs={"n": 0}, outputs={"o": "alias"}, name="other")
        preview = s.submit("alias", **options, dry_run=True)
        self.assertIn("alias", str(preview["warnings"]))
        self.assertIsNone(s.run_of("alias"))
        for phrase in ("slurm", "gpu", "o0"):
            self.assertIn(phrase, warning)
        pool = s.submit("o0", **options, fresh=True)["pool"]
        script = s.batches.path(pool) / "job.sh"
        subprocess.run([script], check=True, timeout=10,
                       env={"CUDA_VISIBLE_DEVICES": "0", "PRAXIC_JOB_PARTITION": "same"})
        self.assertTrue(s.collect(pool)[pool]["succeeded"])
        self.assertEqual(s.show("o0")["run"]["partition"], "same")
        self.assertNotIn("warnings", s.submit("o0", **options))
        self.assertIn("gpu", str(s.submit("o0", partition="same")["warnings"]))
        with self.assertRaisesRegex(Error, "unexpected keyword") as refusal:
            s.submit("o0", machine="delayed", partition="invalid")
        self.assertNotIn("inspect.py", str(refusal.exception))

    def test_structured_preview_opaque_ticket_and_dataclass(self):
        source = '''from __future__ import annotations
from dataclasses import dataclass

@dataclass
class Job:
    label: str
''' + DELAYED + '''
    preview_key = "qsub"

    def command(self, name, script, size):
        return dict(label=Job(name).label, executable=str(script))

    def submit(self, request):
        (home / "label").write_text(request["label"])
        return "123[4].server"
'''
        (self.installed / "api.py").write_text(source)
        preview = self.study.submit("o0", machine="api", dry_run=True)
        self.assertIn("praxic-<POOL>", text.render("submit", preview))
        self.assertFalse((self.installed / "label").exists())
        sent = self.study.submit("o0", machine="api")
        self.assertEqual(sent["jobs"], ["123[4].server"])
        label = (self.installed / "label").read_text()
        self.listing.write_text(f"{label} 123[4].server up")
        self.study.cancel(sent["pool"])
        self.assertEqual((self.installed / "stopped").read_text(), "123[4].server")

    def test_ambiguous_receipt_and_matching_names_cannot_cause_a_retry(self):
        (self.installed / "reply").write_text("a\nb\n")
        with self.assertRaisesRegex(Error, "uncertain"):
            self.study.submit("o0", machine="delayed", jobs=2)
        batch, = self.study.batches.active()
        label = f"praxic-{batch.name}"
        for listing in ("", "other a up", f"{label} a up\n{label} b down", f"{label} a up\nother a up"):
            self.listing.write_text(listing)
            active = self.study.collect(batch.name)[batch.name]
            self.assertEqual(active["submission_stdout"], "a\nb\n")
            self.assertEqual(active["job_ids"], [])
            self.assertEqual(active["unconfirmed"], label)
            self.assertEqual(active["workers"][1]["state"], "not submitted")
            with self.assertRaisesRegex(Error, "uncertain"):
                self.study.submit("o0", machine="delayed")
        self.assertEqual((self.installed / "calls").read_text(), label + "\n")
        self.listing.write_text(f"{label} a up\n{label} b up")
        self.assertIn("unknown", str(self.study.cancel(batch.name)["warnings"]))
        self.assertFalse((self.installed / "stopped").exists())
        with self.assertRaisesRegex(Error, "active jobs"):
            self.study.collect(batch.name, confirm_ended=True)
        self.listing.write_text(f"{label} a up")
        self.assertEqual(self.study.collect()[batch.name]["job_ids"], ["a"])
        self.study.cancel(batch.name)
        self.assertEqual((self.installed / "stopped").read_text(), "a")
        self.listing.write_text(f"{label} a down")
        final = self.study.collect(batch.name)[batch.name]
        self.assertFalse(final["running"])
        self.assertEqual(final["unfinished"], ["w0"])

    def test_machine_change_is_detected_before_loading_code_even_for_cancellation(self):
        s = self.study
        pool = s.submit("o0", machine="delayed")["pool"]
        source = self.installed / "delayed.py"
        source.write_text("raise RuntimeError('wrong code ran')")
        with open_study(self.root) as client:
            self.assertEqual(client.status()["pools"][pool]["machine"]["name"], "delayed")
            for action in (client.collect, client.cancel):
                with self.assertRaisesRegex(Error, "Machine delayed changed"):
                    action(pool)
            self.assertTrue((s.batches.path(pool) / "cancel").exists())
            source.unlink()
            with self.assertRaisesRegex(Error, "Cannot load machine"):
                client.collect(pool)
            self.assertTrue(client.run("o1")["succeeded"])
            source.write_text(DELAYED)
            self.listing.write_text(f"praxic-{pool} 11 up")
            client.cancel(pool)
            self.assertEqual((self.installed / "stopped").read_text(), "11")

    def test_ticket_and_cancellation_are_scoped_to_the_machine_even_if_files_are_missing(self):
        s = self.study
        self.script("sbatch", "echo 11")
        self.script("squeue", "echo 11 COMPLETED")
        self.script("scancel", "exit 9")
        one = s.submit("o0", machine="delayed")["pool"]
        two = s.submit("o1")["pool"]
        self.listing.write_text(f"praxic-{one} 11 up")
        reports = s.collect()
        self.assertEqual(reports[one]["jobs"], {"11": "warming"})
        self.assertFalse(reports[two]["running"])
        s.batches.path(one).rename(self.root / "hidden")
        with self.assertRaisesRegex(Error, "active jobs"):
            s.collect(one, confirm_ended=True)
        s.cancel(one)
        self.assertEqual((self.installed / "stopped").read_text(), "11")

    def test_installed_and_builtin_slurm_agree_on_refusals_and_conflicting_replies(self):
        (self.installed / "site.py").write_text("from praxic.workflow.delftblue import Adapter\n")
        self.script("sbatch", "echo 'sbatch: error: No such partition' >&2; exit 1")
        self.script("squeue", "")
        with self.assertRaisesRegex(Error, "No such partition.*See praxic collect"):
            self.study.submit("o0", machine="site")
        self.assertFalse(self.study.batches.active())
        self.script("sbatch", "echo 42; echo 'sbatch: error: No such partition' >&2; exit 1")
        with self.assertRaisesRegex(Error, "No such partition.*uncertain"):
            self.study.submit("o0", machine="site")
        batch, = self.study.batches.active()
        self.assertTrue(self.study.collect()[batch.name]["running"])
        with self.assertRaisesRegex(Error, "uncertain"):
            self.study.run("o0")
        self.script("squeue", f"echo 42 PENDING praxic-{batch.name}")
        self.assertEqual(self.study.collect()[batch.name]["job_ids"], ["42"])

    def test_a_bad_poll_holds_work_until_independent_confirmation(self):
        s = self.study
        pool = s.submit("o0", machine="delayed")["pool"]
        self.listing.write_text("garbage")
        with self.assertRaisesRegex(Error, "Cannot check delayed jobs"):
            s.collect(pool)
        with self.assertRaisesRegex(Error, "Cannot check delayed jobs"):
            s.run("o0")
        self.assertTrue(s.run("o1")["succeeded"])
        final = s.collect(pool, confirm_ended=True)[pool]
        self.assertIn("could not be checked", str(final["warnings"]))
        self.assertFalse(final["succeeded"])
        self.assertEqual(s.run("o0")["ran"], ["w0"])

    def test_check_every_worker_before_starting_any(self):
        for options in (dict(workers=[{}, {"gpus": 1}]), dict(nodes=2), dict(unknown=3)):
            with self.subTest(options=options), self.assertRaises(Error):
                self.study.submit(machine="bench", **options)
        with self.assertRaisesRegex(Error, "Invalid machine name"):
            self.study.submit(machine="../bench")
        self.assertFalse(list(self.receipts.iterdir()))
        self.assertFalse(self.study.batches.active())

    def test_slurm_site_can_change_only_the_allocation_policy(self):
        (self.installed / "lab.py").write_text('''
from praxic.workflow.slurm import Slurm

class Adapter(Slurm):
    def resources(self, size, extra):
        return [*super().resources(size, extra), "--exclusive"]
''')
        shutil.copyfile(SOURCE / "praxic/workflow/delftblue.py", self.installed / "delft.py")
        for target, machine, flag in (("o0", "lab", "--mem=301M"), ("o1", "delft", "--mem-per-cpu=151M")):
            preview = self.study.submit(target, machine=machine, memory=301, cores=2, dry_run=True)
            sent = self.study.submit(target, machine=machine, memory=301, cores=2)
            args = (self.home / f"{sent['jobs'][0]}.args").read_text().splitlines()
            self.assertIn(flag, args)
            self.assertIn("--exclusive" if machine == "lab" else "--ntasks=1", args)
            self.assertEqual(["sbatch", *args], [arg.replace("<POOL>", sent["pool"])
                                                 for arg in preview["requests"][0]["sbatch"]])
            self.assertTrue(self.finish(sent["pool"])["succeeded"])

    def test_existing_study_keeps_runs_and_refuses_to_change_with_an_old_pool(self):
        s = self.study
        s.run("o0")
        pool = s.submit("o1", machine="delayed")["pool"]
        downgrade(s, 11)
        with self.assertRaisesRegex(Error, "version that submitted"):
            s.value("unused", 1)
        self.assertEqual(s.records.version, 11)
        self.assertEqual(s.read("o0"), b"result-0\n")
        with sqlite3.connect(s.home / "study.db") as db:
            db.execute("DELETE FROM pool WHERE name = ?", (pool,))
        db.close()
        s.value("unused", 1)
        self.assertEqual(s.records.version, VERSION)
        self.assertEqual(s.read("o0"), b"result-0\n")
