"""Work that waits for results of another batch, with every step under control."""

import shutil
from unittest import mock

from praxic import Error, open_study, text
from praxic.workflow import engine, machines, supplies
from tests.helpers import own
from tests.workflow.helpers import MixedCase, SlurmCase


class QueueCase(SlurmCase):
    """Slurm accepts jobs 1, 2, ... and lists them as pending. The tests do their work."""

    def setUp(self):
        super().setUp()
        self.script("sbatch", f"""
cd {self.home}
n=$(($(ls *.args 2>/dev/null | wc -l)+1))
printf '%s\\n' "$@" > "$n.args"
echo "$n PENDING $(sed -n 's/--job-name=//p' "$n.args")" >> queue
echo "$n" """)
        self.script("squeue", f"cat {self.home}/queue")
        s = self.study
        s.value("size", 1)
        self.declare_mesh()
        s.use("mesh", name="make-mesh", inputs={"n": "size"}, outputs={"o": "mesh"})
        self.upper("mesh", "solve")
        self.upper("solve", "plot")

    def declare_mesh(self, script="echo mesh {n:value} > {o}"):
        self.study.template("mesh", ["sh", "-c", script], outputs=["o"])

    def gone(self, *jobs, state="FAILED"):
        """These jobs left the queue."""
        queue = self.home / "queue"
        queue.write_text("".join(line for line in queue.read_text().splitlines(True) if line.split()[0] not in jobs))
        names = {job: next(arg.split("=", 1)[1] for arg in self.args(job) if arg.startswith("--job-name="))
                 for job in jobs}
        self.script("sacct", "\n".join(f"echo '{job}|{names[job]}|{state}'" for job in jobs))

    def work(self, pool, **options):
        engine.work(self.study.home / "batches" / pool, cores=1, **options)

    def states(self, *names):
        return {n: self.study.show(n)["state"] for n in names}

    def args(self, job):
        return (self.home / f"{job}.args").read_text().splitlines()

    def log(self, pool):
        folder = self.study.home / "batches" / pool
        return supplies.Log(folder, engine.load(folder)).read()

    def answer(self, pool, ask=None):
        return supplies.Suppliers(self.study.home, ask=ask).judge(self.log(pool))


