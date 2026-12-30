"""What can go wrong between several machines that change one study, step by step.

``on`` and ``Elsewhere`` simulate the machines, see tests/machines.py.
"""

import errno
import json
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from unittest import mock

import praxic
from praxic import Error, machine
from praxic.graph import changes, records
from praxic.store import Conflict
from tests.helpers import StudyCase, downgrade, stranded
from tests.machines import SOURCE, Elsewhere, on
from tests.workflow.helpers import SlurmCase

LINK = os.link


def numbered(target):
    return Path(target).name.isdigit()


class MachineCase(StudyCase):
    def setUp(self):
        super().setUp()
        for target, name, value in ((changes, "COURTESY", 0.1), (records, "CLAIM_WAIT", 0.1)):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.changes = self.study.home / "changes"

    def open(self, name="other", root=None):
        with on(name):
            study = praxic.open_study(root or self.root)
        self.addCleanup(study.close)
        return study

    def at_link(self, before=None, *, instead=None):
        """Do something when the next change is about to get its number, or do something ``instead``."""
        def link(source, target, **options):
            if not numbered(target):
                return LINK(source, target, **options)
            patch.stop()
            if instead:
                return instead(source, target)
            before()
            return LINK(source, target, **options)
        patch = mock.patch.object(os, "link", link)
        patch.start()

    def values(self, study=None):
        study = study or praxic.open_study(self.root)
        self.addCleanup(study.close)
        return {name: json.loads(study.read(name)) for name in study.names()}


