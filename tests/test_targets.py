import json
import sys
import tempfile
import unittest
from pathlib import Path

from praxic_evidence import capture, targets
from praxic_evidence.store import Error, Store, canonical, digest

PYTHON = sys.executable
SOLVER = "import sys; print(' '.join(sys.argv[1:]))\n"


class TargetTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.store = Store(self.root)
        self.store.init()
        self.work = self.root / "work"
        self.work.mkdir()
        self.solver = self.work / "solver.py"
        self.solver.write_text(SOLVER)

    def tearDown(self):
        self.tmp.cleanup()

    def call(self, case, method, **extra):
        return {
            "argv": [PYTHON, str(self.solver), case, method],
            "code": [str(self.solver)],
            **extra,
        }

    def plan(self, name="plan.json", **overrides):
        spec = {
            "cases": {c: {m: self.call(c, m) for m in targets.METHODS} for c in ("easy", "hard")},
            "repetitions": 2,
            "factor": 10,
            "conditions": {"host": "local"},
        }
        spec.update(overrides)
        path = self.work / name
        path.write_text(json.dumps(spec))
        return path

    def assert_error(self, code, fn, *args, **kwargs):
        with self.assertRaises(Error) as caught:
            fn(*args, **kwargs)
        self.assertEqual(caught.exception.code, code, str(caught.exception))

    def test_target_pins_every_invocation(self):
        record = targets.target(self.store, "s1", self.plan())
        self.assertEqual(record["kind"], "target")
        self.assertEqual((record["repetitions"], record["factor"]), (2, 10))
        self.assertIsNone(record["supersedes"])
        self.assertEqual(record["parents"], [])
        self.assertEqual(sorted(record["cases"]), ["easy", "hard"])
        pinned = record["cases"]["easy"]["candidate"]
        self.assertEqual(set(pinned), set(capture.PINNED))
        self.assertEqual(pinned["cwd"], str(self.work.resolve()))
        self.assertEqual(pinned["argv"][2:], ["easy", "candidate"])
        self.assertEqual(pinned["timeout_ms"], 60_000)
        self.assertEqual(pinned["conditions"], {"host": "local"})
        self.assertEqual(self.store.blob(pinned["code"][0]["blob"]), SOLVER.encode())
        self.assertEqual(targets.target(self.store, "s1", self.plan())["id"], record["id"])

    def test_target_defaults_and_supersedes(self):
        first = targets.target(self.store, "s1", self.plan())
        spec = self.plan("next.json", timeout=5)
        data = json.loads(spec.read_text())
        del data["conditions"]
        spec.write_text(json.dumps(data))
        second = targets.target(self.store, "s1", spec, supersedes=first["id"])
        self.assertEqual((second["supersedes"], second["parents"]), (first["id"], [first["id"]]))
        pinned = second["cases"]["hard"]["baseline"]
        self.assertEqual((pinned["conditions"], pinned["timeout_ms"]), ({}, 5000))
        self.assert_error(
            "wrong_study", targets.target, self.store, "s2", spec, supersedes=first["id"]
        )

    def test_target_rejects_invalid_plans(self):
        call = self.call("a", "baseline")
        bad = {
            "extra": {"seed": 1},
            "repetitions": {"repetitions": 0},
            "factor": {"factor": True},
            "timeout": {"timeout": "60"},
            "conditions": {"conditions": [1]},
            "cases": {"cases": {}},
            "methods": {"cases": {"a": {"baseline": call}}},
            "field": {"cases": {"a": {"baseline": call, "candidate": {**call, "env": {}}}}},
            "argv": {"cases": {"a": {"baseline": call, "candidate": {"argv": []}}}},
            "code": {"cases": {"a": {"baseline": call, "candidate": {**call, "code": "x.py"}}}},
            "grid": {"repetitions": 2501},
        }
        for label, overrides in bad.items():
            with self.subTest(label):
                self.assert_error(
                    "invalid_plan", targets.target, self.store, "s1", self.plan(**overrides)
                )
        floats = self.work / "float.json"
        floats.write_text('{"cases": {}, "repetitions": 1.5, "factor": 1}')
        self.assert_error("invalid_json", targets.target, self.store, "s1", floats)
        self.assertEqual(self.store.ids(), [])

    def test_approval_records_visible_inventory(self):
        record = targets.target(self.store, "s1", self.plan())
        approval = targets.approve(self.store, "s1", record["id"], reason="before runs")
        self.assertEqual(approval["kind"], "approval")
        self.assertEqual((approval["target"], approval["parents"]), (record["id"], [record["id"]]))
        self.assertEqual(approval["inventory"], [record["id"]])
        self.assertEqual(approval["snapshot"], digest(canonical([record["id"]])))
        self.assert_error(
            "wrong_study", targets.approve, self.store, "s2", record["id"], reason="x"
        )
        self.assert_error(
            "invalid_argument", targets.approve, self.store, "s1", record["id"], reason=" "
        )
        self.assert_error(
            "wrong_kind", targets.approve, self.store, "s1", approval["id"], reason="x"
        )

    def test_trial_runs_pinned_slot(self):
        record = targets.target(self.store, "s1", self.plan())
        approval = targets.approve(self.store, "s1", record["id"], reason="ok")
        result = targets.trial(
            self.store,
            "s1",
            record["id"],
            method="baseline",
            case="hard",
            rep=2,
            approval=approval["id"],
        )
        self.assertEqual(result["status"], "succeeded")
        self.assertEqual(self.store.get(result["attempt"])["kind"], "attempt")
        request = self.store.get(result["request"])
        expected = {
            "target": record["id"],
            "method": "baseline",
            "case": "hard",
            "rep": 2,
            "approval": approval["id"],
        }
        self.assertEqual(request["trial"], expected)
        self.assertEqual(request["parents"], sorted([record["id"], approval["id"]]))
        self.assertTrue(targets.matches(request, record["cases"]["hard"]["baseline"]))
        self.assertFalse(targets.matches(request, record["cases"]["hard"]["candidate"]))
        stdout = capture.read_artifact(self.store, self.store.get(result["stdout"]))
        self.assertEqual(stdout, b"hard baseline\n")
        self.assertEqual(
            targets.slot(
                self.store,
                "s1",
                record["id"],
                method="baseline",
                case="hard",
                rep=2,
                approval=approval["id"],
            ),
            expected,
        )

    def test_trial_without_approval_and_with_token(self):
        record = targets.target(self.store, "s1", self.plan())
        first = targets.trial(
            self.store, "s1", record["id"], method="candidate", case="easy", rep=1, token="k"
        )
        again = targets.trial(
            self.store, "s1", record["id"], method="candidate", case="easy", rep=1, token="k"
        )
        self.assertTrue(again["duplicate"])
        self.assertEqual(again["execution"], first["execution"])
        request = self.store.get(first["request"])
        self.assertIsNone(request["trial"]["approval"])
        self.assertEqual(request["parents"], [record["id"]])
        self.assert_error(
            "token_conflict",
            targets.trial,
            self.store,
            "s1",
            record["id"],
            method="candidate",
            case="easy",
            rep=2,
            token="k",
        )

    def test_trial_detects_changed_code_before_recording(self):
        record = targets.target(self.store, "s1", self.plan())
        before = set(self.store.ids())
        self.solver.write_text(SOLVER + "# changed\n")
        with self.assertRaises(Error) as caught:
            targets.trial(self.store, "s1", record["id"], method="baseline", case="easy", rep=1)
        self.assertEqual(caught.exception.code, "target_changed")
        self.assertIn("code", str(caught.exception))
        self.assertEqual(set(self.store.ids()), before)

    def test_matches_compares_every_pinned_field(self):
        pinned = targets.target(self.store, "s1", self.plan())["cases"]["easy"]["baseline"]
        request = {**pinned, "token": None, "nonce": "n", "retry_of": None, "trial": {}}
        self.assertTrue(targets.matches(request, pinned))
        for key in capture.PINNED:
            with self.subTest(key):
                self.assertFalse(targets.matches({**request, key: "other"}, pinned))
                self.assertFalse(
                    targets.matches({k: v for k, v in request.items() if k != key}, pinned)
                )
        self.assertFalse(targets.matches({**request, "executable_digest": "0" * 64}, pinned))

    def test_slot_validation(self):
        record = targets.target(self.store, "s1", self.plan())
        other = targets.target(self.store, "s1", self.plan("other.json", factor=2))
        foreign = targets.approve(self.store, "s1", other["id"], reason="other")
        key = record["id"]
        cases = [
            ("invalid_argument", {"method": "oracle", "case": "easy", "rep": 1}),
            ("unknown_case", {"method": "baseline", "case": "medium", "rep": 1}),
            ("invalid_argument", {"method": "baseline", "case": "easy", "rep": 0}),
            ("invalid_argument", {"method": "baseline", "case": "easy", "rep": 3}),
            ("invalid_argument", {"method": "baseline", "case": "easy", "rep": True}),
            (
                "wrong_target",
                {"method": "baseline", "case": "easy", "rep": 1, "approval": foreign["id"]},
            ),
        ]
        for code, args in cases:
            with self.subTest(args):
                self.assert_error(code, targets.slot, self.store, "s1", key, **args)
                self.assert_error(code, targets.trial, self.store, "s1", key, **args)
        self.assert_error(
            "wrong_study",
            targets.slot,
            self.store,
            "s2",
            key,
            method="baseline",
            case="easy",
            rep=1,
        )

    def test_retry_must_repeat_the_same_slot(self):
        record = targets.target(self.store, "s1", self.plan())
        key = record["id"]
        first = targets.trial(self.store, "s1", key, method="baseline", case="easy", rep=1)
        retry = targets.trial(
            self.store,
            "s1",
            key,
            method="baseline",
            case="easy",
            rep=1,
            retry_of=first["execution"],
        )
        request = self.store.get(retry["request"])
        self.assertEqual(request["retry_of"], first["execution"])
        self.assertEqual(request["parents"], sorted([key, first["execution"]]))
        for args in (
            {"method": "baseline", "case": "easy", "rep": 2},
            {"method": "candidate", "case": "easy", "rep": 1},
            {"method": "baseline", "case": "hard", "rep": 1},
        ):
            with self.subTest(args):
                self.assert_error(
                    "retry_mismatch",
                    targets.trial,
                    self.store,
                    "s1",
                    key,
                    retry_of=first["execution"],
                    **args,
                )
        approval = targets.approve(self.store, "s1", key, reason="late")
        self.assert_error(
            "retry_mismatch",
            targets.trial,
            self.store,
            "s1",
            key,
            method="baseline",
            case="easy",
            rep=1,
            approval=approval["id"],
            retry_of=first["execution"],
        )
        plain = capture.run(self.store, "s1", [PYTHON, str(self.solver)], cwd=self.work)
        self.assert_error(
            "retry_mismatch",
            targets.trial,
            self.store,
            "s1",
            key,
            method="baseline",
            case="easy",
            rep=1,
            retry_of=plain["execution"],
        )
        self.assert_error(
            "wrong_kind",
            targets.trial,
            self.store,
            "s1",
            key,
            method="baseline",
            case="easy",
            rep=1,
            retry_of=first["request"],
        )

    def test_plain_capture_request_is_unchanged(self):
        result = capture.run(self.store, "s1", [PYTHON, "-c", "pass"], cwd=self.work)
        request = self.store.get(result["request"])
        self.assertNotIn("trial", request)
        self.assertEqual(
            set(request) - set(capture.PINNED),
            {"id", "schema", "kind", "study", "parents", "token", "retry_of", "nonce"},
        )
        self.assertEqual(self.store.get(result["attempt"])["request"], request["id"])


if __name__ == "__main__":
    unittest.main()
