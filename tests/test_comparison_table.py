"""Reconsider actual saved stages without scheduling them or trusting reported numbers."""

import os
import shutil
import sys
import tempfile
import unittest
from copy import deepcopy
from dataclasses import asdict, replace
from pathlib import Path
from unittest.mock import patch

from praxic_evidence import bindings, dispatch, performance, tables
from praxic_evidence.graph import View
from praxic_evidence.policy import Policy
from praxic_evidence.science import Science, readout
from praxic_evidence.selection import metric, select
from praxic_evidence.store import METADATA, Error, Store, canonical, parse


def saved_runs(case, source):
    store = Store(case.enterContext(tempfile.TemporaryDirectory()))
    shutil.copytree(source / ".praxic", store.path)
    runs = {
        store.get(r["submission"])["run_id"]: r["id"] for r in View(store).by_kind["manager_run"]
    }
    return store, runs


def projection(policy, node="square", measurement="command"):
    return {"node": node, "measurement": measurement, "comparison": asdict(policy)}


def revise(store, record, *, parents=None, **changes):
    fields = {k: v for k, v in record.items() if k not in METADATA}
    return store.add(
        record["kind"],
        record["study"],
        fields | changes,
        parents=record["parents"] if parents is None else parents,
    )


class ComparisonTableTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = Path(cls.enterClassContext(tempfile.TemporaryDirectory()))
        cls.archive = Store(root)
        cls.archive.init()
        (root / "number").write_text("6")
        (root / "square.py").write_text(
            "from pathlib import Path\n"
            "Path('out').write_text(str(int(Path('input.txt').read_text()) ** 2))\n"
        )
        cls.cpus = [min(os.sched_getaffinity(0))]
        cls.policy = Policy(
            placement={"cpus": cls.cpus},
            record=["affinity", "architecture"],
            reuse={"*": {"mode": "content"}},
            comparison={
                "match": [
                    "inputs.input.txt",
                    "inputs_digest",
                    "upstream.seed",
                    "code.square.py",
                    "code_digest",
                    "argv",
                    "executable_digest",
                    "environment",
                    "affinity",
                    "architecture",
                    "placement.cpus",
                    "manager",
                    "manager_version",
                ],
                "vary": ["conditions.trial.variant"],
            },
        )

        def run(name, variant, policy, jobs=1):
            stages = [
                dispatch.Stage(
                    "seed",
                    {
                        "name": "copy",
                        "argv": ["/bin/cp", "number", "part"],
                        "files": ["number"],
                        "outputs": ["part"],
                    },
                ),
                dispatch.Stage(
                    "square",
                    {
                        "name": "compute",
                        "argv": [sys.executable, "-B", "square.py"],
                        "code": ["square.py"],
                        "outputs": ["out"],
                        "inputs": {"input.txt": {"step": "seed", "output": "part"}},
                        "conditions": {"trial": {"variant": variant}},
                    },
                ),
            ]
            return dispatch.prepare(
                cls.archive,
                "compute",
                name,
                stages,
                cwd=root,
                engine="local",
                policy=policy,
                jobs=jobs,
            ).run()

        cls.first = run("first", "a", cls.policy)
        cls.duplicate = run("first", "a", cls.policy)
        warm = replace(cls.policy, placement={}, record=[])
        cls.cached = run("warm", "a", warm, jobs=2)
        cls.recovered_hit = run("warm", "a", warm, jobs=2)
        cls.second = run("second", "b", cls.policy)
        cls.runs = [cls.first["id"], cls.second["id"]]

    def setUp(self):
        self.store = Store(self.enterContext(tempfile.TemporaryDirectory()))
        shutil.copytree(self.archive.path, self.store.path)
        self.science = Science(self.store, study="interpretation")

    def record(self, runs, policy):
        table = tables.record(self.store, runs, projection=projection(policy))
        return table, tables.read(self.store, table["id"])

    def experiment(self, table):
        return self.science.from_table(table["id"], text="Compare recorded workers", scope="trial")

    def test_discredit_blocks_cached_comparison_and_new_readings(self):
        g = self.science
        table, _ = self.record([self.cached["id"], self.second["id"]], self.policy)
        exp = self.experiment(table)
        self.assertEqual(g.status(exp)["status"], "available")
        output = bindings.run_file(g, self.first["id"], "square", "out", scope="trial")
        bindings.discredit(g, output, reason="bad output")
        before = self.store.ids()
        self.assertEqual(g.status(exp)["status"], "unavailable")
        with self.assertRaises(Error) as caught:
            select(g, exp, fields={"ok": metric("eligible", case="comparison")})
        self.assertEqual(caught.exception.code, "occurrence_discredited")
        self.assertEqual(self.store.ids(), before)

    def test_science_api_reopens_the_same_comparison(self):
        opts = {"node": "square", "scope": "trial", "text": "Compare recorded workers"}
        g = self.science
        ids = self.store.ids()
        for policy in (None, {}, "fresh"):
            with self.assertRaises(Error):
                g.compare_runs(self.runs, policy=policy, **opts)
        self.assertEqual(self.store.ids(), ids)
        with patch("subprocess.Popen", side_effect=AssertionError("unexpected execution")):
            exp = g.compare_runs(self.runs, policy=self.policy, **opts)
            table, doc = self.record(self.runs, self.policy)
            self.assertEqual(exp, self.experiment(table))
            self.assertEqual(g.manifest(exp), doc)
            decision = g.result(exp, "comparison", "eligible")
            self.assertEqual(g[decision]["value"], 1)
            self.assertTrue(set(self.runs) <= set(g.trace(decision)["records"]))

    def test_change_the_question_over_the_same_runs_and_bind_the_readings(self):
        g = self.science
        with patch("subprocess.Popen", side_effect=AssertionError("unexpected execution")):
            table, doc = self.record(self.runs, self.policy)
            self.assertEqual(self.record(iter(self.runs), self.policy)[0], table)
            new = Policy(comparison={"match": ["conditions.trial.variant"]})
            changed, other = self.record(self.runs, new)
            experiment = self.experiment(table)
            eligibility = g.result(experiment, "comparison", "eligible")
            count = g.result(experiment, "comparison", "executions")
            elapsed = g.result(experiment, self.first["id"], "elapsed_ns")
            refused = g.result(self.experiment(changed), "comparison", "eligible")
        self.assertNotEqual(table["id"], changed["id"])
        self.assertEqual([g[k]["value"] for k in (eligibility, count, refused)], [1, 2, 0])
        self.assertTrue(all(type(g[k]["value"]) is int for k in (eligibility, count, refused)))
        self.assertEqual(doc["metrics"][1:], other["metrics"][1:])
        provenance = doc["provenance"]
        self.assertEqual(provenance["policy"], asdict(self.policy))
        self.assertEqual(provenance["samples"], other["provenance"]["samples"])
        self.assertEqual(provenance["decision"], self.policy.compare(provenance["samples"]))
        self.assertEqual(provenance["decision"]["groups"], {'["a"]': 1, '["b"]': 1})
        self.assertIn(
            "sample 1 differs on conditions.trial.variant",
            other["provenance"]["decision"]["reasons"],
        )
        job = self.first["nodes"]["square"]
        self.assertEqual(g[elapsed]["value"], self.store.get(job["execution"])["elapsed_ns"])
        statement = g.hypothesis(
            "Both variants were eligible.",
            f"{readout(eligibility)} = 1 ∧ {readout(count)} = 2",
            scope="trial",
        )
        binding = g.bind(statement, using=[eligibility, count])
        self.assertEqual([i["value"] for i in g.inputs(binding)["using"]], [1, 2])
        self.assertEqual(g.status(statement)["role"], "Hypothesis")
        self.assertFalse(g.status(statement)["usable"])
        trace = g.trace(statement)["records"]
        for key in (*self.runs, job["worker"], job["execution"], job["producer"], table["id"]):
            self.assertIn(key, trace)
        self.assertIn(elapsed, g.impact(job["worker"])["objects"])
        # A completely unrecorded condition cannot be established post hoc.
        _, missing = self.record(self.runs, Policy(comparison={"match": ["hostname"]}))
        self.assertIn("sample 0 lacks hostname", missing["provenance"]["decision"]["reasons"])

    @unittest.skipUnless(os.getenv("PRAXIC_LEAN_TOOLCHAIN"), "requires a trusted Lean release")
    def test_scoped_proof_loses_support_when_eligibility_is_withdrawn(self):
        g = self.science
        toolchain = os.environ["PRAXIC_LEAN_TOOLCHAIN"]
        table, _ = self.record(self.runs, self.policy)
        exp = self.experiment(table)
        eligibility = g.result(exp, "comparison", "eligible")
        elapsed = g.result(exp, self.runs[0], "elapsed_ns")
        claim = g.hypothesis(
            "The pair qualified and the first command had a positive duration.",
            f"{readout(eligibility)} = 1 ∧ 0 < {readout(elapsed)}",
            scope="trial",
        )
        proof = g.prove(
            claim, "by rw [h0, h1]; decide", using=[eligibility, elapsed], toolchain=toolchain
        )
        self.assertEqual(proof["status"], "accepted")
        self.assertTrue(g.replay(claim, toolchain=toolchain)["live"]["supported"])
        g.retract(eligibility, reason="Use a stricter comparison.")
        self.assertEqual(g.status(claim)["status"], "unsupported")

    def test_reuse_duplicate_and_recovered_hit_never_add_a_timing(self):
        reports = [self.first, self.duplicate, self.cached, self.recovered_hit]
        runs = [r["id"] for r in reports]
        policy = Policy(comparison={"fresh": False, "match": ["affinity", "placement.cpus"]})
        table, doc = self.record(runs, policy)
        self.assertEqual(
            doc["metrics"][0], {"case_id": "comparison", "eligible": 0, "executions": 1}
        )
        samples = doc["provenance"]["samples"]
        self.assertEqual(
            [(s["cached"], s["duplicate"]) for s in samples],
            [(False, False), (False, True), (True, False), (True, True)],
        )
        self.assertEqual(doc["provenance"]["decision"]["groups"], {"[]": 1})
        self.assertIn("sample 1 has no unique producer", doc["provenance"]["decision"]["reasons"])
        exp = self.experiment(table)
        for i, sample in enumerate(samples[1:], 1):
            self.assertEqual(sample["producer"], samples[0]["request"])
            self.assertEqual(sample["producer_submission"], self.first["submission"])
            self.assertEqual(sample["worker"], samples[0]["worker"])
            self.assertEqual(sample["execution"], samples[0]["execution"])
            self.assertFalse(sample["fresh"])
            self.assertIsNone(sample["elapsed_ns"])
            self.assertEqual(doc["metrics"][i + 1], {"case_id": runs[i]})
            with self.assertRaisesRegex(Error, "integer"):
                self.science.result(exp, runs[i], "elapsed_ns")
        cached = samples[2]
        self.assertNotEqual(cached["request"], cached["producer"])
        self.assertEqual(cached["allocation"], {})
        self.assertEqual(cached["facts"]["affinity"], self.cpus)
        self.assertIsNone(cached["facts"]["manager_version"])
        self.assertEqual(cached["facts"]["placement"], {"requested_jobs": 1, "cpus": self.cpus})
        self.assertEqual(cached["placement"]["requested_jobs"], 2)
        warm = [self.cached["id"]]
        old, recorded = self.record(warm, policy)
        self.assertEqual(recorded["metrics"][0]["eligible"], 1)
        self.assertIn(self.first["submission"], self.science.trace(self.experiment(old))["records"])
        _, strict = self.record(warm, Policy())
        self.assertEqual(strict["metrics"][0]["eligible"], 0)
        self.assertIn(
            "sample 0 is not a fresh execution", strict["provenance"]["decision"]["reasons"]
        )

    def test_reject_malformed_projections_and_mislabeled_runs(self):
        p = projection(self.policy)
        for selection in (
            p | {"samples": []},
            p | {"output": "out"},
            p | {"measurement": "manager"},
            p | {"measurement": "poisson-solver"},
            p | {"node": "unavailable"},
            p | {"node": ["square"]},
            p | {"comparison": {}},
            p | {"comparison": self.policy},
            p | {"comparison": p["comparison"] | {"version": True}},
            p | {"comparison": p["comparison"] | {"comparison": {"repetitions": True}}},
            p | {"comparison": p["comparison"] | {"comparison": {"vary": ["a"], "match": ["a"]}}},
            {"node": "square", "comparison": p["comparison"]},
        ):
            with self.subTest(selection=selection), self.assertRaises(Error):
                tables.record(self.store, self.runs, projection=selection)
        for runs in (None, [], self.runs * 2, [self.first]):
            with self.subTest(runs=runs), self.assertRaises(Error):
                self.record(runs, self.policy)
        with (
            patch.object(dispatch, "inspect_run", return_value=self.second),
            self.assertRaises(Error),
        ):
            self.record(self.runs, self.policy)
        # A second manager ID cannot turn one fresh worker into two samples.
        original = self.store.get(self.runs[0])
        again = revise(self.store, original, elapsed_ns=original["elapsed_ns"] + 1)
        with self.assertRaisesRegex(Error, "claimed fresh twice"):
            self.record([self.runs[0], again["id"]], self.policy)

    def test_rehashed_numbers_policy_provenance_and_links_are_checked(self):
        table, doc = self.record(self.runs, self.policy)
        for keys, value in (
            (("metrics", 0, "eligible"), True),
            (("metrics", 1, "elapsed_ns"), 1),
            (("provenance", "decision", "groups"), {}),
            (("provenance", "decision", "reasons"), ["ok"]),
            (("provenance", "samples", 0, "manager_run"), self.runs[1]),
            (("provenance", "samples", 0, "worker"), self.second["nodes"]["square"]["worker"]),
            (("provenance", "samples", 0, "facts", "manager"), "parsl"),
        ):
            altered = deepcopy(doc)
            target = altered
            for k in keys[:-1]:
                target = target[k]
            target[keys[-1]] = value
            wrong = revise(self.store, table, blob=self.store.put_blob(canonical(altered)))
            with self.subTest(keys=keys), self.assertRaises(Error):
                self.experiment(wrong)
        for changes in (
            {"projection": projection(Policy())},
            {"runs": self.runs[::-1]},
            {"parents": self.runs},
            {"reported": doc["metrics"]},
        ):
            with self.subTest(changes=changes), self.assertRaises(Error):
                self.experiment(revise(self.store, table, **changes))
        exp = self.experiment(table)
        result = self.science.result(exp, "comparison", "eligible")
        worker = self.first["nodes"]["square"]["worker"]
        (self.store.path / "records" / f"{worker}.json").unlink()
        self.assertFalse(self.science.status(result)["usable"])