class Races(MachineCase):
    def test_a_single_change_is_repeated_on_the_new_state(self):
        s, other = self.study, self.open()

        def overtake():
            with on("other"):
                other.value("theirs", 1)

        self.at_link(overtake)
        s.value("mine", 1)
        self.assertEqual(self.values(), {"theirs": 1, "mine": 1})
        self.assertEqual(self.values(s), self.values(other))

    def test_a_reader_with_an_old_view_sees_a_whole_older_state_and_cannot_write_on_it(self):
        s, other = self.study, self.open()
        s.value("x", 1)
        self.assertEqual(other.read("x"), b"1")
        with s.edit():
            s.value("x", 2)
            s.value("y", 2)
        seen = {}
        read = changes.Changes.read

        def late(files, number):
            """The first looks still miss what is there."""
            seen[number] = seen.get(number, 0) + 1
            return None if seen[number] <= 3 else read(files, number)

        with on("other"), mock.patch.object(changes.Changes, "read", late):
            self.assertEqual(self.values(other), {"x": 1})
            other.value("z", 3)
        self.assertEqual(self.values(), {"x": 2, "y": 2, "z": 3})

    def test_a_machine_that_wakes_after_its_number_was_deleted(self):
        s, other = self.study, self.open()
        s.value("x", 0)
        self._sleep_through_100_changes(s, other)

    def test_a_machine_that_wakes_and_still_remembers_the_old_directory(self):
        s, other = self.study, self.open()
        s.value("x", 0)
        add, copies = changes.Changes.add, s.records.files.newest()

        def forgetful(files, *args, **options):
            if files is not s.records.files:
                return add(files, *args, **options)
            with (mock.patch.object(files, "newest", return_value=copies),
                  mock.patch.object(files, "has", return_value=True)):
                return add(files, *args, **options)

        with mock.patch.object(changes.Changes, "add", forgetful):
            self._sleep_through_100_changes(s, other)

    def _sleep_through_100_changes(self, s, other):
        number = s.records._number + 1

        def meanwhile():
            with on("other"):
                for n in range(1, 101):
                    other.value("x", n)
            self.assertFalse((self.changes / str(number)).exists())

        self.at_link(meanwhile)
        with self.assertRaises(Conflict), s.edit():
            s.value("x", -1)
        self.assertFalse((self.changes / str(number)).exists())
        self.assertEqual((self.values()["x"], json.loads(s.read("x"))), (100, 100))

    def test_a_machine_that_sleeps_right_after_its_change_was_saved_does_not_repeat_it(self):
        s, other = self.study, self.open()
        s.value("x", 0)
        for later, known in ((3, True), (40, True), (150, False)):
            with self.subTest(later=later):
                before = json.loads(s.read("x"))

                def then_sleep(source, target, later=later):
                    LINK(source, target)
                    with on("other"):
                        for n in range(later):
                            other.value("y", n)

                def add_one():
                    with s.edit():
                        s.value("x", json.loads(s.read("x")) + 1)

                self.at_link(instead=then_sleep)
                if known:
                    s.records.repeat(lambda: s.value("x", json.loads(s.read("x")) + 1), s.edit)
                else:
                    with self.assertRaisesRegex(Error, "Cannot tell whether this change was saved") as unclear:
                        add_one()
                    self.assertNotIsInstance(unclear.exception, Conflict)
                self.assertEqual(self.values()["x"], before + 1)
                self.assertEqual(self.values(s), self.values())

    def test_a_refusal_counts_only_if_it_is_about_the_latest_state(self):
        """Here others replaced a value and deleted its old copy while we were about to read it."""
        s, other = self.study, self.open()
        s.value("x", 1)

        def meanwhile():
            with on("other"):
                other.value("x", 2)
                other.clean()

        with self.assertRaisesRegex(Conflict, "Another machine changed.*older state"), s.edit():
            meanwhile()
            s.read("x")
        self.assertEqual(s.read("x"), b"2")
        with s.looking():
            with on("other"):
                other.value("x", 3)
                other.clean()
            with self.assertRaisesRegex(Error, "deleted"):
                s.read("x")  # The caller asked for one state.
        find, moved = type(s).digest_of, []

        def slow(study, row):
            if study is s and not moved:
                moved.append(True)
                with on("other"):
                    other.value("x", 4)
                    other.clean()
            return find(study, row)

        with mock.patch.object(type(s), "digest_of", slow):
            self.assertEqual(s.read("x"), b"4")
        with self.assertRaisesRegex(Error, "no data named") as wrong, s.edit():
            s.read("typo")
        self.assertNotIsInstance(wrong.exception, Conflict)

    def test_a_copy_that_is_deleted_while_someone_opens_the_study(self):
        s = self.study
        read, seen = changes.Changes.read, []

        def meanwhile(files, number):
            found = read(files, number)
            if not seen:
                seen.append(number)
                for n in range(100):
                    s.value("x", n)
                self.assertFalse(files.copy(number).exists())
            return found

        with mock.patch.object(changes.Changes, "read", meanwhile):
            other = self.open()
        self.assertEqual(self.values(other), {"x": 99})
        self.assertFalse((self.changes / f"{seen[0]}.db").exists())

    def test_old_changes_are_deleted_but_never_the_newest_copy(self):
        for n in range(200):
            self.study.value("x", n)
        names = {p.name for p in self.changes.iterdir()}
        self.assertLess(len(names), 110)
        self.assertLessEqual(len([n for n in names if n.endswith(".db")]), 2)
        self.assertEqual(self.values(), {"x": 199})

    def test_killed_at_any_moment_a_writer_leaves_a_whole_state(self):
        code = """
n = int(study.read("x"))
while True:
    n += 1
    with study.edit():
        study.value("x", n)
        study.value("y", n)
    print(n, flush=True)
"""
        self.study.value("x", 0)
        self.study.value("y", 0)
        for delay in (0.01, 0.03, 0.05, 0.08, 0.13):
            writer = Elsewhere(self, "writer", code)
            writer.says()
            time.sleep(delay)
            writer.process.send_signal(signal.SIGKILL)
            _, out, _ = writer.end()
            told = max(map(int, out.split()), default=0)
            found = self.values()
            self.assertEqual(found["x"], found["y"])
            self.assertGreaterEqual(found["x"], told)


