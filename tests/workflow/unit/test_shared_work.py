"""Between seeing what to do and recording it, somebody else can write first."""

import json
import sqlite3
import subprocess
from contextlib import suppress
from unittest.mock import patch

from praxic import Error, open_study
from praxic.workflow import machines, slurm, submission, supplies
from praxic.workflow.batches import Outdated
from tests.helpers import StudyCase, downgrade
from tests.machines import on
from tests.unit.test_decisions import step
from tests.workflow.unit.test_follow import FollowCase
from tests.workflow.unit.test_supplies import QueueCase


class Starting(FollowCase):
    def edit_every_time(self, method="register"):
        batches = self.study.batches
        original, edits = getattr(batches, method), []

        def write(*args, **kwargs):
            edits.append(1)
            self.assertLess(len(edits), 5, "unrelated edits keep restarting the plan")
            with on("writer"), open_study(self.root) as other:
                other.value("private", len(edits))
            return original(*args, **kwargs)

        self.enterContext(patch.object(batches, method, write))
        return edits

    def test_run_while_another_machine_edits(self):
        self.decide("pick", step("a"))
        edits = self.edit_every_time()
        self.assertTrue(self.study.run("pick", fresh=True)["succeeded"])
        self.assertEqual(len(edits), 2)

    def test_submit_while_another_machine_edits(self):
        self.copy("a", "one")
        self.script("sbatch", "echo 11")
        edits = self.edit_every_time()
        self.assertEqual(self.study.submit("a")["jobs"], ["11"])
        self.assertEqual(len(edits), 1)

    def test_add_while_another_machine_edits(self):
        self.copy("a", "one")
        self.copy("b", self.study.value("two", 2))
        self.script("sbatch", "echo 11")
        self.script("squeue", "echo 11 RUNNING")
        pool = self.study.submit("a", idle_seconds=60)["pool"]
        edits = self.edit_every_time("add")
        self.assertEqual(self.study.add(pool, "b")["state"], "added")
        self.assertEqual(len(edits), 1)

    def test_follow_while_another_machine_edits(self):
        self.decide("pick", step("a"))
        edits = self.edit_every_time()
        self.assertTrue(self.follow("pick", idle_seconds=0)["succeeded"])
        self.assertEqual(len(edits), 2)

    def test_sizing_a_mixture_of_reuse_and_new_work_is_once_and_outside_the_edit(self):
        s = self.study
        self.copy("orig", "one")
        s.run("orig")
        self.copy("again", "one")
        self.copy("extra", s.value("two", 2))
        self.script("sbatch", "echo 11")
        command = slurm.Slurm.command

        def size(*args, **kwargs):
            self.assertFalse(s.records.db.in_transaction)
            return command(*args, **kwargs)

        with patch.object(slurm.Slurm, "command", autospec=True, side_effect=size) as sized:
            result = s.submit("again", "extra")
        self.assertIn("again.out", result["reused"])
        self.assertEqual(result["operations"], ["extra"])
        self.assertEqual(sized.call_count, 1)

    def test_follow_prepares_one_request_for_many_steps_of_the_same_size(self):
        self.commands("echo {n:value} > {o}", 3)
        with patch.object(slurm.Slurm, "command", autospec=True, side_effect=slurm.Slurm.command) as sized:
            self.assertTrue(self.follow(idle_seconds=0)["succeeded"])
        self.assertEqual(sized.call_count, 1)

    def test_retry_with_nothing_left_to_do_removes_the_unregistered_folder(self):
        s = self.study
        self.copy("a", "one")
        register = s.batches.register

        def meanwhile(*args, **kwargs):
            with on("writer"), open_study(self.root) as other:
                other.run("a")
            return register(*args, **kwargs)

        with patch.object(s.batches, "register", meanwhile):
            self.assertIsNone(s.submit("a")["pool"])
        self.assertEqual(list((s.home / "batches").iterdir()), [])

    def test_follow_explains_a_changed_plan_and_stops_after_its_patience_runs_out(self):
        self.copy("a", "one")
        self.patience(0)
        with patch.object(self.study.batches, "register", side_effect=[Outdated] * 4):
            with self.assertRaisesRegex(Error, "plan.*follow") as stopped:
                self.follow("a")
        self.assertNotIn("Checking again", str(stopped.exception))
        self.assertIn("plan", " ".join(self.lines))
        self.assertFalse(self.jobs())

    def hide_new_work(self):
        register = self.study.batches.register
        calls = []

        def meanwhile(*args, **kwargs):
            if not calls:
                with on("writer"), open_study(self.root) as other, other.edit():
                    other.use("copy", name="private", inputs={"x": 77}, outputs={"o": "secret"})
                    other.tag("mine", "secret", hide=True)
            calls.append(1)
            return register(*args, **kwargs)

        self.enterContext(patch.object(self.study.batches, "register", meanwhile))

    def test_run_skips_a_new_hidden_result_on_retry(self):
        self.copy("a", "one")
        self.hide_new_work()
        self.assertEqual(self.study.run()["ran"], ["a"])
        self.assertTrue(self.study.run("secret")["succeeded"])

    def test_follow_skips_a_new_hidden_result_in_the_next_round(self):
        self.decide("pick", step("a"))
        self.hide_new_work()
        self.assertNotIn("private", self.follow(idle_seconds=0)["ran"])

    def test_cli_follow_delivers_failures_from_more_than_one_pool(self):
        s = self.study
        self.commands("echo {n:value}; exit 1", 2)
        self.copy("ok", "one")  # Needs another look after collecting the two failed pools.
        pools = [s.submit(name)["pool"] for name in ("o0", "o1")]
        for pool in pools:
            self.wait_for(lambda pool=pool: (s.batches.path(pool) / "results/0").exists())
        cli = self.start("follow", "--every", "0.02", "--idle-seconds", "0")
        out, err = cli.communicate(timeout=20)
        self.assertEqual(cli.returncode, 1, (out, err))
        self.assertEqual(set(json.loads(out)["failed"]), {"w0", "w1"})
        self.assertNotIn("Unread failures", out + err)
        with open_study(self.root) as reader:
            self.assertFalse(reader.batches.unreported())
        self.assertEqual(set(s.run()["failed"]), {"w0", "w1"})

    def test_a_follower_that_loses_a_reservation_still_reports_what_it_collected(self):
        s = self.study
        self.commands("echo {n:value}; exit 1", 1)
        self.copy("ok", "one")
        pool = s.submit("o0")["pool"]
        self.wait_for(lambda: (s.batches.path(pool) / "results/0").exists())
        self.wait_for(lambda: not subprocess.check_output([self.home / "squeue"]))
        register, calls = s.batches.register, []

        def lose_once(*args, **kwargs):
            if not calls:
                calls.append(1)
                raise Outdated
            # The retry knows about this failure. Other readers have no report yet.
            self.assertIn(pool, s.batches.unreported())
            s.batches.check_retries({"w0"})
            return register(*args, **kwargs)

        with patch.object(s.batches, "register", lose_once):
            result = self.follow(idle_seconds=0)
        self.assertIn("w0", result["failed"])
        self.assertFalse(s.batches.unreported())
        self.assertEqual(result["ran"], ["ok"])

    def test_a_chosen_steps_hidden_inline_value_goes_with_its_operation(self):
        self.decide("pick", step("a", x=7))
        self.study.run()
        self.study.tag("mine", "a.out", hide=True)
        self.assertIn("a.x", self.study.remove("a", cascade=True)["removed"])