@unittest.skipUnless(os.getenv("PRAXIC_COMPARISON_BENCHMARK"), "requires saved Parsl benchmark")
class SavedSolverComparisonTest(unittest.TestCase):
    def setUp(self):
        self.store, runs = saved_runs(self, Path(os.environ["PRAXIC_COMPARISON_BENCHMARK"]))
        self.repeats = [runs[f"repeat-{i}"] for i in range(1, 4)]
        self.plain = runs["plain"]
        self.match = [k for k in performance.MATCH if k != "software"]
        self.policy = Policy(comparison={"match": self.match, "repetitions": 3})
        self.selection = projection(self.policy, "p2_solve_native", "poisson-solver")

    def test_real_solver_timing_and_absent_probe(self):
        def record(runs, policy):
            table = tables.record(
                self.store, runs, projection=self.selection | {"comparison": asdict(policy)}
            )
            return tables.read(self.store, table["id"])

        with patch("subprocess.Popen", side_effect=AssertionError("unexpected solver launch")):
            doc = record(self.repeats, self.policy)
            strict = record(self.repeats, Policy(comparison={"match": list(performance.MATCH)}))
            mixed = record([*self.repeats, self.plain], self.policy)
        self.assertEqual(
            doc["metrics"][0], {"case_id": "comparison", "executions": 3, "eligible": 1}
        )
        self.assertIn("sample 0 lacks software", strict["provenance"]["decision"]["reasons"])
        self.assertIn(
            "sample 3 differs on instrumentation", mixed["provenance"]["decision"]["reasons"]
        )
        self.assertEqual(doc["metrics"][1:], strict["metrics"][1:])
        for sample, row in zip(doc["provenance"]["samples"], doc["metrics"][1:], strict=True):
            job = dispatch.inspect_run(self.store, row["case_id"])["nodes"]["p2_solve_native"]
            artifact = self.store.get(job["outputs"]["solver-meta.json"])
            meta = parse(self.store.blob(artifact["blob"]))
            self.assertEqual(row["elapsed_ns"], meta["elapsed_ns"])
            self.assertNotEqual(row["elapsed_ns"], job["elapsed_ns"])
            self.assertEqual(sample["measurement"], artifact["id"])
            self.assertEqual(sample["facts"]["solver"], meta["executable_digest"])
            self.assertEqual(sample["facts"]["degree"], 2)
            self.assertIsNone(sample["facts"]["software"])
            self.assertEqual(sample["missing"], ["software"])

    def test_wrong_solver_labels_and_substituted_samples(self):
        for node in (
            "p1_solve_native",
            "p2_assemble_native",
            "p02_solve_native",
            "x_p2_solve_native",
        ):
            with self.subTest(node=node), self.assertRaises(Error):
                tables.record(
                    self.store, self.repeats[:1], projection=self.selection | {"node": node}
                )
        report = dispatch.inspect_run(self.store, self.repeats[0])
        sample = performance.sample(self.store, report)
        for change in (
            {"manager_run": self.plain},
            {"scheduled_step": sample["request"]},
            {"execution": sample["measurement"]},
            {"measurement": sample["execution"]},
            {"fresh": False},
            {"elapsed_ns": 10},
            {"facts": sample["facts"] | {"degree": 1}},
            {"facts": sample["facts"] | {"solver": "other"}},
            {"facts": sample["facts"] | {"configuration": "other"}},
            {"facts": sample["facts"] | {"problem": "other"}},
        ):
            with (
                self.subTest(change=change),
                patch.object(performance, "sample", return_value=sample | change),
                self.assertRaises(Error),
            ):
                tables.record(self.store, self.repeats[:1], projection=self.selection)

    def test_degree_and_inner_timer_must_agree_with_their_surroundings(self):
        nodes = dispatch.inspect_run(self.store, self.repeats[0])["nodes"]
        assembly = self.store.get(nodes["p2_assemble_native"]["producer"])
        config = assembly["argv"][assembly["argv"].index("--config") + 1]
        degree = next(f["blob"] for f in assembly["inputs"] if f["path"] == config)
        job = nodes["p2_solve_native"]
        start = self.store.get(job["execution"])["started_monotonic_ns"]
        timer = self.store.get(job["outputs"]["solver-meta.json"])["blob"]
        blob = self.store.blob
        # Isolate the semantic checks even if the altered bytes are trusted by the store.
        for key, update, message in (
            (degree, {"degree": 1}, "Assembly degree"),
            (timer, {"started_monotonic_ns": start - 1}, "Solver interval"),
            (timer, {"elapsed_ns": job["elapsed_ns"] + 1}, "Solver interval"),
            (timer, {"executable_digest": "0" * 64}, "recorded solver"),
        ):
            altered = canonical(parse(blob(key)) | update)

            def substitute(k, key=key, altered=altered):
                return altered if k == key else blob(k)

            with (
                self.subTest(update=update),
                patch.object(self.store, "blob", side_effect=substitute),
                self.assertRaisesRegex(Error, message),
            ):
                tables.record(self.store, self.repeats[:1], projection=self.selection)


