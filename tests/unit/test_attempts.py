"""Last failed attempts remain visible without changing freshness."""

import json
from unittest.mock import patch

from praxic.workflow import engine
from tests.unit.test_access import AccessCase
from tests.workflow.helpers import SlurmCase


class Attempts(AccessCase):
    def test_shallow_check_does_not_visit_the_parent_inputs_for_a_failure(self):
        s = self.study
        s.file(self.write("seed", "a"))
        self.upper("seed", "parent")
        flag = self.root / "stop"
        s.template("end", ["sh", "-c", f"test ! -f {flag} && cp {{p:path}} {{x}}"], outputs=["x"])
        s.use("end", name="finish", inputs={"p": "parent"})
        s.run()
        flag.touch()
        s.run("finish", fresh=True)
        with patch.object(s, "_file_digest", side_effect=PermissionError("seed")):
            check = s.check("finish", levels=1)
        self.assertTrue(check["current"])
        self.assertIn("finish", check["failures"])
        self.write("seed", "b")
        self.assertNotIn("failures", s.check("finish", levels=2))

    def test_bad_failure_index_only_warns_and_does_not_hold_a_batch_open(self):
        s = self.study
        s.template("cp", "cp {d:path} {x}", outputs=["x"])
        s.use("cp", name="one", inputs={"d": 123})
        s.run()
        index = s.home / "last-failures.json"
        for damage in (b"{", b"[]", b'{"one":{}}', b'{"one":null}', b"\xff"):
            index.write_bytes(damage)
            for args in (["status"], ["check", "one"], ["show", "one.x"], ["show", "one"]):
                with self.subTest(damage=damage, args=args):
                    self.assertIn("Warning:", self.cli(*args))
                    self.assertEqual(index.read_bytes(), damage)
        self.assertIn("last-failures", self.cli("run", "one", "--fresh"))
        self.assertEqual(s.read("one"), b"123")
        self.assertFalse(list((s.home / "batches").iterdir()))
        index.unlink(missing_ok=True)
        index.mkdir()
        batch = s._batch(s._plan("one", fresh=True))
        engine.work(batch)
        report = s.collect(batch.name)[batch.name]
        self.assertEqual(report["ran"], ["one"])
        self.assertIn("last-failures", str(report["warnings"]))
        self.assertFalse(batch.exists())

    def test_bad_entry_and_unwritable_index_do_not_change_run_results(self):
        s = self.study
        s.template("fail", "false {n:path} {out}", outputs=["out"])
        s.use("fail", name="one", inputs={"n": 1})
        s.run()
        index = s.home / "last-failures.json"
        saved = index.read_text()
        for key, bad in (("logs", [None]), ("pool", "../bad"), ("inputs", {}), ("error", 42)):
            entry = json.loads(saved)
            entry["one"][key] = bad
            index.write_text(json.dumps(entry))
            with self.subTest(key=key):
                self.assertIn("last-failures", self.cli("check", "one", code=1))
        index.write_text(saved)
        (s.home / ".last-failures.json").mkdir()
        s.template("fail", "cp {n:path} {out}", outputs=["out"])
        report = s.run()
        self.assertIn("last-failures", str(report["warnings"]))
        self.assertEqual(report["ran"], ["one"])
        self.assertEqual(s.read("one"), b"1")
        self.assertFalse(list((s.home / "batches").iterdir()))

    def test_withdrawn_input_and_missing_log(self):
        s = self.study
        s.value("source", 1)
        s.withdraw("source", "Unsure")
        s.template("fail", "false {n:path} {x}", outputs=["x"])
        s.use("fail", name="one", inputs={"n": "source"})
        s.run()
        check = self.report("check", "one", code=1)
        self.assertEqual(check["counts"], {"unsupported": 1})
        failure = check["failures"]["one"]
        (self.root / failure["logs"][0]).unlink()
        for remove_history in (False, True):
            if remove_history:
                (s.home / "history").rename(s.home / "moved")
            self.assertEqual(s.show("one.x")["last_failure"]["logs"], [])
            text = self.cli("check", "one", code=1)
            self.assertIn(failure["batch"], text)
            self.assertIn("log unavailable", text)
            self.assertNotIn(".praxic/", text)
        s.value("source", 2)
        self.assertNotIn("failures", s.check())

    def test_failed_fresh_repeat_does_not_invalidate_a_good_result(self):
        s = self.study
        flag = self.root / "stop"
        s.template("solve", ["sh", "-c", f"if test -f {flag}; then echo oops >&2; exit 7; fi; echo ok > {{out}}"],
                   outputs=["out"])
        s.use("solve", name="one")
        self.cli("run", "one")
        before = self.report("check")
        flag.touch()
        self.cli("run", "one", "--fresh", code=1)
        check = self.report("check")
        failure = check.pop("failures")["one"]
        self.assertEqual(check, before)
        self.assertEqual(self.report("status")["check"]["failures"]["one"], failure)
        self.assertEqual(self.report("show", "one.out")["last_failure"], failure)
        self.assertEqual(self.report("show", "one")["last_failure"], failure)
        self.assertEqual(failure["error"], "Exit status 7")
        log, = failure["logs"]
        self.assertEqual((self.root / log).read_text(), "oops\n")
        for args in (["status"], ["check", "one"], ["show", "one.out"]):
            text = self.cli(*args)
            self.assertIn("last attempt failed", text)
            self.assertIn(log, text)
        self.assertEqual(s.read("one"), b"ok\n")
        flag.unlink()
        self.cli("run", "one", "--fresh")
        self.assertNotIn("failures", s.check())
        self.assertNotIn("last_failure", s.show("one.out"))
        self.assertNotIn("last attempt failed", self.cli("status"))

    def test_failure_follows_exact_inputs_and_declaration_only(self):
        s = self.study
        s.template("solve", "false {n:path} {a} {b}", outputs=["a", "b"])
        s.value("source", 1)
        s.value("other", 1)
        s.use("solve", name="bad", inputs={"n": "source"})
        self.upper("bad.a", "blocked")
        s.run()
        self.assertEqual(self.report("check", "bad", code=1)["failures"]["bad"]["results"],
                         ["bad.a", "bad.b"])
        self.assertEqual(s.show("bad.a")["state"], "not run")
        self.assertNotIn("last_failure", s.show("blocked"))
        self.assertNotIn("failures", s.check("blocked"))
        s.value("source", 2)
        self.assertNotIn("last_failure", s.show("bad.a"))
        s.value("source", 1)
        s.use("solve", name="bad", inputs={"n": "other"})
        self.assertNotIn("failures", s.check())
        s.run("bad")
        s.template("solve", "false {n:path} {a} {b}", outputs=["a", "b"], resources={"seconds": 2})
        self.assertNotIn("failures", s.check())
        s.run("bad")
        s.template("solve", "true {n:path} {a} {b}", outputs=["a", "b"], resources={"seconds": 2})
        self.assertNotIn("failures", s.check())

    def test_same_batch_parent_and_an_edit_while_work_is_running(self):
        s = self.study
        s.file(self.write("seed", "a"))
        self.upper("seed", "parent")
        s.template("broken", "false {p:path} {out}", outputs=["out"])
        s.use("broken", name="read", inputs={"p": "parent"})
        s.run()
        self.assertIn("last_failure", s.show("read.out"))
        self.write("seed", "b")
        self.assertNotIn("failures", s.check())
        batch = s._batch(s._plan())
        engine.work(batch)
        self.write("seed", "c")
        self.assertIn("read", s.collect(batch.name)[batch.name]["failed"])
        self.assertNotIn("last_failure", s.show("read.out"))

    def test_removing_and_recreating_an_operation_does_not_transfer_a_failure(self):
        s = self.study
        s.template("fail", "false {out}", outputs=["out"])
        s.use("fail", name="first")
        s.run()
        s.use("fail", name="first")
        self.assertIn("failures", s.check())
        s.remove("first", cascade=True)
        s.use("fail", name="first")
        self.assertNotIn("failures", s.check())

    def test_outdated_result_and_an_attempt_without_a_log(self):
        self.solver(threads=(4,))
        s = self.study
        s.run()
        self.write("solver.py", "raise SystemExit(4)")
        s.run("solve4")
        self.assertIn("last attempt failed", self.cli("check", "solution4", code=1))
        self.assertEqual(s.show("solution4")["state"], "out of date")
        s.template("big", "touch {out}", outputs=["out"], resources={"cores": 2})
        s.use("big", name="too-big")
        s.run("too-big", cores=1)
        self.assertEqual(s.show("too-big.out")["last_failure"]["logs"], [])
        self.assertIn("no command log", self.cli("check", "too-big", code=1))