class Supplies(QueueCase):
    def test_a_chain_over_three_pools_in_any_order_of_collection(self):
        s = self.study
        a = s.submit("mesh")["pool"]
        second = s.submit("solve")
        b, c = second["pool"], s.submit("plot")["pool"]
        self.assertEqual((second["operations"], second["awaits"]), (["make-solve"], {"make-mesh": a}))
        self.assertIn("--dependency=afterany:1", self.args(2))
        self.assertIn("--dependency=afterany:2", self.args(3))
        self.assertIn(f"Waiting for make-mesh in batch {a}", text.render("status", s.status()))
        self.assertIn("Waiting for make-mesh", s.status()["pools"][b]["waiting"]["make-solve"])
        self.assertIn("Waiting for make-solve", s.show("plot")["pending"]["waiting"])
        for pool in (a, b, c):
            self.work(pool)
        self.gone("1", "2", "3", state="COMPLETED")
        report = s.collect(c)[c]
        self.assertTrue(report["succeeded"])
        self.assertEqual(report["awaits"]["make-solve"], {"batch": b, "state": "supplied"})
        self.assertEqual(self.states("mesh", "solve", "plot"), dict.fromkeys(("mesh", "solve", "plot"), "current"))
        for pool in (b, a):
            self.assertEqual(len(s.collect(pool)[pool]["ran"]), 1)
        self.assertEqual(self.states("mesh", "solve", "plot"), dict.fromkeys(("mesh", "solve", "plot"), "current"))
        self.assertEqual((s.read("plot"), s.run("plot")["ran"]), (b"MESH 1\n", []))

    def test_a_result_that_replaces_an_older_one_is_kept_when_the_child_is_collected_first(self):
        s = self.study
        s.run("solve")
        s.value("size", 2)
        a, b = s.submit("mesh")["pool"], s.submit("solve")["pool"]
        self.work(a)
        self.work(b)
        self.gone("2", state="COMPLETED")
        s.collect(b)
        self.assertEqual((s.read("solve"), self.state("solve")), (b"MESH 2\n", "current"))
        self.assertTrue(s.collect(a)[a]["running"])

    def test_a_correction_reaches_work_that_has_not_started(self):
        s = self.study
        self.declare_mesh(": {n:value}; exit 3")
        a, b = s.submit("mesh")["pool"], s.submit("solve")["pool"]
        self.work(a)
        self.gone("1")
        with self.assertRaisesRegex(Error, "Earlier work failed"):
            s.submit("solve")
        waiting = s.status()["pools"][b]["waiting"]["make-solve"]
        self.assertRegex(waiting, f"make-mesh failed in batch {a}. Exit status 3.*run mesh again")
        self.declare_mesh("echo better {n:value} > {o}")
        again = s.submit("solve")
        self.assertEqual((again["operations"], again["elsewhere"]), (["make-mesh"], {"make-solve": b}))
        self.assertIn(f"Waiting for make-mesh in batch {again['pool']}",
                      s.status()["pools"][b]["waiting"]["make-solve"])
        with self.assertRaisesRegex(Error, "still working on"):
            s.submit("solve")
        self.work(again["pool"])
        self.work(b)
        self.gone("2", "3", state="COMPLETED")
        self.assertTrue(s.collect(b)[b]["succeeded"])
        self.assertEqual((s.read("solve"), self.state("solve")), (b"BETTER 1\n", "current"))

    def test_a_value_that_the_study_has_already_ends_the_wait(self):
        s = self.study
        s.run("mesh")
        s.value("size", 2)
        a, b = s.submit("mesh")["pool"], s.submit("solve")["pool"]
        self.script("scancel", "true")
        s.cancel(a)
        self.gone("1", state="CANCELLED")
        s.collect(a)
        s.value("size", 1)
        s.collect(b)  # Any change to the batches passes on what the graph knows now.
        self.work(b)
        self.gone("2", state="COMPLETED")
        s.collect(b)
        self.assertEqual((s.read("solve"), self.state("solve")), (b"MESH 1\n", "current"))

    def test_lost_suppliers(self):
        """The parent never ran, for one reason or another. The child says so and does not wait forever."""
        s = self.study

        def cancel(a):
            self.script("scancel", "true")
            self.assertIn(f"make-mesh for batch {b}", str(s.cancel(a)["warnings"]))
            self.gone(a_job, state="CANCELLED")

        def die(a):
            self.gone(a_job, state="NODE_FAIL")

        def aside(a):
            self.gone(a_job)
            s.collect(a, set_aside=True)

        def collected(a):
            self.gone(a_job)
            s.collect(a)

        for n, (lose, why) in enumerate((
                (cancel, "was cancelled before make-mesh finished"), (die, "ended before make-mesh finished"),
                (aside, "files of batch .* are gone"), (collected, "ended before make-mesh finished"))):
            with self.subTest(why=why, n=n):
                a_job, b_job = str(2 * n + 1), str(2 * n + 2)
                a, b = s.submit("mesh")["pool"], s.submit("solve", "plot")["pool"]
                lose(a)
                self.work(b)
                self.gone(a_job, b_job)
                report = s.collect(b)[b]
                self.assertEqual(report["blocked"], ["make-solve", "make-plot"])
                self.assertFalse(report["succeeded"])
                self.assertRegex(report["awaits"]["make-mesh"]["error"], why)
                self.assertEqual(self.states("solve", "plot"), {"solve": "not run", "plot": "not run"})
                s.collect()
        self.assertEqual(s.run("plot")["ran"], ["make-mesh", "make-solve", "make-plot"])

    def test_a_parent_that_was_blocked_itself(self):
        s = self.study
        self.declare_mesh(": {n:value}; exit 3")
        a, b = s.submit("solve")["pool"], s.submit("plot")["pool"]
        self.work(a)
        self.work(b)
        self.gone("1", "2")
        self.assertEqual(s.collect(b)[b]["awaits"]["make-solve"]["state"], "blocked")
        self.assertEqual(self.states("mesh", "solve", "plot"), {"mesh": "failed", "solve": "blocked", "plot": "blocked"})
        self.assertEqual(s.check("plot")["blocked"]["make-plot"]["blocked_by"], "make-mesh")

    def test_a_changed_parent_is_not_taken_for_the_present_one(self):
        s = self.study
        a = s.submit("mesh")["pool"]
        s.value("size", 2)
        with self.assertRaisesRegex(Error, f"{a} works on a different.*make-mesh"):
            s.submit("solve")
        s.value("size", 1)
        b = s.submit("solve")["pool"]
        s.value("size", 2)
        self.work(a)
        self.work(b)
        self.gone("1", "2", state="COMPLETED")
        self.assertTrue(s.collect(b)[b]["succeeded"])
        self.assertEqual(self.states("mesh", "solve"), {"mesh": "out of date", "solve": "waiting"})
        self.assertEqual(s.run("solve")["ran"], ["make-mesh", "make-solve"])
        self.assertEqual(s.read("solve"), b"MESH 2\n")

    def test_an_unwritten_value_moves_with_an_archived_or_damaged_parent(self):
        s = self.study
        a, b = s.submit("mesh")["pool"], s.submit("solve")["pool"]
        self.work(a)
        result = s.home / "batches" / a / "results/0"
        good = result.read_bytes()
        for worker in (s.home / "batches" / a / "workers").iterdir():
            worker.unlink()  # as if it were still there
        result.write_bytes(b"{")
        self.assertEqual(self.answer(b), {})  # It can be repaired while a job is there.
        result.write_bytes(good)
        self.gone("1", state="COMPLETED")
        s.collect(a)
        self.assertEqual(self.answer(b)["data mesh"]["status"], "supplied")
        self.work(b)
        self.assertEqual(s.collect(b)[b]["ran"], ["make-solve"])

    def test_a_damaged_result_blocks_only_once_nobody_can_repair_it(self):
        s = self.study
        a, b = s.submit("mesh", idle_seconds=60)["pool"], s.submit("solve")["pool"]
        folder = s.home / "batches" / a
        (folder / "results/0").write_bytes(b"{")
        self.assertEqual(self.answer(b), {})
        self.gone("1")
        self.work(b)
        self.assertIn("Damaged", s.collect(b)[b]["awaits"]["make-mesh"]["error"])

    def test_a_damaged_result_in_the_same_pool_does_not_hold_its_worker(self):
        s = self.study
        a = s.submit("mesh")["pool"]
        part = s.add(a, "solve")["batch"]
        (s.home / "batches" / a / "results/0").write_bytes(b"{")
        self.work(a)
        self.gone("1")
        self.assertEqual(s.collect(a)[a]["additions"][part]["blocked"], ["make-solve"])

    def test_two_workers_use_one_value_and_run_it_once(self):
        s = self.study
        starts = self.root / "starts"
        s.template("upper", ["sh", "-c", f"echo x >> {starts}; cat {{x:path}} > {{y}}"], outputs=["y"])
        a, b = s.submit("mesh")["pool"], s.submit("solve")["pool"]
        workers = [self.worker(s.home / "batches" / b, "--cores", "1") for _ in range(3)]
        self.wait_for(lambda: len(list((s.home / "batches" / b / "workers").iterdir())) >= 3)
        self.work(a)
        self.assertEqual([w.wait(20) for w in workers], [0, 0, 0])
        self.assertEqual(starts.read_text(), "x\n")
        self.assertEqual(s.collect(b)[b]["ran"], ["make-solve"])

    def test_twins_and_a_reuse_of_an_output_nobody_asked_for(self):
        s = self.study
        s.clone("make-mesh", name="also", outputs={"o": "mesh2"})
        self.upper("mesh2", "solve2")
        a, b = s.submit("mesh", "mesh2")["pool"], s.submit("solve2")["pool"]
        self.work(a)
        self.work(b)
        self.gone("1", "2", state="COMPLETED")
        s.collect()
        self.assertEqual(self.states("mesh2", "solve2"), {"mesh2": "current", "solve2": "current"})

    def test_a_kept_open_pool_only_has_to_start_and_your_own_condition_wins(self):
        s = self.study
        s.submit("mesh", idle_seconds=60)
        preview = s.submit("solve", dry_run=True)
        self.assertIn("--dependency=after:1", preview["requests"][0]["sbatch"])
        self.assertEqual(preview["awaits"].keys(), {"make-mesh"})
        s.submit("solve", extra=["--dependency=singleton"])
        self.assertEqual([a for a in self.args(2) if "dependency" in a], ["--dependency=singleton"])
        s.value("free", 5)
        s.use("mesh", name="make-other", inputs={"n": "free"}, outputs={"o": "other"})
        s.submit("plot", "other")  # Something can start at once.
        self.assertNotIn("--dependency", "".join(self.args(3)))

    def test_only_jobs_that_can_still_end_are_a_condition(self):
        s = self.study
        a = s.submit("mesh", jobs=2)["pool"]
        self.gone("1")
        s.collect(a)
        s.submit("solve")
        self.assertIn("--dependency=afterany:2", self.args(3))

    def test_jobs_never_wait_for_each_other_in_a_circle(self):
        s = self.study
        a, b = s.submit("mesh")["pool"], s.submit("solve")["pool"]
        with self.assertRaisesRegex(Error, f"pool {b} start only after"):
            s.add(a, "plot")
        self.assertEqual(s.submit("plot")["operations"], ["make-plot"])

    def test_named_work_that_stays_elsewhere_is_refused_unless_it_belongs_to_the_step(self):
        s = self.study
        s.value("free", 5)
        s.use("mesh", name="make-other", inputs={"n": "free"}, outputs={"o": "other"})
        a = s.submit("mesh")["pool"]
        preview = s.submit("mesh", "other", dry_run=True)
        self.assertEqual((preview["run"], preview["elsewhere"]), (["make-other"], {"make-mesh": a}))
        self.assertEqual((list(preview["work_files"]), preview["requests"]), (["make-other"], []))
        self.assertIn(f"{a} is still working on make-mesh", str(preview["warnings"]))
        with self.assertRaisesRegex(Error, f"{a} is still working on make-mesh"):
            s.submit("mesh", "other")
        report = s.submit("mesh", "solve")
        self.assertEqual((report["operations"], report["awaits"]), (["make-solve"], {"make-mesh": a}))
        self.assertCountEqual(s.submit()["operations"], ["make-plot", "make-other"])  # all that is left

    def test_an_unknown_supplier_keeps_the_work_waiting_with_a_reason(self):
        s = self.study
        a, b = s.submit("mesh")["pool"], s.submit("solve")["pool"]
        self.script("squeue", "exit 1")
        self.assertEqual(self.answer(b, machines.poll), {})
        self.assertIn(a, s.status()["pools"][b]["waiting"]["make-solve"])

    def test_an_interrupted_client_leaves_the_wait_for_the_next_one(self):
        s = self.study
        self.declare_mesh(": {n:value}; exit 3")
        a, b = s.submit("mesh")["pool"], s.submit("solve")["pool"]
        self.work(a)
        self.gone("1")
        s.collect(a)
        self.declare_mesh()
        with mock.patch.object(s.batches, "redirect"):
            c = s.submit("mesh")["pool"]
        self.assertEqual(self.log(b).at["data mesh"]["batch"], a)
        with open_study(self.root) as other:
            other.collect(c)
        self.assertEqual(self.log(b).at["data mesh"]["batch"], c)

    def test_a_missing_archive_ends_the_wait(self):
        s = self.study
        a, b = s.submit("mesh")["pool"], s.submit("solve")["pool"]
        self.gone("1")
        s.collect(a)
        shutil.rmtree(s.home / "history" / a)
        s.collect(b)
        self.assertIn("files of batch", s.status()["pools"][b]["waiting"]["make-solve"])
        self.work(b)
        self.assertEqual(s.collect(b)[b]["blocked"], ["make-solve"])

    def test_a_dead_local_run(self):
        s = self.study
        batch = s._batch(s._plan("mesh"))
        report = s.submit("solve")
        self.assertEqual(report["awaits"], {"make-mesh": batch.name})
        self.assertNotIn("--dependency", "".join(self.args(1)))
        own(s, batch)
        self.work(report["pool"])
        self.gone("1")
        self.assertEqual(s.collect(report["pool"])[report["pool"]]["blocked"], ["make-solve"])


