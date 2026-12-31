"""One condition across decision rounds, retries and concurrent edits."""

import re
import shutil
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from praxic import Error, cli, open_study, text
from praxic.graph.records import NeedsClaim
from praxic.workflow.batches import Outdated
from tests.machines import on
from tests.unit.test_decisions import step
from tests.workflow.unit.test_follow import FollowCase


class Selection(FollowCase):
    def setUp(self):
        super().setUp()
        self.script("sbatch", f"echo x >> {self.home}/c; wc -l < {self.home}/c")
        self.script("squeue", "for i in 1 2 3 4; do echo $i RUNNING; done")
        s = self.study
        s.value("q", 1)
        self.decide("d", step("a", "q"))
        s.run("d.next")
        self.says("d", step("b", x=5))
        s.run("d.next")
        self.says("d", step("a", "q"))
        s.value("q", 7)
        # Selecting w alone also binds the decision, but does not ask to run its steps.
        self.copy("w", "d.next")
        self.copy("old", "q")
        s.tag("hide", "old.out", hide=True)
        s.tag("paper", "d.next", "w.out", "old.out")
        self.copy("pre", s.value("other", 35))
        self.pool = s.submit("pre.out", idle_seconds=60)["pool"]
        s.remove("pre", cascade=True)
        self.quiet = self.snapshot()
        self.copy("sup", "other")
        self.copy("dep", "sup.out")
        s.submit("sup.out")
        self.assertIn("sup", s.submit("dep.out")["awaits"])
        # Keep the active pools without giving a broad condition any extra matches.
        s.remove("sup", cascade=True)
        self.assertTrue(s.batches._waiting())
        self.waiting = self.snapshot()
        self.script("sbatch", "echo 4")

    def snapshot(self):
        folder = self.enterContext(TemporaryDirectory())
        return shutil.copytree(self.study.home, folder, dirs_exist_ok=True)

    def answer(self, command, condition, change=None):
        with TemporaryDirectory() as folder:
            shutil.copytree(self.waiting if change == "waiting" else self.quiet, folder + "/.praxic")
            with open_study(folder) as s:
                method = "add" if command == "add" else "register"
                original = getattr(s.batches, method)
                attempts = 0

                def reserve(*args, **kwargs):
                    nonlocal attempts
                    attempts += 1
                    if attempts == 1:
                        if isinstance(change, Exception):
                            raise change
                        if change in ("other", "q"):
                            with on("writer"), open_study(folder) as other:
                                other.value(change, 8)
                    return original(*args, **kwargs)

                args = [self.pool] if command == "add" else []
                with patch.object(s.batches, method, reserve):
                    options = {"cores": 1} if command == "run" else {}
                    report = getattr(s, command)(*args, select=condition, **options)
                if isinstance(change, Exception):
                    self.assertGreater(attempts, 1)
                result = {k: report.get(k) for k in ("ran", "operations", "selected", "reused", "chosen",
                                                      "hidden", "succeeded", "current")}
                result["exit"] = int(cli._unhappy(SimpleNamespace(command=command), report))
                summary = text.render(command, report)
                summary = re.sub(r"\d{8}-\d{6}-[0-9a-f]{6}", "POOL", summary)
                result["summary"] = re.sub(r"[\d.]+ s\b", "TIME", summary).replace(folder, "ROOT")
                return result

    def test_state_words(self):
        for command in ("run", "submit", "add"):
            for word in self.study.WORDS:
                for condition in (word, f"{word} and paper", f"not {word}", f"not {word} and paper"):
                    with self.subTest(command=command, condition=condition):
                        expected = self.answer(command, condition)
                        for change in ("waiting", "other", "q"):
                            with self.subTest(change=change):
                                self.assertEqual(self.answer(command, condition, change), expected)

    def test_retries_after_binding(self):
        for command in ("run", "submit", "add"):
            condition = "stale and paper"
            expected = self.answer(command, condition)
            self.assertEqual(expected["reused"], ["d.next"])
            self.assertEqual(expected["chosen"]["d"]["steps"], ["a"])
            self.assertIn("a", expected["ran"] or expected["operations"])
            # An addition takes the claim before it can commit reuse. Under the claim
            # only an outdated plan is retried. The other errors must reach the caller.
            reasons = [Outdated()]
            if command != "add":
                reasons.extend([NeedsClaim(), Error("Busy"), OSError("file changed")])
            for reason in reasons:
                with self.subTest(command=command, reason=reason):
                    self.assertEqual(self.answer(command, condition, reason), expected)
