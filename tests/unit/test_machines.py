"""What can go wrong between several machines that change one study, step by step.

``on`` and ``Elsewhere`` simulate the machines, see tests/machines.py.
"""

import contextlib
import errno
import json
import os
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from unittest import mock

import praxic
from praxic import Error, machine
from praxic.graph import changes, records
from praxic.store import Blobs, Conflict
from praxic.study import Study
from praxic.workflow import batches, engine, slurm, submission
from praxic.workflow.batches import Batches
from praxic.workflow.state import State
from tests.helpers import StudyCase, downgrade, stranded
from tests.machines import SOURCE, Elsewhere, interrupted, on
from tests.workflow.helpers import SlurmCase

LINK = os.link


def fails(code, text="on purpose"):
    def failing(*args, **options):
        raise OSError(code, text)
    return failing


def numbered(target):
    return Path(target).name.isdigit()


@contextlib.contextmanager
def impatient():
    """Do not wait long for files that will not show up."""
    with mock.patch.object(changes, "PATIENCE", 0.1), mock.patch.object(records, "PATIENCE", 0.1):
        yield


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

    def at_link(self, before=None, *, instead=None, once=True):
        """Do something when the next change is about to get its number, or do something ``instead``."""
        def link(source, target, **options):
            if not numbered(target):
                return LINK(source, target, **options)
            if once:
                patch.stop()
            if instead:
                return instead(source, target)
            before()
            return LINK(source, target, **options)
        patch = mock.patch.object(os, "link", link)
        patch.start()
        self.addCleanup(patch.stop)
        return patch

    def numbers(self):
        return sorted(int(p.name) for p in self.changes.glob("*/*") if p.name.isdigit())

    def path(self, number, root=None):
        return changes.Changes((root or self.root) / ".praxic").path(number)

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

    def test_no_number_ever_becomes_free_again(self):
        """However late a writer is, and whatever it still remembers, it is told that nothing was saved."""
        s, third, other = self.study, self.open("third"), self.open()
        s.value("x", 0)
        third.names()
        read, seen = changes.Changes.read, {}

        def meanwhile():
            with on("other"):
                for n in range(1, 101):
                    other.value("x", n)
            seen.update(dict.fromkeys(range(self.numbers()[-1] + 2), 0))

        def forgetful(files, number):
            """Another look at the directory first shows what it was before."""
            if files is other.records.files or number not in seen:
                return read(files, number)
            seen[number] += 1
            return None if seen[number] < 3 else read(files, number)

        with mock.patch.object(changes.Changes, "read", forgetful):
            for late, name in ((s, "one"), (third, "two")):
                with on(name):
                    late.names()
                    seen.clear()
                    self.at_link(meanwhile)
                    with self.assertRaisesRegex(Conflict, "Nothing of this change was saved"), late.edit():
                        late.value("x", -1)
                    self.assertTrue(seen)
                    seen.clear()
        self.assertEqual(self.numbers(), list(range(self.numbers()[-1] + 1)))
        for study in (s, third, other, None):
            self.assertEqual(self.values(study), {"x": 100})

    def test_a_machine_that_sleeps_right_after_its_change_was_saved_knows_that(self):
        s, other = self.study, self.open()
        s.value("x", 0)
        for later in (3, 40, 150):
            with self.subTest(later=later):
                before = json.loads(s.read("x"))

                def then_sleep(source, target, later=later):
                    LINK(source, target)
                    with on("other"):
                        for n in range(later):
                            other.value("y", n)

                self.at_link(instead=then_sleep)
                with s.edit():
                    s.value("x", json.loads(s.read("x")) + 1)
                self.assertEqual(self.values()["x"], before + 1)
                self.assertEqual(self.values(s), self.values())

    def test_a_writer_that_dies_right_after_the_link_has_saved_its_change(self):
        for before in (True, False):
            code = f"""
link = os.link
def last(source, target, **options):
    if not str(target).rpartition("/")[2].isdigit():
        return link(source, target, **options)
    if {before}:
        os._exit(7)
    link(source, target, **options)
    os._exit(7)
os.link = last
with study.edit():
    study.value("x", 7)
    study.value("y", 7)
"""
            last = self.numbers()[-1]
            self.assertEqual(Elsewhere(self, "dying", code).end()[0], 7)
            self.assertEqual(self.numbers()[-1], last + (not before))
            self.assertEqual(self.values(), {} if before else {"x": 7, "y": 7})
        self.study.value("x", 1)
        self.assertEqual(self.values(), {"x": 1, "y": 7})

    def test_a_late_full_copy_keeps_nobody_on_an_old_state(self):
        s, other = self.study, self.open()
        save, late = changes.Changes.save_copy, []

        def slow(files, number, key, data):
            if files is s.records.files and not late:
                late.append(number)
                with on("other"):
                    for n in range(150):
                        other.value("x", n)
            save(files, number, key, data)

        with mock.patch.object(changes.Changes, "save_copy", slow):
            for n in range(60):
                s.value("y", n)
        self.assertTrue(late)
        for study in (s, other, None):
            self.assertEqual(self.values(study), {"x": 149, "y": 59})

    def test_full_copies_only_save_time(self):
        for n in range(200):
            self.study.value("x", n)
        copies = self.study.home / "copies"
        self.assertEqual(len(list(copies.iterdir())), 2)
        self.assertEqual(self.numbers(), list(range(201)))
        shutil.rmtree(copies)
        self.assertEqual(self.values(), {"x": 199})

    def test_a_full_copy_that_is_not_what_was_saved_only_costs_time(self):
        s = self.study
        for n in range(80):
            s.value("x", n)
        folder = s.home / "copies"
        newest, earlier = sorted(folder.iterdir(), key=lambda p: int(p.name.partition("-")[0]), reverse=True)
        good = newest.read_bytes()
        with praxic.open_study(self.root / "another", create=True) as another:
            for n in range(80):
                another.value("x", -n)
        foreign = max((another.home / "copies").iterdir())
        changed = bytearray(good)
        changed[good.index(b"file", 5000)] ^= 1
        for data in (b"", good[:5000], bytes(changed), earlier.read_bytes(), foreign.read_bytes()):
            newest.write_bytes(data)
            self.assertEqual(self.values(), {"x": 79})
        newest.write_bytes(b"")
        shutil.copy(foreign, folder)
        study = self.open()
        for n in range(80, 160):
            study.value("x", n)
        self.assertEqual(self.values(), {"x": 159})
        self.assertFalse(newest.exists())
        self.assertEqual(len(list(folder.iterdir())), 2)

    def test_a_long_change_does_not_slow_down_every_opening(self):
        with self.study.edit():
            for n in range(1000):
                self.study.value(f"x{n}", 1)
        self.assertEqual(len(list((self.study.home / "copies").iterdir())), 1)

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

    def test_a_full_copy_that_is_deleted_while_someone_opens_the_study(self):
        s = self.study
        for n in range(40):
            s.value("x", n)
        find, seen = changes.Changes.newest_copies, []

        def meanwhile(files):
            found = find(files)
            if not seen:
                seen.extend(found)
                shutil.rmtree(files.copies)
            return found

        with mock.patch.object(changes.Changes, "newest_copies", meanwhile):
            other = self.open()
        self.assertTrue(seen)
        self.assertEqual(self.values(other), {"x": 39})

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


    def test_after_an_interrupt_at_any_step_of_a_change_later_ones_are_saved(self):
        s, step, lines = self.study, 0, None

        def both():
            with s.edit():
                s.value("left", step)
                s.value("right", step)

        while lines is None:
            step += 3
            lines = interrupted(both, step)
            s.value("later", step)
            found = self.values()
            with self.subTest(step=step):
                self.assertEqual((found["later"], found.get("left")), (step, found.get("right")))
                self.assertEqual(self.values(s), found)
        self.assertGreater(step, 300)


