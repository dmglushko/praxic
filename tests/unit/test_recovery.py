"""Interruptions and short-lived filesystem answers on a shared study."""

import errno
import json
import os
from pathlib import Path
from unittest import mock

import praxic
from praxic.graph import changes
from praxic.store import Error, Unclear
from praxic.workflow import engine, slurm, submission
from praxic.workflow.batches import Outdated
from tests.helpers import StudyCase, downgrade, stranded
from tests.machines import interrupted, on
from tests.workflow.helpers import SlurmCase


class Repeated(StudyCase):
    def test_a_mark_keeps_its_condition_and_output_on_each_attempt(self):
        s = self.study
        self.solver((4,))
        s.run()
        original = (self.root / "solver.py").read_text()
        self.write("solver.py", original + "# changed\n")
        s.claim("same", "Threads do not matter for this solver")
        downgrade(s, 11)
        mark = praxic.irrelevant(8, because="same", given=iter(["code"]), outputs=iter(["solution"]))
        for name in ("solve4", "second"):
            s.use("solve", name=name, inputs={"code": "solver.py", "matrix": "matrix", "threads": mark},
                  outputs={"solution": "solution4", "timing": "timing4"} if name == "solve4" else {})
            rules = list(s.records.rules_of(name))
            self.assertEqual([(r["output"], r["given"]) for r in rules], [("solution", {"code": "solver.py"})])
        self.write("solver.py", original)
        self.assertFalse(s.check("solution4")["current"])
        self.assertEqual(s.plan("solution4")["run"], ["solve4"])

    def test_a_bad_launcher_request_never_changes_the_study(self):
        for version in (16, 15, 12, 11, 10):
            with praxic.open_study(self.root / str(version), create=True) as s:
                s.template("make", "touch {o}", outputs=["o"])
                s.use("make", name="make")
                if version < 16:
                    downgrade(s, version)
                before = s.records.last
                for options in (dict(cores=0), dict(cores=len(os.sched_getaffinity(0)) + 1),
                                dict(memory=-1), dict(cores=1.5)):
                    with self.subTest(version=version, options=options):
                        with self.assertRaises(Error):
                            s.run("make.o", **options)
                        self.assertEqual(s.records.last, before)
                        self.assertFalse(s.batches.state.unread())

    def test_a_read_after_an_interrupt_sees_other_writers(self):
        s = self.study
        with praxic.open_study(self.root) as other:
            for step in range(1, 100):
                with self.subTest(step=step):
                    finished = interrupted(s.names, step, {"look", "looking"})
                    other.value("x", step)
                    self.assertEqual(s.read("x"), str(step).encode())
                    if finished is not None:
                        break

    def test_a_collision_never_ends_or_removes_the_other_folder(self):
        s = self.study
        self.upper(s.value("x", "a"), "one")
        self.upper(s.value("y", "b"), "two")
        pool = stranded(s, "one", host="elsewhere")
        foreign = pool.with_name("another")
        foreign.mkdir()
        for folder in (pool, foreign):
            with self.subTest(folder=folder), mock.patch.object(engine, "new_pool", return_value=folder):
                with self.assertRaises((Error, FileExistsError)):
                    s.run("two")
                self.assertTrue(folder.is_dir())
                self.assertFalse((folder / "ended").exists())

    def test_continuous_changes_end_with_a_retry_instruction(self):
        s = self.study
        self.upper(s.value("x", "a"), "one")
        with mock.patch.object(s, "_check_plan", side_effect=[Outdated] * 30) as check:
            with self.assertRaisesRegex(Error, "Try again"):
                s.submit("one")
            self.assertLess(check.call_count, 30)
            self.assertFalse(list((s.home / "batches").iterdir()))


