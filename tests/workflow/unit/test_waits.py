"""Work that waits, while its suppliers fail, repeat, change and get lost. All with the real lease."""

import json
import time
from pathlib import Path
from unittest import mock

from praxic import Error, open_study, text
from praxic.workflow import engine, machines, slurm, supplies
from tests.workflow.helpers import CPU, GPU, MixedCase, SlurmCase
from tests.workflow.unit.test_supplies import QueueCase


class Base(QueueCase):
    def cancelled(self, pool, job):
        self.script("scancel", "true")
        self.study.cancel(pool)
        self.gone(job, state="CANCELLED")

    def soon(self, pool, *options, limit=15):
        """The worker of a pool must finish in time. It runs in its own process."""
        worker = self.worker(self.study.home / "batches" / pool, "--cores", "1", *options)
        self.addCleanup(worker.wait)
        self.addCleanup(worker.kill)
        start = time.monotonic()
        self.assertEqual(worker.wait(limit), 0)
        return time.monotonic() - start

    def settle(self, pool):
        """What a worker of this pool would write down after a few looks."""
        log, suppliers = self.log(pool), supplies.Suppliers(self.study.home, ask=machines.poll)
        for _ in range(3):
            supplies.settle(log, suppliers)
        return log.made


class Waits(Base):
    def test_a_repeat_does_not_take_a_finished_input_away(self):
        s = self.study
        a, b = s.submit("mesh")["pool"], s.submit("solve")["pool"]
        self.work(a)
        self.gone("1", state="COMPLETED")
        s.collect(a)
        c = s.submit("mesh", fresh=True)["pool"]
        self.cancelled(c, "3")
        self.soon(b)
        self.assertEqual(s.collect(b)[b]["ran"], ["make-solve"])
        self.assertEqual(self.state("solve"), "current")

    def test_twins_with_an_output_that_nobody_asked_their_batch_for(self):
        s = self.study
        s.template("mesh", ["sh", "-c", "echo mesh {n:value} > {o}; echo log > {log}"], outputs=["o", "log"])
        s.use("mesh", name="make-mesh", inputs={"n": "size"}, outputs={"o": "mesh", "log": "log"})
        s.clone("make-mesh", name="also", outputs={"o": "mesh2", "log": "log2"})
        self.upper("log2", "solve2")
        a, b = s.submit("mesh", "mesh2")["pool"], s.submit("solve2")["pool"]
        self.work(a)
        self.work(b)
        self.gone("1", "2", state="COMPLETED")
        s.collect()
        self.assertEqual(self.states("log2", "solve2"), {"log2": "current", "solve2": "current"})

    def test_a_cancelled_parent_is_given_up_at_once(self):
        s = self.study
        a, b = s.submit("mesh")["pool"], s.submit("solve")["pool"]
        self.cancelled(a, "1")
        self.assertLess(self.soon(b), 8)

    def test_cancel_names_the_wait_even_if_the_worker_gives_up_at_once(self):
        s = self.study
        a, b = s.submit("mesh")["pool"], s.submit("solve")["pool"]
        self.script("scancel", "true")
        cancel = engine.cancel

        def immediate(batch):
            cancel(batch)
            self.gone("1", state="CANCELLED")
            self.assertIn("was cancelled", self.settle(b)["data mesh"]["error"])

        with mock.patch.object(engine, "cancel", immediate):
            self.assertIn(f"make-mesh for batch {b}", str(s.cancel(a)["warnings"]))

    def test_unreadable_wait_in_another_pool_cannot_stop_cancel(self):
        s = self.study
        s.use("mesh", name="make-other", inputs={"n": 2}, outputs={"o": "other"})
        self.upper("other", "o2")
        a, b = s.submit("mesh")["pool"], s.submit("solve")["pool"]
        s.submit("other")
        unreadable = s.batches.path(s.submit("o2")["pool"]) / "supplies"
        self.script("scancel", f'echo "$@" > {self.home}/cancelled')
        is_dir = Path.is_dir

        def check(path):
            if path == unreadable:
                raise PermissionError(path)
            return is_dir(path)

        with mock.patch.object(Path, "is_dir", check):
            report = s.cancel(a)
        self.assertTrue((s.batches.path(a) / "cancel").exists())
        self.assertEqual((self.home / "cancelled").read_text(), "1\n")
        self.assertIn(f"make-mesh for batch {b}", str(report["warnings"]))

    def test_cancel_still_stops_the_job_if_it_cannot_list_dependents(self):
        s = self.study
        a = s.submit("mesh")["pool"]
        self.script("scancel", f'echo "$@" > {self.home}/cancelled')
        with mock.patch.object(s.batches, "_waiting", side_effect=OSError("stale handle")):
            report = s.cancel(a)
        self.assertTrue((s.batches.path(a) / "cancel").exists())
        self.assertEqual((self.home / "cancelled").read_text(), "1\n")
        self.assertIn("stale handle", str(report["warnings"]))

    def test_cancel_skips_a_result_that_is_already_available(self):
        s = self.study
        a = s.submit("mesh")["pool"]
        s.submit("solve")
        self.work(a)
        self.script("scancel", "true")
        self.assertNotIn("make-mesh", str(s.cancel(a)))

    def test_cancel_skips_a_batch_that_was_itself_cancelled(self):
        s = self.study
        a, b = s.submit("mesh")["pool"], s.submit("solve")["pool"]
        self.cancelled(b, "2")
        self.assertNotIn(b, str(s.cancel(a)))

    def test_failed_cancel_still_names_the_work_that_depends_on_it(self):
        s = self.study
        a, b = s.submit("mesh")["pool"], s.submit("solve")["pool"]
        self.script("scancel", "echo refused >&2; exit 1")
        with self.assertRaisesRegex(Error, f"refused.*make-mesh for batch {b}"):
            s.cancel(a)

    def test_many_lost_inputs_are_given_up_together(self):
        s = self.study
        names = [f"m{i}" for i in range(20)]
        for i, name in enumerate(names):
            s.use("mesh", name=f"make-{name}", inputs={"n": i}, outputs={"o": name})
            self.upper(name, f"s{i}")
        s.submit(*names)
        b = s.submit(*(f"s{i}" for i in range(20)))["pool"]
        self.gone("1")
        self.assertLess(self.soon(b), 12)
        self.assertEqual(len(s.collect(b)[b]["blocked"]), 20)

    def test_the_notice_of_blocked_work_survives_a_failure_beside_it(self):
        s = self.study
        self.declare_mesh(": {n:value}; exit 3")
        s.template("bad", ["sh", "-c", "exit 4 # {o}"], outputs=["o"])
        s.use("bad", name="make-bad", outputs={"o": "bad"})
        a = s.submit("mesh")["pool"]
        b = s.submit("solve", "bad")["pool"]
        self.work(a)
        self.work(b)
        self.gone("1", "2")
        s.collect(a)
        s.batches.defer = True  # This client dies before it can say anything.
        s.collect(b)
        with open_study(self.root) as other:
            self.declare_mesh()
            with self.assertRaisesRegex(Error, "Earlier work failed"):
                other.run("solve")

    def test_a_solve_that_reads_another_value_now_is_not_already_queued(self):
        s = self.study
        s.submit("mesh")
        b = s.submit("solve")["pool"]
        s.value("other", 5)
        self.upper("other", "solve")
        with self.assertRaisesRegex(Error, "different recipe, input"):
            s.add(b, "solve")
        with self.assertRaisesRegex(Error, "different recipe, input"):
            s.submit("plot")

    def test_the_operation_of_the_mesh_gets_another_output_port(self):
        s = self.study
        self.declare_mesh(": {n:value}; exit 3")
        a, b = s.submit("mesh")["pool"], s.submit("solve")["pool"]
        self.work(a)
        self.gone("1")
        s.collect(a)
        s.remove("mesh", cascade=True)
        s.template("grid", ["sh", "-c", "echo grid {n:value} > {g}"], outputs=["g"])
        s.use("grid", name="make-mesh", inputs={"n": "size"}, outputs={"g": "mesh"})
        self.upper("mesh", "solve")
        c = s.submit("mesh")["pool"]
        self.work(c)
        self.soon(b)
        self.gone("2", "3", state="COMPLETED")
        self.assertEqual(s.collect(b)[b]["ran"], ["make-solve"])
        self.assertEqual((s.read("solve"), self.state("solve")), (b"GRID 1\n", "current"))

    def test_one_failed_parent_is_corrected_while_another_still_runs(self):
        s = self.study
        s.template("side", ["sh", "-c", "echo side > {o}"], outputs=["o"])
        s.use("side", name="make-side", outputs={"o": "side"})
        s.template("both", ["sh", "-c", "cat {x:path} {y:path} > {o}"], outputs=["o"])
        s.use("both", name="make-both", inputs={"x": "mesh", "y": "side"}, outputs={"o": "both"})
        self.declare_mesh(": {n:value}; exit 3")
        a, side = s.submit("mesh")["pool"], s.submit("side")["pool"]
        b = s.submit("both")["pool"]
        self.work(a)
        self.gone("1")
        s.collect(a)
        self.declare_mesh()
        again = s.submit("both")
        self.assertEqual((again["operations"], again["elsewhere"], again["feeds"]),
                         (["make-mesh"], {"make-both": b, "make-side": side}, ["make-both"]))
        with self.assertRaisesRegex(Error, "is still working on"):
            s.submit("side", "mesh")


    def suppliers(self):
        return supplies.Suppliers(self.study.home, ask=machines.poll)

    def test_the_end_of_a_supplier_does_not_count_against_its_correction(self):
        """A client points the wait elsewhere just before a worker writes that the old supplier ended."""
        s = self.study
        a, b = s.submit("mesh")["pool"], s.submit("solve")["pool"]
        self.gone("1")
        log, publish, again = self.log(b), engine._publish, []

        def slow(path, value, **options):
            if path.parent.name == "supplies" and not again:
                again.append(None)
                s.collect(a)
                again[0] = s.submit("mesh")["pool"]
            return publish(path, value, **options)

        with mock.patch.object(engine, "_publish", slow):
            supplies.settle(log, self.suppliers())
        self.assertEqual((log.made, log.at["data mesh"]["batch"]), ({}, again[0]))
        self.work(again[0])
        self.work(b)
        self.gone("2", "3", state="COMPLETED")
        self.assertEqual(s.collect(b)[b]["ran"], ["make-solve"])

    def test_a_correction_that_a_worker_cannot_see_yet_still_counts(self):
        s = self.study
        a, b = s.submit("mesh")["pool"], s.submit("solve")["pool"]
        self.gone("1")
        s.collect(a)
        c = s.submit("mesh")["pool"]
        stale = StaleListing(self, lambda path: path.parent.name == "supplies")
        log = self.log(b)
        supplies.settle(log, self.suppliers())
        self.assertEqual((log.made, log.at["data mesh"]["batch"]), ({}, a))
        stale.hidden = False
        supplies.settle(log, self.suppliers())
        self.assertEqual((log.made, log.at["data mesh"]["batch"]), ({}, c))

    def test_a_damaged_result_of_a_pool_that_goes_on_is_given_up_after_a_lease(self):
        s = self.study
        a, b = s.submit("mesh", idle_seconds=60)["pool"], s.submit("solve")["pool"]
        (s.home / "batches" / a / "results/0").write_bytes(b"{")
        suppliers, log = self.suppliers(), self.log(b)
        with mock.patch.object(time, "monotonic", return_value=1000) as clock:
            self.assertEqual(suppliers.judge(log), {})
            clock.return_value += engine.LEASE + 1
            self.assertIn("Damaged", suppliers.judge(log)["data mesh"]["error"])

    def test_slurm_is_asked_at_once_and_then_ever_less_often(self):
        s = self.study
        s.submit("mesh")
        b = s.submit("solve")["pool"]
        asked = []
        suppliers = supplies.Suppliers(s.home, ask=lambda *a, **kw: asked.append(clock.return_value) or machines.poll(*a, **kw))
        log = self.log(b)
        with mock.patch.object(time, "monotonic", return_value=0) as clock:
            for clock.return_value in range(600):
                self.assertEqual(suppliers.judge(log), {})
        self.assertEqual(asked[:5], [0, 5, 15, 35, 75])
        self.assertLess(len(asked), 15)

    def test_one_question_covers_all_silent_pools(self):
        s = self.study
        s.template("both", ["sh", "-c", "cat {x:path} {y:path} > {o}"], outputs=["o"])
        s.use("mesh", name="make-side", inputs={"n": 7}, outputs={"o": "side"})
        s.use("both", name="make-both", inputs={"x": "mesh", "y": "side"}, outputs={"o": "both"})
        s.submit("mesh")
        s.submit("side")
        b = s.submit("both")["pool"]
        asked = []
        supplies.Suppliers(s.home, ask=lambda ref, ids, **kw: asked.append(sorted(ids.values())) or machines.poll(ref, ids, **kw)).judge(self.log(b))
        self.assertEqual(asked, [["1", "2"]])

    def test_a_worker_at_its_time_limit_says_what_it_waited_for(self):
        s = self.study
        a, b = s.submit("mesh")["pool"], s.submit("solve")["pool"]
        self.work(b, walltime=0)
        self.gone("2", state="COMPLETED")
        report = s.collect(b)[b]
        self.assertEqual(report["unfinished"], ["make-solve"])
        self.assertIn(f"still waited for make-mesh from batch {a}", report["stopped"])

    def test_an_input_that_is_set_back_counts_even_if_the_next_submit_is_refused(self):
        s = self.study
        s.run("mesh")
        s.value("size", 2)
        a, b = s.submit("mesh")["pool"], s.submit("solve")["pool"]
        s.value("size", 1)
        with self.assertRaisesRegex(Error, "still working on|different recipe"):
            s.submit("solve")
        self.assertIn("digest", self.log(b).at["data mesh"])
        self.cancelled(a, "1")
        self.soon(b)
        self.gone("2", state="COMPLETED")
        s.collect(b)
        self.assertEqual((s.read("solve"), self.state("solve")), (b"MESH 1\n", "current"))

    def test_a_twin_and_its_sibling_are_corrected_together(self):
        """The twins share one command in the new batch. The waiting batch knows them by their own names."""
        s = self.study
        self.declare_mesh(": {n:value}; exit 3")
        s.clone("make-mesh", name="also", outputs={"o": "mesh2"})
        s.template("both", ["sh", "-c", "cat {x:path} {y:path} > {o}"], outputs=["o"])
        s.use("both", name="make-both", inputs={"x": "mesh", "y": "mesh2"}, outputs={"o": "both"})
        a, b = s.submit("mesh", "mesh2")["pool"], s.submit("both")["pool"]
        self.work(a)
        self.gone("1")
        s.collect(a)
        self.declare_mesh()
        again = s.submit("both")
        self.assertEqual(again["feeds"], ["make-both"])
        self.work(again["pool"])
        self.work(b)
        self.gone("2", "3", state="COMPLETED")
        self.assertEqual(s.collect(b)[b]["ran"], ["make-both"])
        self.assertTrue(s.check("both")["current"])

    def test_only_work_that_uses_the_new_results_is_said_to_use_them(self):
        s = self.study
        s.use("mesh", name="make-other", inputs={"n": 5}, outputs={"o": "other"})
        s.submit("mesh")
        self.assertNotIn("elsewhere", s.submit())  # It has all that is left, and waits for the mesh.
        s.use("mesh", name="make-third", inputs={"n": 6}, outputs={"o": "third"})
        report = s.submit()
        self.assertEqual(report["operations"], ["make-third"])
        self.assertNotIn("feeds", report)
        self.assertNotIn("uses the new results", "\n".join(text._elsewhere(report)))

    def test_a_solve_that_waits_for_a_repeat_on_purpose(self):
        s = self.study
        s.run("solve")
        report = s.submit("mesh", "solve", fresh=True)
        self.assertEqual(report["operations"], ["make-mesh", "make-solve"])
        self.work(report["pool"])
        self.gone("1", state="COMPLETED")
        self.assertEqual(s.collect(report["pool"])[report["pool"]]["ran"], ["make-mesh", "make-solve"])

    def test_a_stored_copy_that_shows_up_late(self):
        s = self.study
        a, b = s.submit("mesh")["pool"], s.submit("solve")["pool"]
        self.work(a)
        result = json.loads((s.home / "batches" / a / "results/0").read_bytes())
        copy = s.blobs.path(result["outputs"]["o"])
        copy.rename(copy.with_name("hidden"))
        worker = self.worker(s.home / "batches" / b, "--cores", "1")
        self.addCleanup(worker.kill)
        self.wait_for(lambda: list((s.home / "batches" / b / "claims").iterdir()))
        copy.with_name("hidden").rename(copy)
        self.assertEqual(worker.wait(15), 0)
        self.gone("1", "2", state="COMPLETED")
        self.assertEqual(s.collect(b)[b]["ran"], ["make-solve"])