class Filesystem(MachineCase):
    """What happens if the one guarantee we need is missing, or the disk has problems."""

    def test_two_machines_with_the_same_number_are_noticed(self):
        s, other = self.study, self.open()

        def overtaken(source, target):
            with on("other"):
                other.value("theirs", 1)
            os.replace(source, target)  # a filesystem that lets both succeed

        self.at_link(instead=overtaken)
        s.value("mine", 1)
        for look in (other.names, lambda: other.value("next", 1)):
            with on("other"), self.assertRaisesRegex(Error, "does not keep hard links exclusive"):
                look()

        def lost(source, target):  # The other one overwrote ours before we looked.
            LINK(source, target)
            Path(target).unlink()
            Path(target).write_bytes(self.path(1).read_bytes())  # Another complete change with a valid id.

        self.at_link(instead=lost)
        with self.assertRaisesRegex(Error, "does not keep hard links exclusive"):
            s.value("last", 1)

    def test_an_error_after_the_link_does_not_hide_that_the_change_was_saved(self):
        errors = [OSError(code, "the reply got lost") for code in (errno.EIO, errno.ENOSPC, errno.EPERM, errno.ESTALE)]
        for number, error in enumerate((*errors, FileExistsError(errno.EEXIST, "sent twice"))):
            def reply(source, target, error=error):
                LINK(source, target)
                raise error

            before = self.study.records._number
            self.at_link(instead=reply)
            self.study.value("x", number)
            self.assertEqual(self.study.records._number, before + 1)
            self.assertEqual(self.values()["x"], number)

    def test_an_error_says_what_was_saved(self):
        for code, message in ((errno.EPERM, "refuses hard links.*Nothing was changed"),
                              (errno.ENOSPC, "Cannot save a change.*Nothing was changed"),
                              (errno.EIO, "Cannot tell whether this change was saved")):
            with self.subTest(message):
                patch = self.at_link(instead=fails(code), once=False)
                with self.assertRaisesRegex(Error, message) as refused:
                    self.study.value("x", code)
                self.assertNotIsInstance(refused.exception, Conflict)
                patch.stop()
                self.assertEqual((self.values(), self.values(self.study)), ({}, {}))
        with (mock.patch.object(os, "fsync", fails(errno.ENOSPC, "No space left")),
              self.assertRaisesRegex(Error, "No space left.*Nothing was changed")):
            self.study.value("x", 1)
        self.assertFalse([p for p in self.changes.rglob("*") if p.name.startswith(".new-")])
        self.study.value("x", 1)
        self.assertEqual(self.values(), {"x": 1})

    def test_after_one_unclear_answer_nothing_proves_that_a_change_was_not_saved(self):
        read = changes._bytes
        for number, (code, seen) in enumerate(((errno.EDQUOT, None), (errno.EPERM, None), (errno.EIO, OSError(errno.EIO, "x")))):
            asked = []

            def link(source, target, code=code, asked=asked):
                asked.append(target)
                if len(asked) == 1:
                    LINK(source, target)
                    raise OSError(errno.EIO, "the reply got lost")
                raise OSError(code, "later")

            def blind(path, asked=asked, seen=seen):
                if path not in asked:
                    return read(path)
                if seen:
                    raise seen
                return None

            patch = self.at_link(instead=link, once=False)
            with (mock.patch.object(changes, "_bytes", blind),
                  self.assertRaisesRegex(Error, "Cannot tell whether this change was saved") as unclear):
                self.study.value("x", number)
            patch.stop()
            self.assertNotIn("Nothing was changed", str(unclear.exception))
            self.assertEqual((self.values()["x"], self.values(self.study)["x"]), (number, number))

    def test_a_disk_that_does_not_confirm_a_saved_change_is_reported(self):
        with (mock.patch.object(changes, "_flush", fails(errno.EIO)),
              self.assertRaisesRegex(Error, "was saved, but the disk did not confirm it")):
            self.study.value("x", 1)
        self.study.value("y", 2)
        self.assertEqual((self.values(), self.values(self.study)), ({"x": 1, "y": 2},) * 2)

    def test_problems_with_upkeep_do_not_concern_a_saved_change(self):
        with mock.patch.object(changes.Changes, "save_copy", fails(errno.ENOSPC)) as _:
            for n in range(50):
                self.study.value("x", n)
        self.assertEqual(self.values(), {"x": 49})

    def test_no_locks_of_any_kind_are_needed(self):
        self.study.value("x", 1)
        downgrade(self.study, 11)
        with (mock.patch.object(socket.socket, "bind", fails(errno.EPERM)),
              mock.patch("fcntl.lockf", fails(errno.ENOLCK)), mock.patch("fcntl.flock", fails(errno.ENOLCK))):
            self.study.value("y", 2)
            self.upper("y", "big")
            self.assertEqual(self.study.run()["ran"], ["make-big"])
            self.study.clean()
        self.assertEqual(self.values()["y"], 2)

    def test_processes_here_take_turns(self):
        with self.study.records.files.lock("graph"):
            with self.assertRaisesRegex(Error, "Busy"), self.study.records.files.lock("graph", timeout=0):
                pass
            with on("other"), self.study.records.files.lock("graph", timeout=0):
                pass

    def test_an_incomplete_copy_of_a_study_is_noticed(self):
        for n in range(4):
            self.study.value("x", n)
        last = self.study.records._number
        for missing in (last - 1, 0):
            copy = self.root / f"copy without {missing}"
            shutil.copytree(self.study.home, copy / ".praxic")
            self.path(missing, copy).unlink()
            with impatient(), self.assertRaisesRegex(Error, "incomplete copy"):
                other = self.open(root=copy)
                report = other.verify()
                self.assertEqual((report["data_complete"], report["missing_changes"]), (False, [missing]))
                other.value("x", 9)
            self.assertFalse(self.path(last + 1, copy).exists())

    def test_a_copy_that_lacks_several_changes_is_not_continued(self):
        for n in range(80):
            self.study.value("x", n)
        self.assertEqual(self.numbers(), list(range(81)))
        copied = max(int(p.name.partition("-")[0]) for p in (self.study.home / "copies").iterdir())
        cases = {"two in a row": ([78, 79], False), "after the full copy": (range(copied + 1, 80), False),
                 "around the full copy": (range(copied - 2, 80), False), "before it": ([5, 6, 7], True),
                 "without one": ([5, 6, 7], False), "the last ones": (range(copied - 5, 81), False)}
        for name, (missing, readable) in cases.items():
            with self.subTest(name), impatient():
                copy = self.root / name
                shutil.copytree(self.study.home, copy / ".praxic")
                for number in missing:
                    self.path(number, copy).unlink()
                if name == "without one":
                    shutil.rmtree(copy / ".praxic/copies")
                before = set(copy.rglob("*"))
                if readable:
                    other = self.open(root=copy)
                    self.assertEqual(other.read("x"), b"79")
                    self.assertEqual(other.verify()["missing_changes"], list(missing))
                with self.assertRaisesRegex(Error, "incomplete copy"):
                    (other if readable else self.open(root=copy)).value("x", 100)
                self.assertEqual({p for p in copy.rglob("*") if "blobs" not in p.parts}, {p for p in before if "blobs" not in p.parts})

    def test_a_listing_that_shows_too_little_does_not_hide_a_missing_change(self):
        files, listdir = changes.Changes(self.root / "many"), os.listdir
        for number in range(1200):
            files.path(number).parent.mkdir(parents=True, exist_ok=True)
            if number != 1150:
                files.path(number).touch()

        def old(folder):
            """What a network filesystem can show some time after it was true."""
            return [name for name in listdir(folder) if not (name.isdigit() and 1 <= int(name) <= 1100 and name != "1000")]

        with mock.patch.object(os, "listdir", old):
            self.assertEqual((files.missing(), files.missing(patience=0.1)), ([1150], [1150]))
        for number in range(1, 1100):
            files.path(number).unlink()
        self.assertEqual(files.missing()[-1], 1150)

    def test_names_and_contents_of_copies_that_nobody_here_wrote(self):
        copies, bad = self.study.home / "copies", b"no database at all"
        copies.mkdir(exist_ok=True)
        self.study.value("x", 1)
        number, key = self.study.records._number, self.study.records.last
        for name in ("\u00b2-a-b.db", changes._copy_name(number, key, bad)):
            (copies / name).write_bytes(bad)
        (self.changes / "\u00b2").mkdir()
        (self.changes / "0" / "\u00b2").touch()
        study = self.open()
        self.assertEqual((self.values(study), study.records.files.missing()), ({"x": 1}, []))

    def test_an_older_state_can_be_restored_on_purpose(self):
        self.study.value("x", 0)
        shutil.copytree(self.changes, self.root / "backup")
        for n in range(80):
            self.study.value("x", n)
        shutil.rmtree(self.changes)
        shutil.copytree(self.root / "backup", self.changes)
        with impatient(), self.assertRaisesRegex(Error, "delete .*copies"):
            self.open()
        shutil.rmtree(self.study.home / "copies")
        other = self.open()
        other.value("y", 1)
        self.assertEqual(self.values(), {"x": 0, "y": 1})

    def test_damage_to_a_change_is_noticed(self):
        for n in range(80):
            self.study.value("x", n)
        self.assertTrue(self.study.verify()["intact"])
        for number in (0, 3, 79):
            path = self.path(number)
            good = path.read_bytes()
            path.write_bytes(good[:-9] + b"?" + good[-8:])
            report = self.open().verify() if number < 64 else self.study.verify()
            self.assertFalse(report["intact"], number)
            path.write_bytes(good)

    def test_two_copies_that_changed_separately_are_not_merged(self):
        s, copy = self.study, self.root / "copy"
        s.value("x", 1)
        shutil.copytree(s.home, copy / ".praxic")
        there = self.open(root=copy)
        for n in range(40):
            s.value("here", n)
            there.value("there", n)
        there.value("more", 1)
        shutil.copytree(self.changes, copy / ".praxic/changes", dirs_exist_ok=True)
        for _ in range(2):
            with self.assertRaisesRegex(Error, "changed separately"):
                self.open(root=copy).names()
            shutil.rmtree(copy / ".praxic/copies", ignore_errors=True)

    def test_a_study_that_was_replaced_is_not_continued(self):
        s = self.study
        for n in range(3):
            s.value("x", n)
        saved = self.root / "saved"
        shutil.copytree(s.home, saved)
        for restored in (True, False):
            study = self.open()
            study.value("later", 1)
            shutil.rmtree(s.home)
            if restored:
                shutil.copytree(saved, s.home)
            fresh = praxic.open_study(self.root, create=True)
            self.addCleanup(fresh.close)
            for n in range(5):
                fresh.value("new", n)
            for use in (study.names, lambda study=study: study.value("y", 1)):
                with self.assertRaisesRegex(Error, "Open it again|does not follow"):
                    use()
            self.assertNotIn("y", fresh.names())


