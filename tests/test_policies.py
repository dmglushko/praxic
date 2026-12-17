"""Versioned policy files and their use by real local workers."""

import hashlib
import json
import os
import sys
import tempfile
import unittest
from dataclasses import asdict
from pathlib import Path

from praxic_evidence import dispatch, performance
from praxic_evidence.policy import Policy
from praxic_evidence.store import Error, Store, canonical

PROFILES = Path(__file__).resolve().parents[1] / "examples" / "policies"


class PolicyFilesTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = root / "policy.json"

    def test_file_requires_version_but_constructor_still_supplies_defaults(self):
        self.path.write_bytes(b'{"version": 1}')
        policy = Policy.load(str(self.path))
        self.assertEqual(policy, Policy())
        self.assertEqual(
            asdict(policy),
            {
                "version": 1,
                "placement": {},
                "record": ["cpu_model", "affinity", "architecture", "libraries"],
                "reuse": {},
                "comparison": {},
            },
        )
        with self.path.open("rb") as previous:
            policy.save(str(self.path))
            self.assertEqual(previous.read(), b'{"version": 1}')
        self.assertEqual(self.path.read_bytes(), canonical(asdict(policy)))
        self.assertEqual(Policy.load(self.path), policy)

    def test_legacy_record_custom_fact_paths_and_canonical_digest(self):
        record = {
            "version": 1,
            "placement": {"cpus": [1, 2], "nodes": {"left": [1]}},
            "record": ["libraries"],
            "reuse": {
                "solve": {"mode": "content", "match": ["sw.blas"], "upstream": "bytes"},
                "*": {"mode": "read_only", "match": ["unknown"]},
            },
            "comparison": {"match": ["méthode"], "vary": ["ranks"]},
        }
        policy = Policy(**record)
        self.assertEqual(asdict(policy), record)
        self.path.write_text(json.dumps(record, indent=4), encoding="utf-8")
        loaded = Policy.load(self.path)
        self.assertEqual(loaded, policy)
        self.assertEqual(loaded.digest, hashlib.sha256(canonical(record)).hexdigest())
        loaded.save(self.path)
        self.assertEqual(hashlib.sha256(self.path.read_bytes()).hexdigest(), policy.digest)
        self.assertEqual(Policy.load(self.path).digest, policy.digest)
        with self.assertRaises(AttributeError):
            policy.digest = "forged"

        self.assertEqual(loaded.decision("solve", {"sw": {"blas": "abc"}})["cache"], "use")
        missing = loaded.decision("solve", {})
        self.assertEqual((missing["cache"], missing["missing"]), ("off", ["sw.blas"]))
        with self.assertRaisesRegex(Error, "unknown"):
            loaded.decision("other", {})
        samples = [
            {"execution": str(n), "fresh": True, "facts": {"méthode": "A", "ranks": n}}
            for n in (1, 2)
        ]
        self.assertTrue(loaded.compare(samples)["eligible"])
        del samples[0]["facts"]["méthode"]
        self.assertFalse(loaded.compare(samples)["eligible"])

    def test_strict_file_format(self):
        for raw in (
            b"",
            b"null",
            b"[]",
            b"{}",
            b'{"version": 1} {}',
            b'{"version": true}',
            b'{"version": 2}',
            b'{"version": 1.0}',
            b'{"version": 1, "version": 1}',
            b'{"version": 1, "comparison": {"fresh": true, "fresh": false}}',
            b'{"version": 1, "comparison": {"repetitions": NaN}}',
            b'{"version": 1, "reuse": {"\xff": {"mode": "fresh"}}}',
            b'{"version": 1, "reuse": {"\\ud800": {"mode": "fresh"}}}',
        ):
            with self.subTest(raw=raw), self.assertRaises(Error):
                self.path.write_bytes(raw)
                Policy.load(self.path)

    def test_load_and_override_reject_unsupported_requirements(self):
        for invalid in (
            {"digest": "forged"},
            {"launch": {"threads": 4}},
            {"placement": {"gpus": 1}},
            {"placement": {"cpus": [True]}},
            {"placement": {"cpus": [0, 0]}},
            {"placement": {"cpus": [1], "nodes": {"left": [2]}}},
            {"record": None},
            {"record": ["hostname", "hostname"]},
            {"record": ["threads"]},
            {"reuse": {"*": {"mode": "refresh"}}},
            {"reuse": {"solve": {"mode": "content", "upstream": "none"}}},
            {"reuse": {"solve": {"mode": "content", "requires": ["affinity"]}}},
            {"reuse": {"solve": {"mode": "fresh", "match": "cpu_model"}}},
            {"comparison": {"match": ["cpu"], "vary": ["cpu"]}},
            {"comparison": {"match": ["cpu", "cpu"]}},
            {"comparison": {"repetitions": True}},
            {"comparison": {"repetitions": 0}},
            {"comparison": {"fresh": 1}},
            {"comparison": {"tolerance": 10}},
        ):
            self.path.write_bytes(canonical({"version": 1, **invalid}))
            with self.subTest(invalid=invalid):
                with self.assertRaises(Error):
                    Policy.load(self.path)
                with self.assertRaises(Error):
                    Policy().override(**invalid)
        with self.assertRaisesRegex(Error, "version"):
            Policy().override(version=1)

    def test_whole_section_replacement_isolated_in_both_directions(self):
        base = Policy(
            placement={"cpus": [1, 2], "nodes": {"left": [1]}},
            reuse={"solve": {"mode": "content", "match": ["libraries"]}},
            comparison={"match": ["affinity"], "repetitions": 3},
        )
        before = asdict(base)
        comparison = {"vary": ["affinity"]}
        derived = base.override(comparison=comparison, reuse={"*": {"mode": "fresh"}})
        self.assertEqual(derived.comparison, {"vary": ["affinity"]})
        self.assertEqual(derived.reuse, {"*": {"mode": "fresh"}})
        self.assertEqual(derived.decision("solve", {})["cache"], "off")
        self.assertNotEqual(base.digest, derived.digest)
        self.assertEqual(base.override(placement={"cpus": [2]}).placement, {"cpus": [2]})
        self.assertEqual(base.override(reuse={}, record=[]).record, [])
        self.assertEqual(base.override(reuse={}).reuse, {})
        self.assertEqual(base.override().digest, base.digest)
        derived.record.clear()
        derived.placement["nodes"]["left"].append(2)
        comparison["vary"].append("threads")
        self.assertEqual(derived.comparison, {"vary": ["affinity"]})
        self.assertEqual(asdict(base), before)
        base.placement["cpus"].append(3)
        self.assertEqual(derived.cpus(), [1, 2])

    def test_revalidate_on_export_without_damaging_previous_save(self):
        policy = Policy()
        policy.save(self.path)
        original = self.path.read_bytes()
        first = policy.digest
        policy.record.append("hostname")
        self.assertNotEqual(first, policy.digest)
        policy.record.append("unsupported")
        with self.assertRaises(Error):
            policy.save(self.path)
        with self.assertRaises(Error):
            _ = policy.digest
        with self.assertRaises(Error):
            policy.override(comparison={})
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(Policy.load(self.path).digest, first)


