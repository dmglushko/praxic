"""Interleave independent clients and real workers in private studies."""

import json
import os
import subprocess
import sys
import time

from praxic import Error
from praxic.workflow import engine
from tests.workflow.helpers import SOURCE, SlurmCase


class Add(SlurmCase):
    def wait_for(self, condition):
        limit = time.monotonic() + 10
        while not (value := condition()):
            self.assertLess(time.monotonic(), limit)
            time.sleep(0.005)
        return value

    def pending(self):
        for command, body in (("sbatch", "echo 42"), ("squeue", "echo 42 PENDING"), ("scancel", "true")):
            (self.home / command).write_text("#!/bin/sh\n" + body + "\n")
        return self.study.submit("o0")["batch"]

    def process(self, code, *args):
        p = subprocess.Popen([sys.executable, "-c", code, *args], cwd=self.root, text=True,
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             env={**os.environ, "PYTHONPATH": str(SOURCE)})
        self.addCleanup(p.stdout.close)
        self.addCleanup(p.stdin.close)
        self.addCleanup(p.wait, 10)
        self.addCleanup(p.kill)
        return p

    def test_departure_competes_with_add(self):
        self.commands("echo {n:value} > {o}", 3)
        pool = self.pending()
        worker = self.process("""
import sys
from praxic.workflow import engine
close = engine.close_slot
def pause(*args):
    print("leaving", flush=True)
    input()
    return close(*args)
engine.close_slot = pause
engine.work(sys.argv[1], cores=1)
""", self.study.home / "batches" / pool)
        self.assertEqual(worker.stdout.readline().strip(), "leaving")
        added = self.study.add(pool, "o1")["batch"]
        worker.stdin.write("go\ngo\n")
        worker.stdin.flush()
        self.assertEqual(worker.wait(10), 0)
        self.assertEqual(self.study.collect(pool)[pool]["additions"][added]["ran"], ["w1"])
        with self.assertRaisesRegex(Error, "closed.*submit"):
            self.study.add(pool, "o2")

    def test_crashes_at_publication_boundaries(self):
        self.commands("echo {n:value} > {o}", 5)
        pool = self.pending()
        for i, point in enumerate(("before_manifest", "after_manifest", "after_link", "after_reply"), 1):
            with self.subTest(point=point):
                child = self.process("""
import os, sys, praxic
link = os.link
def crash(when):
    if sys.argv[1] == when:
        os._exit(27)
def publish(src, dst, **kw):
    if dst.name == 'manifest.json':
        crash('before_manifest')
    link(src, dst, **kw)
    if dst.name == 'manifest.json':
        crash('after_manifest')
    if dst.parent.name == 'entries':
        crash('after_link')
os.link = publish
praxic.open_study().add(*sys.argv[2:])
crash('after_reply')
""", point, pool, f"o{i}")
                self.assertEqual(child.wait(10), 27)
                parts = self.study.collect(pool)[pool].get("additions", {})
                self.assertEqual(len(parts), i - 1)
                if i > 1:
                    self.assertEqual(self.study.add(pool, f"o{i}")["state"], "already queued")
        engine.work(self.study.home / "batches" / pool)
        (self.home / "squeue").write_text("#!/bin/sh\n")
        self.assertEqual(len(self.study.collect(pool)[pool]["additions"]), 3)

    def test_cancel_collect_and_duplicate_wait_for_admission(self):
        self.commands("echo {n:value} > {o}", 3)
        pool = self.pending()
        first = self.process("""
import os, sys, praxic
link = os.link
def pause(src, dst, **kw):
    if dst.parent.name == 'entries':
        print('staged', flush=True)
        input()
    return link(src, dst, **kw)
os.link = pause
print(praxic.open_study().add(sys.argv[1], 'o1')['state'])
""", pool)
        self.assertEqual(first.stdout.readline().strip(), "staged")
        others = [self.process("""
import sys, praxic, json
s = praxic.open_study()
print('ready', flush=True)
try:
    print(json.dumps(getattr(s, sys.argv[1])(*sys.argv[2:])))
except praxic.Error as e:
    print(json.dumps(str(e)))
""", action, pool, *args) for action, args in (("collect", []), ("add", ["o1"]), ("cancel", []))]
        for p in others:
            self.assertEqual(p.stdout.readline().strip(), "ready")
        self.assertEqual(first.communicate("\n", timeout=10)[0].strip(), "added")
        collected, duplicate, cancelled = [json.loads(p.communicate(timeout=10)[0]) for p in others]
        self.assertEqual(len(collected[pool]["additions"]), 1)
        if isinstance(duplicate, str):
            self.assertIn("cancel", duplicate)
        else:
            self.assertEqual(duplicate["state"], "already queued")
        self.assertEqual(cancelled["cancelled"], pool)
        with self.assertRaisesRegex(Error, "cancel"):
            self.study.add(pool, "o2")

    def test_dependencies_and_correction_on_one_job(self):
        s = self.study
        self.commands("test {n:value} != 2 || exit 7; echo {n:value} > {o}", 3)
        self.upper("o1", "child")
        self.upper("o2", "blocked")
        pool = s.submit("o0", idle_seconds=30)["batch"]
        self.addCleanup(self.stop, pool)
        self.wait_for(lambda: s.collect(pool)[pool]["ran"])
        part = s.add(pool, "o1")["batch"]
        self.assertEqual(s.add(pool, "o1")["state"], "already queued")
        with self.assertRaisesRegex(Error, "collect"):
            s.add(pool, "child")
        self.wait_for(lambda: s.collect(pool)[pool]["additions"][part]["ran"])
        old = s.run_of("o1")["id"]
        self.assertEqual(s.add(pool, "o1")["state"], "current")
        s.add(pool, "child")
        s.value("w1.n", 9)
        newer = s.add(pool, "o1")["batch"]
        fail = s.add(pool, "o2")["batch"]
        self.wait_for(lambda: s.collect(pool)[pool]["additions"][fail]["failed"])
        s.value("w2.n", 8)
        retry = s.add(pool, "blocked")
        self.assertEqual(retry["operations"], ["w2", "make-blocked"])
        s.close_pool(pool)
        report = self.finish(pool)
        self.assertEqual(report["additions"][newer]["ran"], ["w1"])
        self.assertEqual(s.collect(pool)[pool], report)
        self.assertGreater(s.run_of("o1")["id"], old)
        self.assertEqual(s.read("o1"), b"9\n")
        self.assertEqual(s.read("child"), b"1\n")
        self.assertEqual(len(list(self.home.glob("*.args"))), 1)

    def stop(self, pool):
        if pool in self.study.status()["running"]:
            self.study.cancel(pool)
            self.finish(pool)

    def pause_worker(self, batch, operation):
        worker = self.process("""
import sys
from praxic.workflow import engine
run = engine._Queue._run
def pause(self, name, *args):
    if name == sys.argv[2]:
        print('claimed', flush=True)
        input()
    return run(self, name, *args)
engine._Queue._run = pause
engine.work(sys.argv[1], cores=1)
""", batch, operation)
        self.assertEqual(worker.stdout.readline().strip(), "claimed")
        return worker

    def test_worker_loss_and_walltime(self):
        self.commands("echo {n:value} > {o}", 3)
        pool = self.pending()
        s = self.study
        part = s.add(pool, "o1")["batch"]
        batch = s.home / "batches" / pool
        worker = self.pause_worker(batch, "w1")
        worker.kill()
        worker.wait(10)
        stranded = s.add(pool, "o2")["batch"]
        engine.work(batch, walltime=0)
        (self.home / "squeue").write_text("#!/bin/sh\n")
        with self.assertRaisesRegex(Error, "submit"):
            s.add(pool, "o2")
        report = s.collect(pool)[pool]
        self.assertEqual(report["ran"], ["w0"])
        for key, name in ((part, "w1"), (stranded, "w2")):
            self.assertEqual(report["additions"][key]["unfinished"], [name])

    def test_no_fit_changed_request_and_explicit_close(self):
        self.commands("echo {n:value} > {o}", 3)
        pool = self.pending()
        s = self.study
        s.template("large", "touch {o}", outputs=["o"], resources={"cores": 2})
        s.use("large", name="large")
        with self.assertRaisesRegex(Error, "cores.*submit"):
            s.add(pool, "large.o")
        s.add(pool, "o1")
        s.value("w1.n", 12)
        with self.assertRaisesRegex(Error, "different"):
            s.add(pool, "o1")
        s.close_pool(pool)
        with self.assertRaisesRegex(Error, "closed"):
            s.add(pool, "o2")

    def test_close_wins_after_staging_and_client_dies(self):
        self.commands("echo {n:value} > {o}", 2)
        pool = self.pending()
        child = self.process("""
import os, sys, praxic
link = os.link
def pause(src, dst, **kw):
    if dst.parent.name == 'entries':
        print('staged', flush=True)
        input()
    return link(src, dst, **kw)
os.link = pause
praxic.open_study().add(sys.argv[1], 'o1')
""", pool)
        self.assertEqual(child.stdout.readline().strip(), "staged")
        batch = self.study.home / "batches" / pool
        self.assertEqual(self.worker(batch).wait(10), 0)
        child.kill()
        child.wait(10)
        report = self.study.collect(pool)[pool]
        self.assertTrue(report["closed"])
        self.assertNotIn("additions", report)
        self.assertFalse(engine.addition(batch, 1).exists())
        self.assertEqual(self.study.run("o1")["ran"], ["w1"])

    def test_local_cli_picks_up_work_while_another_command_is_running(self):
        gate, entered = self.root / "gate", self.root / "entered"
        os.mkfifo(gate)
        self.commands(f"if test {{n:value}} = 0; then touch {entered}; read x < {gate}; fi; "
                      "echo {n:value} > {o}", 2)
        worker = self.process("from praxic.cli import main; raise SystemExit(main())",
                              "--json", "run", "o0", "--cores", "2")
        self.wait_for(entered.exists)
        pool, = self.study.status()["running"]
        cli = self.process("from praxic.cli import main; raise SystemExit(main())",
                           "--json", "add", pool, "o1")
        addition = json.loads(cli.communicate(timeout=10)[0])["batch"]
        self.wait_for(lambda: self.study.status()["operations"][addition]["w1"] == "finished")
        self.assertEqual(self.study.status()["operations"][pool]["w0"], "running")
        gate.write_text("go\n")
        report = json.loads(worker.communicate(timeout=10)[0])
        self.assertEqual(report["additions"][addition]["ran"], ["w1"])
        self.assertEqual(self.study.read("o1"), b"1\n")

    def test_added_work_survives_takeover_and_repeated_polling(self):
        self.commands("echo {n:value} > {o}", 2)
        pool = self.pending()
        batch = self.study.home / "batches" / pool
        added = self.study.add(pool, "o1")["batch"]
        first = self.process("""
import sys, os
from praxic.workflow import engine
run = engine._Queue._run
def crash(self, name, *args):
    if name == 'w1':
        os._exit(22)
    return run(self, name, *args)
engine._Queue._run = crash
engine.work(sys.argv[1], cores=1)
""", batch)
        self.assertEqual(first.wait(10), 22)
        survivor = self.worker(batch)
        self.assertEqual(survivor.wait(10), 0)
        self.assertEqual(self.study.collect(pool)[pool]["additions"][added]["ran"], ["w1"])
        original = self.study.run_of("o1")["id"]
        self.study.collect(pool)
        self.assertEqual(self.study.run_of("o1")["id"], original)

    def test_twin_retry_and_fresh_parent_with_an_old_result(self):
        self.commands("echo {n:value} > {o}", 4)
        s = self.study
        s.value("w2.n", 1)
        self.upper("o3", "child")
        s.run("o3")
        pool = self.pending()
        part = s.add(pool, "o1", "o2")["batch"]
        self.assertEqual(s.add(pool, "o2")["batch"], part)
        s.add(pool, "o3", fresh=True)
        with self.assertRaisesRegex(Error, "collect"):
            s.add(pool, "child")
        s.value("w2.n", 5)
        with self.assertRaisesRegex(Error, "different"):
            s.add(pool, "o2")

    def test_collected_parent_while_unrelated_command_is_running(self):
        gate, entered = self.root / "gate", self.root / "entered"
        os.mkfifo(gate)
        self.commands(f"if test {{n:value}} = 0; then touch {entered}; read x < {gate}; fi; "
                      "echo {n:value} > {o}", 2)
        self.upper("o1", "child")
        pool = self.study.submit("o0", "o1", cores=2)["pool"]
        self.addCleanup(self.stop, pool)
        self.wait_for(entered.exists)
        self.wait_for(lambda: self.study.collect(pool)[pool]["ran"])
        part = self.study.add(pool, "child")["batch"]
        self.wait_for(lambda: self.study.collect(pool)[pool]["additions"][part]["ran"])
        self.assertEqual(self.study.read("child"), b"1\n")
        gate.write_text("go\n")
        self.finish(pool)

    def test_two_adders_one_command_and_a_lost_link_reply(self):
        starts = self.root / "starts"
        self.commands(f"echo {{n:value}} >> {starts}; true > {{o}}", 3)
        pool = self.pending()
        children = [self.process("""
import sys, praxic
s = praxic.open_study()
print('ready', flush=True)
input()
print(s.add(sys.argv[1], 'o1')['state'])
""", pool) for _ in range(2)]
        for p in children:
            self.assertEqual(p.stdout.readline().strip(), "ready")
        for p in children:
            p.stdin.write("\n")
            p.stdin.flush()
        self.assertCountEqual([p.communicate(timeout=10)[0].strip() for p in children],
                              ["already queued", "added"])
        child = self.process("""
import os, sys, praxic
link = os.link
def lost(src, dst, **kw):
    link(src, dst, **kw)
    if dst.parent.name == 'entries':
        raise OSError('lost reply')
os.link = lost
print(praxic.open_study().add(sys.argv[1], 'o2')['state'])
""", pool)
        self.assertEqual(child.communicate(timeout=10)[0].strip(), "added")
        batch = self.study.home / "batches" / pool
        workers = [self.worker(batch) for _ in range(2)]
        self.assertEqual([w.wait(10) for w in workers], [0, 0])
        self.assertCountEqual(starts.read_text().split(), ["0", "1", "2"])

    def test_failed_addition_keeps_logs_and_unread_notice(self):
        self.commands("echo diagnostic; test {n:value} = 0 && echo ok > {o}", 2)
        pool = self.pending()
        added = self.study.add(pool, "o1")["batch"]
        engine.work(self.study.home / "batches" / pool)
        (self.home / "squeue").write_text("#!/bin/sh\n")
        self.study.batches.defer = True
        report = self.study.collect(pool)[pool]
        self.assertEqual(self.study.batches.unreported(), [pool])
        part = report["additions"][added]
        path = self.root / report["archive"] / part["directory"] / part["logs"]["w1"][0]
        self.assertEqual(path.read_text(), "diagnostic\n")
        cli = self.process("from praxic.cli import main; raise SystemExit(main())", "--json", "collect")
        self.assertEqual(json.loads(cli.communicate(timeout=10)[0])[pool], report)
        self.assertEqual(cli.returncode, 1)
        self.assertEqual(self.study.batches.unreported(), [])

    def test_invisible_admission_cannot_hide_work_at_archive(self):
        from unittest import mock

        self.commands("echo {n:value} > {o}", 2)
        pool = self.pending()
        added = self.study.add(pool, "o1")["batch"]
        (self.home / "squeue").write_text("#!/bin/sh\n")
        with mock.patch.object(engine, "read_slot", return_value=None):
            with self.assertRaisesRegex(Error, "entry"):
                self.study.collect(pool)
        self.assertEqual(self.study.collect(pool)[pool]["additions"][added]["unfinished"], ["w1"])

    def test_uncertain_job_holds_names_after_early_import(self):
        self.commands("true > {o}", 1)
        (self.home / "sbatch").write_text('#!/bin/sh\nfor script; do :; done\nsh "$script"\nexit 1\n')
        (self.home / "squeue").write_text("#!/bin/sh\n")
        with self.assertRaisesRegex(Error, "uncertain"):
            self.study.submit("o0")
        pool, = self.study.status()["running"]
        self.assertEqual(self.study.collect(pool)[pool]["ran"], ["w0"])
        with self.assertRaisesRegex(Error, "uncertain"):
            self.study.run("o0", fresh=True)
        self.study.collect(pool, confirm_ended=True)
        self.assertEqual(self.study.run("o0", fresh=True)["ran"], ["w0"])

    def test_correct_one_case_before_its_sibling_finishes(self):
        gate, entered = self.root / "gate", self.root / "entered"
        os.mkfifo(gate)
        self.commands(f"if test {{n:value}} = 0; then touch {entered}; read x < {gate}; fi; "
                      "echo {n:value} > {o}", 2)
        s = self.study
        self.upper("o0", "child")
        pool = s.submit("o0", "o1", cores=2)["pool"]
        self.addCleanup(self.stop, pool)
        self.wait_for(entered.exists)
        self.wait_for(lambda: s.collect(pool)[pool]["ran"])
        with self.assertRaisesRegex(Error, "w0.*finish.*collect"):
            s.add(pool, "child")
        old = s.run_of("o1")["id"]
        s.value("w1.n", 9)
        added = s.add(pool, "o1")["batch"]
        self.wait_for(lambda: s.collect(pool)[pool]["additions"][added]["ran"])
        newer = s.run_of("o1")["id"]
        self.assertGreater(newer, old)
        s.value("w1.n", 1)
        s.collect(pool)
        self.assertEqual(s.run_of("o1")["id"], newer)
        gate.write_text("go\n")
        self.finish(pool)
        self.assertEqual(s.run_of("o1")["id"], newer)

    def test_report_failure_once_even_when_collector_dies(self):
        self.commands("test {n:value} != 1 || exit 7; echo {n:value} > {o}", 2)
        s = self.study
        pool = self.pending()
        added = s.add(pool, "o1")["batch"]
        engine.work(s.home / "batches" / pool)
        child = self.process("""
import praxic, sys, os
s = praxic.open_study()
s.batches.defer = True
s.collect(sys.argv[1])
os._exit(22)
""", pool)
        self.assertEqual(child.wait(10), 22)
        s.value("w1.n", 5)
        with self.assertRaisesRegex(Error, "Earlier work failed"):
            s.run("o1")
        self.assertEqual(s.run("o1")["ran"], ["w1"])
        self.assertEqual(s.run()["ran"], [])
        (self.home / "squeue").write_text("#!/bin/sh\n")
        self.assertEqual(s.run()["ran"], [])
        self.assertIn("w1", s.collect(pool)[pool]["additions"][added]["failed"])
        self.assertEqual(s.collect(), {})

    def test_failed_parent_corrected_by_reuse_and_local_run(self):
        self.commands("test {n:value} != 1 || exit 7; echo {n:value} > {o}", 3)
        s = self.study
        self.upper("o1", "child")
        self.upper("o2", "other")
        pool = s.submit("o0", idle_seconds=30)["pool"]
        self.addCleanup(self.stop, pool)
        self.wait_for(lambda: s.collect(pool)[pool]["ran"])
        s.value("w2.n", 1)
        part = s.add(pool, "o1", "o2")["batch"]
        self.wait_for(lambda: s.collect(pool)[pool]["additions"][part]["failed"])
        s.value("w1.n", 0)
        self.assertEqual(s.add(pool, "o1")["state"], "current")
        self.assertEqual(s.add(pool, "child")["state"], "added")
        s.value("w2.n", 9)
        self.assertEqual(s.run("o2")["ran"], ["w2"])
        self.assertEqual(s.add(pool, "other")["state"], "added")
        s.close_pool(pool)
        self.finish(pool)
        self.assertEqual(s.run("o1", "o2")["ran"], [])

    def test_copied_manifest_and_part_lookup(self):
        self.commands("echo {n:value} > {o}", 2)
        pool = self.pending()
        s = self.study
        part = s.add(pool, "o1")["batch"]
        batch = s.home / "batches" / pool
        entry = engine.entry(batch, 1)
        data = entry.read_bytes()
        entry.unlink()
        entry.write_bytes(data)
        self.assertEqual(s.collect(pool)[pool]["additions"][part]["unfinished"], ["w1"])
        self.assertEqual(s.collect(part)[part]["pool"], pool)
        with self.assertRaisesRegex(Error, f"cancel {pool}"):
            s.cancel(part)
        engine.work(batch)
        (self.home / "squeue").write_text("#!/bin/sh\n")
        self.assertEqual(s.collect(part)[part]["ran"], ["w1"])
        self.assertEqual(s.collect(part)[part]["ran"], ["w1"])

    def test_bad_pool_does_not_prevent_local_finish_or_unrelated_work(self):
        from unittest import mock

        self.commands("echo {n:value} > {o}", 4)
        s = self.study
        pool = self.pending()
        s.add(pool, "o1")
        batch = s.home / "batches" / pool
        work = engine.work

        def corrupt(*args, **kwargs):
            work(*args, **kwargs)
            entry = engine.entry(batch, 1)
            entry.unlink()
            entry.write_text("invalid")

        with mock.patch.object(engine, "work", corrupt):
            self.assertEqual(s.run("o2")["ran"], ["w2"])
        self.assertIn(pool, s.status()["unreadable"])
        self.assertEqual(s.run("o3")["ran"], ["w3"])
        for target in ("o0", "o1"):
            with self.assertRaisesRegex(Error, pool):
                s.run(target)
        with self.assertRaisesRegex(Error, pool):
            s.collect(pool)
        self.assertEqual(s.cancel(pool)["cancelled"], pool)

    def test_round_robin_between_batches(self):
        starts = self.root / "starts"
        self.commands(f"echo {{n:value}} >> {starts}; true > {{o}}", 12)
        s = self.study
        (self.home / "sbatch").write_text("#!/bin/sh\necho 42\n")
        (self.home / "squeue").write_text("#!/bin/sh\necho 42 RUNNING\n")
        pool = s.submit(*(f"o{i}" for i in range(11)))["pool"]
        s.add(pool, "o11")
        engine.work(s.home / "batches" / pool, cores=1)
        self.assertIn("11", starts.read_text().split()[:2])

    def test_idle_announcement_and_short_output(self):
        from praxic import text

        self.commands("echo {n:value} > {o}", 2)
        with subprocess.Popen([sys.executable, "-m", "praxic", "run", "o0", "--idle-seconds", "12"],
                              cwd=self.root, env={**os.environ, "PYTHONPATH": str(SOURCE)},
                              stderr=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as cli:
            try:
                line = cli.stderr.readline()
                pool, = self.study.status()["running"]
                self.assertIn(pool, line)
                self.assertIn("wait", line)
                self.wait_for(lambda: self.study.collect(pool)[pool]["ran"])
                current = self.study.add(pool, "o0")
                self.assertIn("nothing was queued", text.render("add", current).lower())
                self.study.add(pool, "o1")
                self.study.close_pool(pool)
                output, _ = cli.communicate(timeout=10)
                self.assertNotIn("additions:", output)
                report = self.study.collect(pool)[pool]
                part, = report["additions"].values()
                report["additions"] = {f"{pool}.{i}": part for i in range(200)}
                summary = text.render("collect", {pool: report})
                self.assertLess(len(summary.splitlines()), 20)
                self.assertIn("200", summary)
            finally:
                cli.kill()

    def test_partial_import_crash_and_damaged_result_advice(self):
        self.commands("echo {n:value} > {o}", 2)
        s = self.study
        pool = s.submit("o0", idle_seconds=30)["pool"]
        self.addCleanup(self.stop, pool)
        root = s.home / "batches" / pool
        self.wait_for(lambda: (root / "results/0").exists())
        child = self.process("""
import praxic, sys, os
replace = os.replace
def stop(src, dst):
    if dst.name == 'imported.json':
        os._exit(22)
    replace(src, dst)
os.replace = stop
praxic.open_study().collect(sys.argv[1])
""", pool)
        self.assertEqual(child.wait(10), 22)
        s.records.refresh(now=True)
        old = s.run_of("o0")["id"]
        s.collect(pool)
        self.assertEqual(s.run_of("o0")["id"], old)
        added = s.add(pool, "o1")["batch"]
        path = root / "additions" / added / "results/0"
        self.wait_for(path.exists)
        path.write_bytes(b"{")
        self.assertIn("w1", s.collect(pool)[pool]["additions"][added]["failed"])
        for action in (lambda: s.add(pool, "o1"), lambda: s.run("o1"), lambda: s.submit("o1")):
            with self.subTest(action=action), self.assertRaisesRegex(Error, f"close {pool}"):
                action()

    def test_unread_sibling_survives_named_part_delivery(self):
        self.commands("exit 7", 2)
        pool = self.pending()
        s = self.study
        added = s.add(pool, "o1")["batch"]
        engine.work(s.home / "batches" / pool)
        (self.home / "squeue").write_text("#!/bin/sh\n")
        report = s.collect(added)[added]
        self.assertIn("w1", report["failed"])
        self.assertIn(pool, report["warnings"][0])
        self.assertEqual(s.batches.unreported(), [pool])
        with self.assertRaisesRegex(Error, pool):
            s.run("o0")
        self.assertEqual(s.batches.unreported(), [])

    def test_corrupted_hard_link_does_not_block_independent_work(self):
        self.commands("echo {n:value} > {o}", 3)
        s = self.study
        pool = self.pending()
        s.add(pool, "o1")
        root = s.home / "batches" / pool
        engine.entry(root, 1).write_bytes(b"{")
        (root / "names.json").write_text("null")
        with self.assertRaisesRegex(Error, pool):
            s.close_pool(pool)
        self.assertEqual(s.run("o2")["ran"], ["w2"])
        with self.assertRaisesRegex(Error, pool):
            s.run("o1")

    def test_pre_pool_archive_and_unread_notice(self):
        s = self.study
        old = s.batches.history / "old"
        old.mkdir(parents=True)
        report = {"running": False, "archive": "history/old", "failed": {"w": {"error": "failed"}},
                  "blocked": [], "unfinished": []}
        (old / "report.json").write_text(json.dumps(report))
        s.batches.notices.mkdir()
        (s.batches.notices / "old").touch()
        self.assertEqual(s.collect(), {"old": report})
        self.assertEqual(s.collect("old"), {"old": report})
        self.assertEqual(s.collect(), {})

    def test_retry_after_collecting_parent_uses_published_bytes(self):
        self.commands("echo {n:value} > {o}", 2)
        s = self.study
        self.upper("o1", "child")
        pool = self.pending()
        added = s.add(pool, "child")["batch"]
        worker = self.pause_worker(s.home / "batches" / pool, "make-child")
        self.assertEqual(s.collect(added)[added]["ran"], ["w1"])
        self.assertEqual(s.add(pool, "child")["state"], "already queued")
        s.value("w1.n", 4)
        s.run("o1")
        with self.assertRaisesRegex(Error, "different"):
            s.add(pool, "child")
        worker.stdin.write("go\n")
        worker.stdin.flush()
        self.assertEqual(worker.wait(10), 0)

    def test_one_notice_for_failure_and_blocked_descendants(self):
        self.commands("exit 7", 2)
        self.upper("o0", "child")
        self.upper("child", "grandchild")
        s = self.study
        batch = self.batch()
        engine.work(batch)
        with self.assertRaisesRegex(Error, "Earlier work failed"):
            s.run("o0")
        s.template("work", ["sh", "-c", "echo {n:value} > {o}"], outputs=["o"])
        self.assertEqual(s.run("grandchild")["ran"], ["w0", "make-child", "make-grandchild"])
        with self.assertRaisesRegex(Error, "Earlier work failed"):
            s.run("o1")

    def test_queued_additions_are_summarized(self):
        from praxic import text

        part = {"operations": {"w": "queued"}, "unfinished": ["w"], "failed": {}, "blocked": []}
        report = {"pool": "p", "running": True, "additions": {str(i): part for i in range(59)}}
        summary = text.render("collect", {"p": report})
        self.assertIn("59 queued", summary)
        self.assertLess(len(summary.splitlines()), 10)
