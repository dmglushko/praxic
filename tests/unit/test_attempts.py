"""Last failed attempts remain visible without changing freshness."""

import json
from unittest.mock import patch

from praxic import Error, view
from praxic.workflow import engine
from tests.unit.test_access import AccessCase
from tests.workflow.helpers import SlurmCase


class Attempts(AccessCase):
    def test_collected_failure_and_blocked_descendants_are_distinct_from_unstarted_work(self):
        s = self.study
        s.template("solve", "false {x}", outputs=["x"])
        s.use("solve", name="first")
        s.clone("first", name="same")
        self.upper("first.x", "child")
        self.upper("child", "end")
        s.clone("first", name="later")
        run = s.run("end", "same")
        failed, = run["failed"]
        blocked = set(run["blocked"])
        self.assertEqual(len(blocked), 3)
        for args in (("status",), ("check",), ("plan",), ("list",)):
            with self.subTest(args=args):
                code = int(args[0] == "check")
                report = self.report(*args, code=code)
                if args[0] == "status":
                    report = report["check"]
                self.assertEqual(set(report["blocked"]), blocked)
                self.assertEqual(set(report["failures"]), {failed})
                self.assertIn(f"blocked by {failed}", self.cli(*args, code=code))
        for name, state in ((f"{failed}.x", "failed"), ("end", "blocked")):
            for args in (("check", name), ("show", name), ("trace", name)):
                with self.subTest(args=args):
                    for prefix in ((), ("--json",)):
                        result = self.cli(*prefix, *args, code=int(args[0] == "check"))
                        self.assertIn(state, result)
                        self.assertNotIn("not run", result)
        self.assertEqual(s.check()["counts"], {"failed": 1, "blocked": 3, "not run": 1})
        self.assertEqual(s.show("end")["last_blocked"]["blocked_by"], failed)
        states = {n["id"]: n["state"] for n in view.model(s)["nodes"] if n["type"] == "data"}
        self.assertEqual((states[failed + ".x"], states["end"]), ("failed", "blocked"))
        with self.assertRaisesRegex(Error, "blocked"):
            s.lean_export("proof", {"x": "end"})
        self.assertEqual([r["name"] for r in s.listing(state="not run")["data"]], ["later.x"])
        self.assertEqual([r["name"] for r in s.listing(state="failed")["data"]], [failed + ".x"])
        self.assertEqual({r["from"] for r in s.listing(state="blocked")["data"]}, blocked)
        for option in ("--table", "--csv"):
            table = self.cli("list", "--template", "solve", option, "--name", failed)
            self.assertIn("failed", table)
            self.assertNotIn("not run", table)
            blocked_table = self.cli("list", "--template", "solve", option, "--state", "blocked")
            self.assertIn("blocked", blocked_table)
            self.assertNotIn("not run", blocked_table)
        s.template("solve", "touch {x}", outputs=["x"])
        self.assertNotIn("blocked", s.check())
        self.assertTrue(s.run()["succeeded"])
        self.assertNotIn("last_blocked", s.show("end"))

    def test_blocked_command_never_received_its_parents_old_result(self):
        s = self.study
        s.template("solve", "touch {x}", outputs=["x"])
        s.use("solve", name="first")
        s.run()
        self.upper("first.x", "child")
        s.template("solve", "false {x}", outputs=["x"])
        self.assertEqual(s.run()["blocked"], ["make-child"])
        self.assertEqual(s.show("child")["last_blocked"]["blocked_by"], "first")
        self.assertEqual(s.check("child")["counts"], {"blocked": 1})

    def test_rewiring_an_intermediate_breaks_the_old_chain_of_blocked_results(self):
        s = self.study
        s.template("broken", "false {x}", outputs=["x"])
        s.use("broken", name="bad")
        s.template("copy", "cp {x:path} {y}", outputs=["y"])
        s.use("copy", name="mid", inputs={"x": "bad"})
        s.use("copy", name="end", inputs={"x": "mid"})
        self.assertEqual(set(s.run("end")["blocked"]), {"mid", "end"})
        self.assertEqual(s.trace("end")["last_blocked"]["blocked_by"], "bad")
        s.value("seed", 73)
        s.use("copy", name="mid", inputs={"x": "seed"})
        self.assertNotIn("blocked", s.check("end"))
        self.assertTrue(s.run("mid")["succeeded"])
        self.assertIn("bad", s.check()["failures"])
        self.assertEqual(s.check("end")["counts"], {"not run": 1})
        self.assertNotIn("last_blocked", s.show("end.y"))
        self.assertEqual(s.trace("end")["state"], "not run")
        self.assertNotIn("blocked", s.plan("end"))
        self.assertFalse(s.listing(state="blocked")["data"])

    def test_another_blocking_parent_survives_repair_of_the_reported_one(self):
        s = self.study
        for name in ("left", "right"):
            s.template("fail-" + name, f"false {name} {{out}}", outputs=["out"])
            s.use("fail-" + name, name=name)
        s.template("join", ["sh", "-c", "cat {x:path} {y:path} > {z}"], outputs=["z"])
        s.use("join", name="child", inputs={"x": "left", "y": "right"})
        self.upper("child.z", "end")
        self.assertEqual(set(s.run("end", cores=2)["failed"]), {"left", "right"})
        first = s.show("child.z")["last_blocked"]["blocked_by"]
        second, = {"left", "right"} - {first}
        s.template("fail-" + first, "touch {out}", outputs=["out"])
        self.assertTrue(s.run(first)["succeeded"])
        self.assertEqual(s.check("end")["counts"], {"blocked": 1})
        self.assertEqual(s.show("child.z")["last_blocked"]["blocked_by"], second)
        self.assertEqual(s.trace("end")["last_blocked"]["blocked_by"], second)
        self.assertIn(f"blocked by {second}", self.cli("check", "end", code=1))
        original = s.show("child.z")["last_blocked"]["batch"]
        self.assertIn(second, s.run(second)["failed"])
        retry = s.show(second)["last_failure"]["batch"]
        self.assertNotEqual(retry, original)
        self.assertEqual(s.check()["counts"], {"current": 1, "failed": 1, "blocked": 2})
        for result in ("child.z", "end"):
            attempt = s.trace(result)["last_blocked"]
            self.assertEqual((attempt["blocked_by"], attempt["batch"], attempt["cause_batch"]),
                             (second, original, retry))
            message = self.cli("trace", result)
            self.assertIn(f"blocked by {second} in batch {original}", message)
            self.assertIn(f"latest failure in batch {retry}", message)
        s.template("fail-" + second, "touch {out}", outputs=["out"])
        self.assertNotIn("blocked", s.check())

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
        deeper = s.check("finish", levels=2)
        self.assertFalse(deeper["current"])
        self.assertEqual(deeper["failures"], check["failures"])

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
        self.assertEqual(self.report("trace", "one")["last_failure"], failure)
        self.assertEqual(s.trace("one.out")["state"], "current")
        self.assertEqual(failure["error"], "Exit status 7")
        log, = failure["logs"]
        self.assertEqual((self.root / log).read_text(), "oops\n")
        for args in (["status"], ["check", "one"], ["show", "one.out"], ["trace", "one.out"]):
            text = self.cli(*args)
            self.assertIn("last collected attempt failed", text)
            self.assertIn(log, text)
        self.assertEqual(s.read("one"), b"ok\n")
        self.assertIn("failed", self.cli("list", "--state", "current"))
        row, = s.table("solve", state="failed")["rows"]
        self.assertEqual((row["state.out"], row["last_outcome"]), ("current", "failed"))
        flag.unlink()
        self.cli("run", "one", "--fresh")
        self.assertNotIn("failures", s.check())
        self.assertNotIn("last_failure", s.show("one.out"))
        self.assertNotIn("last_failure", s.trace("one.out"))
        self.assertNotIn("last collected attempt failed", self.cli("status"))

    def test_trace_keeps_stored_values_and_reports_their_latest_blocked_attempt(self):
        s = self.study
        flag = self.root / "stop"
        s.template("solve", ["sh", "-c", f"test ! -f {flag} && touch {{x}} {{y}}"], outputs=["x", "y"])
        s.use("solve", name="first")
        self.upper("first.x", "child")
        self.assertTrue(s.run()["succeeded"])
        flag.touch()
        self.assertFalse(s.run("first", "child", fresh=True)["succeeded"])
        for result in s.trace("first")["results"]:
            self.assertEqual((result["state"], result["last_outcome"]), ("current", "failed"))
        trace = self.report("trace", "child")
        self.assertEqual((trace["state"], trace["last_outcome"]), ("current", "blocked"))
        self.assertEqual(trace["last_blocked"], s.show("child")["last_blocked"])
        self.assertIn("blocked by first", self.cli("trace", "child"))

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
        self.assertEqual(s.show("bad.a")["state"], "failed")
        self.assertEqual(s.show("blocked")["state"], "blocked")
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
        self.assertIn("read", s.check()["failures"])
        batch = s._batch(s._plan())
        engine.work(batch)
        self.write("seed", "c")
        self.assertIn("read", s.collect(batch.name)[batch.name]["failed"])
        self.assertIn("last_failure", s.show("read.out"))
        s.run("parent")
        self.assertNotIn("last_failure", s.show("read.out"))

    def test_input_freshness_is_independent_of_attempted_contents(self):
        s = self.study
        s.template("broken", "false {d:path} {x}", outputs=["x"])
        s.template("cp", "cp {d:path} {x}", outputs=["x"])
        s.value("seed", 1)
        s.use("cp", name="parent", inputs={"d": "seed"})
        s.use("cp", name="child", inputs={"d": "parent"})
        s.use("broken", name="fail", inputs={"d": "child"})
        s.run()

        def visible(source, state):
            with self.subTest(state=state):
                self.assertEqual(self.state(source), state)
                failure = s.check("fail", levels=1)["failures"]["fail"]
                self.assertEqual(s.status()["check"]["failures"]["fail"], failure)
                self.assertEqual(s.show("fail")["last_failure"], failure)
                self.assertEqual(s.show("fail.x")["last_failure"], failure)

        visible("child.x", "current")
        s.value("seed", 2)
        visible("child.x", "waiting")
        s.run("parent")
        visible("child.x", "out of date")
        s.withdraw("seed", "Wrong")
        visible("child.x", "unsupported")
        s.withdraw("child.x", "Wrong")
        visible("child.x", "withdrawn")
        s.restore("seed")
        s.restore("child.x")
        s.run("child")
        self.assertNotIn("failures", s.check("fail"))

        s.claim("ok", "Good")
        s.use("broken", name="fail", inputs={"d": "ok"})
        s.run("fail")
        visible("ok", "assumed")
        s.use("cp", name="later", inputs={"d": 4})
        with self.assertRaisesRegex(Error, "not run"):
            s.judge("ok", evidence=["later.x"], reasoning="Read it", who="A")
        visible("ok", "not run")
        s.run("later")
        s.confirm("ok", who="A")
        s.value("later.d", 5)
        s.run("later")
        visible("ok", "needs review")
        self.assertIn("fail", s.run("fail")["failed"])
        visible("ok", "needs review")
        s.claim("ok", "New text")
        self.assertNotIn("failures", s.check("fail"))

        s.file(self.write("file", "abc"))
        s.use("broken", name="fail", inputs={"d": "file"})
        s.run("fail")
        (self.root / "file").unlink()
        self.assertEqual(self.state("file"), "missing")
        self.assertNotIn("failures", s.check("fail"))
        self.write("file", "abc")
        visible("file", "current")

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
        self.assertIn("last collected attempt failed", self.cli("check", "solution4", code=1))
        self.assertEqual(s.show("solution4")["state"], "out of date")
        self.assertEqual(s.trace("solution4")["state"], "out of date")
        self.assertEqual(s.trace("solution4")["last_outcome"], "failed")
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
        self.assertIn("last collected attempt failed", self.cli("status"))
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
