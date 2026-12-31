"""Conditions and hidden data, for work that waits for another batch."""

from unittest import mock

from praxic import Error, cli, text
from praxic.workflow import engine
from tests.unit.test_access import AccessCase
from tests.workflow.unit.test_waits import Base


class TaggedWaits(AccessCase, Base):
    def setUp(self):
        super().setUp()
        s = self.study
        for tag, name in (("first", "mesh"), ("next", "solve"), ("last", "plot")):
            s.tag(tag, name)

    def chosen(self, condition):
        return [row["name"] for row in self.study.listing(select=condition)["data"]]

    def failed_mesh(self):
        """The mesh failed and is corrected now, while the solution still waits for it."""
        s = self.study
        self.declare_mesh(": {n:value}; exit 3")
        a, b = s.submit(select="first")["pool"], s.submit(select="next")["pool"]
        self.work(a)
        self.gone("1")
        s.collect(a)
        self.declare_mesh()
        return b

    def test_a_condition_starts_work_that_waits_and_finds_it(self):
        s = self.study
        a = s.submit(select="first")["pool"]
        b = s.submit(select="next")
        self.assertEqual((b["selected"], b["awaits"]), (1, {"make-mesh": a}))
        self.assertEqual((self.chosen("awaiting-input"), self.chosen("queued and not awaiting-input")), (["solve"], ["mesh"]))
        c = s.submit(select="last or next")  # The solution is chosen too, but is under way.
        self.assertEqual((c["operations"], c["awaits"]), (["make-plot"], {"make-solve": b["pool"]}))
        self.work(a)
        self.assertEqual(self.chosen("awaiting-input"), ["plot"])
        self.work(b["pool"])
        self.work(c["pool"])
        self.gone("1", "2", "3", state="COMPLETED")
        s.collect()
        self.assertEqual(self.chosen("current and (first or next or last)"), ["mesh", "solve", "plot"])
        with self.assertRaisesRegex(Error, "'awaiting-input' has a meaning"):
            s.tag("awaiting-input", "mesh")

    def test_chosen_work_that_others_have_is_named(self):
        s = self.study
        a = s.submit("mesh", idle_seconds=60)["pool"]
        s.value("n2", 2)
        s.use("mesh", name="make-other", inputs={"n": "n2"}, outputs={"o": "other"})
        with self.assertRaisesRegex(Error, "still working on make-mesh"):
            s.submit(select="first")
        report = s.add(a, select="name:other or first")
        self.assertEqual((report["operations"], report["elsewhere"]), (["make-other"], {"make-mesh": a}))
        self.assertIn(f"make-mesh: {a}", text.render("add", report))
        self.assertEqual(s.add(a, select="first")["state"], "already queued")

    def test_preview_when_other_batches_have_all_the_work(self):
        s = self.study
        held = {"make-mesh": s.submit("mesh")["pool"]}
        for condition in ("queued", "awaiting-input"):
            with self.subTest(condition=condition):
                if condition == "awaiting-input":
                    held["make-solve"] = s.submit("solve")["pool"]
                report = self.report("submit", "--dry-run", "--select", condition)
                self.assertEqual((report["run"], report["requests"]), ([], []))
                self.assertFalse(report.get("work_files"))
                self.assertEqual(report["elsewhere"], held)
                self.assertIn("still working on", str(report["warnings"]))
                with self.assertRaisesRegex(Error, "still working on"):
                    s.submit(select=condition)

    def test_trace_keeps_hidden_work_that_still_needs_an_input(self):
        s = self.study
        mesh = s.submit("mesh")["pool"]
        s.submit("solve", "plot")
        s.tag("old", "size", "solve", hide=True)
        full = self.report("trace", "plot")
        short = self.report("trace", "plot", "--exclude-hidden")
        self.assertIn("solve", full["steps"])
        self.assertNotIn("hidden", full)
        self.assertEqual(short["steps"]["solve"], full["steps"]["solve"])
        self.assertEqual(short["hidden"]["included"]["solve"]["state"], "not run, awaiting input")
        self.assertEqual(short["hidden"]["states"], {"current": 1})
        self.assertEqual(short["pending"], full["pending"])
        self.assertIn(mesh, full["pending"]["waiting"])

    def test_trace_reports_the_same_wait_for_a_result_and_its_hidden_input(self):
        s = self.study
        mesh = s.submit("mesh")["pool"]
        s.submit("solve", "plot")
        s.tag("old", "solve", hide=True)
        before = s.batches.progress()
        self.work(mesh)
        # The mesh arrives while we read the trace. Both steps waited for it together.
        with mock.patch.object(s.batches, "progress", side_effect=[before, s.batches.progress()]):
            report = s.trace("plot", exclude_hidden=True)
        self.assertIn("awaiting input", report["hidden"]["included"]["solve"]["state"])
        self.assertIn(mesh, report["pending"]["waiting"])

    def test_a_chosen_repeat_is_built_on(self):
        s = self.study
        s.run("solve")
        a = s.submit(select="first", fresh=True)["pool"]
        b = s.submit(select="first or next", fresh=True)
        self.assertEqual((b["operations"], b["awaits"]), (["make-solve"], {"make-mesh": a}))
        self.assertEqual(self.log(b["pool"]).at["data mesh"]["fresh"], "itself")
        self.assertEqual(self.chosen("current and awaiting-input"), ["solve"])

    def test_hidden_work_that_waits_is_counted_and_named(self):
        s = self.study
        b = self.failed_mesh()
        s.tag("old", "solve", "plot", hide=True)
        for report in (s.check(), s.status()["check"], s.listing(), s.plan(), s.submit(dry_run=True)):
            hidden = report["hidden"]
            self.assertIn("not run, awaiting input", str(hidden))
            self.assertEqual(hidden["left_out"] + len(hidden.get("included", ())), 2)
        report = s.submit(select="last", include_hidden=True)
        self.assertEqual((report["operations"], report["awaits"]), (["make-mesh", "make-plot"], {"make-solve": b}))
        self.assertEqual(report["hidden"]["included"]["solve"], {"tags": ["old"], "state": "not run, awaiting input"})
        self.assertRegex(text.render("submit", report), "make-solve(.|\n)*Included although a tag hides it: solve")
        self.assertEqual(self.log(b).at["data mesh"]["batch"], report["pool"])

    def test_a_correction_also_reaches_hidden_work(self):
        s = self.study
        b = self.failed_mesh()
        s.tag("old", "solve", "plot", hide=True)
        report = s.submit()
        self.assertEqual((report["operations"], report["hidden"]["states"]),
                         (["make-mesh"], {"not run, awaiting input": 1, "not run": 1}))
        self.assertEqual(self.log(b).at["data mesh"]["batch"], report["pool"])

    def test_hidden_work_that_is_not_reached_or_blocked_is_named(self):
        s = self.study
        b = self.failed_mesh()
        s.tag("old", "solve", hide=True)
        create = engine.create

        def late(*args, **options):
            self.settle(b)
            return create(*args, **options)

        with mock.patch.object(engine, "create", late):
            report = s.submit(select="last")  # needs the hidden solution
        self.assertEqual((report["unreached"], list(report["hidden"]["included"])), (["make-solve"], ["solve"]))
        self.assertTrue(cli._unhappy(mock.Mock(command="submit"), report))
        self.assertIn("make-solve needs this new work", text.render("submit", report))
        self.work(b)
        self.assertEqual(s.check(select="blocked and old")["selected"], 1)
        self.gone("2")
        self.assertEqual(s.collect(b)[b]["blocked"], ["make-solve"])  # Collecting hides nothing.

    def test_hidden_work_that_was_blocked_is_counted_as_such(self):
        s = self.study
        self.declare_mesh(": {n:value}; exit 3")
        a, b = s.submit("mesh")["pool"], s.submit("solve", "plot")["pool"]
        s.tag("old", "solve", "plot", hide=True)
        self.work(a)
        self.work(b)
        for collected in (False, True):
            with self.subTest(collected=collected):
                self.assertIn("blocked", str(s.check()["hidden"]["states"]))
                self.assertEqual(self.chosen("blocked and old"), ["solve", "plot"])
                self.assertIn("blocked", text.render("status", s.status()))
            self.gone("1", "2")
            s.collect()