@unittest.skipUnless(os.getenv("PRAXIC_POISSON_MATRIX"), "requires a saved two-degree matrix")
class SavedDegreeComparisonTest(unittest.TestCase):
    def test_select_each_degree_and_preserve_the_cached_worker(self):
        source = Path(os.environ["PRAXIC_POISSON_MATRIX"]) / "parsl/adiak+hwloc+reframe+spack"
        store, runs = saved_runs(self, source)
        policy = Policy(comparison={"match": list(performance.MATCH), "fresh": False})
        report = dispatch.inspect_run(store, runs["cold"])
        for degree in (1, 2):
            node = f"p{degree}_solve_native"
            original = performance.sample(store, report, degree)
            table = tables.record(
                store,
                [runs["cold"], runs["warm"]],
                projection=projection(policy, node, "poisson-solver"),
            )
            doc = tables.read(store, table["id"])
            summary, cold, warm = doc["metrics"]
            self.assertEqual(summary, {"case_id": "comparison", "eligible": 0, "executions": 1})
            self.assertEqual(cold, {"case_id": runs["cold"], "elapsed_ns": original["elapsed_ns"]})
            self.assertEqual(warm, {"case_id": runs["warm"]})
            fresh, cached = doc["provenance"]["samples"]
            self.assertTrue(cached["cached"])
            self.assertEqual(cached["worker"], fresh["worker"])
            self.assertEqual(cached["execution"], original["execution"])
            self.assertEqual(cached["facts"]["degree"], degree)
            self.assertEqual(store.get(cached["measurement"])["original"], original["measurement"])
            self.assertEqual(
                doc["provenance"]["decision"]["reasons"], ["sample 1 has no unique producer"]
            )
