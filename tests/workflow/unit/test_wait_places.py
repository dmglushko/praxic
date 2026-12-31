"""Whether a wait gets what it needs, for each data item: repeats, moved outputs, hidden files and dead batches."""

import os
import platform
import time
from pathlib import Path
from unittest import mock

from praxic import Error, cli, text
from praxic.workflow import engine, slurm, supplies
from tests.workflow.helpers import CPU, GPU, MixedCase, SlurmCase
from tests.workflow.unit.test_supplies import QueueCase
from tests.workflow.unit.test_waits import Base, StaleListing


class HiddenResults:
    """Listings leave out these results, as if this client had cached them. Asking for one by name helps
    only after an exclusive creation has reached the server."""

    def __init__(self, test, wanted):
        self.told, self.patches = set(), []
        listdir, read, make = os.listdir, Path.read_bytes, Path.mkdir

        def hidden(path):
            return wanted(path) and path not in self.told

        def list_(path="."):
            return [n for n in listdir(path) if not wanted(Path(path) / n)]

        def read_bytes(path):
            if hidden(path):
                raise FileNotFoundError(path)
            return read(path)

        def mkdir(path, *args, **kw):
            try:
                return make(path, *args, **kw)
            except FileExistsError:
                self.told.add(path)
                raise

        for owner, name, new in ((os, "listdir", list_), (Path, "read_bytes", read_bytes), (Path, "mkdir", mkdir)):
            patch = mock.patch.object(owner, name, new)
            patch.start()
            self.patches.append(patch)
        test.addCleanup(self.stop)

    def stop(self):
        while self.patches:
            self.patches.pop().stop()


def sign_off(pool):
    engine.save(pool / "workers/old", dict(id="old", slot=0, host="node7", pid=1, start_ticks=1, beat=3, left=True,
                                           reason="walltime"))