class Collected(AccessCase, SlurmCase):
    def test_collected_slurm_failure_and_success(self):
        self.commands("echo diagnostic; exit 5", 1)
        s = self.study
        report = self.finish(s.submit("w0")["batch"])
        failure = self.report("check", "o0", code=1)["failures"]["w0"]
        self.assertEqual(failure["logs"], [report["archive"] + "/" + report["logs"]["w0"][0]])
        self.assertIn("last attempt failed", self.cli("status"))
        self.assertEqual(s.show("o0")["last_failure"], failure)
        s.template("work", "touch {o}", inputs={"n": None}, outputs=["o"])
        self.assertNotIn("failures", s.check())
        self.assertEqual(self.finish(s.submit("w0")["batch"])["ran"], ["w0"])
        self.assertNotIn("last_failure", s.show("o0"))

    def test_addition_log_moves_with_the_pool_and_an_old_poll_cannot_revive_a_failure(self):
        self.commands("test {n:value} != 1 || exit 5; echo yes > {o}", 2)
        s = self.study
        self.script("sbatch", "echo 42")
        self.script("squeue", "echo 42 PENDING")
        pool = s.submit("w0")["pool"]
        added = s.add(pool, "w1")["batch"]
        engine.work(s.home / "batches" / pool)
        self.assertTrue(s.collect(pool)[pool]["running"])
        log, = s.show("o1")["last_failure"]["logs"]
        self.assertIn(f"batches/{pool}/additions/{added}/logs", log)
        self.assertTrue((self.root / log).is_file())
        self.script("squeue", "")
        self.finish(pool)
        log, = s.status()["check"]["failures"]["w1"]["logs"]
        self.assertIn(f"history/{pool}/additions/{added}/logs", log)
        self.assertTrue((self.root / log).is_file())
        s.value("w1.n", 0)
        self.assertEqual(s.run("w1")["reused"], ["o1"])
        s.collect(pool)
        self.assertNotIn("failures", s.check())
