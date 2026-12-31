"""Waits over several pools and commands: longer repeats, jobs that hold each other back, and what a client says."""

import json
from pathlib import Path
from unittest import mock

from praxic import Error, cli
from praxic.workflow import engine
from praxic.workflow.batches import Batches
from tests.workflow.unit.test_wait_places import HiddenResults, sign_off
from tests.workflow.unit.test_waits import Base


class Chains(Base):
    def side(self, name="side"):
        self.study.template("side", ["sh", "-c", "echo side > {o}"], outputs=["o"])
        self.study.use("side", name=f"make-{name}", outputs={"o": name})

    def meanwhile(self, owner, name, act, *, after=False):
        """Others do something just before, or just after, the first call of this function."""
        inner, done = getattr(owner, name), []

        def call(*args, **options):
            first = not done
            done.append(None)
            if first and not after:
                act()
            result = inner(*args, **options)
            if first and after:
                act()
            return result

        patch = mock.patch.object(owner, name, call)
        patch.start()
        self.addCleanup(patch.stop)

    def broken_mesh(self):
        self.declare_mesh(": {n:value}; exit 3")

    def failed(self, *pools):
        """These first pools failed, somebody saw that, and the mesh is corrected now."""
        for pool in pools:
            self.work(pool)
        self.gone(*map(str, range(1, len(pools) + 1)))
        for pool in pools:
            self.study.collect(pool)
        self.declare_mesh()

    # 1

    def test_the_middle_of_a_repeated_chain_is_never_the_old_one(self):
        s = self.study
        s.run("plot")
        a = s.submit("mesh", "solve", fresh=True)["pool"]
        report = s.submit("mesh", "plot", fresh=True)
        c = report["pool"]
        self.assertEqual((report["operations"], report["awaits"]), (["make-plot"], {"make-solve": a}))
        s.collect()
        self.assertEqual(self.log(c).at["data solve"].get("batch"), a)
        self.cancelled(a, "1")
        s.collect(a)
        self.soon(c)
        self.gone("2", state="COMPLETED")
        report = s.collect(c)[c]
        self.assertEqual((report["blocked"], report["succeeded"]), (["make-plot"], False))

    def test_the_middle_of_a_repeated_chain_may_find_that_its_input_is_the_same(self):
        s = self.study
        self.upper("solve", "post")
        s.run()
        a = s.submit("mesh", "plot", fresh=True)["pool"]
        c = s.submit("mesh", "post", fresh=True)["pool"]
        self.work(a)
        self.soon(c)
        self.gone("1", "2", state="COMPLETED")
        reports = s.collect()
        self.assertEqual((reports[a]["reused"], reports[c]["ran"]), (["solve"], ["make-post"]))

    def test_a_result_that_was_only_reused_is_no_repeat(self):
        """A later batch takes the old solve, because its new mesh is the same."""
        s = self.study
        self.upper("solve", "post")
        s.run()
        a = s.submit("solve", fresh=True)["pool"]
        c = s.submit("solve", "plot", fresh=True)["pool"]
        self.cancelled(a, "1")
        s.collect(a)
        d = s.submit("mesh", "post", fresh=True)["pool"]
        self.assertEqual(self.log(c).at["data solve"]["batch"], d)
        self.work(d)
        self.assertIn("took an earlier result", self.settle(c)["data solve"]["error"])

    # 2

    def test_a_wait_never_moves_to_jobs_that_start_after_its_own(self):
        """The commands could run, but the job that now makes the mesh starts only once the waiting job has ended."""
        s = self.study
        self.side()
        self.broken_mesh()
        a, b = s.submit("mesh")["pool"], s.submit("solve", "side")["pool"]
        self.upper("side", "draw")
        s.submit("draw")
        self.assertIn("--dependency=afterany:2", self.args(3))
        self.failed(a)
        s.remove("draw", cascade=True)
        s.remove("mesh", cascade=True)
        s.use("upper", name="make-draw", inputs={"x": "side"}, outputs={"y": "mesh"})
        s.collect(b)
        self.assertEqual(self.log(b).at["data mesh"]["batch"], a)
        self.soon(b)
        self.gone("2")
        self.assertEqual(s.collect(b)[b]["blocked"], ["make-solve"])

    def test_a_correction_for_a_chain_of_three_pools_needs_no_cancellation(self):
        s = self.study
        self.upper("plot", "report")
        self.broken_mesh()
        a, b, c = (s.submit(name)["pool"] for name in ("mesh", "solve", "plot"))
        self.failed(a)
        d = s.submit("report")
        self.assertEqual((d["operations"], d["awaits"]), (["make-mesh", "make-report"], {"make-plot": c}))
        self.assertEqual(self.log(b).at["data mesh"]["batch"], d["pool"])

    # 3

    def two_inputs(self):
        s = self.study
        for i in "12":
            s.use("mesh", name=f"make-m{i}", inputs={"n": "size"} if i == "1" else {"n": 2}, outputs={"o": f"m{i}"})
        s.template("both", ["sh", "-c", "cat {x:path} {y:path} > {o}"], outputs=["o"])
        s.use("both", name="make-both", inputs={"x": "m1", "y": "m2"}, outputs={"o": "both"})
        self.broken_mesh()
        first, second, b = (s.submit(name)["pool"] for name in ("m1", "m2", "both"))
        self.failed(first, second)
        return b

    def test_work_that_lost_one_of_two_inputs_is_not_fed(self):
        s = self.study
        b = self.two_inputs()

        def give_up():
            log = self.log(b)
            log.publish({"data m1": {**log.at["data m1"], "status": "failed", "error": "late", "blocked_by": "make-m1"}})

        self.meanwhile(engine, "create", give_up)
        report = s.submit("both")
        self.assertEqual((report.get("feeds"), report["unreached"]), (None, ["make-both"]))
        self.assertTrue(cli._unhappy(mock.Mock(command="submit"), report))

    def test_work_in_the_middle_that_gave_up_is_reported(self):
        s = self.study
        self.broken_mesh()
        a, b = s.submit("mesh")["pool"], s.submit("solve")["pool"]
        self.failed(a)
        self.meanwhile(engine, "create", lambda: self.settle(b))
        report = s.submit("plot")
        self.assertEqual((report["awaits"], report["unreached"]), ({"make-solve": b}, ["make-solve"]))
        self.assertRegex(str(report["warnings"]), f"make-solve.*{b}")

    def test_work_that_got_the_correction_at_once_is_fed(self):
        s = self.study
        self.broken_mesh()
        a, b, c = (s.submit(name)["pool"] for name in ("mesh", "solve", "plot"))
        self.failed(a)

        def deliver():
            self.work(max(s.batches.state.owners(), key=lambda pool: pool not in (b, c)))
            self.settle(b)
            self.work(b)
            self.settle(c)

        # A preliminary look can also redirect old waits, before the new batch exists.
        self.meanwhile(Batches, "fed", deliver)
        report = s.submit("plot")
        self.assertEqual((report["feeds"], report.get("unreached")), (["make-plot", "make-solve"], None))

    # 4

    def test_an_addition_takes_another_command_of_the_same_supplier(self):
        s = self.study
        s.use("mesh", name="make-other", inputs={"n": 5}, outputs={"o": "other"})
        self.upper("other", "solve2")
        a, b = s.submit("mesh", "other")["pool"], s.submit("solve", idle_seconds=1)["pool"]
        s.add(b, "solve2")
        self.work(a)
        self.soon(b)
        self.gone("2", state="COMPLETED")
        hidden = HiddenResults(self, lambda path: path.parent == s.home / "batches" / a / "results")
        s.collect(b)
        hidden.stop()
        self.assertEqual(self.states("other", "solve", "solve2"),
                         {"other": "current", "solve": "current", "solve2": "current"})

    # 5

    def test_a_pool_with_another_kind_of_waits_holds_up_nothing_else(self):
        s = self.study
        s.submit("mesh")
        b = s.submit("solve")["pool"]
        path = s.home / "batches" / b / "manifest.json"
        manifest = json.loads(path.read_bytes())
        at = manifest["awaits"]["data mesh"]
        for number, changes in enumerate((
                {"format": engine.BATCH_FORMAT - 1, "awaits": ["make-mesh"]}, {"awaits": ["make-mesh"]},
                {"awaits": {"data mesh": None}}, {"awaits": {"data mesh": [at]}}, {"awaits": {"make-mesh": at}},
                {"awaits": {"data mesh": {**at, "output": None}}}, {"awaits": {}}, {"commands": None}, {"commands": [5]})):
            path.unlink()
            path.write_text(json.dumps({**manifest, **changes}))
            with self.subTest(changes):
                for name in ("side", "local"):
                    s.use("mesh", name=f"make-{name}{number}", inputs={"n": 10 * number + len(name)},
                          outputs={"o": f"{name}{number}"})
                self.assertIn(b, s.status()["unreadable"])
                report = s.submit(f"side{number}")
                self.assertTrue(report["jobs"])
                self.assertIn(b, str(report["warnings"]))
                self.assertEqual(s.run(f"local{number}")["ran"], [f"make-local{number}"])
                with self.assertRaisesRegex(Error, b):
                    s.collect()

    def test_an_error_before_the_first_request_keeps_nothing_reserved(self):
        """Whatever goes wrong after the work was registered, but before anybody could start it."""
        s = self.study
        self.broken_mesh()
        a, b = s.submit("mesh")["pool"], s.submit("solve")["pool"]
        self.failed(a)
        for owner, name in ((Batches, "redirect"), (Batches, "fed"), (Batches, "early"), (Batches, "submit"),
                            (engine, "load"), (Path, "write_text")):
            for error in (RuntimeError, KeyboardInterrupt, Error):
                for start in (s.submit, s.run):
                    if start == s.run and name in ("submit", "write_text"):
                        continue
                    with self.subTest(name, error=error, start=start), mock.patch.object(owner, name, side_effect=error("odd")):
                        with self.assertRaises(error):
                            start("mesh")
                    self.assertEqual(s.batches.holding({"make-mesh"}), {})
                    self.assertEqual(s.batches.state.owners().keys(), {b})
        self.assertEqual(s.submit("mesh")["operations"], ["make-mesh"])

    def test_the_shape_of_the_waits_has_its_own_format(self):
        self.assertEqual(engine.BATCH_FORMAT, 13)

    # 6

    def test_a_worker_that_signed_off_counts_although_its_job_was_never_confirmed(self):
        s = self.study
        self.broken_mesh()
        a, b = s.submit("mesh")["pool"], s.submit("solve")["pool"]
        self.failed(a)
        self.script("sbatch", "echo lost")
        with self.assertRaisesRegex(Error, "Unexpected reply"):
            s.submit("mesh")
        c = self.log(b).at["data mesh"]["batch"]
        self.assertNotEqual(c, a)
        self.assertEqual(self.settle(b), {})
        sign_off(s.home / "batches" / c)
        self.assertEqual([m["status"] for m in self.settle(b).values()], ["unfinished"])
        self.assertTrue(s.collect(c)[c]["running"])  # Another job of that name may still come.

    # Small ones

    def test_jobs_that_were_held_back_for_the_failed_attempt_may_start_early(self):
        s = self.study
        self.broken_mesh()
        a, b, c = (s.submit(name)["pool"] for name in ("mesh", "solve", "plot"))
        self.failed(a)
        report = s.submit("plot")
        self.assertEqual(report["feeds"], ["make-plot", "make-solve"])
        self.assertRegex(str(report["warnings"]), f"The jobs of {b} were held back for earlier work")
        self.assertNotIn(c, str(report["warnings"]))

    def test_a_dry_run_says_that_the_jobs_would_wait_for_each_other(self):
        """The new mesh needs a job that starts only after the pool that waits for the mesh."""
        s = self.study
        self.side()
        self.broken_mesh()
        a = s.submit("mesh")["pool"]
        s.submit("solve", "side")
        self.upper("side", "draw")
        c = s.submit("draw")["pool"]
        self.failed(a)
        s.remove("mesh", cascade=True)
        self.upper("draw", "mesh")
        self.assertRegex(str(s.submit("mesh", dry_run=True)["warnings"]), f"would be refused.*{c} start only after")
        with self.assertRaisesRegex(Error, f"jobs of pool {c} start only after"):
            s.submit("mesh")

    def test_nothing_new_joins_work_on_a_repeat_that_failed(self):
        s = self.study
        s.run("mesh")
        a = s.submit("mesh", fresh=True)["pool"]
        b = s.submit("mesh", "plot", fresh=True)["pool"]
        self.upper("plot", "top")
        self.cancelled(a, "1")
        s.collect(a)
        with self.assertRaisesRegex(Error, f"make-solve in batch {b} waits for a repeat that will not come"):
            s.submit("top")
        report = s.submit("mesh", "top", fresh=True)
        self.assertEqual((report["operations"], report["awaits"]), (["make-mesh", "make-top"], {"make-plot": b}))
        self.assertEqual(self.log(b).at["data mesh"]["batch"], report["pool"])

    def test_a_closed_pool_is_waited_for_until_its_end(self):
        s = self.study
        a = s.submit("mesh", idle_seconds=60)["pool"]
        s.close_pool(a)
        self.assertIn("--dependency=afterany:1", s.submit("solve", dry_run=True)["requests"][0]["sbatch"])

    def test_an_output_that_nobody_asked_a_twin_for_is_bound_too(self):
        s = self.study
        s.template("mesh", ["sh", "-c", "echo mesh {n:value} > {o}; echo log > {log}"], outputs=["o", "log"])
        s.use("mesh", name="make-mesh", inputs={"n": "size"}, outputs={"o": "mesh", "log": "log"})
        s.clone("make-mesh", name="also", outputs={"o": "mesh2", "log": "log2"})
        a = s.submit("mesh", "mesh2")["pool"]
        self.assertEqual(s.submit()["elsewhere"], {"also": a})
        self.work(a)
        self.gone("1", state="COMPLETED")
        s.collect(a)
        self.assertEqual(self.state("log2"), "current")

    def test_twins_with_an_input_that_does_not_matter_are_already_queued(self):
        s = self.study
        for i in "12":
            s.use("mesh", name=f"make-t{i}", inputs={"n": int(i) + 5}, outputs={"o": f"t{i}"})
        s.template("cut", ["sh", "-c", "cat {x:path} > {o}; : {t:path}"], outputs=["o"])
        s.claim("same", "The value t does not change the cut")
        s.ignore("t", because="same", given={}, template="cut")
        self.side()
        for i in "12":
            s.use("cut", name=f"cut{i}", inputs={"x": "size", "t": f"t{i}"}, outputs={"o": f"c{i}"})
        s.submit("t1", "t2")
        b = s.submit("side", idle_seconds=60)["pool"]
        added = s.add(b, "c1", "c2")["batch"]
        self.assertEqual((s.add(b, "c1", "c2")["batch"], s.add(b, "c2")["batch"]), (added, added))

    def test_a_failed_repeat_that_a_value_replaces_is_not_lost(self):
        s = self.study
        s.run("mesh")
        self.broken_mesh()
        a = s.submit("mesh", fresh=True)["pool"]
        b = s.submit("mesh", "solve", fresh=True)["pool"]
        self.work(a)
        self.gone("1")
        s.collect(a)
        s.remove("mesh", cascade=True)
        s.value("mesh", "by hand")
        self.upper("mesh", "solve")
        self.upper("solve", "plot")
        self.assertEqual(s.submit("plot", dry_run=True)["awaits"], {"make-solve": b})
        self.assertEqual(s.submit("plot")["awaits"], {"make-solve": b})
        self.assertIn("digest", self.log(b).at["data mesh"])

    def test_a_failed_repeat_that_another_operation_makes_again_is_not_lost(self):
        s = self.study
        s.run("mesh")
        a = s.submit("mesh", fresh=True)["pool"]
        b = s.submit("mesh", "solve", fresh=True)["pool"]
        self.cancelled(a, "1")
        s.collect(a)
        s.remove("mesh", cascade=True)
        s.use("mesh", name="better-mesh", inputs={"n": 7}, outputs={"o": "mesh"})
        self.upper("mesh", "solve")
        self.upper("solve", "plot")
        with mock.patch.object(Batches, "redirect"):  # That client died.
            c = s.submit("mesh")["pool"]
        self.assertEqual(s.submit("plot")["awaits"], {"make-solve": b})
        self.assertEqual(self.log(b).at["data mesh"]["batch"], c)

    def test_a_value_ends_the_wait_for_a_repeat(self):
        s = self.study
        s.run("solve")
        a = s.submit("mesh", fresh=True)["pool"]
        b = s.submit("mesh", "solve", fresh=True)["pool"]
        self.cancelled(a, "1")
        s.collect(a)
        s.remove("mesh", cascade=True)
        s.value("mesh", "by hand")
        self.upper("mesh", "solve")
        s.collect(b)
        self.soon(b)
        self.gone("2", state="COMPLETED")
        self.assertEqual((s.collect(b)[b]["ran"], self.state("solve")), (["make-solve"], "current"))