class Records(MachineCase):
    """What the next change of the format can rely on."""

    def next_format(self):
        for name, value in (("STEPS", {**records.STEPS, 18: "CREATE TABLE notes (name TEXT PRIMARY KEY) STRICT"}), ("VERSION", 18)):
            patch = mock.patch.object(records, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def test_the_first_change_makes_the_steps_to_a_newer_format(self):
        s, other = self.study, self.open()
        s.value("x", 1)
        self.next_format()
        self.assertEqual((s.names(), s.records.has("notes"), s.records.version), (["x"], False, 17))
        with s.edit():
            pass
        self.assertFalse(s.records.has("notes"))
        with s.edit():
            s.records.db.execute("INSERT INTO notes VALUES ('t')")
        for study in (s, other, self.open()):
            self.assertEqual(study.names(), ["x"])
            self.assertEqual(study.records.db.execute("SELECT name FROM notes").fetchone()[0], "t")
            self.assertEqual(study.records.version, 18)
        with praxic.open_study(self.root / "new", create=True) as new:
            self.assertTrue(new.records.has("notes"))

    def test_an_open_client_refuses_a_format_that_is_newer_than_itself(self):
        s = self.study
        old = Elsewhere(self, "old", """
study.names()
for use in (study.names, lambda: study.value("y", 1), lambda: praxic.open_study(study.root)):
    pause()
    try:
        use()
    except praxic.Error as exc:
        print(exc)
""")
        self.assertEqual(old.says(), "ready")
        self.next_format()
        s.value("x", 1)
        last = self.numbers()[-1]
        for _ in range(3):
            old.go_on()
            self.assertIn("uses format 18, but Praxic reads 9 to 17", old.says())
            old.says()
        self.assertEqual(self.numbers()[-1], last)

    def test_a_change_of_an_unknown_table_makes_everybody_read_again(self):
        s, other = self.study, self.open()
        self.next_format()
        other.names()
        loads = other.records.loads
        with s.edit():
            s.records.db.execute("INSERT INTO notes VALUES ('t')")
        other.names()
        self.assertGreater(other.records.loads, loads)

    def test_every_form_of_statement_has_the_same_effect_elsewhere_or_is_refused(self):
        s, other = self.study, self.open()
        db = s.records.db
        s.value("x", 1)
        insert = "INSERT INTO data (name, kind, content) VALUES "
        with s.edit():
            db.execute(insert + "(:name, 'file', :text)", {"name": "named", "text": "é \udcff".encode("utf-8", "ignore").decode()})
            db.executemany(insert + "(:n, 'file', :c)", [{"n": f"many {n}", "c": None} for n in range(3)])
            db.executemany(insert + "(?, 'file', ?)", ((f"lists {n}", str(n)) for n in range(3)))
            db.execute(insert + "('one', 'file', 'a'), ('two', 'file', 'b')")
            db.execute(insert + "('one', 'file', 'c') ON CONFLICT (name) DO UPDATE SET content = excluded.content || 'd'")
            db.execute("INSERT OR IGNORE INTO data (name, kind) VALUES ('one', 'claim')")
            db.execute("WITH a(n) AS (SELECT name FROM data) INSERT INTO data (name, kind) SELECT n || '!', 'claim' FROM a")
            db.execute("UPDATE data SET about = upper(name) WHERE rowid % 2")
            db.execute("DELETE FROM data WHERE name LIKE 'many%' AND name NOT LIKE '%!'")
            db.execute("INSERT INTO operation (does, inputs, outputs, happened) VALUES (?, ?, ?, ?)", (1.5, 2**60, True, None))
            db.execute("UPDATE operation SET happened = 'then' WHERE happened IS NULL")
        for study in (other, self.open()):
            study.names()
            self.assertEqual(list(study.records.db.iterdump()), list(db.iterdump()))
        before = self.numbers()
        for sql, args in ((insert + "('y', 'file', '') RETURNING name", ()), ("UPDATE data SET about = random()", ()),
                          ("UPDATE data SET about = datetime('now')", ()), ("UPDATE data SET about = CURRENT_TIMESTAMP", ()),
                          (insert + "(last_insert_rowid(), 'file', '')", ()), (insert + "('y', 'file', ?)", (b"bytes",)),
                          ("UPDATE data SET about = random /* ( */ -- (\n ()", ()), ("UPDATE data SET about = \"random\"()", ()),
                          ("UPDATE data SET about = [random] ()", ())):
            with self.subTest(sql), self.assertRaises(AssertionError), s.edit():
                db.execute(sql, args)
        self.assertEqual((self.numbers(), list(self.open().records.db.iterdump())), (before, list(db.iterdump())))

    def test_everything_works_without_assertions(self):
        code = "import praxic, sys; s = praxic.open_study(sys.argv[1], create=True); s.value('x', 1); print(s.records.version)"
        done = subprocess.run([sys.executable, "-O", "-c", code, str(self.root / "new")], cwd=SOURCE,
                              capture_output=True, text=True)
        self.assertEqual(done.stdout.strip(), str(records.VERSION), done.stderr)
        self.assertEqual(self.open(root=self.root / "new").read("x"), b"1")

    def test_a_write_that_others_would_not_see_is_refused(self):
        db = self.study.records.db
        writes = (lambda: db.executescript("DELETE FROM data"), lambda: db.cursor().execute("DELETE FROM data"))
        self.study.value("x", 1)
        for write in writes:
            with self.assertRaises((AssertionError, sqlite3.OperationalError)), self.study.edit():
                write()
        with self.assertRaises(AssertionError):
            db.execute("DELETE FROM data")
        self.assertEqual((self.values(), self.values(self.study)), ({"x": 1},) * 2)
        with self.study.edit():
            db.execute("WITH old AS (SELECT 'y' AS name) INSERT INTO data (name, kind) SELECT name, 'claim' FROM old")
            db.executemany("INSERT INTO data (name, kind) VALUES (?, 'claim')", [("z",), ("w",)])
        self.assertEqual(self.open().names(), self.study.names())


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
        self.study.clean()
        self.assertIsNone(self.study.batches.state.claim())

    def test_after_a_restart_only_a_local_disk_proves_that_the_holder_is_gone(self):
        s = self.study
        for local in (True, False):
            with self.subTest(local=local), mock.patch.object(machine, "local_disk", return_value=local):
                with mock.patch.object(machine, "BOOT", "before the restart"):
                    s.batches.state.take({**machine.identity(self.root), "id": "abc", "since": "then"})
                if local:
                    s.clean()
                else:
                    self.assertEqual(s.run()["ran"], [])  # There is nothing to change.
                    with self.assertRaisesRegex(Error, "take-over abc"):
                        s.clean()
                    s.take_over("abc")
                    s.clean()

    def test_a_process_that_we_may_not_look_at_is_not_gone(self):
        s = self.study
        for change in ({"space": "another container"}, {}):
            claim = {**machine.identity(self.root, os.getppid()), "id": "abc", "since": "then", **change}
            s.batches.state.take(claim)
            with (mock.patch.object(machine, "running", return_value=False if change else None),
                  self.assertRaisesRegex(Error, "take-over abc")):
                s.clean()
            s.batches.state.give_back("abc")

    def test_what_we_do_not_know_about_a_process_never_proves_that_it_ended(self):
        info = machine.identity(self.root, os.getppid())
        with mock.patch.object(machine, "local_disk", return_value=True):
            unknown = mock.patch.object(Path, "read_bytes", side_effect=OSError), mock.patch.object(os, "readlink", side_effect=OSError)
            with unknown[0], unknown[1]:
                places = [(machine._boot(), machine._space()) for _ in range(2)]
            gone = {**info, "pid": 2**22 + 1}
            for (boot, space), theirs in ((places[0], {}), ((machine.BOOT, machine.SPACE), {"boot": places[1][0]}),
                                          (places[0], {"boot": places[1][0], "space": places[1][1]}),
                                          ((machine.BOOT, places[0][1]), {"space": places[1][1]})):
                with self.subTest(boot=boot, space=space, theirs=theirs), mock.patch.multiple(machine, BOOT=boot, SPACE=space):
                    self.assertFalse(self.study.batches.state.over({**gone, "id": "abc", **theirs}))
        self.assertTrue(self.study.batches.state.over({**gone, "id": "abc"}))
        hidden = mock.patch.object(machine, "process", side_effect=FileNotFoundError)  # as with /proc mounted hidepid=2
        with hidden:
            self.assertIsNone(machine.running(info))
            self.assertFalse(machine.running(gone))

    def test_a_result_counts_even_if_the_claim_cannot_be_given_back(self):
        s = self.study
        self.upper(s.value("small", "a"), "big")
        with mock.patch.object(State, "give_back", side_effect=Error("no space")):
            self.assertEqual(s.run()["ran"], ["make-big"])
        self.assertTrue(s.batches.state.claim())
        s.clean()
        self.assertIsNone(s.batches.state.claim())

    def test_a_failure_counts_as_reported_only_after_the_claim_is_back(self):
        s = self.study
        s.template("fail", ["sh", "-c", "exit 7"], outputs=["o"])
        s.use("fail", name="wrong", outputs={"o": "never"})
        give_back, unread = State.give_back, []

        def giving_back(state, key, moved):
            given = give_back(state, key, moved)
            unread.append(s.batches.unreported())
            return given

        with (mock.patch.object(State, "give_back", giving_back),
              mock.patch.object(Batches, "acknowledge", side_effect=Error("no space"))):
            self.assertIn("wrong", s.run()["failed"])
        self.assertTrue(unread[-1])
        with self.assertRaisesRegex(Error, "Earlier work failed"):
            s.run()
        self.assertEqual(s.batches.unreported(), [])
        self.assertIn("wrong", s.run()["failed"])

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
        remove = Batches.remove_copies

        def removing(batches, paths):
            with on("other"), self.assertRaisesRegex(Error, "is deleting stored copies. Nothing was changed"):
                other.value("again", 700)
            return remove(batches, paths)

        with mock.patch.object(Batches, "remove_copies", removing):
            s.clean()
        self.assertEqual(self.values(), {})
        with on("other"):
            other.value("again", 700)

            def meanwhile():
                """Our edit has kept the copy, and is about to say who uses it."""
                with on("mine"):
                    s.remove("again")
                    s.clean()

            self.at_link(meanwhile)
            other.value("twice", 700)
        self.assertEqual(self.values(), {"twice": 700})
        self.assertEqual(s.read("twice"), b"700")

    def test_a_wrong_take_over_at_any_moment_loses_no_copy(self):
        s, other = self.study, self.open()
        values = {f"x{n}": 700 + n for n in range(4)}
        for moved in range(5):
            with self.subTest(moved=moved):
                for name, value in values.items():
                    s.value(name, value)
                for name in values:
                    s.remove(name)
                replace, count = os.replace, [0]

                def late(source, target, moved=moved, replace=replace, count=count):
                    if Path(target).parent.parent.name == "aside" or moved == 4 and numbered(target):
                        if count[0] == moved:
                            count[0] = 99
                            with on("other"):
                                other.take_over(other.batches.state.claim()["id"])
                                for name, value in values.items():
                                    other.value(name, value)
                        count[0] += 1
                    replace(source, target)

                def last(source, target, late=late, moved=moved, count=count, **options):
                    if count[0] == moved == 4 and numbered(target):
                        late(target, target, replace=lambda *_: None)
                    LINK(source, target, **options)

                with (mock.patch.object(os, "replace", late), mock.patch.object(os, "link", last),
                      self.assertRaisesRegex(Error, "took over")):
                    s.clean()
                self.assertEqual(count[0], 100)
                for study in (s, other):
                    self.assertEqual(self.values(study), values)
                self.assertFalse(s.verify()["deleted"])

    def test_copies_come_back_if_a_process_is_lost_while_it_deletes(self):
        s = self.study
        for n in range(3):
            s.value(f"x{n}", 700 + n)
            s.remove(f"x{n}")
        blobs = set(os.listdir(s.blobs.directory))
        lost = Elsewhere(self, "lost", """
replace = os.replace
def last(source, target):
    replace(source, target)
    if "aside" in str(target):
        os._exit(7)
os.replace = last
study.clean()
""")
        self.assertEqual(lost.end()[0], 7)
        self.assertLess(set(os.listdir(s.blobs.directory)), blobs)
        s.take_over(s.batches.state.claim()["id"])
        self.assertEqual(set(os.listdir(s.blobs.directory)), blobs)
        s.clean()
        self.assertEqual((os.listdir(s.blobs.directory), os.listdir(s.home / "aside")), ([], []))

    def test_a_copy_that_a_lost_process_still_moves_is_not_deleted(self):
        s, other = self.study, self.open()
        for n in range(3):
            s.value(f"x{n}", 700 + n)
        blobs, replace = s.blobs.directory, os.replace
        names, folder = set(os.listdir(blobs)), s.home / "aside" / "abc"
        with on("lost"):
            s.batches.state.take({**machine.identity(self.root), "id": "abc", "since": "then"})
        folder.mkdir(parents=True)
        first, late, _ = sorted(names)
        replace(blobs / first, folder / first)

        def meanwhile(source, target, **options):
            LINK(source, target, **options)
            if Path(source) == folder / first:
                replace(blobs / late, folder / late)

        with mock.patch.object(os, "link", meanwhile), on("other"):
            other.take_over("abc")
            other.clean()
        self.assertEqual(set(os.listdir(blobs)), names)

    def test_a_drop_that_moved_nothing_because_of_a_take_over_is_refused(self):
        s, other, replace = self.study, self.open(), os.replace
        self.upper(s.value("small", "a"), "big")
        s.run()

        def late(source, target, **options):
            if "/aside/" in str(target):
                patch.stop()
                with on("other"):
                    other.take_over(other.batches.state.claim()["id"])
            return replace(source, target, **options)

        patch = mock.patch.object(os, "replace", late)
        patch.start()
        self.addCleanup(patch.stop)
        with self.assertRaisesRegex(Error, "took over"):
            s.drop("big")
        self.assertEqual(s.read("big"), b"A")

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


    def soon(self, act):
        """A call that may first have to report, once, that earlier work ended early."""
        try:
            return act()
        except Error as exc:
            self.assertIn("ended early", str(exc))
            return act()

    def test_an_interrupt_while_a_run_starts_blocks_nothing(self):
        """Neither in this process, which goes on, nor elsewhere."""
        s, step, lines = self.study, 0, None
        self.upper(s.value("small", "a"), "big")
        starting = {"run", "_start", "_new_pool", "_write_batch", "create", "register", "work", "edit", "_link"}
        while lines is None:
            step += 7
            s.value("small", f"a{step}")
            lines = interrupted(lambda: s.run("big"), step, starting)
            with self.subTest(step=step):
                self.assertTrue(self.soon(lambda: s.run("big"))["current"])
                self.assertEqual(s.read("big"), f"A{step}".encode())
                self.assertEqual((list((s.home / "batches").glob("*")), s.batches.active()), ([], []))
        self.assertGreater(step, 100)

    def test_a_run_that_may_be_listed_is_told_and_blocks_nothing(self):
        s, number = self.study, 0
        self.upper(s.value("small", "a"), "big")
        flush, link = changes._flush, []

        def unconfirmed(folder):
            raise OSError(errno.EIO, "disk")

        for reuse in (False, True):
            with self.subTest(reuse=reuse):
                if reuse:
                    s.value("small", "b")
                    s.run("big")
                    s.value("small", "a")
                number += 1
                with mock.patch.object(changes, "_flush", unconfirmed), self.assertRaisesRegex(Error, "did not confirm"):
                    s.run("big")
                self.assertTrue(self.soon(lambda: s.run("big"))["current"])
                self.assertEqual((s.read("big"), s.batches.active()), (b"A", []))
        self.assertEqual((flush, link), (changes._flush, []))

    def test_a_failure_right_after_the_folder_was_made_leaves_no_folder(self):
        s, publish = self.study, engine._publish
        self.upper(s.value("small", "a"), "big")

        def full(path, *args, **options):
            if path.name == "manifest.json":
                raise OSError(errno.ENOSPC, "full")
            return publish(path, *args, **options)

        with mock.patch.object(engine, "_publish", full), self.assertRaises(OSError):
            s.run("big")
        self.assertEqual(os.listdir(s.home / "batches"), [])
        self.assertEqual(s.run("big")["ran"], ["make-big"])

    def test_a_plan_counts_only_if_nothing_that_it_looked_at_has_changed(self):
        s, other, create = self.study, self.open(), engine.create
        s.template("show", ["sh", "-c", "cat {x:path} > {o}; echo ' '$OMP_NUM_THREADS >> {o}"], outputs=["o"],
                   inputs={"n": None, "salt": None}, resources={"cores": "n"})
        for name in ("n", "x", "salt"):
            s.value(name, 1)
        s.use("show", name="show", inputs={"x": "x", "n": "n", "salt": "salt"}, outputs={"o": "shown"})
        s.claim("same", "x does not matter")

        def ignoring():
            s.ignore("x", because="same", given={}, operation="show")

        def equal():
            other.use("show", name="as-well", inputs={"x": "x", "n": "n", "salt": "salt"}, outputs={"o": "equal"})
            other.run("equal")

        for x, before, change, ran, shown in (
                ("input", None, lambda: other.value("x", "b"), ["show"], b"b 2"),
                ("amount", None, lambda: other.value("n", 1), ["show"], b"amount 1"),
                ("equal", None, equal, [], b"equal 2"),
                ("withdrawal", ignoring, lambda: other.withdraw("same", "it does"), ["show"], b"withdrawal 2")):
            with self.subTest(x):
                created = []
                s.value("n", 2)
                s.value("x", x)
                s.value("salt", x)

                def then_change(*args, created=created, change=change, **options):
                    folder = create(*args, **options)
                    if not created:
                        created.append(folder)
                        with on("other"):
                            change()
                    return folder

                if before:
                    before()
                with mock.patch.object(engine, "create", then_change):
                    report = s.run("shown")
                self.assertEqual(len(created), 1)
                self.assertFalse((s.home / "history" / created[0].name).exists())  # This plan was never used.
                self.assertTrue(report["current"], report["problems"])
                self.assertEqual((report["ran"], s.read("shown").strip()), (ran, shown))

    def test_a_result_that_someone_drops_meanwhile_is_made_again(self):
        s, other = self.study, self.open()
        self.upper(s.value("small", "a"), "middle")
        s.template("twice", ["sh", "-c", "cat {x:path} {x:path} > {o}"], outputs=["o"])
        s.use("twice", name="last", inputs={"x": "middle"}, outputs={"o": "end"})
        s.run()
        plan, has = Study._plan_and_reuse, Blobs.has

        def then_drop(study, *targets, **options):
            found = plan(study, *targets, **options)
            if not dropped:
                dropped.append(True)
                with on("other"):
                    other.drop("middle")
            return found

        def remembers(blobs, key, *, sure=False):
            """A network filesystem can still show the name of a deleted file."""
            return not sure or has(blobs, key, sure=True)

        for target, fresh, ran in (("middle", False, ["make-middle"]), ("end", True, ["make-middle", "last"])):
            dropped = []
            with (self.subTest(target), mock.patch.object(Study, "_plan_and_reuse", then_drop),
                  mock.patch.object(Blobs, "has", remembers)):
                self.assertEqual(s.run(target, fresh=fresh)["ran"], ran)
                self.assertEqual(s.read("middle"), b"A")
            self.assertEqual(os.listdir(s.home / "batches"), [])

    def test_an_import_brings_its_copies_even_if_someone_cleans_up_meanwhile(self):
        s, other = self.study, self.open()
        with praxic.open_study(self.root / "source", create=True) as source:
            source.value("x", 700)
        repeat, seen = s.records.repeat, []

        def later(work, edit):
            if not seen:
                seen.append(True)
                with on("other"):
                    other.clean()
            return repeat(work, edit)

        with mock.patch.object(s.records, "repeat", later):
            s.import_study("source", "there")
        self.assertEqual(self.values(), {"there/x": 700})

    def test_a_judgment_never_carries_the_words_of_someone_else(self):
        s, other = self.study, self.open()
        s.value("seen", 1)
        alice, bob = ("It holds", "saw it hold", "Alice"), ("It FAILS", "saw it fail", "Bob")

        def judge(study, words):
            study.judge("c", words[0], reasoning=words[1], evidence=["seen"], who=words[2])

        def meanwhile(source, target, before):
            if before:
                with on("other"):
                    judge(other, bob)
            LINK(source, target)
            if not before:
                with on("other"):
                    judge(other, bob)

        for before, last in ((True, alice), (False, bob)):
            self.at_link(instead=lambda *paths, before=before: meanwhile(*paths, before))
            judge(s, alice)
            for study in (s, other):
                shown = study.show("c")
                words = shown["contents"], study.read("c.reasoning").decode(), shown["run"]["who"]
                self.assertEqual((words, shown["state"]), (last, "current"))
            s.judge("c", "Reset", reasoning="none", evidence=["seen"], who="nobody")

    def test_nobody_judges_what_they_could_not_see(self):
        s, other = self.study, self.open()
        s.value("seen", 1)
        s.value("also", 1)

        def bob(what):
            with on("other"):
                if what == "claim":
                    other.claim("c", "It FAILS")
                elif what == "lean":
                    other.claim("c", "It holds", lean="False")
                elif what == "evidence":
                    other.value("seen", 2)
                else:
                    other.judge("c", reasoning="saw it fail", evidence=["also"], who="Bob")

        alice = {"judge": lambda: s.judge("c", reasoning="saw it", evidence=["seen"], who="Alice"),
                 "confirm": lambda: s.confirm("c", who="Alice")}
        for act, whats in (("judge", ("claim", "lean", "evidence")), ("confirm", ("claim", "evidence", "judgment"))):
            for what in whats:
                with self.subTest(act=act, what=what):
                    s.value("seen", 1)
                    s.judge("c", "It holds", reasoning="saw it before", evidence=["seen"], who="Carol", lean="True")
                    self.at_link(lambda what=what: bob(what))
                    with self.assertRaisesRegex(Error, "Look at it again") as refused:
                        alice[act]()
                    self.assertNotIsInstance(refused.exception, Conflict)
                    self.assertNotEqual(s.show("c")["run"]["who"], "Alice")
                    alice[act]()
                    self.assertEqual((s.show("c")["run"]["who"], s.show("c")["state"]), ("Alice", "current"))

    def test_nobody_judges_a_formal_statement_that_they_did_not_give(self):
        s, other = self.study, self.open()
        s.value("seen", 1)
        s.claim("c", "It holds", lean="Old")

        def bob(text="It holds"):
            with on("other"):
                other.claim("c", text, lean="False")

        def alice():
            s.judge("c", lean="True", reasoning="saw it", evidence=["seen"], who="Alice")

        self.at_link(bob)
        alice()
        self.assertEqual((s.show("c")["lean"], s.show("c")["run"]["who"]), ("True", "Alice"))
        s.claim("c", "It holds", lean="Old")
        self.at_link(lambda: bob("It FAILS"))
        with self.assertRaisesRegex(Error, "Look at it again"):
            alice()

    def test_an_argument_that_can_be_read_once_counts_in_a_repeated_call(self):
        calls = (
            lambda s: s.template("t", "echo {x:path} {o}", outputs=iter(["o"]), env=iter(["LANG_T"])),
            lambda s: s.template("u", iter(["echo", "{x:path}", "{o}"]), outputs=["o"]),
            lambda s: s.ignore("x", because="c", given={}, template="u", outputs=iter(["o"])),
            lambda s: s.judge("c", reasoning="why", evidence=iter(["x", "y"]), who="Alice"))
        def meanwhile(other):
            with on("other"):
                other.value("theirs", 1)

        for number, older in [(n, older) for n in range(len(calls)) for older in (False, True)]:
            with (self.subTest(number=number, older=older), mock.patch.dict(os.environ, LANG_T="C"),
                  praxic.open_study(self.root / f"{number}{older}", create=True) as s):
                s.value("x", 1)
                s.value("y", 1)
                s.claim("c", "It holds")
                for n, call in enumerate(calls):
                    if n == number and older:
                        downgrade(s, 11)
                    elif n == number:
                        other = self.open(root=s.root)
                        self.at_link(lambda other=other: meanwhile(other))
                    call(s)
                self.assertEqual("theirs" in s.names(), not older)
                self.assertEqual(s.template_spec("t")["env"], {"LANG_T": "C"})
                self.assertEqual(s.template_spec("u")["argv"], ["echo", "{x:path}", "{o}"])
                self.assertEqual([rule["output"] for rule in s.records.rules.values()], ["o"])
                self.assertEqual(set(s.records.ops["judge:c"]["inputs"]), {"reasoning", "x", "y"})

    def test_a_dropped_result_is_not_reused_within_a_batch(self):
        s, has = self.study, Blobs.has
        self.upper(s.value("small", "a"), "middle")
        self.upper("middle", "end")
        s.run()
        s.drop("middle", "end")

        def remembers(blobs, key, *, sure=False):
            """A network filesystem can still show the name of a deleted file."""
            return not sure or has(blobs, key, sure=True)

        with mock.patch.object(Blobs, "has", remembers):
            self.assertTrue(s.run("end")["current"])
        self.assertEqual((s.read("middle"), s.read("end")), (b"A", b"A"))

    def test_a_separate_run_makes_four_changes(self):
        s = self.study
        self.upper(s.value("small", "a"), "big")
        last = self.numbers()[-1]
        self.assertEqual(s.run("big")["ran"], ["make-big"])
        self.assertEqual(self.numbers()[-1] - last, 4)

    def test_a_refused_call_leaves_nothing_behind(self):
        s = self.study
        self.upper(s.value("small", "a"), "big")
        s.run()
        before = sorted(p for p in s.home.rglob("*") if p.is_file())
        for call in (lambda: s.run("typo"), lambda: s.submit("typo"), lambda: s.collect("typo"), lambda: s.cancel("typo"),
                     lambda: s.add("typo", "big"), lambda: s.close_pool("typo"), lambda: s.drop("typo"),
                     lambda: s.drop("small"), lambda: s.take_over("typo"), lambda: s.confirm("typo"),
                     lambda: s.submit("big", workers=[{"jobs": 0}], fresh=True)):
            with self.assertRaises(Error):
                call()
            self.assertEqual(sorted(p for p in s.home.rglob("*") if p.is_file()), before)

    def test_a_refused_start_reuses_nothing(self):
        s = self.study
        self.upper(s.value("small", "a"), "big")
        s.run()
        self.upper("small", "again")  # This would reuse the result.
        s.template("wide", "nproc {o}", outputs=["o"], resources={"cores": 8})
        s.use("wide", name="wide", outputs={"o": "width"})
        s.template("odd", "no-such-program {o}", outputs=["o"])
        s.use("odd", name="odd", outputs={"o": "never"})
        before = self.numbers()
        for call in (lambda: s.submit("again", "width", workers=[{"cores": 1}]), lambda: s.run("again", "never")):
            with self.assertRaisesRegex(Error, "cannot run|not installed"):
                call()
            self.assertEqual((self.numbers(), self.state("again")), (before, "not run"))
        self.assertEqual(s.run("again")["reused"], ["again"])

    def test_a_plan_that_no_longer_holds_leaves_no_folder(self):
        s, other = self.study, self.open()
        self.upper(s.value("small", "a"), "middle")
        self.upper("middle", "end")
        s.run()
        s.value("small", "b")
        s.run("middle")
        create, dropped = engine.create, []

        def then_drop(*args, **options):
            batch = create(*args, **options)
            if not dropped:
                dropped.append(True)
                with on("other"):
                    other.drop("middle")
            return batch

        with mock.patch.object(engine, "create", then_drop):
            self.assertEqual(s.run("end")["ran"], ["make-middle", "make-end"])
        self.assertEqual((s.read("end"), os.listdir(s.home / "batches")), (b"B", []))

    def test_no_copy_is_deleted_once_a_run_counts_on_it(self):
        s, other = self.study, self.open()
        self.upper(s.value("small", "a"), "middle")
        self.upper("middle", "end")
        s.run("middle")
        work = engine.work

        def meanwhile(batch, **options):
            for act in (lambda: other.drop("middle"), other.clean):
                with on("other"), self.assertRaisesRegex(Error, "unfinished batches first"):
                    act()
            return work(batch, **options)

        with mock.patch.object(engine, "work", meanwhile):
            self.assertEqual(s.run("end")["ran"], ["make-end"])

    def test_a_poll_that_finds_nothing_new_leaves_nothing_behind(self):
        s = self.study
        self.upper(s.value("small", "a"), "big")
        s.run()
        numbers = self.numbers()
        for _ in range(3):
            self.assertEqual((s.run()["ran"], s.run("big")["ran"], s.collect()), ([], [], {}))
        self.assertEqual(self.numbers(), numbers)

    def test_a_saved_file_is_the_one_in_the_report(self):
        s = self.study
        self.write("source.txt", "one")
        s.file("source", "source.txt")
        states = type(s).states

        def meanwhile(study, *args, **options):
            self.write("source.txt", "two")
            return states(study, *args, **options)

        with (mock.patch.object(type(s), "states", meanwhile),
              self.assertRaisesRegex(Error, "changed while it was being saved")):
            s.save("out", {"source": "copy.txt"})
        self.assertEqual(os.listdir(self.root / "out"), [])
        report = s.save("out", {"source": "copy.txt"})
        self.assertEqual(praxic.store.hash_file(self.root / "out/copy.txt"), report["digests"]["source"])

    def test_clocks_of_other_machines_decide_nothing(self):
        s, real = self.study, time.time
        self.write("source.txt", "one")
        s.file("source", "source.txt")
        with on("other"), mock.patch.object(praxic.store.time, "time", lambda: real() + 600):
            other = self.open()
            other.digest_of(other.data("source"))
            self.assertEqual(other.digests.memory, {})
        s.value("x", 1)
        for folder in (s.blobs.directory, self.path(0).parent):
            (folder / ".new-in-use").write_text("")
            (folder / ".new-left").write_text("")
            os.utime(folder / ".new-left", (1, 1))
        with mock.patch.object(time, "time", lambda: real() + 1e6):
            s.clean()
        for folder in (s.blobs.directory, self.path(0).parent):
            self.assertEqual([p.name for p in folder.glob(".*")], [".new-in-use"])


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

    def test_a_folder_that_someone_lists_before_we_do_is_still_ours(self):
        s, create = self.study, engine.create
        self.commands("echo {n:value} > {o}", 1)
        with on("other"):
            other = praxic.open_study(self.root)
        self.addCleanup(other.close)

        def then_adopt(*args, **options):
            folder = create(*args, **options)
            with on("other"), self.assertRaisesRegex(Error, "Cannot check local pool"):
                other.collect(folder.name)
            return folder

        with mock.patch.object(engine, "create", then_adopt):
            self.assertEqual(s.run()["ran"], ["w0"])
        self.assertEqual(s.batches.active(), [])

    def test_jobs_on_another_cluster_are_refused_or_remembered(self):
        s, calls = self.study, self.home / "calls"
        for name in ("squeue", "sacct", "scancel"):
            self.script(name, f"echo {name} >> {calls}")
        self.script("sbatch", "echo '23;there'")
        self.commands("echo {n:value} > {o}", 2)
        for flag in ("--clusters=there", "-Mthere", "-M", "--cluster=there", "--clus"):
            with self.assertRaisesRegex(Error, "another cluster"):
                s.submit("o0", extra=[flag])
        for name in ("SLURM_CLUSTERS", "SBATCH_CLUSTERS"):
            with mock.patch.dict(os.environ, {name: "there"}), self.assertRaisesRegex(Error, name):
                s.submit("o0")
        self.assertEqual(s.batches.active(), [])
        with self.assertRaisesRegex(Error, "scancel --clusters=there 23"):
            s.submit("o0", jobs=2)
        pool, = s.batches.active()
        self.assertEqual((s.batches.state.active()[pool.name].cluster, submission.announced(pool).cluster), ("there",) * 2)
        self.assertEqual(s.batches.state.active()[pool.name].jobs, ["23"])
        for act in (lambda: s.collect(pool.name), lambda: s.cancel(pool.name), lambda: s.run("o0")):
            with self.assertRaisesRegex(Error, "on the Slurm cluster there"):
                act()
        self.assertFalse(calls.exists())

    def test_a_pool_that_a_late_process_archives_is_not_called_lost(self):
        s, load = self.study, engine.load
        self.script("sbatch", "echo 23")
        self.script("squeue", "echo 23 PENDING")
        self.commands("echo {n:value} > {o}", 2)
        pool = s.submit("o0")["pool"]
        batch, moved = s.home / "batches" / pool, s.home / "history" / pool

        def late(folder):
            if batch.exists():
                moved.parent.mkdir(exist_ok=True)
                batch.rename(moved)
            return load(folder)

        with mock.patch.object(engine, "load", late), self.assertRaisesRegex(Error, "moved to the archive. Try again"):
            s.add(pool, "o1")
        with self.assertRaisesRegex(Error, "No active pool"):
            s.add(pool, "o1")

    def test_a_pool_that_moves_after_it_was_read_only_needs_another_try(self):
        """Someone who was taken over by mistake can still finish the step that archives it."""
        s = self.study
        self.upper(s.value("small", "a"), "big")
        batch, look = stranded(s, "big"), batches._look

        def late(*args):
            if batch.exists():
                (s.home / "history").mkdir(exist_ok=True)
                batch.rename(s.home / "history" / batch.name)
            return look(*args)

        with (mock.patch.object(batches, "_look", late),
              self.assertRaisesRegex(Error, "has just moved to the archive. Try again")):
            s.collect()
        self.assertEqual(s.collect(), {})
        self.assertEqual(s.run()["ran"], ["make-big"])

    def test_a_collector_that_is_quicker_than_the_end_of_a_submission(self):
        s, update, done = self.study, State.update, []
        self.script("sbatch", "echo 23")
        self.script("squeue", "")
        self.script("sacct", f'echo "23|praxic-$(ls {s.home}/batches)|FAILED"')
        self.commands("echo {n:value} > {o}", 1)
        with on("other"):
            other = praxic.open_study(self.root)
        self.addCleanup(other.close)

        def then_collect(state, pool, **fields):
            update(state, pool, **fields)
            if not done and fields.get("submitter", "") is None:
                with on("other"):
                    done.append(other.collect(pool)[pool])

        with mock.patch.object(State, "update", then_collect):
            report = s.submit()
        self.assertEqual((report["jobs"], done[0]["job_outcomes"]), (["23"], {"23": "FAILED"}))
        told = submission.announced(s.home / "history" / report["pool"])
        self.assertEqual((told.jobs, told.outcomes), (["23"], {"0": "FAILED"}))

    def test_an_accepted_job_is_named_even_if_nothing_can_be_saved_any_more(self):
        s, update, asked = self.study, State.update, []
        self.script("sbatch", "echo 23")
        self.script("squeue", "echo 23 PENDING")
        self.commands("echo {n:value} > {o}", 1)

        def full(state, pool, **fields):
            asked.append(fields)
            if len(asked) > 1:
                raise Error("Cannot save a change: full")
            update(state, pool, **fields)

        with mock.patch.object(State, "update", full), self.assertRaisesRegex(Error, "full.*submitted 23"):
            s.submit()
        # The receipt reached the workers even though the records could not be updated.
        with self.assertRaisesRegex(Error, "still working on w0"):
            s.run()
        pool, = s.batches.active()
        self.assertEqual(s.batches.state.active()[pool.name].jobs, ["23"])

    def test_an_interrupt_while_jobs_are_submitted_blocks_nothing(self):
        """Not even in the same process, which could still be submitting."""
        s, step, lines, calls = self.study, 0, None, self.home / "calls"
        self.commands("echo {n:value} > {o}", 1)
        self.script("sbatch", f"echo x >> {calls}; echo 23")
        self.script("squeue", "")
        self.script("sacct", f"if [ -e {calls} ]; then echo \"23|praxic-$(ls {s.home}/batches)|CANCELLED\"; fi")
        while lines is None:
            step += 7
            calls.unlink(missing_ok=True)
            lines = interrupted(s.submit, step, {"submit", "_start", "_new_pool", "register", "update", "_link"})
            with self.subTest(step=step):
                self.assertLessEqual(len(calls.read_text().split()) if calls.exists() else 0, 1)
                for path in s.batches.active():
                    report = s.collect(path.name)[path.name]
                    if report["running"]:  # Only if nobody can know whether Slurm was asked.
                        self.assertIn("unconfirmed", report)
                        self.assertFalse(calls.exists())
                        report = s.collect(path.name, confirm_ended=True)[path.name]
                    self.assertEqual((report["running"], report["unfinished"]), (False, ["w0"]))
                self.assertEqual((list((s.home / "batches").glob("*")), s.batches.active()), ([], []))
        self.assertGreater(step, 50)

    def test_a_pool_with_jobs_on_two_clusters_is_left_to_a_person(self):
        s, calls = self.study, self.home / "calls"
        self.script("sbatch", f"echo x >> {self.home}/asked; test $(wc -l < {self.home}/asked) = 1 && echo '23;cluster' "
                              "|| echo '24;there'")
        self.script("squeue", f"echo 23 RUNNING praxic-$(ls {s.home}/batches); echo 24 RUNNING other")
        self.script("scancel", f"echo $@ >> {calls}")
        self.commands("echo {n:value} > {o}", 1)
        with self.assertRaisesRegex(Error, "scancel --clusters=there 24"):
            s.submit(jobs=3)
        pool, record = s.batches.state.active().popitem()
        self.assertEqual((record.jobs, record.cluster), (["23", "24"], "cluster and there"))
        for act in (lambda: s.cancel(pool), lambda: s.collect(pool), lambda: s.run()):
            with self.assertRaisesRegex(Error, "cluster and there"):
                act()
        self.assertFalse(calls.exists())
        with self.assertRaisesRegex(Error, "active jobs: 23$"):
            s.collect(pool, confirm_ended=True)
        self.script("squeue", "echo 24 RUNNING other")
        self.assertFalse(s.collect(pool, confirm_ended=True)[pool]["running"])

    def test_a_job_in_the_queue_vetoes_a_confirmation_wherever_it_is(self):
        s = self.study
        self.script("sbatch", "echo 23")
        self.commands("echo {n:value} > {o}", 1)
        pool = s.submit()["pool"]
        for config, queue in (("exit 1", "echo 23 RUNNING"), ("echo ClusterName = there", f"echo 23 RUNNING praxic-{pool}")):
            slurm._cluster = None
            self.script("scontrol", config)
            self.script("squeue", queue)
            with self.assertRaisesRegex(Error, "cluster"):  # A number alone says nothing.
                s.collect(pool)
            for way in ("confirm_ended", "set_aside"):
                with self.subTest(config=config, way=way), self.assertRaisesRegex(Error, "active jobs: 23"):
                    s.collect(pool, **{way: True})
        slurm._cluster = None
        self.script("scontrol", "echo ClusterName = cluster")
        self.assertTrue(s.collect(pool)[pool]["running"])

    def test_a_setting_that_names_only_this_cluster_is_accepted(self):
        self.script("sbatch", "echo 23")
        self.commands("echo {n:value} > {o}", 1)
        with mock.patch.dict(os.environ, SLURM_CLUSTERS="cluster,there"), self.assertRaisesRegex(Error, "SLURM_CLUSTERS"):
            self.study.submit()
        with mock.patch.dict(os.environ, SLURM_CLUSTERS="cluster"):
            self.assertEqual(self.study.submit()["jobs"], ["23"])

    def test_a_confirmation_asks_slurm_again(self):
        self.script("sbatch", "echo 23")
        self.script("squeue", "echo 23 RUNNING")
        self.commands("echo {n:value} > {o}", 1)
        pool = self.study.submit()["pool"]
        self.assertTrue(self.study.collect(pool)[pool]["running"])
        self.script("squeue", "")
        self.assertFalse(self.study.collect(pool, confirm_ended=True)[pool]["running"])

    def test_an_addition_is_planned_again_if_its_input_changed(self):
        s, create = self.study, engine.create
        self.script("sbatch", "echo 23")
        self.script("squeue", "echo 23 PENDING")
        s.value("x", "old")
        s.template("show", ["sh", "-c", "cat {x:path} > {o}"], outputs=["o"])
        for name in ("one", "two"):
            s.use("show", name=name, inputs={"x": "x"}, outputs={"o": f"{name}-o"})
        pool = s.submit("one-o")["pool"]
        with on("other"):
            other = praxic.open_study(self.root)
        self.addCleanup(other.close)

        def then_change(*args, **options):
            folder = create(*args, **options)
            if other.read("x") == b"old":
                with on("other"):
                    other.value("x", "new")
            return folder

        with mock.patch.object(engine, "create", then_change):
            self.assertEqual(s.add(pool, "two-o")["state"], "added")
        folder, = (s.home / "batches" / pool / "additions").glob("*/*")
        task, = engine.load(folder)["tasks"].values()
        self.assertEqual(s.blobs.read(task["stage"]["in-x"]["blob"]), b"new")

    def test_a_pool_of_an_earlier_version_takes_no_additions(self):
        """Its workers would look for them in another folder."""
        s = self.study
        self.script("sbatch", "echo 23")
        self.script("squeue", "echo 23 PENDING")
        self.commands("echo {n:value} > {o}", 3)
        pool = s.submit("o0")["pool"]
        self.assertEqual(s.add(pool, "o1")["state"], "added")
        path = s.home / "batches" / pool / "manifest.json"
        manifest = json.loads(path.read_bytes())
        path.write_text(json.dumps({k: v for k, v in manifest.items() if k != "additions"}))
        numbers = sorted((s.home / "changes").rglob("*"))
        with self.assertRaisesRegex(Error, "earlier version"):
            s.add(pool, "o2")
        self.assertEqual(sorted((s.home / "changes").rglob("*")), numbers)

    def test_a_pool_is_asked_about_where_it_was_submitted(self):
        """Slurm commands follow these variables, but the pool is on the cluster of this machine."""
        self.commands("echo {n:value} > {o}", 1)
        self.script("sbatch", "echo 23")
        pool = self.study.submit()["pool"]
        self.script("squeue", "test -z \"$SLURM_CLUSTERS\" && echo 23 RUNNING")
        with mock.patch.dict(os.environ, SLURM_CLUSTERS="there"):
            self.assertEqual(self.study.collect(pool)[pool]["jobs"], {"23": "RUNNING"})

    def test_an_addition_is_not_cleared_by_a_client_that_was_taken_over(self):
        s, create, rename = self.study, engine.create, Path.rename
        self.script("sbatch", "echo 23")
        self.script("squeue", "echo 23 PENDING")
        self.commands("echo {n:value} > {o}", 3)
        pool = s.submit("o0")["pool"]
        batch, done = s.home / "batches" / pool, []
        (batch / "additions" / f"{pool}.1").mkdir(parents=True)  # left by a client that died
        with on("other"):
            other = praxic.open_study(self.root)
        self.addCleanup(other.close)

        def meanwhile():
            if not done:
                done.append(True)
                with on("other"):
                    other.take_over(other.batches.state.claim()["id"])
                    done.append(other.add(pool, "o1")["batch"])
                engine.work(batch)

        def created(*args, **options):
            folder = create(*args, **options)
            meanwhile()
            return folder

        def renamed(path, target):
            meanwhile()
            return rename(path, target)

        with (mock.patch.object(engine, "create", created), mock.patch.object(Path, "rename", renamed),
              self.assertRaisesRegex(Error, "took over")):
            s.add(pool, "o2")
        self.script("squeue", "")
        self.script("sacct", "echo '23|x|COMPLETED'")
        part = s.collect(pool)[pool]["additions"][done[1]]
        self.assertEqual(part["ran"], ["w1"])
        self.assertTrue(list((s.home / "history" / pool / part["directory"] / "logs").iterdir()))

    def test_only_the_cluster_that_has_the_jobs_can_say_if_they_ended(self):
        s, calls = self.study, self.home / "calls"

        def use(cluster):
            slurm._cluster = None
            self.script("scontrol", f"echo '  ClusterName             = {cluster}'")

        self.addCleanup(setattr, slurm, "_cluster", None)
        for name in ("squeue", "sacct", "scancel"):
            self.script(name, f"echo {name} >> {calls}")
        self.script("sbatch", "echo 23")
        self.commands("echo {n:value} > {o}", 2)
        use("here")
        pool = s.submit("o0")["batch"]
        use("there")
        calls.unlink(missing_ok=True)
        for act in (lambda: s.collect(), lambda: s.collect(pool), lambda: s.cancel(pool), lambda: s.run("o0")):
            with self.assertRaisesRegex(Error, "on the Slurm cluster here, and this machine uses there"):
                act()
        self.assertTrue((s.home / "batches" / pool / "cancel").exists())
        self.assertEqual(s.run("o1")["ran"], ["w1"])
        report = s.collect(pool, confirm_ended=True)[pool]
        self.assertIn("on your word alone", " ".join(report["warnings"]))
        self.assertEqual(calls.read_text(), "squeue\n")  # Only for jobs with the name of this pool.
        self.assertEqual(s.run("o0")["ran"], ["w0"])

    def test_a_poll_of_waiting_jobs_leaves_nothing_behind(self):
        self.script("sbatch", "echo 23")
        self.script("squeue", "echo 23 PENDING")
        self.commands("echo {n:value} > {o}", 2)
        pool = self.study.submit("o0")["batch"]
        self.study.collect()
        before = sorted((self.study.home / "changes").rglob("*"))
        for _ in range(3):
            self.assertTrue(self.study.collect()[pool]["running"])
            self.assertTrue(self.study.collect(pool)[pool]["running"])
        self.assertEqual(sorted((self.study.home / "changes").rglob("*")), before)
        engine.work(self.study.home / "batches" / pool)
        self.assertEqual(self.study.collect()[pool]["ran"], ["w0"])

    def test_another_machine_that_is_still_submitting(self):
        self.commands("echo {n:value} > {o}", 1)
        self.script("squeue", "")
        self.script("scancel", f"echo $1 >> {self.home}/cancelled")
        self.script("sbatch", f"touch {self.home}/asked; while [ ! -e {self.home}/go ]; do sleep 0.02; done; echo 23")
        there = Elsewhere(self, "there", "study.submit()")
        self.wait_for((self.home / "asked").exists)
        pool, = self.study.status()["running"]
        with self.assertRaisesRegex(Error, pool):
            self.study.run("o0")
        self.assertTrue(self.study.collect(pool)[pool]["running"])
        self.assertIn("there may still be submitting a job", " ".join(self.study.cancel(pool)["warnings"]))
        (self.home / "go").touch()
        code, _, err = there.end()
        self.assertIn("ancel", err)
        self.assertEqual((self.home / "cancelled").read_text(), "23\n")
        self.script("squeue", "")
        self.script("sacct", "echo '23|CANCELLED'")
        self.assertEqual(self.study.collect(pool, confirm_ended=True)[pool]["ran"], [])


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

    def test_a_change_made_right_after_the_upgrade_counts(self):
        """Another machine that already sees the new files is faster than the one that made them."""
        for judged in (False, True):
            with self.subTest(judged=judged):
                s, add = self.open("mine"), changes.Changes.add_base
                s.value("x", 0)
                s.value("x", 1)
                downgrade(s, 11)
                other = self.open()

                def then_other(files, *args, add=add, other=other):
                    done = add(files, *args)
                    if files is not other.records.files:
                        with on("other"):
                            other.value("x", int(other.read("x")) + 1)
                    return done

                with mock.patch.object(changes.Changes, "add_base", then_other), on("mine"):
                    if judged:
                        with self.assertRaisesRegex(Error, "Look at it again"):
                            s.judge("c", "One", reasoning="I saw 1", evidence=["x"], who="Alice")
                    else:
                        with s.edit():
                            s.value("x", int(s.read("x")) + 1)
                self.assertEqual(self.values(), {"x": 2 if judged else 3})

    def test_an_upgrade_during_the_last_check_for_old_pools(self):
        other, check = self.open(), self.study.records.before_upgrade

        def check_pools():
            with on("other"):
                other.value("y", 2)
            check()

        with on("mine"), mock.patch.object(self.study.records, "before_upgrade", check_pools):
            with self.study.edit():
                self.study.value("z", 3)
        self.assertEqual(self.values(), {"x": 1, "y": 2, "z": 3})

    def test_another_machine_finishes_the_upgrade_first(self):
        other, lock, times = self.open(), changes.Changes.without_older_versions, []

        def then_other(files):
            """The first time to start the new study, the second time to retire the old file."""
            times.append(files)
            if times == [self.study.records.files] * 2:
                with on("other"):
                    other.value("y", 1)
            return lock(files)

        with mock.patch.object(changes.Changes, "without_older_versions", then_other):
            self.study.value("z", 1)
        self.assertEqual(self.values(), {"x": 1, "y": 1, "z": 1})
        self.assertEqual(list(self.study.home.glob("*changed-later*")), [])

    def test_an_error_during_the_upgrade_says_what_was_saved(self):
        flush, link = changes._flush, []

        def fail(folder):
            raise OSError(errno.EIO, "disk")

        with mock.patch.object(changes, "_flush", fail), self.assertRaisesRegex(Error, "change was not made"):
            self.study.value("y", 1)
        self.assertEqual(self.values(), {"x": 1})
        self.study.value("y", 1)
        self.assertEqual((self.values(), flush, link), ({"x": 1, "y": 1}, flush, []))

    def test_what_an_older_version_writes_after_an_interrupted_upgrade_is_kept(self):
        with (mock.patch.object(changes.Changes, "retire", side_effect=KeyboardInterrupt),
              self.assertRaises(KeyboardInterrupt)):
            self.study.value("y", 1)
        old = sqlite3.connect(self.old, isolation_level=None)
        old.execute("INSERT INTO data (name, kind) VALUES ('late', 'claim')")
        old.close()
        study = self.open()
        with self.assertRaisesRegex(Error, "changed-later") as refused:
            study.value("z", 1)
        kept, = self.study.home.glob("*changed-later*")
        self.assertIn(str(kept), str(refused.exception))
        self.assertEqual(sqlite3.connect(kept).execute("SELECT name FROM data ORDER BY name").fetchall(), [("late",), ("x",)])
        study.value("z", 1)
        self.assertEqual(self.values(), {"x": 1, "z": 1})

    def test_a_refused_call_leaves_the_study_in_its_older_format(self):
        for call in (lambda: self.study.claim("x", "a file"), lambda: self.study.withdraw("typo", "why"),
                     lambda: self.study.value("x", 1)):
            with contextlib.suppress(Error):
                call()
            self.assertFalse(self.changes.exists())
        s = self.study
        for call in (lambda: s.run("typo"), lambda: s.submit("typo"), lambda: s.collect("typo"), lambda: s.collect(),
                     lambda: s.collect("typo", confirm_ended=True), lambda: s.collect("typo", set_aside=True),
                     lambda: s.cancel("typo"), lambda: s.add("typo", "x"), lambda: s.close_pool("typo"),
                     lambda: s.drop("typo"), lambda: s.drop("x"), lambda: s.collect(confirm_ended=True), lambda: s.run()):
            with contextlib.suppress(Error):
                call()
            self.assertFalse(self.changes.exists())
        self.study.value("y", 1)
        self.assertEqual(self.values(), {"x": 1, "y": 1})

    def test_a_change_that_an_older_format_has_no_place_for(self):
        """It cannot be tried out there, so the study becomes current at once."""
        claim = {**engine._identity(), "id": "me"}
        self.assertIsNone(self.study.batches.state.take(claim))
        self.assertEqual(self.study.batches.state.claim(), claim)

    def test_an_interrupted_upgrade_is_finished(self):
        with (mock.patch.object(changes.Changes, "retire", side_effect=KeyboardInterrupt),
              self.assertRaises(KeyboardInterrupt)):
            self.study.value("y", 1)
        self.assertEqual(sqlite3.connect(self.old).execute("PRAGMA user_version").fetchone()[0], 11)
        study = self.open()
        study.value("z", 1)
        self.assertEqual(self.values(), {"x": 1, "z": 1})
        self.assertEqual(sqlite3.connect(self.old).execute("PRAGMA user_version").fetchone()[0], records.SINCE)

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

    def test_a_failed_upgrade_changes_nothing(self):
        """This process goes on with the older study, and can try again."""
        for owner, target in ((os, "link"), (os, "fsync"), (changes.Changes, "keep_old")):
            with (self.subTest(target), mock.patch.object(owner, target, fails(errno.ENOSPC)),
                  self.assertRaisesRegex(Error, "Nothing was changed")):
                self.study.value("y", 1)
            self.assertEqual((self.study.records.version, self.values(self.study)), (11, {"x": 1}))
            self.assertEqual(self.study.status()["size"]["data"], 1)
        self.study.value("y", 1)
        self.assertEqual(self.values(), {"x": 1, "y": 1})

    def test_unread_failures_and_active_pools_are_visible_before_the_first_change(self):
        s = self.study
        s.template("fail", ["sh", "-c", "exit 7"], outputs=["o"])
        s.use("fail", name="wrong", outputs={"o": "never"})
        s.batches.defer = True
        failed = s.run()
        self.assertIn("wrong", failed["failed"])
        with on("other"):
            stranded(self.open(), "never", fresh=True)
        downgrade(s, 11)
        old = self.open()
        self.assertEqual(old.batches.unreported(), s.batches.unreported())
        self.assertTrue(old.batches.unreported())
        self.assertEqual(old.show("never")["state"], "failed")
        self.assertTrue(old.status()["running"])
        with self.assertRaisesRegex(Error, "version that submitted"):
            old.value("y", 1)
