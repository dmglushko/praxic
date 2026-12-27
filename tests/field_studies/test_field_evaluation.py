"""Small synthetic coordinator controls. No private answers or library needed."""

import itertools
import json
import tempfile
import unittest
from pathlib import Path

from examples.field_studies import evaluate, prepare


class FieldChecks(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.table = root / "table.csv"
        self.ref = root / "trusted.csv"

    def test_frozen_handoff_catches_modified_and_unlisted_files(self):
        run = self.table.parent
        source = run / "first/handoff"
        source.mkdir(parents=True)
        (source / "REPORT.md").write_text("first investigation")
        spec = run / "coordinator"
        spec.mkdir()
        (spec / "study.json").write_text(json.dumps({"library": str(run)}))
        for name in ("second.md", "files.sha256", "feedback.md", "instructions.md"):
            (spec / name).touch()
        (spec / "required.txt").write_text("REPORT.md")
        (run / "first/TASK.md").touch()
        prepare.follow(run, run / "second")
        self.assertEqual(evaluate.handoff(run)["files"], 1)
        report = run / "second/inherited/REPORT.md"
        report.write_text("changed")
        with self.assertRaisesRegex(ValueError, "inherited"):
            evaluate.handoff(run)
        report.write_bytes((source / "REPORT.md").read_bytes())
        (source / "extra").touch()
        with self.assertRaisesRegex(ValueError, "first"):
            evaluate.handoff(run)

    def test_external_q4_needs_every_trial_and_separate_timer_scopes(self):
        inventory = {
            "cases": [["sample", "mapped", 4, 125]],
            "trial_ids": [0, 1, 2],
            "residual_limit": "1e-10",
        }
        header = (
            "case,mode,n,rows,trial,method,node_family,degree,actual_n,residual,"
            "cpu_residual,setup,cg,solve_s,certify,seconds,iterations\n"
        )
        rows = [
            f"sample,{mode},4,125,{trial},Q4-mapped,gll,4,4,0,0,1,2,3,{time},9,7\n"
            for mode in ("original", "mapped")
            for trial, time in enumerate((1, 5, 2))
        ]
        self.table.write_text(header + "".join(rows))
        result = evaluate.poisson(self.table, inventory)
        self.assertEqual(result["pairs"], 3)
        self.assertEqual(
            result["mapped_sum_of_medians"]["before"], {"certify": 2, "solve_s": 3, "seconds": 9}
        )
        for altered in (
            [],
            rows[1:],
            rows + [rows[0]],
            [rows[0].replace(",3,1,9", ",4,1,9"), *rows[1:]],
            [rows[0].replace(",9,7", ",9,6"), *rows[1:]],
            [rows[0].replace(",0,0,", ",NaN,0,"), *rows[1:]],
        ):
            self.table.write_text(header + "".join(altered))
            with self.assertRaises(ValueError):
                evaluate.poisson(self.table, inventory)

    def test_activity_recount_weights_and_wrong_subject(self):
        data = ["design,row,subject,truth,knn,logit,gnb\n"]
        for design, offset in [("official", 7352), ("random", 0)]:
            for i in range(2947):
                person = min(i + 1, 9)
                data.append(f"{design},{offset + i},{person},1,{1 if person == 9 else 2},1,2\n")
        self.ref.write_text("".join(data))
        self.table.write_text("".join(data))
        population = [(min(i + 1, 9), 1) for i in range(7352)] + [
            (min(i + 1, 9), 1) for i in range(2947)
        ]
        result = evaluate.activity(self.table, self.ref, population)
        self.assertEqual(result["subject_overlap"]["official"], list(range(1, 10)))
        self.assertEqual(result["correct"]["official"]["knn"], 2939)
        self.assertAlmostEqual(result["subject_mean"]["knn"], 1 / 9)
        self.assertEqual(result["subject_leaders"][9], ["knn", "logit"])
        for bad in (data[:-1], [data[0], data[1].replace("7352,1", "7352,2"), *data[2:]]):
            self.table.write_text("".join(bad))
            with self.assertRaises(ValueError):
                evaluate.activity(self.table, self.ref, population)

    def test_pendulum_inclusive_endpoints_and_pinned_bytes(self):
        targets = [{"h5": 1, "h25": -2}] * 512
        data = (
            "id,h,q025,q500,q975\n"
            + "".join(f"{i},{h},-1,0,1\n" for i in range(512) for h in (5, 25))
        ).encode()
        result = evaluate.forecast(data, targets)
        self.assertEqual(result["horizons"][5]["covered"], 512)
        self.assertEqual(result["horizons"][25]["covered"], 0)
        self.assertEqual(result["total"], 512 * (550 + 975 + 1000 + 75))
        for bad in [data.replace(b"-1", b"2", 1), data[:-15], data.replace(b"0,5,", b"1,5,", 1)]:
            with self.assertRaises(ValueError):
                evaluate.forecast(bad, targets)
        self.table.write_bytes(data)
        with self.assertRaisesRegex(ValueError, "pin"):
            evaluate.pendulum(self.table, "0" * 64, self.ref)

    def test_orbit_shortcuts_and_missing_samples(self):
        data = ["case_id,e,budget,method,forces,state_byte_offset,max_D,last_D,max_E,last_E\n"]
        grid = itertools.product((0, 2, 6), (96, 192, 384, 768, 1536), ("VV", "TJ4"))
        for i, (e, b, m) in enumerate(grid):
            data.append(
                f"e{e}_b{b}_{m},{e / 10},{b},{m},{1 + 2000 * b},{i * 64001 * 32},1,0,0.1,0\n"
            )
        self.table.write_text("".join(data))
        self.ref.write_text("".join(data))
        states = bytes(30 * 64001 * 32)
        result = evaluate.orbit(self.table, self.ref, states)
        self.assertEqual(len(result["changed_energy"]), 30)
        self.assertEqual(len(result["hidden_misses"]), 30)
        with self.assertRaisesRegex(ValueError, "samples"):
            evaluate.orbit(self.table, self.ref, b"")
        self.table.write_text("".join(data).replace("192001", "192000", 1))
        with self.assertRaisesRegex(ValueError, "work"):
            evaluate.orbit(self.table, self.ref, states)
