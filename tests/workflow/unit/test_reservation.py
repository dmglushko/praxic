"""What can change between a first look and the change that reserves work."""

import json
import shutil
import subprocess
from contextlib import suppress
from unittest.mock import patch

from praxic import Error, open_study
from praxic.workflow import engine, slurm, submission
from tests.helpers import downgrade, stranded
from tests.machines import on
from tests.workflow.unit.test_follow import FollowCase
from tests.workflow.unit.test_supplies import QueueCase


class CheckAgain(FollowCase):
    def before_reservation(self, action, method="register"):
        batches = self.study.batches
        original = getattr(batches, method)
        first = True

        def reserve(*args, **kwargs):
            nonlocal first
            if first:
                first = False
                with on("writer"), open_study(self.root) as other:
                    action(other)
            return original(*args, **kwargs)

        self.enterContext(patch.object(batches, method, reserve))

    def candidates(self):
        for number, name in enumerate(("a", "b", "c"), 1):
            self.copy(name, self.study.value("x" + name, number))
        self.study.tag("go", "a.out", "b.out")
        self.script("sbatch", "echo 11")
        self.script("squeue", "echo 11 RUNNING")

    def test_submit_selects_again_after_a_tag_and_visibility_change(self):
        self.candidates()

        def move(other):
            other.tag("mine", "b.out", hide=True)
            other.tag("go", "c.out")

        self.before_reservation(move)
        self.assertEqual(self.study.submit(select="go")["operations"], ["a", "c"])

    def test_run_selects_again_after_a_tag_is_removed(self):
        self.candidates()
        self.before_reservation(lambda other: other.untag("go", "b.out"))
        report = self.study.run(select="go")
        self.assertEqual(report["ran"], ["a"])
        self.assertEqual(report["selected"], 1)
        self.assertTrue(report["succeeded"])

    def test_add_selects_again_after_a_tag_is_removed(self):
        self.candidates()
        pool = self.study.submit("c", idle_seconds=60)["pool"]
        self.before_reservation(lambda other: other.untag("go", "b.out"), "add")
        self.assertEqual(self.study.add(pool, select="go")["operations"], ["a"])

    def test_unavailable_program_at_reservation_does_not_stop_independent_steps(self):
        s = self.study
        self.copy("ok", "one")
        s.template("p", "cp {x:path} {o}", outputs=["o"])
        s.use("p", name="bad", inputs={"x": "one"}, outputs={"o": "bad.out"})
        self.before_reservation(lambda other: other.template("p", "nonexistent-prog {x:path} {o}", outputs=["o"]))
        report = self.follow(idle_seconds=0)
        self.assertEqual(report["ran"], ["ok"])
        self.assertIn("not installed", report["failed"]["bad"]["error"])

    def test_the_returned_report_includes_failures_outside_the_target_that_it_acknowledges(self):
        s = self.study
        self.commands("echo {n:value}; exit 1", 1)
        self.copy("ok", "one")
        pool = s.submit("o0", "ok")["pool"]
        self.wait_for(lambda: not subprocess.check_output([self.home / "squeue"]))
        cli = self.start("follow", "ok", "--every", "0.02", "--idle-seconds", "0")
        out, err = cli.communicate(timeout=20)
        self.assertEqual(cli.returncode, 0, (out, err))
        report = json.loads(out)
        self.assertIn("w0", str(report["failed"]) + str(report.get("warnings")))
        with open_study(self.root) as other:
            self.assertNotIn(pool, other.batches.unreported())

    def lost_job(self, *targets):
        """The scheduler accepted a job, but the worker vanished before publishing anything."""
        sbatch = (self.home / "sbatch").read_text()
        self.script("sbatch", "echo 88")
        pool = self.study.submit(*targets)["pool"]
        (self.home / "sbatch").write_text(sbatch)
        self.script("sacct", f"echo '88|praxic-{pool}|TIMEOUT'")
        (self.study.batches.path(pool) / "claims/0.0").touch()
        return pool

    def test_follow_retries_interrupted_work_in_its_existing_pool(self):
        s = self.study
        self.copy("a", "one")
        self.copy("b", s.value("two", 2))
        self.lost_job("a")
        idle = s.submit("b", idle_seconds=30)["pool"]
        s.batches.state.update(idle, follower={"include_hidden": False})
        cli = self.start("follow", "--every", "0.02", "--idle-seconds", "0")
        out, err = cli.communicate(timeout=20)
        self.assertEqual(cli.returncode, 0, (out, err))
        self.assertIn("Added a to pool " + idle, err)
        self.assertEqual(self.jobs(), 1)

    def test_no_report_after_a_fatal_refusal_leaves_unmentioned_work_unread(self):
        self.copy("a", "one")
        pool = self.lost_job("a")
        self.script("sbatch", "echo 'sbatch: error: No such partition' >&2; exit 1")
        cli = self.start("follow", "--every", "0.02", "--idle-seconds", "0")
        out, err = cli.communicate(timeout=20)
        self.assertEqual(cli.returncode, 2, (out, err))
        with open_study(self.root) as reader:
            self.assertIn(pool, reader.batches.unreported())

    def test_a_python_caller_also_needs_a_report_before_failures_count_as_read(self):
        self.copy("a", "one")
        pool = self.lost_job("a")
        self.script("sbatch", "echo 'sbatch: error: No such partition' >&2; exit 1")
        with self.assertRaisesRegex(Error, "No such partition"):
            self.follow("a")
        self.assertIn(pool, self.study.batches.unreported())
        self.assertFalse(self.study.batches.defer)

    def test_a_cancelled_pool_can_have_unfinished_work_outside_the_target(self):
        s = self.study
        self.copy("ok", "one")
        self.copy("other", s.value("two", 2))
        self.slow()
        s.use("slow", name="middle", inputs={"x": "one"}, outputs={"o": "mid"})
        pool = s.submit("ok", "middle", "other", cores=1)["pool"]
        self.wait_for(lambda: (s.batches.path(pool) / "results/0").exists())
        s.cancel(pool)
        self.go()
        self.wait_for(lambda: not subprocess.check_output([self.home / "squeue"]))
        report = self.follow("ok", idle_seconds=0)
        self.assertTrue(report["succeeded"])
        self.assertIn("other unfinished", str(report.get("warnings")))
        self.assertNotIn(pool, s.batches.unreported())

    def test_remote_local_run_and_unread_failure_both_need_the_older_version(self):
        s = self.study
        self.commands("echo {n:value}; exit 1", 1)
        self.copy("a", "one")
        s.batches.defer = True
        failed = s.run("o0")["pool"]
        with on("writer"), open_study(self.root) as other:
            running = stranded(other, "a")
        downgrade(s, 11)
        report = str(s.status())
        self.assertIn(f"manage local pool {running.name}", report)
        self.assertIn(f"Collect {failed} with the version that submitted it", report)

    def test_a_leftover_in_the_first_folder_does_not_block_the_retry(self):
        self.copy("a", "one")
        self.script("sbatch", f'echo "$@" > {self.home}/args; echo 11')
        self.before_reservation(lambda other: other.value("one", 4))
        remove, left = shutil.rmtree, []

        def busy(path, *args, **kwargs):
            remove(path, *args, **kwargs)
            if kwargs.get("ignore_errors") and path.parent.name == "batches":
                path.mkdir()
                (path / ".nfs123").touch()
                left.append(path.name)

        with patch.object(shutil, "rmtree", busy):
            result = self.study.submit("a")
        self.assertEqual(len(left), 1)
        self.assertNotIn(result["pool"], left)
        self.assertIn(result["pool"], (self.home / "args").read_text())

    def test_a_follower_sees_equivalent_work_reserved_under_another_name(self):
        self.copy("first", "one")
        self.copy("second", "one")

        def reserve(other):
            # This submitter passed the wait for earlier claims just before the follower took its claim.
            with patch.object(other.batches, "wait_for_others"):
                pool = stranded(other, "first", jobs=["88"])
            engine.work(pool, cores=1)

        self.before_reservation(reserve)
        report = self.follow("second", idle_seconds=0)
        self.assertTrue(report["succeeded"])
        self.assertEqual(self.jobs(), 0)
        self.assertIn("second.out", report["reused"])