class ProfileTest(unittest.TestCase):
    def test_numerical_reuse_selects_named_libraries_across_cpu_masks(self):
        policy = Policy.load(PROFILES / "numerical-reuse.json")
        libs = {"libblas.so.3": "a", "liblapack.so.3": "b"}
        facts = {"libraries": libs, "affinity": [0]}
        first = policy.decision("solve_native", facts)
        self.assertEqual(first["cache"], "use")
        other = {"libraries": libs | {"extra": "c"}, "affinity": [1]}
        self.assertEqual(first, policy.decision("solve_native", other))
        for name in libs:
            changed = {"libraries": libs | {name: "different"}}
            self.assertNotEqual(first["match"], policy.decision("solve_native", changed)["match"])
            missing = {"libraries": {k: v for k, v in libs.items() if k != name}}
            self.assertEqual(policy.decision("solve_native", missing)["cache"], "off")
        problem = {"degree": 2, "problem": "p", "solver": "s", "configuration": "c"}
        sample = {"execution": "one", "fresh": False, "facts": facts | problem}
        self.assertTrue(policy.compare([sample])["eligible"])
        self.assertFalse(policy.compare([sample, sample])["eligible"])
        other_sample = {"execution": "two", "fresh": True, "facts": other | problem}
        self.assertTrue(policy.compare([sample, other_sample])["eligible"])
        other["libraries"]["libblas.so.3"] = "different"
        self.assertFalse(policy.compare([sample, other_sample])["eligible"])

    def test_solver_profiles_match_the_timing_bridge_and_require_fresh_groups(self):
        for name, count, vary in (
            ("fresh-solver", 3, []),
            ("vary-hardware", 2, ["affinity"]),
            ("strict-reproduction", 2, []),
        ):
            with self.subTest(name=name):
                policy = Policy.load(PROFILES / f"{name}.json")
                self.assertEqual(
                    policy.comparison["match"], [k for k in performance.MATCH if k not in vary]
                )
                self.assertEqual(policy.comparison.get("vary", []), vary)
                observed = {
                    "cpu_model": "A",
                    "architecture": "x86_64",
                    "affinity": [0],
                    "hwloc": {"topology_digest": "t"},
                    "libraries": {"libblas.so.3": "a", "liblapack.so.3": "b"},
                    "spack": {"spec_digest": "s"},
                }
                self.assertTrue(observed.keys() <= set(policy.record))
                decision = policy.decision("solve_native", observed)
                self.assertEqual(decision["missing"], [])
                self.assertEqual(decision["cache"], "off")
                expected = "off" if name == "strict-reproduction" else "use"
                self.assertEqual(policy.decision("assemble_native", observed)["cache"], expected)

                facts = dict.fromkeys(performance.MATCH, "observed")
                samples = [
                    {"execution": f"{cpu}-{i}", "fresh": True, "facts": facts | {"affinity": [cpu]}}
                    for cpu in ([0, 1] if vary else [0])
                    for i in range(count)
                ]
                self.assertTrue(policy.compare(samples)["eligible"])
                self.assertFalse(policy.compare(samples[:-1])["eligible"])
                if vary:
                    self.assertFalse(policy.compare(samples[:count])["eligible"])
                samples[-1]["fresh"] = False
                self.assertFalse(policy.compare(samples)["eligible"])
                samples[-1]["fresh"] = True
                samples[-1]["facts"]["instrumentation"] = "none"
                self.assertFalse(policy.compare(samples)["eligible"])

    def test_saved_policy_governs_a_real_two_node_dispatch(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        store = Store(root)
        store.init()
        (root / "equation").write_text("6 42")
        (root / "solve.py").write_text(
            "import json, os\n"
            "from pathlib import Path\n"
            "a, b = map(int, Path('problem').read_text().split())\n"
            "Path('out').write_text(json.dumps([b // a, sorted(os.sched_getaffinity(0))]))\n"
        )
        stages = [
            dispatch.Stage(
                "input",
                {
                    "name": "assemble_native",
                    "argv": ["/bin/cp", "equation", "problem"],
                    "files": ["equation"],
                    "outputs": ["problem"],
                },
            ),
            dispatch.Stage(
                "solve",
                {
                    "name": "solve_native",
                    "argv": [sys.executable, "-I", "-B", "-S", "solve.py"],
                    "code": ["solve.py"],
                    "inputs": {"problem": {"step": "input", "output": "problem"}},
                    "outputs": ["out"],
                },
            ),
        ]
        mask = [min(os.sched_getaffinity(0))]
        # This integer solver uses no BLAS. Compare native worker facts directly.
        policy = Policy(
            placement={"cpus": mask, "nodes": {"solve": mask}},
            record=["affinity", "architecture"],
            reuse={"*": {"mode": "content"}},
            comparison={"match": ["affinity", "architecture"], "repetitions": 2},
        )

        def run(name, selected):
            path = root / "selected.json"
            selected.save(path)
            submission = dispatch.prepare(
                store, "scalar", name, stages, cwd=root, engine="local", policy=Policy.load(path)
            )
            path.unlink()
            report = submission.run()
            stored = store.get(report["submission"])["policy"]
            self.assertEqual(stored, asdict(selected))
            self.assertEqual(Policy(**stored).digest, selected.digest)
            return dispatch.inspect_run(store, report["id"])["nodes"]

        first = run("first", policy)
        warm = run("warm", policy.override(reuse={"*": {"mode": "read_only"}}))
        fresh = run(
            "repeat", policy.override(reuse=policy.reuse | {"solve_native": {"mode": "fresh"}})
        )
        self.assertTrue(warm["solve"]["cached"])
        self.assertEqual(first["solve"]["execution"], warm["solve"]["execution"])
        self.assertTrue(fresh["input"]["cached"])
        self.assertTrue(fresh["solve"]["fresh"])
        self.assertFalse(policy.compare([first["solve"], warm["solve"]])["eligible"])
        self.assertTrue(policy.compare([first["solve"], fresh["solve"]])["eligible"])
        result = store.get(fresh["solve"]["outputs"]["out"])
        self.assertEqual(json.loads(store.blob(result["blob"])), [7, mask])
