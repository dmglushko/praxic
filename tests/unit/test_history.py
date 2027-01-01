"""Private files survive separately from results, across copies and interrupted changes."""

import errno
import json
import os
import shutil
import tempfile
from pathlib import Path
from unittest.mock import patch

import praxic
from praxic import Error, history
from praxic.graph import records
from tests.helpers import stranded
from tests.machines import on
from tests.workflow.helpers import SOURCE, EngineCase, SlurmCase


def data(run, file="out-o"):
    return Path(run["files"][file]["path"]).read_bytes()


class History(EngineCase):
    def test_format_16_archived_failure_can_be_acknowledged(self):
        folder = self.root / "previous"
        with patch.object(records, "VERSION", 16), patch.object(records, "STEPS", {}), \
                patch.object(history, "collect"), patch.object(history, "trim"), patch.object(history, "dispose"):
            with praxic.open_study(folder, create=True) as old:
                old.template("t", ["sh", "-c", "exit 1"], outputs=["o"])
                old.use("t", name="work")
                old.batches.defer = True
                old.run()
                pool, = old.batches.unreported()
        with praxic.open_study(folder) as study:
            self.assertEqual(study.records.version, 16)
            self.assertIn(f"praxic collect {pool}", study.status()["next"])
            self.assertIn("work", study.collect(pool)[pool]["failed"])
            self.assertFalse(study.batches.unreported())
            study.value("new", 1)
        with praxic.open_study(folder) as study:
            self.assertEqual(study.records.version, 17)
            self.assertFalse(study.batches.unreported())

    def test_bad_argument_leaves_no_staged_file_in_history(self):
        s = self.study
        s.file(self.write("src", "input"))
        s.template("make", ["sh", "-c", "printf '\\000' > {o}"], outputs=["o"])
        s.use("make", name="m", outputs={"o": "made"})
        s.template("t", "echo {x:path} {y:value} {o}", outputs=["o"])
        s.use("t", name="work", inputs={"x": "src", "y": "made"})
        self.assertIn("not text", s.run()["failed"]["work"]["error"])
        self.assertFalse(list((s.home / "kept").glob("*")))

    def test_only_changed_input_bytes_remain_after_chmod_and_replacement(self):
        s = self.study
        s.file(self.write("src", "before"))
        s.template("t", ["sh", "-c", "chmod u+x {x:path}; touch -d @1 {y:path}; "
                         "cp {x:path} tmp; mv tmp {z:path}; printf after! > {a:path}; touch {o}"],
                   outputs=["o"])
        s.use("t", name="work", inputs=dict.fromkeys("xyza", "src"))
        s.run()
        run, = s.history()["runs"]
        self.assertEqual(set(run["files"]), {"out-o", "in-a"})
        self.assertEqual(data(run, "in-a"), b"after!")

    def test_equal_checkpoints_share_space_across_batches_and_studies(self):
        s = self.study
        self.commands("printf abc > checkpoint; exit 1", 2)
        s.run()
        s.run()
        s.clean()

        def check(study):
            report = study.history()
            self.assertEqual(report["used"], 12)
            paths = [Path(run["files"]["checkpoint"]["path"]) for run in report["runs"]]
            self.assertEqual(len(set(paths)), 4)
            self.assertTrue(all(path.samefile(paths[0]) for path in paths))
            self.assertFalse(study.blobs.has(praxic.store.digest(b"abc")))
            return paths

        paths = check(s)
        s.extract("part")
        with praxic.open_study(self.root / "part") as part:
            self.assertFalse(check(part)[0].samefile(paths[0]))
        with praxic.open_study(self.root / "other", create=True) as other:
            other.import_study(self.root / "part", "from")
            check(other)
        s.history(remove=s.history()["runs"][0]["id"])
        self.assertFalse(paths[0].exists())
        self.assertEqual(s.history(limit=3)["used"], 3)
        self.assertEqual(paths[-1].read_bytes(), b"abc")

    def test_copy_can_share_a_blob_without_owning_it(self):
        s = self.study
        self.commands("printf abc > {o}; cp {o} extra", 1)
        s.run()
        run, = s.history()["runs"]
        self.assertTrue(Path(run["files"]["extra"]["path"]).samefile(run["files"]["out-o"]["path"]))
        s.history(limit=0)
        self.assertEqual(s.read("o0"), b"abc")

    def test_open_scratch_writer_cannot_change_another_checkpoint(self):
        self.commands("printf abc > checkpoint; exit 1", 1)
        writers = []
        chmod = Path.chmod

        def opened(path, mode):
            if path.name == "checkpoint":
                writers.append(self.enterContext(path.open("ab")))
            return chmod(path, mode)

        with patch.object(Path, "chmod", opened):
            self.study.run()
            self.study.run()
        for writer in writers:
            writer.write(b"more")
            writer.flush()
        self.assertEqual(len(writers), 2)
        for run in self.study.history()["runs"]:
            self.assertEqual(data(run, "checkpoint"), b"abc")

    def test_damaged_checkpoint_is_never_used_for_a_new_run(self):
        self.commands("printf abc > checkpoint; exit 1", 1)
        self.study.run()
        first, = self.study.history()["runs"]
        path = Path(first["files"]["checkpoint"]["path"])
        path.chmod(0o644)
        path.write_bytes(b"bad")
        self.study.run()
        self.assertEqual(data(self.study.history()["runs"][-1], "checkpoint"), b"abc")

    def test_full_disk_can_still_keep_a_checkpoint_by_rename(self):
        self.commands("printf abc > checkpoint; exit 1", 1)
        with patch.object(history, "_snapshot", side_effect=OSError(errno.ENOSPC, "disk full")):
            self.study.run()
        run, = self.study.history()["runs"]
        self.assertEqual(data(run, "checkpoint"), b"abc")

    def test_default_limit(self):
        self.assertEqual(self.study.history()["limit"], 15 << 30)

    def test_open_writer_can_grow_an_empty_file_after_collection(self):
        s = self.study
        self.commands("touch extra {o}", 1)
        writers = []
        chmod = Path.chmod

        def opened(path, mode):
            if path.name == "extra":
                writers.append(self.enterContext(path.open("ab")))
            return chmod(path, mode)

        with patch.object(Path, "chmod", opened):
            s.run()
        writers[0].write(b"more")
        writers[0].flush()
        self.assertEqual(s.history("unrelated")["used"], 4)
        self.assertEqual(s.history(limit=3)["runs"][0]["files"]["extra"]["reason"], "limit")

    def test_read_only_folder(self):
        self.commands("mkdir sub; echo ok > sub/file; chmod 555 sub; touch {o}", 1)
        self.study.run()
        self.assertEqual(data(self.study.history()["runs"][0], "sub/file"), b"ok\n")

    def test_failed_save_returns_space_and_trim_keeps_empty_files(self):
        s = self.study
        s.history(limit=2)
        self.commands("touch empty {o}; echo a > first; echo b > second", 1)
        keep = history._keep

        def save(home, path, **options):
            if path.name == "first":
                raise PermissionError("cannot keep")
            return keep(home, path, **options)

        with patch.object(history, "_keep", side_effect=save):
            s.run()
        self.assertEqual(data(s.history()["runs"][0], "second"), b"b\n")
        self.assertEqual(data(s.history(limit=0)["runs"][0], "empty"), b"")

    def test_reimport_restores_previously_dropped_output(self):
        s = self.study
        self.commands("echo {n:value} > {o}", 1)
        s.run()
        s.value("w0.n", 1)
        s.run()
        with praxic.open_study(self.root / "other", create=True) as other:
            other.history(limit=0)
            other.import_study(self.root, "base")
            self.assertEqual(other.history()["runs"][0]["files"]["out-o"]["reason"], "limit")
            s.value("w0.n", 0)
            s.run()
            other.import_study(self.root, "base")
            self.assertEqual(other.read("base/o0"), b"0\n")
            self.assertEqual(data(other.history()["runs"][0]), b"0\n")

    def test_two_names_with_the_same_printed_form_keep_both_files(self):
        folder = self.root / "scratch"
        folder.mkdir()
        (folder / r"\udcff").write_bytes(b"literal")
        (folder / os.fsdecode(b"\xff")).write_bytes(b"raw")
        files = history.preserve(self.study.home, folder, {}, {}, {}, history.Allowance(20))
        self.assertCountEqual([(self.study.home / "kept" / f["token"]).read_bytes() for f in files.values()],
                              [b"literal", b"raw"])

    def test_walk_handles_deep_trees(self):
        folder = self.root / "scratch"
        folder.mkdir()
        deep = folder
        try:
            for _ in range(1050):
                deep = deep / "d"
                deep.mkdir()
            (deep / "note").touch()
            self.assertIn((deep, ["note"]), history._walk(folder))
        finally:
            (deep / "note").unlink(missing_ok=True)
            while deep != folder:
                deep.rmdir()
                deep = deep.parent

    def test_transfer_loses_only_the_unreadable_file(self):
        self.commands("echo hi > extra; touch {o}", 1)
        self.study.run()
        with patch.object(history, "_keep", side_effect=PermissionError("unreadable")):
            self.study.extract("part")
        with praxic.open_study(self.root / "part") as part:
            run, = part.history()["runs"]
            self.assertEqual(data(run), b"")
            self.assertIn("unreadable", run["files"]["extra"]["reason"])

    def test_upgrade_waits_for_format_16_workers(self):
        with patch.object(records, "VERSION", 16), patch.object(records, "STEPS", {}):
            with praxic.open_study(self.root / "previous", create=True) as old:
                old.template("touch", "touch {o}", outputs=["o"])
                old.use("touch", name="work")
                stranded(old)
        with praxic.open_study(self.root / "previous") as study:
            self.assertEqual(study.history()["runs"], [])
            with self.assertRaisesRegex(Error, "older version"):
                study.value("new", 1)
            self.assertEqual(study.records.version, 16)

    def test_exact_names_on_reuse_without_a_batch_even_after_removal(self):
        s = self.study
        self.commands("echo {n:value} > {o}", 2)
        s.run("o0")
        s.value("w1.n", 0)
        self.assertEqual(s.run("o1")["reused"], ["o1"])
        s.remove("w1", cascade=True)
        first, = s.history("w1")["runs"]
        self.assertEqual(first["bound"], ["o0"])
        self.assertEqual(s.history("o1")["runs"], [first])
        self.assertEqual(data(first), b"0\n")
        with self.assertRaisesRegex(Error, "still refers"):
            s.history(remove=first["id"])

    def test_limit_cannot_destroy_reuse_evidence_or_logs(self):
        s = self.study
        self.commands("echo proof; echo {n:value} > {o}; echo scratch > extra", 1)
        s.run()
        s.judge("good", "Enough", evidence=["o0"], who="Ada", reasoning="Checked")
        s.value("w0.n", 7)
        s.run()
        first, second = s.history(limit=0)["runs"]
        self.assertEqual(data(first), b"0\n")
        self.assertEqual(data(second), b"7\n")
        self.assertEqual(Path(first["log"]).read_text(), "proof\n")
        self.assertIn("dropped", first["files"]["extra"])
        s.value("w0.n", 0)
        self.assertEqual(s.run()["reused"], ["o0"])
        s.value("w0.n", 7)
        s.run()
        s.clean()
        self.assertTrue(s.verify()["data_complete"])
        self.assertEqual(s.history()["used"], 0)
        self.assertNotIn("path", s.history()["runs"][0]["files"]["out-o"])

    def test_an_explicit_drop_is_recorded_and_never_undone_by_history(self):
        s = self.study
        self.commands("echo x > {o}; echo x > copy", 1)
        s.run()
        s.drop("o0")
        run, = s.history()["runs"]
        self.assertEqual(data(run, "copy"), b"x\n")
        self.assertEqual(run["files"]["out-o"]["reason"], "drop")
        with self.assertRaisesRegex(Error, "deleted"):
            s.read("o0")
        s.clean()
        self.assertEqual(s.history()["used"], 2)

    def test_skip_one_oversized_file_before_evicting_anything_else(self):
        s = self.study
        s.history(limit=5)
        self.commands("printf abc > {o}; exit 1", 1)
        s.run()
        self.commands("truncate -s 8G core; printf xy > {o}; exit 1", 1)
        s.run()
        first, last = s.history()["runs"]
        self.assertEqual((data(first), data(last)), (b"abc", b"xy"))
        self.assertEqual(last["files"]["core"]["reason"], "limit")
        self.assertEqual(s.history()["used"], 5)
        s.history(limit=4)
        self.assertNotIn("path", s.history()["runs"][0]["files"]["out-o"])
        self.assertEqual(s.history()["used"], 2)

    def test_a_housekeeping_failure_cannot_fail_a_command(self):
        s = self.study
        self.commands("echo yes > {o}; echo example > extra", 1)
        with patch.object(history, "_keep", side_effect=PermissionError("read only")):
            self.assertTrue(s.run()["current"])
        self.assertEqual(s.read("o0"), b"yes\n")
        self.assertIn("read only", s.history()["runs"][0]["files"]["extra"]["reason"])

    def test_retention_retries_unlink_after_restart_on_another_machine(self):
        s = self.study
        self.commands("echo hi > {o}; exit 1", 1)
        s.run()
        file = Path(s.history()["runs"][0]["files"]["out-o"]["path"])
        with patch.object(history, "dispose", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            s.history(limit=0)
        self.assertTrue(file.exists())
        with on("second"), praxic.open_study(self.root) as second:
            self.assertEqual(second.history()["used"], 0)
            second.history(limit=10)
            self.assertFalse(file.exists())
            second.run()
        self.assertEqual(data(s.history()["runs"][-1]), b"hi\n")
        self.assertEqual(s.history()["used"], 3)

    def test_outside_links_and_unchanged_inputs_are_not_scratch_outputs(self):
        s = self.study
        external = self.root / self.write("outside", "no")
        self.write("src", "source")
        s.file("src")
        s.template("t", ["sh", "-c", f"cat {{x:path}} > {{o}}; ln -s {external} link; mkfifo pipe; "
                         "echo changed > {y:path}"], outputs=["o"])
        s.use("t", name="copy", inputs={"x": "src", "y": "src"})
        s.run()
        run, = s.history()["runs"]
        self.assertEqual(set(run["files"]), {"out-o", "in-y"})
        self.assertEqual(data(run, "in-y"), b"changed\n")
        self.assertEqual(s.read("src"), b"source")
        self.assertEqual(external.read_text(), "no")

    def test_a_worker_waiting_for_collection_is_bounded_too(self):
        s = self.study
        s.history(limit=3)
        self.commands("printf abc > {o}; exit 1", 5)
        batch = self.batch()
        self.assertEqual(self.worker(batch, "--cores", "2").wait(timeout=10), 0)
        self.assertEqual(sum(f.stat().st_size for f in (s.home / "kept").iterdir()), 3)
        s.collect()
        self.assertEqual(len(s.history()["runs"]), 5)
        self.assertEqual(s.history()["used"], 3)

    def test_clean_recovers_a_private_file_without_a_committed_record(self):
        self.commands("echo original > {o}; echo note > note", 1)
        s = self.study
        s.run()
        self.commands("echo different > {o}", 1)
        s.run()
        with patch.object(history, "trim", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            s.clean()
        self.assertEqual(data(s.history()["runs"][0]), b"original\n")
        s.clean()
        self.assertEqual(len(list((s.home / "kept").iterdir())), 2)
        self.assertEqual(data(s.history()["runs"][0]), b"original\n")

    def test_limit_while_work_is_reserved(self):
        self.commands("echo ok > {o}; echo note > note", 1)
        s = self.study
        s.run()
        batch = stranded(s, "o0", fresh=True)
        s.history(limit=0)
        with self.assertRaisesRegex(Error, "unfinished"):
            s.history(remove=1)
        with self.assertRaisesRegex(Error, "unfinished"):
            s.clean()
        self.assertEqual(self.worker(batch).wait(timeout=10), 0)
        s.collect()
        self.assertEqual(s.read("o0"), b"ok\n")
        self.assertEqual(len(s.history()["runs"]), 2)
        self.assertEqual(s.history()["used"], 0)

    def test_only_copy_history_that_fits_in_a_part(self):
        s = self.study
        s.history(limit=2)
        self.commands("echo {n:value} > {o}", 1)
        for i in range(5):
            s.value("w0.n", i)
            s.run()
        with patch.object(history, "_keep", wraps=history._keep) as kept:
            s.extract("part")
            self.assertEqual(kept.call_count, 1)
        with praxic.open_study(self.root / "part") as part:
            report = part.history("o0")
            self.assertEqual(len(report["runs"]), 5)
            self.assertEqual(report["used"], 2)
            self.assertEqual(data(report["runs"][-2]), b"3\n")
            self.assertEqual(part.read("o0"), b"4\n")
        self.assertEqual([data(r) for r in s.history()["runs"]], [f"{i}\n".encode() for i in range(5)])

    def test_part_takes_relevant_history_and_import_keeps_it_private(self):
        s = self.study
        self.commands("echo first; echo {n:value} > {o}", 2)
        s.run()
        s.value("w0.n", 7)
        s.run()
        self.commands("echo second; echo failed > {o}; exit 1", 2)
        s.run("o0")
        s.history(limit=100)
        part = Path(self.enterContext(tempfile.TemporaryDirectory())) / "part"
        s.extract(part, ["o0"])
        with praxic.open_study(part) as taken:
            self.assertEqual(len(taken.history()["runs"]), 3)
            self.assertEqual(taken.history()["limit"], 100)
            self.assertFalse(taken.history("o1")["runs"])
        with praxic.open_study(self.root / "other", create=True) as other:
            other.history(limit=1000)
            for _ in range(2):
                other.import_study(part, "base")
            shutil.rmtree(part)
            other.clean()
            report = other.history("base/w0")
            self.assertEqual(report["limit"], 1000)
            self.assertEqual(report["runs"], other.history("base/o0")["runs"])
            self.assertEqual([data(r) for r in report["runs"]], [b"0\n", b"7\n", b"failed\n"])
            self.assertEqual([Path(r["log"]).read_text() for r in report["runs"]], ["first\n", "first\n", "second\n"])
            self.assertFalse(other.blobs.has(praxic.store.digest(b"failed\n")))
            self.assertFalse(other.blobs.has(praxic.store.digest(b"0\n")))
            self.assertFalse(other.check()["current"])

    def test_cli_inspects_files_and_removes_a_failed_run(self):
        self.commands("echo no > {o}; exit 1", 1)
        self.study.run()
        out, err = self.start("history", "o0").communicate(timeout=10)
        run, = json.loads(out)["runs"]
        self.assertEqual(err, "")
        self.assertEqual(data(run), b"no\n")
        out, _ = self.start("history", "--remove", str(run["id"])).communicate(timeout=10)
        self.assertEqual(json.loads(out)["runs"], [])
        self.assertFalse(Path(run["files"]["out-o"]["path"]).exists())


class Pools(SlurmCase):
    def test_cancelled_run_keeps_its_log_and_checkpoint(self):
        gate, ready = self.root / "gate", self.root / "ready"
        os.mkfifo(gate)
        self.commands(f"echo began; echo part > {{o}}; touch {ready}; read line < {gate}", 1)
        s = self.study
        pool = s.submit("o0")["pool"]
        self.wait_for(ready.exists)
        s.cancel(pool)
        self.finish(pool)
        run, = s.history("o0")["runs"]
        self.assertEqual(run["state"], "interrupted")
        self.assertEqual(data(run), b"part\n")
        self.assertEqual(Path(run["log"]).read_text(), "began\n")

    def test_failure_in_an_addition_on_slurm_and_an_installed_machine(self):
        installed = self.root / "machines"
        installed.mkdir()
        for module in ("bench.py", "workstation.py"):
            shutil.copyfile(SOURCE / "examples" / "machines" / module, installed / module)
        self.enterContext(patch.dict(os.environ, PRAXIC_MACHINES=str(installed), BENCH_HOME=str(installed)))
        self.commands("echo item-{n:value}; echo {n:value} > {o}; test {n:value} = 0", 2)
        s = self.study
        for machine in ("slurm", "bench"):
            pool = s.submit("o0", machine=machine, idle_seconds=30, fresh=True)["pool"]
            s.add(pool, "o1")
            s.close_pool(pool)
            self.finish(pool)
            s.collect(pool)
            run = s.history("w1")["runs"][-1]
            self.assertEqual(run["facts"]["machine"]["name"], machine)
            self.assertEqual(Path(run["log"]).read_text(), "item-1\n")
            self.assertEqual(data(run), b"1\n")
        self.assertEqual(len(s.history("o1")["runs"]), 2)