class Receipts(QueueCase):
    def test_add_never_forgets_a_dispute_even_if_the_queue_then_fails(self):
        s = self.study
        pool = s.submit("mesh", idle_seconds=60)["pool"]
        self.script("squeue", f"test ! -e {self.home}/asked || exit 1; touch {self.home}/asked; echo 1 RUNNING other")
        self.script("scancel", f"touch {self.home}/cancelled")
        with self.assertRaises(Error):
            s.add(pool, "solve")
        with suppress(Error):
            s.cancel(pool)
        self.assertFalse((self.home / "cancelled").exists())
        self.assertEqual(s.batches.state.active()[pool].outcomes["disputes"], {"1": "other"})

    def test_collect_keeps_a_dispute_when_the_group_it_polls_changes(self):
        s = self.study
        pool = s.submit("mesh")["pool"]
        lock = s.batches.lock
        self.script("squeue", "echo 1 RUNNING other")

        def meanwhile(**options):
            with on("writer"), open_study(self.root) as other:
                other.value("new", 4)
                other.template("extra", ["sh", "-c", "echo hello > {o}"], outputs=["o"])
                other.use("extra", name="another", outputs={"o": "second"})
                other.submit("second")
            self.script("squeue", "exit 1")
            return lock(**options)

        with patch.object(s.batches, "lock", meanwhile), on("reader"), self.assertRaisesRegex(Error, "squeue failed"):
            s.collect()
        self.assertEqual(s.batches.state.active()[pool].outcomes.get("disputes"), {"1": "other"})

    def test_a_retry_reports_only_what_the_reserved_work_waits_for(self):
        s = self.study
        pool = s.submit("mesh")["pool"]
        register = s.batches.register

        def finish(*args, **options):
            if s.batches.path(pool).exists():
                self.work(pool)
                self.gone("1", state="COMPLETED")
                with on("collector"), open_study(self.root) as other:
                    other.collect(pool)
            return register(*args, **options)

        with patch.object(s.batches, "register", finish):
            report = s.run("solve")
        self.assertTrue(report["succeeded"])
        self.assertNotIn("awaits", report)

    def test_a_dispute_after_sizing_cannot_become_a_dependency(self):
        s = self.study
        pool = s.submit("mesh")["pool"]
        register = s.batches.register

        def dispute(*args, **options):
            self.script("squeue", "echo 1 RUNNING other")
            with on("writer"), open_study(self.root) as other:
                other.collect(pool)
            return register(*args, **options)

        with patch.object(s.batches, "register", dispute), on("reader"):
            s.submit("solve")
        self.assertFalse(any("--dependency" in arg for arg in self.args(2)))

    def test_the_last_receipt_keeps_an_earlier_slots_dispute(self):
        s = self.study
        send = slurm.Slurm.submit

        def submit(adapter, command):
            job = send(adapter, command)
            if job == "2":
                name, = s.batches.state.active()
                self.script("squeue", "echo 1 RUNNING other")
                with on("collector"), open_study(self.root) as other:
                    other.collect(name)
            return job

        with patch.object(slurm.Slurm, "submit", submit), on("submitter"):
            pool = s.submit("mesh", jobs=2)["pool"]
        record = s.batches.state.active()[pool]
        self.assertEqual(record.outcomes.get("disputes"), {"1": "other"})
        self.assertEqual(submission.announced(s.batches.path(pool)).outcomes, record.outcomes)

    def test_a_completed_look_cannot_answer_a_later_follower(self):
        s = self.study
        pool = s.submit("mesh", idle_seconds=30)["pool"]
        self.assertTrue(s.collect(pool)[pool]["running"])
        self.script("squeue", "echo 1 RUNNING other")
        with s._batch_lock(), self.assertRaises(Error):
            s.batches.open_pool(pool)
        self.assertEqual(s.batches.state.active()[pool].outcomes["disputes"], {"1": "other"})

    def test_one_queue_query_for_an_add(self):
        pool = self.study.submit("mesh", idle_seconds=30)["pool"]
        with patch.object(machines, "poll", wraps=machines.poll) as query:
            self.study.add(pool, "solve")
        self.assertEqual(query.call_count, 1)

    def test_a_failed_cluster_lookup_is_shared_by_the_supplier_pools(self):
        pool = self.study.submit("mesh")["pool"]
        roots = {str(i): self.study.batches.path(pool) for i in range(7)}
        with patch.object(slurm, "_cluster", None), patch.object(
                subprocess, "run", side_effect=subprocess.TimeoutExpired("scontrol", 10)) as ask:
            supplies.Suppliers(self.study.home).look(roots)
            self.assertEqual(ask.call_count, 1)
            self.assertIsNone(slurm.cluster())
            self.assertEqual(ask.call_count, 2)