class Places(Base):
    def two_outputs(self, script="echo a {n:value} > {a}; echo b > {b}"):
        s = self.study
        s.template("pair", ["sh", "-c", script], outputs=["a", "b"])
        s.use("pair", name="make-pair", inputs={"n": "size"}, outputs={"a": "left", "b": "right"})
        s.template("both", ["sh", "-c", "cat {x:path} {y:path} > {o}"], outputs=["o"])
        self.join()

    def join(self):
        self.study.use("both", name="join", inputs={"x": "left", "y": "right"}, outputs={"o": "joined"})

    # 1

    def test_work_on_a_repeat_never_uses_the_old_result(self):
        s = self.study
        runs = self.root / "runs"
        self.declare_mesh(f"echo x >> {runs}; wc -l < {runs} > {{o}}; : {{n:value}}")
        s.run("solve")
        self.assertEqual(s.read("solve"), b"1\n")
        a = s.submit("mesh", fresh=True)["pool"]
        report = s.submit("mesh", "solve", fresh=True)
        b = report["pool"]
        self.assertEqual((report["operations"], report["awaits"]), (["make-solve"], {"make-mesh": a}))
        self.work(a)
        self.work(b)
        self.gone("1", "2", state="COMPLETED")
        self.assertEqual(s.collect(b)[b]["ran"], ["make-solve"])
        self.assertEqual((s.read("solve"), self.state("solve")), (b"2\n", "current"))

    def test_work_on_a_repeat_that_fails_is_blocked(self):
        s = self.study
        s.run("solve")
        a = s.submit("mesh", fresh=True)["pool"]
        b = s.submit("mesh", "solve", fresh=True)["pool"]
        self.cancelled(a, "1")
        s.collect(a)
        self.soon(b)
        self.gone("2", state="COMPLETED")
        report = s.collect(b)[b]
        self.assertEqual((report["blocked"], report["succeeded"]), (["make-solve"], False))

    # 2

    def test_an_unreadable_archive_is_not_a_missing_one(self):
        s = self.study
        a, b = s.submit("mesh")["pool"], s.submit("solve")["pool"]
        self.gone("1")
        s.collect(a)
        manifest = s.home / "history" / a / "manifest.json"
        stat = os.stat

        def unreadable(path, *args, **options):
            if path == manifest:
                raise PermissionError(path)
            return stat(path, *args, **options)

        with mock.patch.object(os, "stat", unreadable):
            s.collect(b)
        self.assertEqual(self.log(b).at["data mesh"]["batch"], a)

    def test_an_unreadable_cancel_marker_does_not_prevent_collecting_the_waiting_batch(self):
        s = self.study
        a, b = s.submit("mesh")["pool"], s.submit("solve")["pool"]
        marker = s.batches.path(a) / "cancel"
        exists = Path.exists

        def unreadable(path):
            if path == marker:
                raise PermissionError(path)
            return exists(path)

        with mock.patch.object(Path, "exists", unreadable):
            self.assertIn(a, s.collect(b)[b]["waiting"]["make-solve"])

    def test_a_cached_listing_of_an_archive_does_not_end_a_wait(self):
        s = self.study
        a, b = s.submit("mesh")["pool"], s.submit("solve")["pool"]
        self.work(a)
        self.gone("1", state="COMPLETED")
        s.collect(a)
        HiddenResults(self, lambda path: path.parent == s.home / "history" / a / "results")
        self.assertEqual([m["status"] for m in self.settle(b).values()], ["supplied"])

    # 3

    def circle(self, last):
        """The operation ``last`` waited for the mesh, and is now declared as what makes it."""
        s = self.study
        self.declare_mesh(": {n:value}; exit 3")
        a, b, c = (s.submit(name)["pool"] for name in ("mesh", "solve", "plot"))
        self.work(a)
        self.gone("1")
        s.collect(a)
        s.remove("mesh", cascade=True)
        s.use("upper", name=last, inputs={"x": "size"}, outputs={"y": "mesh"})
        s.collect(b)
        self.assertEqual(self.log(b).at["data mesh"]["batch"], a)
        self.soon(b)
        self.soon(c)
        self.gone("2", "3")
        self.assertEqual((s.collect(b)[b]["blocked"], s.collect(c)[c]["blocked"]), (["make-solve"], ["make-plot"]))

    def test_a_command_never_waits_for_itself(self):
        self.circle("make-solve")

    def test_commands_of_two_batches_never_wait_for_each_other(self):
        self.circle("make-plot")

    # 4

    def test_a_correction_goes_on_while_workers_write(self):
        s = self.study
        names = [f"m{i}" for i in range(8)]
        for i, name in enumerate(names):
            s.use("mesh", name=f"make-{name}", inputs={"n": f"n{i}"} if s.value(f"n{i}", i) else {}, outputs={"o": name})
        s.template("all", ["sh", "-c", "cat " + " ".join(f"{{{n}:path}}" for n in names) + " > {o}"], outputs=["o"])
        s.use("all", name="make-all", inputs={n: n for n in names}, outputs={"o": "all"})
        s.run("m0")
        s.value("n0", 100)
        old = s.submit("m0")["pool"]
        a, b = s.submit(*names[1:])["pool"], s.submit("all")["pool"]
        folder, worker = s.home / "batches" / a, supplies.Suppliers(s.home, ask=slurm.Scheduler)
        publish, late = engine._publish, []

        def slow(path, value, **options):
            if path.parent.name == "supplies" and len(late) < 5:
                late.append(None)
                self.finish_one(folder, list(engine.load(folder)["tasks"]).index(f"make-m{len(late)}"))
                with mock.patch.object(engine, "_publish", publish):
                    supplies.settle(self.log(b), worker)
            return publish(path, value, **options)

        self.assertEqual(self.log(b).at["data m0"]["batch"], old)
        s.value("n0", 0)
        with mock.patch.object(engine, "_publish", slow):
            s.collect(b)
        log = self.log(b)
        self.assertEqual((len(late), len(log.made)), (5, 5))
        self.assertEqual(log.at["data m0"]["digest"], s.run_of("m0")["digest"])

    def test_a_correction_that_does_not_arrive_is_reported(self):
        """A worker gives up while the client corrects the input, and the client cannot see that yet."""
        s = self.study
        self.declare_mesh(": {n:value}; exit 3")
        a, b = s.submit("mesh")["pool"], s.submit("solve")["pool"]
        self.work(a)
        self.gone("1")
        s.collect(a)
        self.declare_mesh()
        self.settle(b)
        StaleListing(self, lambda path: path.parent.name == "supplies")
        report = s.submit("solve")
        self.assertEqual((report["elsewhere"], report["unreached"]), ({"make-solve": b}, ["make-solve"]))
        self.assertNotIn("feeds", report)
        self.assertRegex(str(report["warnings"]), f"will not use it.*{b}")
        self.assertTrue(cli._unhappy(mock.Mock(command="submit"), report))

    def finish_one(self, folder, index):
        name, task = list(engine.load(folder)["tasks"].items())[index]
        made = {p: self.study.blobs.put(name) for p in task["outputs"]}
        inputs = {p: ref["blob"] for p, ref in task["inputs"].items()}
        facts = {"host": platform.node(), "returncode": 0, "log_file": f"logs/{index}-{'0' * 16}", "started": 1, "seconds": 1}
        engine.save(folder / "results" / str(index),
                    {"status": "ran", "inputs": inputs, "outputs": made, "facts": facts, "finished": time.time()})

    # 5

    def test_another_output_of_the_same_supplier_is_another_request(self):
        s = self.study
        self.two_outputs()
        self.upper("left", "up")
        a, b = s.submit("left", "right")["pool"], s.submit("up", idle_seconds=60)["pool"]
        self.work(a)
        self.settle(b)
        self.upper("right", "up")
        with self.assertRaisesRegex(Error, "different recipe, input"):
            s.add(b, "up")
        self.upper("up", "top")
        with self.assertRaisesRegex(Error, "different recipe, input"):
            s.submit("top")

    def test_outputs_that_swap_their_names(self):
        s = self.study
        self.two_outputs()
        self.upper("left", "up")
        a, b = s.submit("left", "right")["pool"], s.submit("up", idle_seconds=60)["pool"]
        self.work(a)
        self.settle(b)
        s.remove("make-pair", cascade=True)
        s.use("pair", name="make-pair", inputs={"n": "size"}, outputs={"a": "right", "b": "left"})
        self.upper("left", "up")
        with self.assertRaisesRegex(Error, "different recipe, input"):
            s.add(b, "up")

    # 6

    def test_a_supplier_that_is_split_in_two(self):
        s = self.study
        self.two_outputs(": {n:value}; exit 3 # {a} {b}")
        a, b = s.submit("left", "right")["pool"], s.submit("joined")["pool"]
        self.work(a)
        self.gone("1")
        s.collect(a)
        s.remove("make-pair", cascade=True)
        s.use("mesh", name="make-left", inputs={"n": "size"}, outputs={"o": "left"})
        s.use("mesh", name="make-right", inputs={"n": 7}, outputs={"o": "right"})
        self.join()
        c = s.submit("joined")
        self.assertEqual((c["elsewhere"], c["feeds"]), ({"join": b}, ["join"]))
        self.work(c["pool"])
        self.soon(b)
        self.gone("2", "3", state="COMPLETED")
        self.assertEqual(s.collect(b)[b]["ran"], ["join"])
        self.assertEqual((s.read("joined"), self.state("joined")), (b"mesh 1\nmesh 7\n", "current"))

    # 7

    def test_the_output_of_a_twin_is_kept_although_its_result_shows_up_late(self):
        s = self.study
        s.template("mesh", ["sh", "-c", "echo mesh {n:value} > {o}; echo log > {log}"], outputs=["o", "log"])
        s.use("mesh", name="make-mesh", inputs={"n": "size"}, outputs={"o": "mesh", "log": "log"})
        s.clone("make-mesh", name="also", outputs={"o": "mesh2", "log": "log2"})
        self.upper("log2", "solve2")
        a, b = s.submit("mesh", "mesh2")["pool"], s.submit("solve2")["pool"]
        self.work(a)
        self.work(b)
        self.gone("2", state="COMPLETED")
        hidden = HiddenResults(self, lambda path: path.parent == s.home / "batches" / a / "results")
        s.collect(b)
        hidden.stop()
        self.gone("1", "2", state="COMPLETED")
        s.collect()
        self.assertEqual(self.states("log2", "solve2"), {"log2": "current", "solve2": "current"})

    # 8

    def test_a_worker_that_signed_off_counts_without_squeue(self):
        s = self.study
        a, b = s.submit("mesh")["pool"], s.submit("solve")["pool"]
        for name in ("squeue", "sacct"):
            self.script(name, "exit 127")
        suppliers, log = supplies.Suppliers(s.home, ask=slurm.Scheduler), self.log(b)
        with mock.patch.object(time, "monotonic", return_value=1000) as clock:
            self.assertEqual(suppliers.judge(log), {})
            sign_off(s.home / "batches" / a)
            clock.return_value += 6
            self.assertEqual([a["status"] for a in suppliers.judge(log).values()], ["unfinished"])

    # 9

    def test_one_receipt_covers_all_that_was_requested(self):
        s = self.study
        s.use("mesh", name="make-other", inputs={"n": 5}, outputs={"o": "other"})
        a = s.submit("mesh", idle_seconds=60)["pool"]
        part = s.add(a, "other")["batch"]
        self.assertEqual(s.add(a, "other")["batch"], part)
        with self.assertRaisesRegex(Error, "is still working on"):
            s.add(a, "other", "mesh")

    # 10

    def test_nothing_is_left_to_a_cancelled_batch(self):
        s = self.study
        self.declare_mesh(": {n:value}; exit 3")
        a, b = s.submit("mesh")["pool"], s.submit("solve")["pool"]
        self.work(a)
        self.gone("1")
        s.collect(a)
        self.script("scancel", "true")
        s.cancel(b)
        self.declare_mesh()
        with self.assertRaisesRegex(Error, f"{b} was cancelled"):
            s.submit("solve")

    # 11

    def test_a_run_is_interrupted_after_its_input_came_from_elsewhere(self):
        report = dict(ran=[], reused=[], failed={}, blocked=[], unfinished=["make-solve"], succeeded=False,
                      current=False, problems={}, awaits={"make-mesh": {"state": "waiting"}})
        self.assertIn("make-solve", text.render("run", report))


