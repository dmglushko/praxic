"""A submission can lose its reply after the scheduler accepted the job."""

import json
import os
import signal
import subprocess
import sys
from unittest import mock

from praxic import Error, open_study, text
from praxic.workflow import engine
from tests.workflow.helpers import SOURCE, SlurmCase


class Preview(SlurmCase):
    def test_preview_matches_both_sbatch_calls_without_staging_or_submitting(self):
        s = self.study
        s.file(self.write("source", "data"))
        s.template("solve", "cp {x:path} {o}", inputs={"threads": None}, outputs=["o"],
                   resources={"cores": "threads", "ranks": 2, "nodes": 2, "gpus": 1, "memory": 301})
        s.use("solve", inputs={"x": "source", "threads": 2}, name="one")
        options = dict(jobs=2, minutes=5, partition="gpu", account="project",
                       constraint="gpu|fast", qos="short", extra=["--exclusive"])
        before = set(s.home.rglob("*"))
        with open_study(self.root, read_only=True) as reader:
            preview = reader.submit("one.o", dry_run=True, **options)
        with mock.patch("praxic.store.time.time", return_value=10**10):
            self.assertEqual(s.submit("one.o", dry_run=True, **options), preview)
        self.assertEqual(s.digests.db.total_changes, 0)
        cli = self.start("submit", "one.o", "--dry-run", "--jobs", "2", "--minutes", "5",
                         "--partition", "gpu", "--account", "project", "--constraint", "gpu|fast",
                         "--qos", "short", "--extra=--exclusive")
        out, err = cli.communicate(timeout=10)
        self.assertEqual(cli.returncode, 0, err)
        self.assertEqual(json.loads(out), preview)
        self.assertEqual(set(s.home.rglob("*")), before)
        self.assertFalse((self.home / "1.args").exists())
        self.assertTrue(preview["dry_run"])
        self.assertEqual(len(preview["requests"]), 2)
        self.assertIn("--mem-per-cpu=76M", text.render("submit", preview))
        self.assertIn("--account=project", text.render("submit", preview))
        self.script("sbatch", f"""
id=1
test ! -e {self.home}/1.args || id=2
printf '%s\\n' "$@" > {self.home}/$id.args
echo "$id"
""")
        sent = s.submit("one.o", **options)
        for i, request in enumerate(preview["requests"], 1):
            self.assertEqual(request["allocation"], dict(cores=4, nodes=2, memory=301, gpus=1, minutes=5))
            actual = (self.home / f"{i}.args").read_text().splitlines()
            self.assertEqual([arg.replace("<POOL>", sent["pool"]) for arg in request["sbatch"]],
                             ["sbatch", *actual])
            self.assertIn("--memory", request["worker"])
            self.assertIn("--no-requeue", actual)

    def test_requeue_cannot_be_requested_through_extra(self):
        self.commands("echo ok > {o}", 1)
        for flag in ("--requeue", "--requeue=expedite", "--requ"):
            for options in (dict(extra=[flag]), dict(workers=[{}, dict(extra=[flag])])):
                for preview in (True, False):
                    with self.subTest(flag=flag, preview=preview), self.assertRaisesRegex(Error, "requeue"):
                        self.study.submit(dry_run=preview, **options)
        self.assertFalse(self.study.batches.active())

    def test_preview_does_not_collect_or_bind_an_existing_result(self):
        self.commands("echo {n:value} > {o}", 2)
        s = self.study
        s.run("o0")
        s.value("w1.n", 0)
        self.assertEqual(s.submit("o1", dry_run=True)["requests"], [])
        self.upper("o1", "later")
        child = s.submit("later", dry_run=True)
        self.assertEqual(child["run"], ["make-later"])
        self.assertEqual(child["reused"], ["o1"])
        self.assertIsNone(s.run_of("o1"))
        repeat = s.submit("o1", dry_run=True, fresh=True)["requests"]
        self.assertIn("--mem-per-cpu=2048M", repeat[0]["sbatch"])
        batch = s._batch(s._plan("o1", fresh=True))
        engine.work(batch)
        s.submit("o1", dry_run=True)
        self.assertTrue(batch.exists())
        self.assertIsNone(s.run_of("o1"))
        self.assertFalse((batch / "imported.json").exists())

    def test_preview_checks_the_same_limits(self):
        self.commands("echo ok > {o}", 1, cores=2)
        for options in (dict(cores=1), dict(extra=["--array=0-1"]), dict(minutes=1),
                        dict(memory=1, extra=["--mem=3G"])):
            with self.subTest(options=options), self.assertRaises(Error):
                self.study.submit(dry_run=True, **options)
        self.assertFalse(self.study.batches.active())
        self.assertFalse((self.home / "1.args").exists())


