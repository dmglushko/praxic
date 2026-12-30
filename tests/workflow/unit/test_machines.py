"""Try machine-adapters in disposable studies. All allocation commands run locally."""

import hashlib
import json
import os
import shutil
import subprocess
from unittest.mock import patch

from praxic import Error, open_study, text
from praxic.graph.records import VERSION
from praxic.workflow import engine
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
            self.assertEqual(report["submission_error"], "lost reply")
            self.assertEqual(report["job_ids"], [(self.receipts / f"praxic-{batch.name}").read_text()])
            self.assertEqual(client.read("o0"), b"result-0\n")
            self.assertFalse(client.submit("o0", machine="bench")["jobs"])
        self.assertEqual(len(list(self.receipts.iterdir())), 1)

    @staticmethod
    def _ended(study, pool):
        report = study.collect(pool)[pool]
        return not report["running"] and report

    def test_false_end_cannot_release_an_unstarted_or_remote_worker(self):
        s = self.study
        pool = s.submit("o0", machine="delayed")["pool"]
        batch = s.batches.path(pool)
        self.listing.write_text(f"praxic-{pool} 11 down\n")
        report = s.collect(pool)[pool]
        self.assertTrue(report["running"])
        self.assertIn("without a verified worker exit", str(report["warnings"]))
        with self.assertRaisesRegex(Error, "unknown"):
            s.submit("o0", machine="delayed")
        self.assertEqual((self.installed / "calls").read_text(), f"praxic-{pool}\n")
        beat = batch / "workers" / "remote"
        engine.save(beat, dict(id="remote", host="elsewhere", slot=0, beat=1))
        self.assertTrue(s.collect(pool)[pool]["running"])
        with self.assertRaisesRegex(Error, "active work"):
            s.collect(pool, confirm_ended=True)
        beat.unlink()
        subprocess.run(["sh", batch / "job.sh"], check=True, timeout=10)
        self.assertTrue(s.collect(pool)[pool]["succeeded"])
        self.assertEqual(s.read("o0"), b"result-0\n")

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
        self.assertTrue(self.study.collect(batch.name)[batch.name]["running"])
        final = self.study.collect(batch.name, confirm_ended=True)[batch.name]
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

    def test_a_site_refusal_cannot_release_an_uncertain_request(self):
        (self.installed / "site.py").write_text("from praxic.workflow.delftblue import Adapter\n")
        self.script("sbatch", "echo 'sbatch: error: No such partition' >&2; exit 1")
        self.script("squeue", "")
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
        db = s.records.db
        db.execute("ALTER TABLE pool DROP COLUMN machine")
        db.execute("PRAGMA user_version=11")
        with self.assertRaisesRegex(Error, "version that submitted"):
            s.value("unused", 1)
        self.assertEqual(s.records.version, 11)
        self.assertEqual(s.read("o0"), b"result-0\n")
        db.execute("DELETE FROM pool WHERE name = ?", (pool,))
        s.value("unused", 1)
        self.assertEqual(s.records.version, VERSION)
        self.assertEqual(s.read("o0"), b"result-0\n")