class Filesystem(MachineCase):
    """What happens if the one guarantee we need is missing, or a reply gets lost."""

    def test_two_machines_with_the_same_number_are_noticed(self):
        s, other = self.study, self.open()

        def overtaken(source, target):
            with on("other"):
                other.value("theirs", 1)
            os.replace(source, target)  # a filesystem that lets both succeed

        self.at_link(instead=overtaken)
        s.value("mine", 1)
        with on("other"):
            other.value("more", 1)
        for look in (s.names, lambda: s.value("next", 1)):
            with self.assertRaisesRegex(Error, "Two machines|two machines"):
                look()

        def lost(source, target):  # The other one overwrote ours before we looked.
            LINK(source, target)
            change = json.loads(Path(target).read_bytes())
            Path(target).unlink()
            Path(target).write_text(json.dumps({**change, "id": "another"}))

        self.at_link(instead=lost)
        with on("other"), self.assertRaisesRegex(Error, "does not keep hard links exclusive"):
            other.value("last", 1)

    def test_a_lost_reply_does_not_lose_or_repeat_the_change(self):
        for number, error in enumerate((OSError(errno.EIO, "lost"), FileExistsError(errno.EEXIST, "sent twice"))):
            def reply(source, target, error=error):
                LINK(source, target)
                raise error

            before = self.study.records._number
            self.at_link(instead=reply)
            self.study.value("x", number)
            self.assertEqual(self.study.records._number, before + 1)
            self.assertEqual(self.values()["x"], number)

    def test_without_hard_links_nothing_is_changed(self):
        def refuse(source, target):
            raise PermissionError(errno.EPERM, "Operation not permitted")

        self.at_link(instead=refuse)
        with self.assertRaisesRegex(Error, "no hard links.*Nothing was changed"):
            self.study.value("x", 1)
        self.assertEqual(self.values(), {})
        self.assertFalse([p for p in self.changes.iterdir() if p.name.startswith(".new-")])

    def test_a_full_disk_is_explained(self):
        def full(source, target):
            raise OSError(errno.ENOSPC, "No space left on device")

        self.at_link(instead=full)
        with self.assertRaisesRegex(Error, "Cannot save a change.*No space left"):
            self.study.value("x", 1)
        self.study.value("x", 2)
        self.assertEqual(self.values(), {"x": 2})

    def test_an_incomplete_copy_of_a_study_is_noticed(self):
        for n in range(4):
            self.study.value("x", n)
        copy = self.root / "copy"
        shutil.copytree(self.study.home, copy / ".praxic")
        last = self.study.records._number
        (copy / ".praxic/changes" / str(last - 1)).unlink()
        other = praxic.open_study(copy)
        self.addCleanup(other.close)
        with self.assertRaisesRegex(Error, "incomplete copy"):
            other.value("x", 9)
            other.names()


