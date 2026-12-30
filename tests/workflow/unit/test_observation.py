"""Collected results, work in progress and the last collected attempt can differ."""

import json
import os
from unittest.mock import patch

from praxic import open_study, text
from praxic.workflow import engine
from tests.workflow.helpers import SlurmCase


class Observation(SlurmCase):
    def test_plan_marks_unknown_workers_without_polling_the_scheduler(self):
        s = self.study
        self.commands("touch {o}", 3)
        self.script("sbatch", "echo 11")
        self.script("squeue", "echo 11 PENDING")
        pool = s.submit("w0")["pool"]
        added = s.add(pool, "w1")["batch"]
        for command in ("squeue", "sacct", "sbatch"):
            self.script(command, f"touch {self.root}/contacted; exit 1")
        self.assertNotIn("unknown_pools", s.plan("w2"))
        with open_study(self.root, read_only=True) as reader:
            for command, report in (("plan", reader.plan("w1")),
                                    ("submit", reader.submit("w1", dry_run=True))):
                self.assertEqual(report["pending"], {"w1": {"state": "queued", "batch": added}})
                self.assertIn(pool, report["unknown_pools"])
                message = text.render(command, report)
                self.assertIn("w1 queued", message)
                self.assertIn(f"Pool {pool} status unknown", message)
                self.assertNotIn("Would run", message)
            (s.home / "batches" / pool).rename(self.root / "missing")
            plan = reader.plan("w0")
            self.assertNotIn("pending", plan)
            self.assertIn(pool, plan["unknown_pools"])
            self.assertNotIn("Would run", text.render("plan", plan))
        self.assertFalse((self.root / "contacted").exists())

    def test_a_scan_does_not_count_successive_uses_of_one_core_as_simultaneous(self):
        s = self.study
        gate, entered = self.root / "gate", self.root / "entered"
        os.mkfifo(gate)
        fd = os.open(gate, os.O_RDWR | os.O_NONBLOCK)
        self.addCleanup(os.close, fd)
        self.commands(f"touch {entered}-{{n:value}}; read x < {gate}; echo ok > {{o}}", 2)
        worker = self.start("run", "w0", "--cores", "1")
        self.wait_for((self.root / "entered-0").exists)
        pool, = s.batches.active()
        added = s.add(pool.name, "w1")["batch"]
        s.close_pool(pool.name)
        read = engine.results

        def transition(folder, manifest):
            results = read(folder, manifest)
            if folder == pool:
                # The worker finishes the first command and starts the addition
                # while the client is still reading the first batch.
                os.write(fd, b"go\n")
                self.wait_for((self.root / "entered-1").exists)
            return results

        try:
            with patch.object(engine, "results", transition):
                status = s.status()
            states = status["operations"]
            self.assertEqual((states[pool.name]["w0"], states[added]["w1"]), ("running", "queued"))
            self.assertIn("sampled", str(status["warnings"]))
            self.assertIn("simultaneous", text.render("status", status))
            self.assertEqual(s.status()["operations"][added]["w1"], "running")
        finally:
            os.write(fd, b"go\ngo\n")
            _, stderr = worker.communicate(timeout=10)
        self.assertEqual(worker.returncode, 0, stderr)
        self.assertNotIn("warnings", s.status())

    def test_show_labels_assigned_cpu_ids_without_changing_json(self):
        self.commands("touch {o}", 1)
        self.study.run("o0", cores=1)
        report = self.study.show("o0")
        report["run"]["cpus"] = [0]
        self.assertIn("CPU IDs: 0", text.render("show", report))
        self.assertEqual(report["run"]["cpus"], [0])

    def test_fresh_help_explains_siblings_and_downstream_work(self):
        for command in ("run", "plan", "submit", "add"):
            out, err = self.start(command, "--help").communicate(timeout=10)
            self.assertIn("requires names", " ".join(out.split()), err)
            self.assertIn("all outputs", " ".join(out.split()), err)
            self.assertIn("downstream", out)

    def test_json_keeps_full_input_digests_even_when_the_source_changes(self):
        s = self.study
        source = self.write("field.txt", "a" * 100)
        s.file(source)
        s.template("audit", "cp {field:path:own} {out}", inputs={"repeat": None}, outputs=["out"])
        s.use("audit", inputs={"field": "field.txt", "repeat": 7}, name="one")
        self.assertTrue(s.run()["succeeded"])
        digests = {name: s.show(data)["digest"] for name, data in {"field": "field.txt", "repeat": "one.repeat"}.items()}
        self.write("field.txt", "b" * 100)
        report = s.show("one.out")
        self.assertEqual(report["run"]["inputs"], {"field": digests["field"][:12], "repeat": "7"})
        self.assertEqual(report["run"]["input_digests"], digests)
        out, err = self.start("show", "one.out").communicate(timeout=10)
        self.assertEqual(json.loads(out)["run"]["input_digests"], digests, err)
        self.assertNotIn("input_digests", text.render("show", report))
        self.assertEqual(report["run"]["input_digests"], digests)

    def test_running_retry_with_an_earlier_current_result_and_failure(self):
        stop, gate, entered = (self.root / name for name in ("stop", "gate", "entered"))
        self.commands(f"test ! -f {stop} || exit 7; if test -p {gate}; then touch {entered}; "
                      f"read x < {gate}; fi; echo ok > {{o}}", 1)
        s = self.study
        s.run("w0")
        stop.touch()
        failed = s.run("w0", fresh=True)
        self.assertIn("w0", failed["failed"])
        stop.unlink()
        os.mkfifo(gate)
        worker = self.start("run", "w0", "--fresh")
        self.wait_for(entered.exists)
        try:
            status = s.status()
            pool, = status["running"]
            check, plan = s.check("w0", levels=1), s.plan("o0")
            self.assertTrue(check["current"])
            self.assertFalse(plan["run"])
            pending = {"state": "running", "batch": pool}
            failure = s.show("o0")["last_failure"]
            for report in (status["check"], check, plan):
                self.assertEqual(report["pending"], {"w0": pending})
                self.assertEqual(report["failures"], {"w0": failure})
            for name in ("w0", "o0"):
                shown = s.show(name)
                self.assertEqual(shown["pending"], {"operation": "w0", **pending})
                self.assertEqual(shown["last_failure"], failure)
            for args in (("check", "w0"), ("status",), ("plan", "o0"), ("show", "w0"), ("show", "o0")):
                out, err = self.start(*args).communicate(timeout=10)
                self.assertFalse(err)
                message = text.render(args[0], json.loads(out))
                self.assertIn(f"w0 running in batch {pool}", message)
                self.assertEqual(message.count("last collected attempt failed"), 1)
                self.assertIn(failure["logs"][0], message)
                self.assertNotIn("Nothing to run", message)
        finally:
            gate.write_text("go\n")
            worker.communicate(timeout=10)
        self.assertEqual(worker.returncode, 0)
        self.assertNotIn("pending", s.check())
        self.assertNotIn("failures", s.plan())

    def test_remote_retry_does_not_hide_the_failure_or_invite_collection(self):
        self.commands("exit 7; echo ok > {o}", 1)
        s = self.study
        self.assertIn("w0", s.run()["failed"])
        host = engine.platform.node()
        batch = s._batch(s._plan(), local=True)
        with patch.object(engine.platform, "node", return_value="login-node"):
            with open_study(self.root, read_only=True) as reader:
                status = reader.status()
                self.assertEqual(status["check"], reader.check())
                self.assertEqual(status["pools"][batch.name]["remote_host"], host)
                self.assertIn(host, reader.plan("w0")["unknown_pools"][batch.name])
                self.assertNotIn("praxic collect", str(status["next"]))
                for cmd, report in (("status", status), ("check", reader.check("o0")),
                                    ("plan", reader.plan("w0")), ("show", reader.show("o0"))):
                    msg = text.render(cmd, report)
                    self.assertIn("last collected attempt failed", msg)
                    self.assertIn("w0 queued", msg)
                    self.assertNotIn("not run", msg)
                    self.assertNotIn("Collect and plan", msg)

    def test_filters_keep_collected_state_and_pick_the_added_batch(self):
        self.commands("echo {n:value} > {o}", 3)
        s = self.study
        s.run("w1")
        self.script("sbatch", "echo 11")
        self.script("squeue", "echo 11 PENDING")
        pool = s.submit("w0")["pool"]
        added = s.add(pool, "w1", fresh=True)["batch"]
        for state in ("queued", "pending"):
            out, err = self.start("list", "--state", state).communicate(timeout=10)
            self.assertFalse(err)
            first, second = json.loads(out)["data"]
            self.assertEqual((first["name"], first["state"], first["pending"]["batch"]), ("o0", "not run", pool))
            self.assertEqual((second["name"], second["state"], second["pending"]["batch"]), ("o1", "current", added))
        self.assertFalse(s.listing(state="running")["data"])
        self.assertEqual(s.listing(template="work", state="current")["data"], [second])
        self.assertEqual(s.show("o1")["pending"], second["pending"])
        self.assertEqual(s.show("w1")["pending"], second["pending"])
        self.assertIn("w0 queued", text.render("show", s.show("o0")))
        self.assertNotIn("not run", text.render("show", s.show("o0")))
        row, = s.table("work", state="pending", inputs={"n": 1})["rows"]
        self.assertEqual((row["operation"], row["pending"], row["state.o"]), ("w1", "queued", "current"))

    def test_show_and_list_identify_a_running_addition_before_its_first_result(self):
        gate, entered = self.root / "gate", self.root / "entered"
        os.mkfifo(gate)
        self.commands(f"if test {{n:value}} = 1; then touch {entered}; read x < {gate}; fi; echo ok > {{o}}", 2)
        s = self.study
        worker = self.start("run", "w0", "--cores", "1", "--idle-seconds", "55")
        self.wait_for(lambda: any((p / "results/0").exists() for p in s.batches.active()))
        pool, = s.status()["running"]
        added = s.add(pool, "w1")["batch"]
        s.close_pool(pool)
        self.wait_for(entered.exists)
        try:
            shown = s.show("o1")
            self.assertEqual(shown["pending"], {"operation": "w1", "batch": added, "state": "running"})
            self.assertIn(f"w1 running in batch {added}", text.render("show", shown))
            self.assertNotIn("not run", text.render("show", shown))
            entry, = s.listing(state="running")["data"]
            self.assertEqual(entry["pending"], shown["pending"])
            poll = self.start("collect", pool)
            out, err = poll.communicate(timeout=10)
            self.assertEqual(poll.returncode, 1, err)
            report = json.loads(out)[pool]
            self.assertFalse(report["succeeded"])
            self.assertEqual(report["unfinished"], [])
            self.assertEqual(report["additions"][added]["unfinished"], ["w1"])
        finally:
            gate.write_text("go\n")
            _, err = worker.communicate(timeout=10)
        self.assertEqual(worker.returncode, 0, err)
        self.assertTrue(s.collect(pool)[pool]["succeeded"])
        self.assertNotIn("pending", s.show("o1"))

    def test_finished_work_and_failures_await_collection_only_once(self):
        self.commands("test {n:value} = 0 || exit 7; echo ok > {o}", 2)
        s = self.study
        self.script("sbatch", "echo 11")
        self.script("squeue", "echo 11 RUNNING")
        pool = s.submit("w0")["pool"]
        added = s.add(pool, "w1")["batch"]
        batch, = s.batches.active()
        engine.work(batch)
        before = set(s.home.rglob("*"))
        preview = s.submit("o0", dry_run=True)
        for cmd, report in (("plan", s.plan("o0")), ("submit", preview), ("check", s.check("o0")),
                            ("status", s.status()), ("show", s.show("o0"))):
            message = text.render(cmd, report)
            self.assertIn("awaiting collection", message)
            self.assertNotIn("Would run", message)
        self.assertIn("collects first", text.render("submit", preview))
        self.assertIn("collects first", preview["basis"])
        self.assertEqual(preview["pending"]["w0"]["state"], "finished")
        self.assertEqual(s.show("o1")["pending"]["batch"], added)
        self.assertEqual(s.show("w1")["pending"]["state"], "failed")
        self.assertEqual(set(s.home.rglob("*")), before)
        self.assertIsNone(s.run_of("o0"))
        self.assertFalse(s.collect(pool)[pool]["succeeded"])
        self.assertNotIn("pending", s.plan())
        self.assertNotIn("pending", s.show("o0"))
        self.assertIn("last_failure", s.show("o1"))
        self.assertTrue(s.check("w0")["current"])
        self.assertEqual(s.submit("o0", dry_run=True)["requests"], [])