class Preparation(SlurmCase):
    def setUp(self):
        super().setUp()
        self.script("sbatch", "echo 11")
        self.script("squeue", "echo 11 PENDING")
        self.upper(self.study.value("x", "a"), "one")
        self.upper(self.study.file("source", self.write("source", "b")), "two")

    def during_creation(self, change):
        create = engine.create

        def later(*args, **kwargs):
            folder = create(*args, **kwargs)
            if not changed:
                changed.append(True)
                change()
            return folder

        changed = []
        return mock.patch.object(engine, "create", later)

    def test_reuse_can_change_without_changing_the_commands(self):
        s = self.study
        with praxic.open_study(self.root) as other:
            for action in (s.run, s.submit):
                s.value("x", "a")
                s.run("one")
                s.value("x", "c")
                s.run("one")
                self.write("source", action.__name__)
                with self.subTest(action=action), self.during_creation(lambda: other.value("x", "a")):
                    report = action("one", "two")
                    self.assertIn("one", report["reused"])
                    self.assertEqual(s.read("one"), b"A")
                    self.assertTrue(s.check("one")["current"])

    def test_external_edits_need_no_change_to_the_records(self):
        s = self.study
        with self.during_creation(lambda: self.write("source", "run")):
            self.assertTrue(s.run("two")["current"])
        self.assertEqual(s.read("two"), b"RUN")
        self.write("source", "before")
        with self.during_creation(lambda: self.write("source", "submit")):
            pool = s.submit("two")["pool"]
        folder = s.batches.path(pool)
        self.assert_source(folder, b"submit")
        self.upper("source", "add")
        self.write("source", "next")
        with self.during_creation(lambda: self.write("source", "add")):
            s.add(pool, "add")
        self.assert_source(next(folder.glob("additions/*/*")), b"add")

    def assert_source(self, folder, expected):
        task, = engine.load(folder)["tasks"].values()
        self.assertEqual(self.study.blobs.read(task["inputs"]["x"]["blob"]), expected)


class Submission(SlurmCase):
    def setUp(self):
        super().setUp()
        self.commands("echo {n:value} > {o}", 1)
        self.script("squeue", "echo 11 RUNNING; echo 12 RUNNING")
        self.script("scancel", f'echo "$@" >> {self.home}/cancelled')

    def test_a_receipt_survives_an_interrupt_before_the_last_update(self):
        self.check_receipt("cluster")

    def test_a_second_cluster_survives_an_interrupt_before_the_last_update(self):
        self.check_receipt("other")

    def check_receipt(self, second):
        s = self.study
        self.script("sbatch", f"if test -f {self.home}/first; then echo '12;{second}'; "
                              f"else touch {self.home}/first; echo '11;cluster'; fi")
        update = s.batches.state.update

        def stop(pool, **fields):
            if fields.get("jobs") == ["11", "12"] and not stopped:
                stopped.append(True)
                raise KeyboardInterrupt
            update(pool, **fields)

        stopped = []
        with mock.patch.object(s.batches.state, "update", stop):
            with self.assertRaises(KeyboardInterrupt):
                s.submit(jobs=2)
        pool, = s.batches.active()
        self.assertEqual(s.batches.state.active()[pool.name].jobs, ["11", "12"])
        self.check_cancel(pool, second)

    def test_a_later_client_checks_the_file_even_after_a_lost_submitter(self):
        pool = stranded(self.study, "o0", jobs=["11", None])
        submission.announce(pool, ["11", "12"], cluster="cluster and other")
        self.check_cancel(pool, "other")

    def test_a_receipt_that_appears_during_the_poll_cannot_be_overwritten(self):
        s = self.study
        pool = stranded(s, "o0", jobs=["11", None])
        call = slurm._call

        def reply(*args, **kwargs):
            if args[0] == "squeue":
                submission.announce(pool, ["11", "12"], cluster="cluster and other")
            return call(*args, **kwargs)

        with mock.patch.object(slurm, "_call", reply), self.assertRaisesRegex(Error, "cluster"):
            s.cancel(pool.name)
        self.assertFalse((self.home / "cancelled").exists())
        self.assertEqual(submission.announced(pool).jobs, ["11", "12"])

    def check_cancel(self, pool, second):
        cancelled = self.home / "cancelled"
        with praxic.open_study(self.root) as other:
            if second == "cluster":
                other.cancel(pool.name)
                self.assertEqual(cancelled.read_text().split(), ["11", "12"])
            else:
                for act in (other.cancel, other.collect):
                    with self.assertRaisesRegex(Error, "cluster and other"):
                        act(pool.name)
                self.assertFalse(cancelled.exists())
            self.assertEqual(submission.announced(pool).jobs, ["11", "12"])

    def test_a_live_process_can_finish_without_ever_calling_sbatch(self):
        s = self.study
        self.script("squeue", "")
        register = s.batches.register
        for failure in (KeyboardInterrupt, Unclear):
            def stop(*args, failure=failure, **kwargs):
                register(*args, **kwargs)
                raise failure
            with self.subTest(failure=failure), mock.patch.object(s.batches, "register", stop):
                with self.assertRaises(failure):
                    s.submit()
                if failure is KeyboardInterrupt:
                    # No first request was recorded. Even work waiting on us can move on.
                    self.assertFalse(s.batches.active())
                    self.assertFalse(s.batches.state.owners())
                    continue
                # An uncertain write must leave the evidence for the next client.
                pool, = s.batches.active()
                client = self.start("collect", pool.name, "--confirm-ended")
                out, err = client.communicate(timeout=10)
                self.assertEqual(client.returncode, 1, (out, err))  # Collected, with unfinished work.
                self.assertFalse(json.loads(out)[pool.name]["running"])
                self.assertFalse(s.batches.active())