class Claims(MachineCase):
    def test_same_host_name_does_not_mean_same_machine(self):
        with on("one", host="node"):
            mine = machine.identity(self.root)
            self.assertTrue(machine.here(mine, self.root))
        with on("two", host="node"):
            self.assertFalse(machine.here(mine, self.root))

    def test_a_client_that_died_here_needs_no_person(self):
        code = "import os, praxic, sys\ns = praxic.open_study(sys.argv[1])\nwith s.batches.lock(): os._exit(1)"
        subprocess.run([sys.executable, "-c", code, str(self.root)], cwd=SOURCE)
        self.assertTrue(self.study.batches.state.claim())
        self.assertEqual(self.study.collect(), {})
        self.assertIsNone(self.study.batches.state.claim())

    def test_after_a_restart_only_a_local_disk_proves_that_the_holder_is_gone(self):
        s = self.study
        for local in (True, False):
            with self.subTest(local=local), mock.patch.object(machine, "local_disk", return_value=local):
                with mock.patch.object(machine, "BOOT", "before the restart"):
                    s.batches.state.take({**machine.identity(self.root), "id": "abc", "since": "then"})
                if local:
                    s.collect()
                else:
                    with self.assertRaisesRegex(Error, "take-over abc"):
                        s.collect()
                    s.take_over("abc")
                    s.collect()

    def test_take_over_needs_the_right_claim_and_a_process_that_is_not_seen_running(self):
        s, other = self.study, self.open()
        with self.assertRaisesRegex(Error, "nothing is waiting"):
            s.take_over("abc")
        with s.batches.lock():
            claim = s.batches.state.claim()["id"]
            with self.assertRaisesRegex(Error, "still running"):
                s.take_over(claim)
            with on("other"):
                with self.assertRaisesRegex(Error, "No process holds the claim 'abc'"):
                    other.take_over("abc")
                self.assertIn("take-over " + claim, " ".join(other.status()["warnings"]))

    def test_an_edit_waits_while_copies_are_deleted_and_never_keeps_one_that_is_gone(self):
        s, other = self.study, self.open()
        s.value("x", 700)
        s.remove("x")
        delete = type(s)._delete

        def deleting(study, paths):
            with on("other"), self.assertRaisesRegex(Error, "is deleting stored copies. Nothing was changed"):
                other.value("again", 700)
            return delete(study, paths)

        with mock.patch.object(type(s), "_delete", deleting):
            s.clean()
        self.assertEqual(self.values(), {})
        with on("other"):
            other.value("again", 700)

            def meanwhile():
                """Our edit has kept the copy, and is about to say who uses it."""
                s.remove("again")
                s.clean()

            self.at_link(meanwhile)
            other.value("twice", 700)
        self.assertEqual(self.values(), {"twice": 700})
        self.assertFalse(s.verify().get("damaged"))
        self.assertEqual(s.read("twice"), b"700")

    def test_a_late_process_deletes_nothing_after_someone_took_over(self):
        s, other = self.study, self.open()
        s.value("x", 700)
        s.remove("x")
        blobs = set(os.listdir(s.blobs.directory))
        self.assertTrue(blobs)
        delete = type(s)._delete

        def late(study, paths):
            with on("other"):
                other.take_over(other.batches.state.claim()["id"])
                other.value("again", 700)
            return delete(study, paths)

        with mock.patch.object(type(s), "_delete", late), self.assertRaisesRegex(Error, "took over"):
            s.clean()
        self.assertEqual(set(os.listdir(s.blobs.directory)), blobs)
        self.assertEqual(self.values(), {"again": 700})

    def test_a_copied_study_does_not_depend_on_the_process_that_used_the_original(self):
        s = self.study
        s.value("x", 1)
        with s.batches.lock():
            shutil.copytree(s.home, self.root / "copy/.praxic")
        copy = self.open(root=self.root / "copy")
        with on("other"):
            copy.value("y", 1)
            with self.assertRaisesRegex(Error, "take-over") as refused:
                copy.clean()
            copy.take_over(str(refused.exception).split()[-1])
            copy.clean()
        self.assertEqual((set(copy.names()), self.values()), ({"x", "y"}, {"x": 1}))


class Work(MachineCase):
    def test_a_local_run_elsewhere_holds_only_its_own_operations(self):
        s = self.study
        s.template("copy", "cp {x:path} {o}", outputs=["o"])
        for name in ("one", "three"):
            s.use("copy", name=name, inputs={"x": len(name)}, outputs={"o": f"o-{name}"})
        with on("other"):
            stranded(self.open(), "o-one")
        self.assertEqual(s.run("o-three")["ran"], ["three"])
        s.value("free", 1)
        with self.assertRaisesRegex(Error, "Manage it on other"):
            s.run("o-one")