class Conditions(Base):
    """What holds back the jobs of a new pool."""

    def condition(self, job):
        return [arg for arg in self.args(job) if "depend" in arg]

    def test_a_worker_that_signed_off_is_no_condition(self):
        s = self.study
        a = s.submit("mesh", jobs=2)["pool"]
        engine.save(s.home / "batches" / a / "workers/old", dict(engine._identity(), id="old", slot=0, left=True))
        s.submit("solve")
        self.assertEqual(self.condition(3), ["--dependency=afterany:2"])

    def test_a_local_parent_does_not_remove_the_condition_on_another(self):
        s = self.study
        s.template("both", ["sh", "-c", "cat {x:path} {y:path} > {o}"], outputs=["o"])
        s.use("mesh", name="make-side", inputs={"n": 7}, outputs={"o": "side"})
        s.use("both", name="make-both", inputs={"x": "mesh", "y": "side"}, outputs={"o": "both"})
        batch = s._batch(s._plan("side"))
        s.submit("mesh")
        report = s.submit("both")
        self.assertEqual(report["awaits"].keys(), {"make-mesh", "make-side"})
        self.assertIn(batch.name, report["awaits"].values())
        self.assertEqual(self.condition(2), ["--dependency=afterany:1"])

    def test_a_pool_that_only_waits_for_a_start_can_supply_the_other(self):
        s = self.study
        a = s.submit("mesh", idle_seconds=60)["pool"]
        b = s.submit("solve")["pool"]
        self.assertEqual(self.condition(2), ["--dependency=after:1"])
        self.assertEqual(s.add(a, "plot")["awaits"], {"make-solve": b})

    def test_an_abbreviated_condition_of_your_own(self):
        s = self.study
        s.submit("mesh")
        s.submit("solve", extra=["--depend=singleton"])
        self.assertEqual(self.condition(2), ["--depend=singleton"])
        self.assertFalse(slurm.conditional([{"extra": ["--deadline=now", "--delay-boot=1"]}]))