class OnePool(SlurmCase):
    def setUp(self):
        super().setUp()
        self.commands("[ {n:value} != 0 ] || exit 3; echo {n:value} > {o}", 2)
        self.pool = self.study.submit("o0", idle_seconds=30)["pool"]
        self.addCleanup(self.stop)

    def stop(self):
        if self.pool in self.study.status()["running"]:
            self.study.cancel(self.pool)
            self.finish(self.pool)

    # small

    def test_a_parent_that_failed_already_is_refused(self):
        s = self.study
        self.upper("o0", "child")
        results = s.home / "batches" / self.pool / "results"
        self.wait_for(lambda: list(results.glob("[0-9]")))
        with self.assertRaisesRegex(Error, "w0 failed.*collect"):
            s.add(self.pool, "child")


class MixedPlaces(MixedCase):
    # 2

    def test_the_missing_input_is_what_the_server_is_asked_for(self):
        """The CPU job is gone, but it had finished the mesh. The GPU job has yet to do the solve."""
        self.chain()
        s = self.study
        a = s.submit("mesh", "solve", workers=[CPU, GPU])["pool"]
        s.template("draw", ["sh", "-c", "cat {src:path} > {out}"], outputs=["out"])
        s.use("draw", name="do-draw", inputs={"src": "solve"}, outputs={"out": "draw"})
        b = s.submit("draw", workers=[CPU])["pool"]
        folder = s.home / "batches" / a
        index = list(engine.load(folder)["tasks"]).index("do-mesh")
        Places.finish_one(self, folder, index)
        (self.home / "queue").write_text("2 RUNNING\n3 PENDING\n")
        self.script("sacct", f"echo '1|praxic-{a}|NODE_FAIL'")
        HiddenResults(self, lambda path: path == folder / "results" / str(index))
        self.assertEqual(Base.settle(self, b), {})

    log = QueueCase.log

    # 8

    def test_a_mixed_pool_without_squeue_notices_who_signed_off(self):
        """The GPU job must not stay for a mesh that the CPU job left behind."""
        self.chain()
        s = self.study
        pool = s.submit("mesh", "solve", workers=[CPU, GPU])["pool"]
        folder = s.home / "batches" / pool
        for name in ("squeue", "sacct"):
            self.script(name, "exit 127")
            (self.home / name).chmod(0o755)
        gpu = self.start(2)
        time.sleep(3)
        sign_off(folder)
        self.assertEqual(gpu.wait(15), 0)