class MixedSupplies(MixedCase):
    def test_a_gpu_job_leaves_when_nobody_can_make_its_input_in_an_earlier_batch(self):
        """The mesh and the solve are batches of one pool, and the CPU job is lost."""
        self.chain()
        s = self.study
        pool = s.submit("mesh", workers=[dict(cores=1, memory=4096), dict(gpus=1, memory=2048)])["pool"]
        self.assertEqual(s.add(pool, "solve")["awaits"], {"do-mesh": pool})
        (self.home / "queue").write_text("2 RUNNING\n")
        self.script("sacct", f"echo '1|praxic-{pool}|NODE_FAIL'")
        folder = s.home / "batches" / pool
        engine.Worker(folder, cores=1, memory=2048, gpus=1, slot=1).work()
        report = self.end(pool)
        self.assertEqual((report["unfinished"], report["additions"][f"{pool}.1"]["blocked"]),
                         (["do-mesh"], ["do-solve"]))

    def test_a_gpu_job_stays_for_an_input_from_an_earlier_batch(self):
        self.chain()
        s = self.study
        pool = s.submit("mesh", workers=[dict(cores=1, memory=4096), dict(gpus=1, memory=2048)])["pool"]
        s.add(pool, "solve", "post")
        gpu, cpu = self.start(2), None
        self.wait_for(lambda: list((s.home / "batches" / pool / "workers").iterdir()))
        cpu = self.start(1)
        self.assertEqual([p.wait(20) for p in (gpu, cpu)], [0, 0])
        self.assertTrue(self.end(pool)["succeeded"])
        self.assertEqual(s.check("post")["current"], True)