class OneSlurmPool(SlurmCase):
    def setUp(self):
        super().setUp()
        self.gate = self.root / "gate"
        self.commands(f"while [ {{n:value}} = 0 ] && [ ! -e {self.gate} ]; do sleep 0.01; done; "
                      "[ {n:value} != 3 ] || exit 3; echo {n:value} > {o}", 2, seconds=30)
        self.study.template("both", ["sh", "-c", "cat {x:path} {y:path} > {o}"], outputs=["o"])
        self.study.use("both", name="child", inputs={"x": "o0", "y": "o1"}, outputs={"o": "both"})
        self.pool = self.study.submit("o0", cores=2, idle_seconds=30)["pool"]
        self.addCleanup(self.stop)

    def stop(self):
        if self.pool in self.study.status()["running"]:
            self.study.cancel(self.pool)
            self.finish(self.pool)

    def part(self, name):
        return self.study.collect(self.pool)[self.pool]["additions"][name]

    def test_a_parent_is_corrected_while_the_child_is_pending(self):
        """The slow parent keeps the child pending. It has the first result of the other one already."""
        s, pool = self.study, self.pool
        first = s.add(pool, "o1")["batch"]
        self.wait_for(lambda: self.part(first)["ran"])
        child = s.add(pool, "both")
        self.assertEqual((child["operations"], child["awaits"]), (["child"], {"w0": pool}))
        s.value("w1.n", 9)
        newer = s.add(pool, "o1")["batch"]
        self.wait_for(lambda: self.part(newer)["ran"])
        self.assertEqual(self.part(child["batch"])["unfinished"], ["child"])
        with self.assertRaisesRegex(Error, "different recipe, input"):
            s.add(pool, "both")
        self.gate.touch()
        self.wait_for(lambda: self.part(child["batch"])["ran"])
        self.assertEqual((s.read("both"), s.show("both")["state"]), (b"0\n1\n", "out of date"))
        self.assertEqual(s.add(pool, "both")["operations"], ["child"])
        s.close_pool(pool)
        self.assertTrue(self.finish(pool)["succeeded"])
        self.assertEqual((s.read("both"), s.show("both")["state"]), (b"0\n9\n", "current"))

    def test_the_child_runs_after_an_unrelated_case_was_corrected(self):
        s, pool = self.study, self.pool
        self.upper("o0", "single")
        child = s.add(pool, "single")["batch"]
        s.value("w1.n", 9)
        other = s.add(pool, "o1")["batch"]
        self.wait_for(lambda: self.part(other)["ran"])
        self.assertEqual(self.part(child)["unfinished"], ["make-single"])
        self.gate.touch()
        self.wait_for(lambda: self.part(child)["ran"])
        self.assertEqual((s.read("single"), s.show("single")["state"]), (b"0\n", "current"))

    def test_a_parent_fails_and_is_corrected_while_another_runs(self):
        s, pool = self.study, self.pool
        s.value("w1.n", 3)
        s.add(pool, "o1")
        child = s.add(pool, "both")["batch"]
        self.wait_for(lambda: self.part(child)["blocked"])
        self.assertIn("w1 failed", self.part(child)["awaits"]["w1"]["error"])
        s.value("w1.n", 5)
        again = s.add(pool, "both")
        self.assertEqual((again["operations"], again["awaits"]), (["w1", "child"], {"w0": pool}))
        self.gate.touch()
        s.close_pool(pool)
        self.assertEqual(self.finish(pool)["additions"][again["batch"]]["ran"], ["w1", "child"])
        self.assertEqual((s.read("both"), s.show("both")["state"]), (b"0\n5\n", "current"))