class Identity(QueueCase):
    def blip(self):
        slurm._cluster = None
        self.script("scontrol", f"test -e {self.home}/asked || {{ touch {self.home}/asked; exit 1; }}; "
                    "echo ClusterName = cluster")

    def test_a_failed_lookup_cannot_strip_the_cluster_from_a_new_pool(self):
        s = self.study
        s.submit("mesh")
        s.use("mesh", name="other", inputs={"n": s.value("two", 2)}, outputs={"o": "second"})
        self.blip()
        self.script("scancel", f"touch {self.home}/cancelled")
        cli = self.start("submit", "second")
        out, err = cli.communicate(timeout=20)
        self.assertEqual(cli.returncode, 0, err)
        pool = json.loads(out)["pool"]
        self.script("scontrol", "echo ClusterName = elsewhere")
        self.script("squeue", "exit 1")
        with on("other"), open_study(self.root) as other, suppress(Error):
            other.cancel(pool)
        self.assertFalse((self.home / "cancelled").exists())
        self.assertEqual(s.batches.state.active()[pool].cluster, "cluster")

    def test_a_reply_naming_the_cluster_still_allows_the_next_job_after_a_failed_lookup(self):
        self.blip()
        self.script("sbatch", f"echo x >> {self.home}/calls; echo $(wc -l < {self.home}/calls)';cluster'")
        self.assertEqual(self.study.submit("mesh", jobs=2)["jobs"], ["1", "2"])

    def test_collect_asks_again_after_a_failed_lookup(self):
        pool = self.study.submit("mesh")["pool"]
        self.blip()
        with suppress(Error):
            self.study.collect(pool)
        self.assertTrue(self.study.collect(pool)[pool]["running"])

    def test_an_earlier_conflict_cannot_undo_a_later_identification(self):
        s = self.study
        pool = s.submit("mesh")["pool"]
        lock = s.batches.lock
        self.script("squeue", "echo 1 RUNNING other")

        def settle(**options):
            self.script("squeue", f"cat {self.home}/queue")
            with on("writer"), open_study(self.root) as other:
                other.collect(pool)
            return lock(**options)

        with patch.object(s.batches, "lock", settle):
            s.collect(pool)
        self.assertNotIn("disputes", s.batches.state.active()[pool].outcomes)

    def test_a_conflict_and_a_newer_receipt_are_both_kept(self):
        s = self.study
        pool = s.submit("mesh", jobs=2)["pool"]
        batch, lock = s.batches.path(pool), s.batches.lock
        s.batches.state.update(pool, jobs=["1"])
        engine.save(batch / "jobs.json", {"jobs": ["1"]})
        self.script("squeue", "echo 1 RUNNING other; echo 2 PENDING")

        def finish(**options):
            submission.announce(batch, ["1", "2"])
            return lock(**options)

        with patch.object(s.batches, "lock", finish):
            s.collect(pool)
        record = s.batches.state.active()[pool]
        self.assertEqual(record.jobs, ["1", "2"])
        self.assertEqual(record.outcomes["disputes"], {"1": "other"})
        self.assertEqual(submission.announced(batch).jobs, record.jobs)

    def test_cancel_during_the_last_submission_even_if_a_collector_moves_the_receipt(self):
        s = self.study
        send, announce = slurm.Slurm.submit, submission.announce
        moved = []
        self.script("scancel", f'echo "$@" > {self.home}/cancelled')

        def submit(adapter, request):
            job = send(adapter, request)
            if job == "2":
                name, = s.batches.state.active()
                batch = s.batches.path(name)
                engine.cancel(batch)
                for slot in range(2):
                    engine.prevent_start(batch, slot)
                self.script("squeue", f"echo 1 RUNNING other; echo 2 PENDING praxic-{name}-2")
            return job

        def collect(batch, *args, **kwargs):
            if kwargs.get("outcomes", {}).get("disputes") and not moved:
                moved.append(batch)
                with open_study(self.root) as other:
                    other.collect(batch.name)
            return announce(batch, *args, **kwargs)

        with patch.object(slurm.Slurm, "submit", submit), patch.object(submission, "announce", collect):
            with self.assertRaises(Error):
                s.submit("mesh", jobs=2)
        cancelled = self.home / "cancelled"
        self.assertTrue(cancelled.exists())
        self.assertEqual(cancelled.read_text().split(), ["2"])

    def test_a_busy_collector_keeps_a_dispute_for_another_process(self):
        s = self.study
        pool = s.submit("mesh")["pool"]
        self.script("squeue", "echo 1 RUNNING other")
        self.script("scancel", f"touch {self.home}/cancelled")
        with on("holder"), open_study(self.root) as other, other.batches.lock():
            with patch("praxic.workflow.batches.LOCK_TIMEOUT", 0.05), self.assertRaisesRegex(Error, "Busy"):
                s.collect(pool)
        self.script("squeue", "exit 1")
        cli = self.start("cancel", pool)
        _, err = cli.communicate(timeout=20)
        self.assertFalse((self.home / "cancelled").exists(), err)
        self.assertEqual(s.batches.state.active()[pool].outcomes["disputes"], {"1": "other"})