class Submissions(SlurmCase):
    def test_two_machines_submit_the_same_work_once(self):
        self.commands("echo {n:value} > {o}", 1, cores=1, memory=100, seconds=60)
        both = [Elsewhere(self, name, """
pause()
try:
    print("submitted", study.submit()["batch"])
except praxic.Error as exc:
    print("refused", exc)
""") for name in ("one", "two")]
        for one in both:
            self.assertEqual(one.says(), "ready")
        for one in both:
            one.go_on()
        ends = [one.end() for one in both]
        self.assertEqual([code for code, _, _ in ends], [0, 0], ends)
        self.assertEqual(len(list(self.home.glob("*.args"))), 1)
        # Whoever comes second is refused, or finds the result if the job was fast.
        batch, = {out.split()[1] for _, out, _ in ends if out.startswith("submitted")} - {"None"}
        self.finish(batch)
        self.assertEqual(self.study.read("o0"), b"0\n")


class OlderFormats(MachineCase):
    def setUp(self):
        super().setUp()
        self.study.value("x", 1)
        downgrade(self.study, 11)
        self.old = self.study.home / "study.db"

    def test_two_machines_upgrade_at_once(self):
        both = [Elsewhere(self, name, "pause()\nstudy.value(me, 2)") for name in ("one", "two")]
        for one in both:
            self.assertEqual(one.says(), "ready")
        for one in both:
            one.go_on()
        for one in both:
            code, _, err = one.end()
            self.assertEqual(code, 0, err)
        self.assertEqual(self.values(), {"x": 1, "one": 2, "two": 2})
        self.assertTrue(self.old.with_name("study-format-11.db").exists())

    def test_an_interrupted_upgrade_is_finished(self):
        with (mock.patch.object(changes.Changes, "retire", side_effect=KeyboardInterrupt),
              self.assertRaises(KeyboardInterrupt)):
            self.study.value("y", 1)
        self.assertEqual(sqlite3.connect(self.old).execute("PRAGMA user_version").fetchone()[0], 11)
        study = self.open()
        study.value("z", 1)
        self.assertEqual(self.values(), {"x": 1, "z": 1})
        self.assertEqual(sqlite3.connect(self.old).execute("PRAGMA user_version").fetchone()[0], records.VERSION)

    def test_an_older_version_that_has_the_file_open_cannot_write_to_it_any_more(self):
        old = sqlite3.connect(self.old, isolation_level=None)
        self.addCleanup(old.close)
        self.assertEqual(old.execute("SELECT name FROM data").fetchall(), [("x",)])
        self.study.value("y", 1)
        with self.assertRaises(sqlite3.Error):
            old.execute("INSERT INTO data (name, kind) VALUES ('lost', 'claim')")

    def test_nobody_upgrades_while_an_older_version_writes(self):
        old = sqlite3.connect(self.old, isolation_level=None)
        self.addCleanup(old.close)
        old.execute("BEGIN IMMEDIATE")
        code = "import praxic, sys\npraxic.open_study(sys.argv[1]).value('y', 1)"
        done = subprocess.run([sys.executable, "-c", code, str(self.root)], cwd=SOURCE, capture_output=True, text=True)
        self.assertIn("An older version of Praxic is using this study", done.stderr)
        old.execute("COMMIT")
        self.study.value("y", 1)
        self.assertEqual(self.values(), {"x": 1, "y": 1})

    def test_an_interrupted_write_of_an_older_version_is_not_undone_in_place(self):
        """Its machine may still be alive, and then it would lose its journal."""
        code = """
import os, sqlite3, sys
db = sqlite3.connect(sys.argv[1], isolation_level=None)
db.execute("PRAGMA cache_size = 1")
db.execute("BEGIN IMMEDIATE")
for n in range(2000):
    db.execute("INSERT INTO data (name, kind) VALUES (?, 'claim')", (f"half {n}",))
os._exit(1)
"""
        subprocess.run([sys.executable, "-c", code, str(self.old)])
        journal = self.old.with_name("study.db-journal")
        before = self.old.read_bytes(), journal.read_bytes()
        self.assertGreater(len(before[1]), 512)
        self.assertEqual(self.values(), {"x": 1})
        self.assertEqual((self.old.read_bytes(), journal.read_bytes()), before)
        study = self.open()
        study.value("y", 1)
        self.assertEqual(self.values(), {"x": 1, "y": 1})