class StaleListing:
    """Reads of these files fail as if this client had cached their absence, until it asks the server."""

    def __init__(self, test, wanted):
        self.hidden, self.wanted = True, wanted
        read, make = Path.read_bytes, Path.mkdir

        def read_bytes(path):
            if self.hidden and wanted(path) and path.is_file():
                raise FileNotFoundError(path)
            return read(path)

        def mkdir(path, *args, **kw):
            try:
                return make(path, *args, **kw)
            except FileExistsError:
                if wanted(path):
                    self.hidden = False
                raise

        for name, new in (("read_bytes", read_bytes), ("mkdir", mkdir)):
            patch = mock.patch.object(Path, name, new)
            patch.start()
            test.addCleanup(patch.stop)


class Hidden(Base):
    def test_the_final_collection_asks_the_server_what_was_supplied(self):
        s = self.study
        self.declare_mesh(": {n:value}; exit 3")
        a, b = s.submit("mesh")["pool"], s.submit("solve")["pool"]
        self.work(a)
        self.work(b)
        self.gone("1", "2")
        StaleListing(self, lambda path: path.parent.name == "supplies")
        for _ in range(2):
            try:
                report = s.collect(b)[b]
                break
            except Error as exc:
                self.assertIn("Collect again", str(exc))
        self.assertEqual(report["blocked"], ["make-solve"])
        self.assertIn("Exit status 3", report["awaits"]["make-mesh"]["error"])

    def test_a_result_is_not_imported_before_the_input_that_it_used_is_visible(self):
        s = self.study
        a, b = s.submit("mesh")["pool"], s.submit("solve")["pool"]
        self.work(a)
        self.work(b)
        StaleListing(self, lambda path: path.parent.name == "supplies")
        report = s.collect(b)[b]  # Slurm still lists the job, so this is not the final collection.
        self.assertEqual((report["running"], report["ran"]), (True, []))
        self.gone("1", "2", state="COMPLETED")
        self.assertEqual(s.collect(b)[b]["ran"], ["make-solve"])
        self.assertEqual(self.states("mesh", "solve"), {"mesh": "current", "solve": "current"})


class MixedWaits(MixedCase):
    def test_two_pools_do_not_wait_for_each_other_after_a_lost_worker(self):
        self.chain()
        s = self.study
        s.template("draw", ["sh", "-c", "cat {src:path} > {out}"], outputs=["out"], resources={"gpus": 1})
        s.use("draw", name="do-draw", inputs={"src": "solve"}, outputs={"out": "draw"})
        a = s.submit("mesh", workers=[CPU, GPU])["pool"]
        b = s.submit("solve", workers=[dict(GPU, extra=["--dependency=singleton"])])["pool"]
        s.add(a, "draw")
        (self.home / "queue").write_text("2 RUNNING\n3 RUNNING\n")
        self.script("sacct", f"echo '1|praxic-{a}|NODE_FAIL'")
        workers = [self.start(2), self.start(3)]
        self.assertEqual([w.wait(25) for w in workers], [0, 0])
        self.assertEqual(self.end(b)["blocked"], ["do-solve"])
        self.assertEqual(s.collect(a)[a]["unfinished"], ["do-mesh"])