class Upgrades(StudyCase):
    def test_an_old_submission_just_before_the_upgrade_stops_it(self):
        for version in (9, 10, 11, 12):
            with self.subTest(version=version), open_study(self.root / str(version), create=True) as s:
                s.value("a", 1)
                downgrade(s, version)
                files = s.records.files
                lock = files.without_older_versions

                def submit(s=s, version=version, lock=lock):
                    if version < 11:
                        (s.home / "active-pools.json").write_text('["old"]')
                    else:
                        with sqlite3.connect(s.home / "study.db") as db:
                            db.execute("INSERT OR IGNORE INTO pool(name) VALUES ('old')")
                        db.close()
                    return lock()

                with patch.object(files, "without_older_versions", submit):
                    with self.assertRaisesRegex(Error, "version that submitted"):
                        s.value("x", 2)
                self.assertFalse(files.exists(0))

    def test_a_format_10_unread_report_shows_up_before_the_first_change(self):
        s = self.study
        downgrade(s, 10)
        (s.home / "unreported").mkdir()
        (s.home / "unreported" / "old").touch()
        archived = s.home / "history" / "old"
        archived.mkdir(parents=True)
        (archived / "report.json").write_text("{}")
        self.assertIn("Collect old with the version that submitted it", str(s.status()))
