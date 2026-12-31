from pathlib import Path

import praxic
from tests.helpers import StudyCase


class NothingDisappears(StudyCase):
    """nothing-disappears"""

    def test_compare_after_replacement_and_clean(self):
        s = self.study
        self.solver((4,))
        s.run()
        self.write("matrix.txt", "B")
        s.run()
        s.clean()
        first, second = s.history("solution4")["runs"]
        self.assertEqual(s.history("solve4")["runs"], [first, second])
        self.assertNotEqual(first["inputs"]["matrix"], second["inputs"]["matrix"])
        self.assertLessEqual(first["finished"], second["finished"])
        self.assertEqual(first["bound"], [])
        self.assertIn("solution4", second["bound"])
        self.assertEqual(Path(first["files"][first["outputs"]["solution"]]["path"]).read_bytes(), b"A by 4")
        self.assertEqual(s.read("solution4"), b"B by 4")
        self.write("matrix.txt", "A")
        self.assertEqual(s.plan()["run"], ["solve4"])
        s.history(remove=first["id"])
        self.assertEqual(s.history("solution4")["runs"], [second])

    def test_failed_repeat_keeps_partial_files_but_cannot_supply_a_result(self):
        s = self.study
        s.template("solver", ["sh", "-c", "echo broke; printf half > {out}; mkdir d; printf abc > d/checkpoint; exit 1"],
                   outputs=["out"])
        s.use("solver", name="solve", outputs={"out": "solution"})
        s.run()
        s.run()
        self.assertFalse(s.check()["current"])
        with self.assertRaises(praxic.Error):
            s.read("solution")
        s.clean()
        runs = s.history("solution")["runs"]
        self.assertEqual(len(runs), 2)
        for run in runs:
            self.assertEqual(run["state"], "failed")
            self.assertEqual(Path(run["log"]).read_text(), "broke\n")
            self.assertEqual(Path(run["files"]["d/checkpoint"]["path"]).read_bytes(), b"abc")
        self.assertEqual(s.history(limit=3)["used"], 3)
        first, second = s.history("solve")["runs"]
        self.assertGreaterEqual(first["files"]["d/checkpoint"]["dropped"], first["finished"])
        self.assertIn("path", second["files"]["d/checkpoint"])
        self.assertEqual(s.plan()["run"], ["solve"])