class LostReply(SlurmCase):
    def setUp(self):
        super().setUp()
        self.commands("echo full-log; echo kept > {o}", 1)
        self.script("sacct", "")
        self.script("squeue", "")

    def script(self, name, body):
        path = self.home / name
        path.write_text("#!/bin/sh\nset -e\n" + body + "\n")
        path.chmod(0o755)

    def interrupt(self, body, *args):
        self.script("sbatch", """
for arg in "$@"; do
    case "$arg" in --job-name=*) name=${arg#*=} ;; esac
done
echo "$name" >> "$PWD/names"
""" + body)
        proc = subprocess.run(
            [sys.executable, "-m", "praxic", "submit", *args], cwd=self.root, timeout=15,
            env={**os.environ, "PYTHONPATH": str(SOURCE)}, capture_output=True, text=True,
        )
        self.assertIn(proc.returncode, (130, -signal.SIGKILL, 2), proc)
        batch, = engine.batches(self.study.home)
        names = (self.root / "names").read_text().splitlines()
        return batch, names

    def test_second_cli_can_poll_but_not_resubmit_before_the_first_reply(self):
        # The scheduler runs two competing CLI calls while it owes the first
        # submitter a job ID. A second sbatch call would be visible in calls.
        self.script("sbatch", f"""
echo call >> calls
if [ "$(wc -l < calls)" = 1 ]; then
    for cmd in submit collect; do
        "{sys.executable}" -m praxic --json "$cmd" 2> "$cmd.err" > "$cmd.out" && exit 99
        code=$?
        if [ "$cmd" = submit ]; then test "$code" = 2; else test "$code" = 1; fi
    done
    for last do :; done
    sh "$last"
fi
echo 41""")
        sent = subprocess.run(
            [sys.executable, "-m", "praxic", "--json", "submit"], cwd=self.root, timeout=15,
            env={**os.environ, "PYTHONPATH": str(SOURCE)}, capture_output=True, text=True, check=True,
        )
        self.assertEqual((self.root / "calls").read_text(), "call\n")
        error = json.loads((self.root / "submit.err").read_text())["error"]
        self.assertIn("another process", error)
        batch = json.loads(sent.stdout)["batch"]
        poll = json.loads((self.root / "collect.out").read_text())[batch]
        self.assertTrue(poll["running"])
        self.assertTrue(poll["submitting"])
        self.assertEqual(self.study.collect(batch)[batch]["job_ids"], ["41"])
        self.assertEqual(self.study.read("o0"), b"kept\n")

    def test_interrupted_after_the_worker_finished(self):
        batch, names = self.interrupt('sh "$arg"\nkill -INT "$PPID"')
        self.script("sacct", f"echo '91|{names[0]}|COMPLETED'")
        report = self.study.collect()[batch.name]
        self.assertEqual(report["job_ids"], ["91"])
        self.assertFalse(report["running"])
        self.assertEqual(self.study.read("o0"), b"kept\n")
        log, = (self.root / report["archive"] / "logs").glob("0-*")
        self.assertEqual(log.read_text(), "full-log\n")

    def test_killed_during_second_job_recovers_only_the_lost_id(self):
        batch, names = self.interrupt(
            'if [ "$(wc -l < names)" = 1 ]; then echo 11; else kill -KILL "$PPID"; fi',
            "--jobs", "2",
        )
        self.assertNotEqual(*names)
        self.script("sacct", "echo '11|job|COMPLETED'")
        self.script("squeue", f"echo '12 PENDING {names[1]}'\necho '27 RUNNING unrelated'")
        report = self.study.collect()[batch.name]
        self.assertEqual(report["jobs"], {"12": "PENDING"})
        self.assertEqual(json.loads((batch / "jobs.json").read_text()), ["11", "12"])
        with self.assertRaisesRegex(Error, "still working"):
            self.study.submit()
        self.script("scancel", f'echo "$@" > {self.home}/cancelled')
        self.study.cancel(batch.name)
        self.assertEqual((self.home / "cancelled").read_text(), "12\n")

    def test_empty_reply_and_absent_accounting_do_not_release_the_operation(self):
        batch, names = self.interrupt("exit 0")
        report = self.study.collect()[batch.name]
        self.assertEqual(report["unconfirmed"], names[0])
        self.assertTrue(report["running"])
        self.assertNotIn("archive", report)
        with self.assertRaises(Error):
            self.study.submit()
        self.assertTrue(batch.exists())
        self.assertEqual((self.root / "names").read_text().splitlines(), names)
        with self.assertRaises(Error):
            self.study.collect(confirm_ended=True)
        final = self.study.collect(batch.name, confirm_ended=True)[batch.name]
        self.assertFalse(final["running"])
        self.assertEqual(final["unfinished"], ["w0"])
        self.assertEqual(self.study.plan()["run"], ["w0"])

    def test_error_after_queuing_keeps_the_reply_but_only_the_name_can_confirm_it(self):
        calls = self.home / "calls"
        self.script("sbatch", f"""
echo queued >> {calls}
echo 101
echo 'post-submit check: unrecognized option --brief' >&2
exit 1""")
        with self.assertRaisesRegex(Error, "Submission uncertain") as error:
            self.study.submit()
        self.assertIn("101", str(error.exception))
        batch, = engine.batches(self.study.home)
        name = f"praxic-{batch.name}"
        self.script("squeue", "echo '101 PENDING unrelated'")
        pending = self.study.collect()[batch.name]
        self.assertEqual(pending["sbatch_stdout"], "101\n")
        self.assertEqual(pending["unconfirmed"], name)
        self.assertEqual(pending["job_ids"], [])
        self.script("squeue", f"echo '101 PENDING {name}'")
        with self.assertRaisesRegex(Error, "still working"):
            self.study.submit()
        self.assertEqual(calls.read_text(), "queued\n")
        self.assertEqual(self.study.collect()[batch.name]["jobs"], {"101": "PENDING"})
        engine.work(batch)
        self.script("squeue", "")
        self.study.collect()
        saved = self.study.collect(batch.name)[batch.name]
        self.assertEqual(saved["sbatch_stdout"], "101\n")
        self.assertEqual(saved["job_ids"], ["101"])
        self.assertEqual(self.study.read("o0"), b"kept\n")

    def test_warning_followed_by_timeout_does_not_queue_a_second_job(self):
        batch, names = self.interrupt("""
echo 'sbatch: warning: ignoring invalid account setting, using default' >&2
echo 'sbatch: error: Socket timed out on send/recv operation' >&2
exit 1""")
        self.script("squeue", f"echo '101 PENDING {names[0]}'")
        with self.assertRaisesRegex(Error, "still working"):
            self.study.submit()
        self.assertEqual((self.root / "names").read_text().splitlines(), names)
        self.assertEqual(self.study.collect()[batch.name]["jobs"], {"101": "PENDING"})

    def test_a_conflicting_sbatch_line_prevents_a_duplicate_even_with_a_known_refusal(self):
        fatal = "sbatch: fatal: Socket timed out on send/recv operation"
        refusal = "sbatch: error: No such partition"
        option = "sbatch: unrecognized option '--brief'"
        for first, second in (
            (fatal, refusal), (refusal, fatal), (fatal, option),
            ("sbatch: Submitted batch job 101", option), (refusal, "sbatch: unexpected response"),
        ):
            with self.subTest(first=first, second=second):
                batch, names = self.interrupt(f'echo "{first}" >&2\necho "{second}" >&2\nexit 1')
                self.script("squeue", f"echo '101 PENDING {names[-1]}'")
                with self.assertRaisesRegex(Error, "still working"):
                    self.study.submit()
                self.assertEqual((self.root / "names").read_text().splitlines(), names)
                self.script("squeue", "")
                self.assertEqual(self.study.collect()[batch.name]["job_ids"], ["101"])

    def test_malformed_success_keeps_the_entire_reply_for_collection(self):
        batch, names = self.interrupt("echo 101; echo 'site notice'")
        for _ in range(2):
            report = self.study.collect()[batch.name]
            self.assertEqual(report["sbatch_stdout"], "101\nsite notice\n")
            self.assertEqual(report["job_ids"], [])
            self.assertEqual(report["unconfirmed"], names[0])
        self.script("sacct", f"echo '92|{names[0]}|COMPLETED'")
        self.assertEqual(self.study.collect()[batch.name]["job_ids"], ["92"])

    def test_timeout_keeps_a_partial_reply_for_inspection(self):
        timeout = subprocess.TimeoutExpired("sbatch", 60, output=b"12;cluster")
        with mock.patch("subprocess.run", side_effect=timeout), self.assertRaisesRegex(Error, "12;cluster"):
            self.study.submit()
        report, = self.study.collect().values()
        self.assertEqual(report["sbatch_stdout"], "12;cluster")
        self.assertEqual(report["job_ids"], [])
        self.assertIn("unconfirmed", report)

    def test_only_a_positive_exit_with_empty_stdout_and_an_sbatch_line_is_a_refusal(self):
        timeout = "echo 'sbatch: error: Socket timed out on send/recv operation' >&2"
        refusal = "echo 'sbatch: error: No such partition' >&2"
        for script in (
            "echo 'unrecognized option --brief' >&2; exit 1",
            "echo 'wrapper: sbatch: invalid partition' >&2; exit 1",
            "echo 'sbatch: warning' >&2; echo 'Invalid account' >&2; exit 1",
            "echo 'sbatch: post-submit check: unrecognized option --brief' >&2; exit 1",
            "echo 'sbatch: error: post-submit check: unrecognized option --brief' >&2; exit 1",
            "echo 'sbatch: info: contact support if you see Invalid partition name specified' >&2; exit 1",
            "echo 'sbatch: warning: invalid account' >&2; exit 1",
            "echo 'sbatch: error: No such partition reported by earlier check' >&2; exit 1",
            "echo 'sbatch: error: invalid partition specified: missing' >&2; exit 1",
            f"{refusal}; {timeout}; exit 1",
            f"{timeout}; {refusal}; exit 1",
            f"""{timeout}; echo "sbatch: unrecognized option '--brief'" >&2; exit 1""",
            f"echo 101; {refusal}; exit 1",
            f"echo; {refusal}; exit 1",
            f"{refusal}; kill -TERM $$",
            f"{refusal}; exit 0",
        ):
            with self.subTest(script=script):
                self.script("sbatch", script)
                with self.assertRaisesRegex(Error, "Submission uncertain"):
                    self.study.submit()
                batch, = engine.batches(self.study.home)
                self.assertIn("unconfirmed", self.study.collect()[batch.name])
                self.study.collect(batch.name, confirm_ended=True)

    def test_retry_advice_shows_resources_even_when_an_output_shares_the_template_name(self):
        s = self.study
        s.template("solve", "touch {result}", outputs=["result"], resources={"memory": 19000})
        s.use("solve", outputs={"result": "solve"})
        self.script("sbatch", "echo 'sbatch: error: Batch job submission failed: "
                    "Memory required by task is not available' >&2; exit 1")
        with self.assertRaises(Error) as error:
            s.submit("solve")
        self.assertIn("praxic show solve:solve", str(error.exception))
        s.template("solve", "touch {result}", outputs=["result"], resources={"memory": 14000})
        self.assertNotIn("template", s.show("solve"))
        self.assertEqual(s.show("solve:solve")["template"]["resources"]["memory"], 14000)

    def test_refused_memory_request_keeps_its_size_and_retry_instructions(self):
        s = self.study
        self.script("sbatch", "echo 'Exceeded the memory limit per CPU' >&2; exit 1")
        with self.assertRaisesRegex(Error, "Submission uncertain") as error:
            s.submit(memory=19001, cores=2)
        batch, = engine.batches(s.home)
        self.assertIn(f"praxic collect {batch.name}", str(error.exception))
        pending = s.collect(batch.name)[batch.name]
        self.assertTrue(pending["running"])
        self.assertIn("unconfirmed", pending)
        self.assertIn("--confirm-ended", pending["warnings"][0])
        with self.assertRaisesRegex(Error, "uncertain"):
            s.submit()

        # A later template edit must not change the figures from sbatch.
        s.template("work", ["sh", "-c", "echo full-log; echo kept > {o}"], inputs={"n": None},
                   outputs=["o"], resources={"memory": 6000})
        final = s.collect(batch.name, confirm_ended=True)[batch.name]
        self.assertEqual(final["unfinished"], ["w0"])
        self.assertEqual(s.collect(batch.name)[batch.name], final)
        for message in (str(error.exception), " ".join(final["warnings"])):
            for detail in ("19001 MiB / 2 CPUs", "9501 MiB per CPU", "round", "same name",
                           "resources", "praxic show", "praxic guide", "Revising a memory request"):
                self.assertIn(detail, message)
        self.assertEqual(s.show("work")["template"]["resources"]["memory"], 6000)
        self.script("sbatch", 'for arg do :; done\nsh "$arg"\necho 91')
        sent = s.submit("o0")
        self.assertEqual(s.collect(sent["batch"])[sent["batch"]]["ran"], ["w0"])
        self.assertEqual(s.read("o0"), b"kept\n")

    def test_lost_reply_with_recovered_job_does_not_suggest_revising_resources(self):
        batch, names = self.interrupt("echo 'memory limit' >&2; exit 1")
        self.script("squeue", f"echo '92 PENDING {names[0]}'")
        active = self.study.collect(batch.name)[batch.name]
        self.assertEqual(active["jobs"], {"92": "PENDING"})
        self.script("squeue", "")
        self.script("sacct", "echo '92|job|TIMEOUT'")
        ended = self.study.collect(batch.name)[batch.name]
        self.assertEqual(ended["unfinished"], ["w0"])
        self.assertNotIn("warnings", ended)

    def test_external_memory_option_has_no_invented_allocation(self):
        self.script("sbatch", "echo 'unknown allocation failure' >&2; exit 1")
        with self.assertRaisesRegex(Error, "Submission uncertain") as error:
            self.study.submit(extra=["--mem-per-gpu=8G"])
        self.assertNotIn("2048 MiB", str(error.exception))
        batch, = engine.batches(self.study.home)
        report = self.study.collect(batch.name, confirm_ended=True)[batch.name]
        self.assertIn("--extra", " ".join(report["warnings"]))

    def test_transport_error_and_late_accounting_keep_the_reservation(self):
        batch, names = self.interrupt("echo 'socket timed out' >&2; exit 1")
        self.script("sacct", f"echo '92|{names[0]}|RUNNING'")
        self.assertTrue(self.study.collect()[batch.name]["running"])
        with self.assertRaisesRegex(Error, "uncertain"):
            self.study.submit()
        self.script("squeue", f"echo '92 PENDING {names[0]}'")
        with self.assertRaisesRegex(Error, "still has active"):
            self.study.collect(batch.name, confirm_ended=True)
        self.assertTrue(batch.exists())
        self.assertEqual(self.study.collect()[batch.name]["job_ids"], ["92"])

    def test_job_arrays_are_refused_and_array_elements_keep_a_batch_live(self):
        for option in ("--array=0-1", "-a", "-a0-1", "--arr=0-1"):
            with self.assertRaisesRegex(Error, "--jobs"):
                self.study.submit(extra=[option])
        self.assertEqual(engine.batches(self.study.home), [])
        self.script("sbatch", "echo 41")
        self.study.submit()
        batch, = self.study.batches.active()
        self.script("squeue", "echo '41_0 RUNNING'\necho '41_[1-2] PENDING'\necho '410 RUNNING'")
        self.script("scancel", f'echo "$@" > {self.home}/cancelled')
        report = self.study.collect()[batch.name]
        self.assertEqual(report["jobs"], {"41_0": "RUNNING", "41_[1-2]": "PENDING"})
        self.assertTrue(report["running"])
        self.assertTrue(batch.exists())
        self.study.cancel(batch.name)
        self.assertEqual((self.home / "cancelled").read_text(), "41_0 41_[1-2]\n")

    def test_partial_refusal_points_to_the_accepted_job(self):
        self.script("sbatch", f"""
if [ -e {self.home}/started ]; then echo 'sbatch: error: no such partition' >&2; exit 1; fi
touch {self.home}/started
echo 61""")
        with self.assertRaisesRegex(Error, "Already submitted 61") as issue:
            self.study.submit(jobs=2)
        batch, = engine.batches(self.study.home)
        self.assertIn(batch.name, str(issue.exception))
        self.script("squeue", "echo '61 PENDING'")
        active = self.study.collect()[batch.name]
        self.assertEqual(active["jobs"], {"61": "PENDING"})
        self.assertNotIn("unconfirmed", active)
        self.assertNotIn("warnings", active)
        self.script("squeue", "")
        self.script("sacct", "echo '61|job|CANCELLED'")
        ended = self.study.collect()[batch.name]
        self.assertIn("no such partition", ended["submission_error"])
        self.assertIn("submit --dry-run", " ".join(ended["warnings"]))
        self.assertNotIn("MiB", " ".join(ended["warnings"]))
        self.assertEqual(ended["job_ids"], ["61"])

    def test_pending_submissions_cannot_hide_other_failures(self):
        s = self.study
        s.template("bad", "false {o}", outputs=["o"])
        s.use("bad", name="a")
        s.use("bad", name="b")
        s.clone("w0", name="more")
        failed = [s._batch(s._plan(t)) for t in ("a.o", "b.o")]
        for batch in failed:
            engine.work(batch)
        uncertain = [s._batch(s._plan(t)) for t in ("o0", "more.o")]
        for batch in uncertain:
            engine.save(batch / "capacity.json", [dict(kind=1, cores=1, nodes=1, gpus=0, memory=2048,
                                                        minutes=60, partition=None)])
            (batch / "submitting.json").write_text(json.dumps(
                {"name": f"praxic-{batch.name}", "slot": 0, "cores": 1, "memory": 2048}))
        self.script("sbatch", f"touch {self.home}/started; echo 43")
        with self.assertRaisesRegex(Error, "uncertain") as issue:
            s.submit()
        for batch in [*failed, *uncertain]:
            self.assertIn(f"praxic collect {batch.name}", str(issue.exception))
        self.assertFalse((self.home / "started").exists())
        self.script("squeue", "\n".join(f"echo '{i} PENDING praxic-{b.name}'" for i, b in enumerate(uncertain, 41)))
        self.assertEqual(s.submit("a.o")["jobs"], ["43"])

    def test_implicit_collection_checks_all_jobs_before_archiving_any(self):
        self.study.template("bad", "false {o}", outputs=["o"])
        self.study.use("bad", name="bad1")
        batches = [self.study._batch(self.study._plan(target)) for target in ("o0", "bad1.o")]
        for i, batch in enumerate(batches):
            engine.work(batch)
            engine.save(batch / "capacity.json", [dict(kind=1, cores=1, nodes=1, gpus=0, memory=2048,
                                                        minutes=60, partition=None)])
            (batch / "jobs.json").write_text(json.dumps([str(i + 1)]))
        self.script("squeue", "echo 'offline' >&2; exit 1")
        with self.assertRaisesRegex(Error, "offline"):
            self.study.submit()
        self.assertCountEqual(engine.batches(self.study.home), batches)
        self.script("squeue", f"echo one >> {self.home}/calls")
        self.script("sacct", "echo '1|worker|COMPLETED'; echo '2|worker|COMPLETED'")
        with self.assertRaisesRegex(Error, "Earlier work failed"):
            self.study.submit()
        self.assertEqual((self.home / "calls").read_text(), "one\n")
        self.assertEqual(self.study.read("o0"), b"kept\n")
        self.assertIn("bad1", self.study.collect(batches[1].name)[batches[1].name]["failed"])

    def test_import_error_does_not_hide_an_earlier_failed_batch(self):
        s = self.study
        s.template("bad", "false {o}", outputs=["o"])
        s.use("bad", name="bad1")
        failed, other = sorted([s._batch(s._plan(t)) for t in ("bad1.o", "o0")])
        for batch in (failed, other):
            engine.work(batch)
        # Directory order is random within a second. Whichever command came
        # first, make its failure visible before the second import breaks.
        (failed / "results" / "0").write_text('{"status":"failed","error":"test failure"}')
        bring_in = s._import

        def interrupted(batch, *args):
            if batch == other:
                raise Error("cannot import")
            return bring_in(batch, *args)

        with mock.patch.object(s, "_import", interrupted), self.assertRaisesRegex(Error, failed.name) as issue:
            s.submit()
        self.assertIn(other.name, str(issue.exception))
        self.assertTrue(failed.exists())
        with self.assertRaisesRegex(Error, "Earlier work failed"):
            s.submit()
        self.assertTrue(s.collect(failed.name)[failed.name]["failed"])

    def test_drop_cannot_remove_a_blob_published_by_an_uncollected_worker(self):
        self.study.run("o0")
        self.study.template("same", ["sh", "-c", "echo kept > {o}"], outputs=["o"])
        self.study.use("same", name="also")
        batch = self.batch()
        engine.work(batch)
        with self.assertRaisesRegex(Error, "Collect"):
            self.study.drop("o0")
        self.study.collect()
        self.assertEqual(self.study.read("also.o"), b"kept\n")