class Storage(StudyCase):
    def test_a_brief_failure_to_recognize_the_last_change(self):
        s = self.study
        s.value("x", 1)
        files = s.records.files
        for method in ("_stamp", "_bytes"):
            for answer in (None, OSError(errno.ESTALE, "stale"), OSError(errno.EIO, "read"), b""):
                original = getattr(changes, method)
                files._seen = None

                seen = []

                def once(path, original=original, answer=answer, seen=seen):
                    if path == files.path(1) and not seen:
                        seen.append(True)
                        if isinstance(answer, OSError):
                            raise answer
                        return answer
                    return original(path)

                patch = mock.patch.object(changes, method, once)
                with self.subTest(method=method, answer=answer), patch:
                    self.assertEqual(s.read("x"), b"1")

    def test_a_missing_change_is_distinct_from_another_id(self):
        s = self.study
        s.value("x", 1)
        path = s.records.files.path(1)
        path.unlink()
        with mock.patch.object(changes, "PATIENCE", 0), self.assertRaisesRegex(Error, "change 1.*visible|see change 1"):
            s.names()

    def test_open_files_can_be_removed_and_restored(self):
        s = self.study
        s.value("x", "old")
        path = s.blobs.path(s.digest_of(s.data("x")))
        replace = os.replace

        def beegfs(src, dst):
            if Path(src).parent != Path(dst).parent and Path(src).name == path.name:
                raise OSError(errno.EBUSY, "open on another node")
            replace(src, dst)

        s.remove("x")
        with path.open("rb") as reader, mock.patch.object(os, "replace", beegfs):
            original = s.batches.state.deleting

            def interrupt(now=True):
                if not now:
                    raise KeyboardInterrupt
                original(now)

            with mock.patch.object(s.batches.state, "deleting", interrupt), self.assertRaises(KeyboardInterrupt):
                s.clean()
            self.assertEqual(path.read_bytes(), b"old")
            self.assertEqual(s.clean()["bytes"], 3)
            self.assertFalse(path.exists())
            self.assertEqual(reader.read(), b"old")

    def test_a_late_rename_of_an_open_copy_can_still_be_undone(self):
        s = self.study
        self.upper(s.value("x", "abc"), "upper")
        s.run()
        path = s.blobs.path(s.run_of("upper")["digest"])
        replace = os.replace

        def late(src, dst):
            if Path(src) == path:
                if Path(dst).parent != path.parent:
                    raise OSError(errno.EBUSY, "open on another node")
                with on("other"), praxic.open_study(self.root) as other:
                    other.take_over(other.batches.state.claim()["id"])
            replace(src, dst)

        with path.open("rb") as reader, mock.patch.object(os, "replace", late):
            with self.assertRaisesRegex(Error, "took over"):
                s.drop("upper")
            self.assertEqual(reader.read(), b"ABC")
            self.assertEqual(s.read("upper"), b"ABC")

    def test_both_names_after_an_interrupted_restoration_are_safe(self):
        s = self.study
        s.value("x", "old")
        path = s.blobs.path(s.digest_of(s.data("x")))
        aside = s.home / "aside" / "lost" / path.name
        aside.parent.mkdir(parents=True)
        path.rename(aside)
        link = os.link

        def interrupted_link(src, dst, **kwargs):
            link(src, dst, **kwargs)
            if Path(src) == aside:
                raise KeyboardInterrupt

        with aside.open("rb") as reader, mock.patch.object(os, "link", interrupted_link):
            with self.assertRaises(KeyboardInterrupt):
                s.clean()
            self.assertTrue(path.samefile(aside))
            s.clean()
            self.assertFalse(aside.exists())
            self.assertEqual(reader.read(), s.read("x"))

    def test_transient_read_failures_while_opening_and_verifying(self):
        s = self.study
        s.value("x", 1)
        files = s.records.files
        files.save_copy(1, s.records.last, s.records.db.serialize())
        copy, = files.copies.glob("*.db")
        read = Path.read_bytes
        for answer in (FileNotFoundError(), OSError(errno.ESTALE, "stale"), OSError(errno.EIO, "read"), b"", bytes(17)):
            unseen = {files.path(0), files.path(1), copy}

            def briefly(path, unseen=unseen, answer=answer):
                if path in unseen:
                    unseen.remove(path)
                    if isinstance(answer, OSError):
                        raise answer
                    return answer
                return read(path)

            with (self.subTest(answer=answer), mock.patch.object(Path, "read_bytes", briefly),
                  praxic.open_study(self.root) as other):
                self.assertTrue(other.verify()["intact"])
                self.assertFalse(unseen)
                self.assertFalse(other.records.files._bad)
                self.assertEqual(other.read("x"), b"1")

    def test_a_stale_listing_and_stat_do_not_invent_a_gap(self):
        s = self.study
        s.value("x", 1)
        s.value("x", 2)
        path = s.records.files.path(1)
        listing, stat = os.listdir, Path.stat
        answers = iter([errno.ESTALE, errno.ENOENT, errno.EIO])

        def stale(folder):
            names = listing(folder)
            return [n for n in names if n != "1"] if folder == path.parent else names

        def briefly(file, **kwargs):
            if file == path and (code := next(answers, None)):
                raise OSError(code, "try again")
            return stat(file, **kwargs)

        with mock.patch.object(os, "listdir", stale), mock.patch.object(Path, "stat", briefly):
            self.assertTrue(s.verify()["data_complete"])

    def test_a_late_exit_of_an_interrupted_change_cannot_hide_newer_changes(self):
        self.study.value("x", 0)
        for step in range(1, 1000):
            with praxic.open_study(self.root) as s:
                held = []
                finished = interrupted(lambda step=step: s.value("mine", step), step, {"__exit__"}, keep=held)
                with on("writer"), mock.patch.object(changes, "COURTESY", 0):
                    self.study.value("x", step)
                self.assertEqual(s.read("x"), str(step).encode(), step)
                with s.edit():
                    s.value("left", step)
                    held.clear()
                    s.value("right", step)
                for name in ("left", "right"):
                    self.assertEqual(self.study.read(name), str(step).encode(), step)
                if finished is not None:
                    self.assertGreater(finished, 0)
                    return
        self.fail("Never finished the change")

    def test_a_brief_bad_checksum_during_a_read_or_a_link(self):
        s, read = self.study, changes._bytes
        s.value("x", 0)
        for where in ("read", "still", "link"):
            for bad in (lambda d: d[:10], lambda d: d[:len(d)//2], lambda d: bytes(len(d))):
                with self.subTest(where=where, bad=bad), praxic.open_study(self.root) as other:
                    files = s.records.files
                    files._seen = None
                    target = files.path(s.records._number + (where != "still"))
                    if where == "read":
                        other.value("x", s.records._number + 1)
                    hits = []

                    def briefly(path, bad=bad, target=target, hits=hits):
                        data = read(path)
                        if path == target and data:
                            hits.append(1)
                            if len(hits) == 1:
                                return bad(data)
                        return data

                    with mock.patch.object(changes, "_bytes", briefly):
                        if where == "link":
                            s.value("x", s.records._number + 1)
                        self.assertEqual(s.read("x"), other.read("x"))
                        self.assertGreaterEqual(len(hits), 2)

    def test_stat_before_a_link_can_fail_briefly(self):
        s, stat = self.study, Path.stat
        for code in (errno.ESTALE, errno.EIO):
            paths = {s.records.files.path(s.records._number + 2)}

            def briefly(path, paths=paths, code=code, **options):
                if path in paths:
                    paths.remove(path)
                    raise OSError(code, "try again")
                return stat(path, **options)

            with mock.patch.object(Path, "stat", briefly):
                s.value("x", code)
                self.assertFalse(paths)
                self.assertEqual(s.read("x"), str(code).encode())

    def test_restore_when_another_user_owns_the_read_only_copy(self):
        s = self.study
        s.value("x", "old")
        path = s.blobs.path(s.digest_of(s.data("x")))
        aside = s.home / "aside" / "lost" / path.name
        aside.parent.mkdir(parents=True)
        path.rename(aside)
        link = os.link

        def protected(src, dst, **options):
            if src == aside:
                raise PermissionError(errno.EPERM, "protected hard links")
            return link(src, dst, **options)

        replace = os.replace

        def stop_after_publication(src, dst):
            replace(src, dst)
            if dst == path:
                raise KeyboardInterrupt

        with aside.open("rb") as reader, mock.patch.object(os, "link", protected):
            with mock.patch.object(os, "replace", stop_after_publication), self.assertRaises(KeyboardInterrupt):
                s.clean()
            self.assertEqual(aside.read_bytes(), path.read_bytes())
            s.clean()
            self.assertEqual(reader.read(), b"old")
            self.assertEqual(path.stat().st_mode & 0o777, 0o444)
            self.assertFalse(aside.exists())
            self.assertEqual(s.read("x"), b"old")

    def test_a_gap_before_a_good_copy_does_not_delay_readers(self):
        s = self.study
        s.value("x", 1)
        s.value("x", 2)
        s.records.files.save_copy(2, s.records.last, s.records.db.serialize())
        s.records.files.path(1).unlink()
        with mock.patch("time.sleep", side_effect=AssertionError("waited")), praxic.open_study(self.root) as other:
            self.assertEqual(other.read("x"), b"2")

    def test_the_two_node_check_retries_its_own_link_reads(self):
        from tests.two_nodes import Node

        node = Node(self.root, 0, 1, True)
        target = self.root / "links" / "0"
        opening = Path.open
        answers = [errno.ENOENT, errno.EIO, errno.ESTALE]

        def briefly(path, *args, **kwargs):
            if path == target and answers:
                raise OSError(answers.pop(), "brief")
            return opening(path, *args, **kwargs)

        with mock.patch.object(Path, "open", briefly):
            node.links(5)
        self.assertEqual(node.retries, 3)
        self.assertGreater(node.waited, 0)

    def test_bad_reads_after_a_lost_reply_or_a_lost_race(self):
        s, link, read = self.study, os.link, changes._bytes
        for race in (False, True):
            with self.subTest(race=race), praxic.open_study(self.root) as other:
                target = s.records.files.path(s.records._number + 1)
                failures = []

                def reply(source, path, race=race, failures=failures, target=target, **options):
                    if path != target or failures:
                        return link(source, path, **options)
                    if race:
                        with mock.patch.object(os, "link", link), on("writer"), mock.patch.object(changes, "COURTESY", 0):
                            other.value("theirs", 1)
                        failures.extend(range(3))
                        raise FileExistsError
                    link(source, path, **options)
                    failures.extend(range(3))
                    raise OSError(errno.EIO, "reply lost")

                def briefly(path, failures=failures, target=target):
                    if path == target and failures:
                        failures.pop()
                        return b"cut off"
                    return read(path)

                with mock.patch.object(os, "link", reply), mock.patch.object(changes, "_bytes", briefly):
                    if race:
                        s.value("next", 2)
                        self.assertEqual(s.read("theirs"), b"1")
                    else:
                        with self.assertRaises(Unclear):
                            s.value("mine", 1)
                self.assertFalse(failures)
                self.assertEqual(other.read("mine"), b"1")
                s.names()

    def test_verify_reports_a_damaged_base_or_last_change(self):
        s = self.study
        s.value("x", 1)
        for number in (0, 1):
            path = s.records.files.path(number)
            data = path.read_bytes()
            for bad in (data[:-1], b"?" + data[1:], b""):
                with self.subTest(number=number):
                    path.write_bytes(bad)
                    try:
                        report = s.verify()
                        self.assertFalse(report["intact"])
                        self.assertEqual(report["damaged"][0]["copy"], str(path))
                    finally:
                        path.write_bytes(data)

    def test_a_transient_stat_during_a_turn_or_a_check_for_news(self):
        s, stat = self.study, Path.stat
        for code in (errno.ESTALE, errno.EIO):
            paths = {s.records.files.directory}

            def briefly(path, paths=paths, code=code, **options):
                if path in paths:
                    paths.remove(path)
                    raise OSError(code, "try again")
                return stat(path, **options)

            with mock.patch.object(Path, "stat", briefly):
                s.value("x", code)
                self.assertFalse(paths)
                paths.add(s.records.files.path(s.records._number + 1))
                self.assertFalse(s.records.overtaken())
                self.assertFalse(paths)

    def test_recovery_names_the_damaged_private_copy_to_remove(self):
        s = self.study
        aside = s.home / "aside" / "lost" / ("a" * 64)
        aside.parent.mkdir(parents=True)
        aside.write_text("bad")
        link = os.link

        def protected(src, dst, **options):
            if src == aside:
                raise PermissionError
            return link(src, dst, **options)

        with mock.patch.object(os, "link", protected), self.assertRaises(Error) as caught:
            s.clean()
        self.assertIn(f"remove {aside}", str(caught.exception))
        self.assertTrue(aside.exists())

    def test_the_two_node_check_finishes_short_reads(self):
        from tests.two_nodes import Node

        node = Node(self.root, 0, 1, True)
        read = os.pread

        def together(what, value=None):
            if what == "open-reading":
                self.study.value("large-copy", "new")
                self.study.clean()
            return [value]

        node.together = together
        with mock.patch.object(os, "pread", lambda fd, size, offset: read(fd, min(size, 65536), offset)):
            node.open(self.study)

    def test_the_two_node_check_refuses_an_empty_counter_immediately(self):
        from tests.two_nodes import Node

        node = Node(self.root, 0, 1, True)
        node.together = lambda what, value=None: [value]
        read, seen = Path.read_text, []

        def empty(path, *args, **kwargs):
            if path.name == "counter" and not seen:
                seen.append(True)
                return ""
            return read(path, *args, **kwargs)

        with mock.patch.object(Path, "read_text", empty), self.assertRaisesRegex(SystemExit, "counter"):
            node.claim(self.study, 1)
        self.assertEqual(node.retries, 0)

    def test_interrupting_a_look_inside_a_savepoint_preserves_the_interrupt(self):
        s = self.study
        with self.assertRaises(KeyboardInterrupt), s.edit():
            s.value("left", 1)
            with s.edit(pretend=True), s.looking():
                raise KeyboardInterrupt
        self.assertNotIn("left", s.names())

    def test_catching_an_interrupt_cannot_publish_half_an_edit(self):
        s = self.study
        with self.assertRaisesRegex(Error, "interrupted"), s.edit():
            s.value("left", 1)
            try:
                with s.looking():
                    raise KeyboardInterrupt
            except KeyboardInterrupt:
                pass
            s.value("right", 2)
        with praxic.open_study(self.root) as other:
            self.assertEqual(other.names(), [])
