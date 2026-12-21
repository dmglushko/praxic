"""Scoped file bindings, occurrence decisions, plan introspection and scratch reproduction."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from praxic_evidence import bindings, client, dispatch, protocol, selection
from praxic_evidence.bindings import DiagnosticError
from praxic_evidence.graph import View
from praxic_evidence.policy import Policy
from praxic_evidence.science import Science
from praxic_evidence.store import Error, parse
from tests.cli import cli_process

PYTHON = [sys.executable, "-B", "-I", "-S"]


class Base(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.work = self.home / "sources"
        self.work.mkdir()
        (self.work / "add.py").write_text(
            "import json\nfrom pathlib import Path\n"
            "total = int(Path('data/number').read_text()) + 2\n"
            "Path('out.json').write_text(json.dumps({'case_id': 'n', 'total': total}))\n"
        )
        (self.work / "clock.py").write_text(
            "import time\nfrom pathlib import Path\n"
            "Path('fixed').write_text('7')\nPath('clock').write_text(str(time.time_ns()))\n"
        )
        (self.work / "fail.py").write_text(
            "import sys\nsys.stderr.write('line of diagnostic output\\n' * 1000)\nsys.exit(3)\n"
        )
        self.g = Science(self.home / "lab", study="bench")
        self.scope = {"batch": "first"}
        self.other = {"batch": "second"}

    def write(self, name, data):
        path = self.home / name
        path.write_text(data)
        return path

    def capture(self, name="number", data="3", **kw):
        return bindings.capture_file(
            self.g, self.write(name, data), scope=kw.pop("scope", self.scope), **kw
        )

    def status(self, key):
        return self.g.status(key)["status"]

    def stage(self, source, node="add"):
        return dispatch.Stage(
            node,
            {
                "name": node,
                "argv": [*PYTHON, "add.py"],
                "code": ["add.py"],
                "inputs": {"data/number": source},
                "outputs": ["out.json"],
            },
        )

    def plan(self, stages, **kw):
        kw.setdefault("policy", Policy(reuse={"*": {"mode": "content"}}))
        return self.g.plan("Add two", stages=stages, scope=self.scope, cwd=self.work, **kw)


class AtomicDecisions(Base):
    def interleave(self, write):
        # A separate writer commits immediately before BEGIN IMMEDIATE.
        original = self.g.store.batch
        other = Science(self.g.store.root, study=self.g.study)

        def batch():
            write(other)
            self.after = other.store.ids()
            return original()

        return patch.object(self.g.store, "batch", batch)

    def test_pinned_decisions(self):
        file = self.capture()["id"]
        for action in (self.g.retract, lambda *a, **kw: bindings.discredit(self.g, *a, **kw)):
            pin = View(self.g.store).snapshot
            with (
                self.interleave(lambda g, pin=pin: g.note(pin)),
                self.assertRaises(Error) as caught,
            ):
                action(file, reason="bad", snapshot=pin)
            self.assertEqual(caught.exception.code, "snapshot_mismatch")
            self.assertEqual(self.g.store.ids(), self.after)

    def test_competing_reinterpretations(self):
        file = self.capture()["id"]
        self.g.retract(file, reason="wrong")
        with (
            self.interleave(
                lambda g: bindings.reinterpret(g, file, reason="first", scope=self.scope)
            ),
            self.assertRaises(Error) as caught,
        ):
            bindings.reinterpret(self.g, file, reason="second", scope=self.scope)
        self.assertEqual(caught.exception.code, "interpretation_exists")
        self.assertEqual(self.g.store.ids(), self.after)

    def test_run_binding_after_discredit(self):
        file = self.capture()["id"]
        run = bindings.launch(self.plan([self.stage(file)]), "race")
        with (
            self.interleave(lambda g: bindings.discredit(g, file, reason="wrong")),
            self.assertRaises(Error) as caught,
        ):
            bindings.run_file(self.g, run, "add", "out.json", scope=self.scope)
        self.assertEqual(caught.exception.code, "occurrence_discredited")
        self.assertEqual(self.g.store.ids(), self.after)


class FileBindingTest(Base):
    def test_equal_bytes_from_two_instruments_stay_distinct(self):
        first = self.capture("a.txt", origin="thermometer A")
        second = self.capture("b.txt", origin="thermometer B")
        self.assertNotEqual(first["id"], second["id"])
        self.assertNotEqual(first["occurrence"], second["occurrence"])
        self.assertEqual(first["sha256"], second["sha256"])
        self.assertFalse(first["reused"] or second["reused"])
        self.assertEqual(first["matches"], [])
        self.assertEqual([m["id"] for m in second["matches"]], [first["id"]])
        self.assertEqual(second["matches"][0]["declared_origin"], "thermometer A")
        reading = self.g.measure(first["id"], metric="t", pointer="", unit="K")
        decision = bindings.discredit(self.g, first["id"], reason="Thermometer A was uncalibrated")
        self.assertEqual(self.status(first["id"]), "unavailable")
        self.assertEqual(self.status(reading), "unavailable")
        self.assertEqual(self.status(second["id"]), "available")
        self.assertEqual(self.g[decision]["target"], first["occurrence"])
        self.assertEqual(self.g[decision]["propagation"], bindings.PROPAGATION)
        self.assertEqual(bindings.historic_bytes(self.g, first["id"]), b"3")

    def test_key_reuses_a_binding_after_rename_and_rejects_conflicts(self):
        first = self.capture("raw.csv", origin={"instrument": "A"}, key="run-7")
        renamed = self.home / "renamed.csv"
        (self.home / "raw.csv").rename(renamed)
        again = bindings.capture_file(
            self.g, renamed, scope=self.scope, origin={"instrument": "A"}, key="run-7"
        )
        self.assertTrue(again["reused"])
        self.assertEqual(again["id"], first["id"])
        self.assertEqual(self.g[first["id"]]["text"], "raw.csv")
        for change, field in (
            ({"data": "4"}, "sha256"),
            ({"origin": {"instrument": "B"}}, "origin"),
            ({"origin": None}, "origin"),
            ({"scope": self.other}, "scope"),
        ):
            options = {"origin": {"instrument": "A"}, "key": "run-7", "data": "3"} | change
            with self.subTest(field=field), self.assertRaises(DiagnosticError) as caught:
                self.capture("renamed.csv", **options)
            self.assertEqual(caught.exception.code, "key_conflict")
            self.assertIn(field, caught.exception.diagnostics["differs"])
        for bad in ("", 3):
            with self.subTest(key=bad), self.assertRaises(Error):
                self.capture(key=bad)
        self.g.retract(first["id"], reason="Wrong batch")
        with self.assertRaises(DiagnosticError) as caught:
            self.capture("renamed.csv", origin={"instrument": "A"}, key="run-7")
        self.assertEqual(caught.exception.code, "binding_withdrawn")

    def test_relabel_cannot_evade_a_scoped_withdrawal(self):
        f = self.capture()["id"]
        artifact = self.g[f]["artifact"]
        elsewhere = self.g.file_result(artifact=artifact, text="Other study", scope=self.other)
        change = self.g.retract(f, reason="Not the reading we needed")
        relabel = self.g.file_result(artifact=artifact, text="New name", scope=self.scope)
        state = self.g.status(relabel)
        self.assertEqual(state["status"], "unavailable")
        self.assertIn(change, state["issue"])
        self.assertEqual(self.status(elsewhere), "available")
        g = bindings.reinterpret(self.g, f, scope=self.scope, reason="Reviewed the calibration")
        self.assertEqual(self.status(g), "available")
        self.assertEqual(self.g[g]["acknowledges"], [change])
        self.assertEqual(self.g[g]["reinterprets"], f)
        self.assertIn(g, self.g.impact(f)["records"])
        self.assertIn(change, self.g.trace(g)["records"])
        reason = "Reviewed the calibration"
        self.assertEqual(bindings.reinterpret(self.g, f, scope=self.scope, reason=reason), g)
        with self.assertRaises(DiagnosticError) as caught:
            bindings.reinterpret(self.g, f, scope=self.scope, reason="A second opinion")
        self.assertEqual(caught.exception.code, "interpretation_exists")
        self.assertEqual(caught.exception.diagnostics["current"], [g])
        with self.assertRaises(DiagnosticError):
            bindings.reinterpret(self.g, elsewhere, scope=self.other, reason="Same scope")
        with self.assertRaises(Error):
            bindings.reinterpret(self.g, f, scope=self.scope, reason=" ")
        # A later withdrawal that the reinterpretation never saw blocks it too.
        self.g.retract(elsewhere, reason="Second batch was mislabelled")
        self.assertEqual(self.status(g), "available")
        late = self.g.file_result(artifact=artifact, text="Late", scope=self.other)
        self.assertEqual(self.status(late), "unavailable")
        replacement = self.g.file_result(artifact=artifact, text="Successor", scope={"batch": "x"})
        self.g.retract(replacement, reason="Superseded", replacement=None)
        self.assertEqual(self.status(g), "available")

    def test_explicit_replacement_is_not_blocked(self):
        f = self.capture()["id"]
        artifact = self.g[f]["artifact"]
        successor = self.g.file_result(artifact=artifact, text="Corrected label", scope=self.scope)
        self.g.retract(f, reason="Corrected label", replacement=successor)
        self.assertEqual(self.status(successor), "available")
        third = self.g.file_result(artifact=artifact, text="Unrelated relabel", scope=self.scope)
        self.assertEqual(self.status(third), "unavailable")

    def test_discredit_reaches_every_interpretation_including_later_ones(self):
        captured = self.capture(key="k")
        f = captured["id"]
        g = bindings.reinterpret(self.g, f, scope=self.other, reason="Also a second-batch control")
        twin = self.capture("twin", origin="independent acquisition")["id"]
        snapshot = View(self.g.store).snapshot
        self.g.note("Unrelated note")
        with self.assertRaises(Error) as caught:
            bindings.discredit(self.g, f, reason="Wrong", snapshot=snapshot)
        self.assertEqual(caught.exception.code, "snapshot_mismatch")
        decision = bindings.discredit(
            self.g, g, reason="Sensor fault", snapshot=View(self.g.store).snapshot
        )
        for key in (f, g):
            self.assertEqual(self.status(key), "unavailable")
            self.assertIn(decision, self.g.status(key)["issue"])
        later = self.g.file_result(artifact=captured["artifact"], text="Later", scope={"x": "y"})
        self.assertEqual(self.status(later), "unavailable")
        self.assertEqual(self.status(twin), "available")
        for call in (
            lambda: bindings.reinterpret(self.g, f, scope={"z": "z"}, reason="Try again"),
            lambda: self.capture(key="k"),
        ):
            with self.assertRaises(DiagnosticError) as caught:
                call()
            self.assertEqual(caught.exception.code, "occurrence_discredited")
        self.assertEqual(bindings.historic_bytes(self.g, later), b"3")
        info = bindings.provenance(self.g, later)
        self.assertEqual([d["id"] for d in info["discredits"]], [decision])
        self.assertEqual(info["status"], "unavailable")
        self.assertTrue(info["bytes"]["verified"])
        self.assertEqual({i["id"] for i in info["interpretations"]}, {f, g, later})
        json.dumps(info)

    def test_import_provenance_reports_origin_and_bytes(self):
        captured = self.capture(origin={"url": "https://example.org/data"}, key="d1", text="Data")
        info = bindings.provenance(self.g, captured["id"])
        self.assertEqual(info["declared_origin"], {"url": "https://example.org/data"})
        self.assertEqual(info["key"], "d1")
        self.assertEqual(info["occurrence"]["origin"], "imported")
        self.assertIsNone(info["workflow"])
        self.assertIsNone(info["original_producer"])
        self.assertEqual(info["bytes"]["size"], 1)
        pinned = bindings.provenance(View(self.g.store), captured["id"])
        self.assertEqual(pinned["snapshot"], info["snapshot"])
        (self.g.store.path / "blobs" / captured["sha256"]).unlink()
        info = bindings.provenance(self.g, captured["id"])
        self.assertFalse(info["bytes"]["present"] or info["bytes"]["verified"])
        self.assertEqual(info["status"], "unavailable")
        with self.assertRaises(Error):
            bindings.provenance(self.g, self.g[captured["id"]]["artifact"])


class WorkflowBindingTest(Base):
    def test_typed_and_byte_only_inputs_differ_on_withdrawal_not_on_discredit(self):
        file = self.capture()["id"]
        artifact = self.g[file]["artifact"]
        typed_plan = self.plan([self.stage(file)])
        raw_plan = self.plan([self.stage(artifact)])
        kinds = {
            p.id: bindings.preview(p)["stages"][0]["inputs"][0]["kind"]
            for p in (typed_plan, raw_plan)
        }
        self.assertEqual(kinds, {typed_plan.id: "file", raw_plan.id: "bytes"})
        raw_run = bindings.launch(raw_plan, "raw")
        output = bindings.run_file(self.g, raw_run, "add", "out.json", scope=self.scope)
        self.g.retract(file, reason="Withdraw this interpretation")
        info = bindings.preview(typed_plan)
        self.assertFalse(info["launchable"])
        self.assertIn("input_unavailable", [b["code"] for b in info["blockers"]])
        before = self.g.store.ids()
        with self.assertRaises(DiagnosticError) as caught:
            bindings.launch(typed_plan, "typed")
        self.assertEqual(caught.exception.code, "plan_unavailable")
        self.assertEqual(self.g.store.ids(), before)
        self.assertTrue(bindings.preview(raw_plan)["launchable"])
        self.assertEqual(self.status(output), "available")
        other = self.capture("copy", origin="second import")["id"]
        decision = bindings.discredit(self.g, other, reason="Unrelated acquisition")
        self.assertEqual(self.status(output), "available")
        decision = bindings.discredit(self.g, file, reason="The source was corrupted")
        self.assertFalse(bindings.preview(raw_plan)["launchable"])
        self.assertEqual(self.status(raw_plan.id), "unavailable")
        self.assertEqual(self.status(output), "unavailable")
        self.assertEqual(bindings.provenance(self.g, output)["upstream_discredits"], [decision])
        # Future use: a new plan cannot stage the occurrence, typed or byte-only.
        with self.assertRaises(DiagnosticError):
            bindings.reinterpret(self.g, file, scope={"batch": "third"}, reason="Use it again")
        relabel = self.g.file_result(artifact=artifact, text="Relabel", scope={"batch": "third"})
        with self.assertRaises(Error):
            self.plan([self.stage(relabel, node="again")])
        fresh_raw = self.plan([self.stage(artifact, node="again")])
        with self.assertRaises(DiagnosticError) as caught:
            bindings.launch(fresh_raw, "again")
        self.assertEqual(caught.exception.code, "plan_unavailable")

    def test_run_outputs_keep_their_original_producer(self):
        file = self.capture()["id"]
        plan = self.plan([self.stage(file)])
        cold, warm = bindings.launch(plan, "cold"), bindings.launch(plan, "warm")
        fresh_plan = plan.configure(policy=Policy())
        fresh = bindings.launch(fresh_plan, "fresh")
        keys = {
            name: bindings.run_file(self.g, run, "add", "out.json", scope=self.scope)
            for name, run in (("cold", cold), ("warm", warm), ("fresh", fresh))
        }
        self.assertEqual(
            bindings.run_file(self.g, cold, "add", "out.json", scope=self.scope), keys["cold"]
        )
        info = {name: bindings.provenance(self.g, key) for name, key in keys.items()}
        json.dumps(info)
        self.assertEqual(info["cold"]["workflow"]["reuse"], "fresh")
        self.assertEqual(info["warm"]["workflow"]["reuse"], "cached")
        self.assertIsNone(info["warm"]["workflow"]["elapsed_ns"])
        self.assertEqual(info["warm"]["workflow"]["name"], "warm")
        self.assertEqual(info["warm"]["workflow"]["plan"], plan.id)
        self.assertEqual(info["warm"]["occurrence"]["id"], info["cold"]["occurrence"]["id"])
        for name in ("cold", "warm"):
            reading = self.g.measure(keys[name], metric="total", pointer="/total", unit="K")
            source = selection.legend(View(self.g.store), reading)["source"]
            self.assertEqual(source["occurrence"], info["cold"]["occurrence"]["id"])
            self.assertEqual(source["execution"], info["cold"]["workflow"]["execution"])
        selected = {name: item["selection"]["artifact"] for name, item in info.items()}
        self.assertNotEqual(selected["warm"], selected["cold"])
        self.assertEqual(
            info["warm"]["original_producer"]["execution"], info["cold"]["workflow"]["execution"]
        )
        self.assertEqual(info["warm"]["original_producer"]["name"], "cold")
        self.assertNotEqual(info["fresh"]["occurrence"]["id"], info["cold"]["occurrence"]["id"])
        self.assertEqual(info["fresh"]["bytes"]["sha256"], info["cold"]["bytes"]["sha256"])
        self.assertEqual(self.g[keys["warm"]]["producer"], info["cold"]["workflow"]["execution"])
        bindings.discredit(self.g, keys["cold"], reason="The worker host was faulty")
        self.assertEqual(self.status(keys["warm"]), "unavailable")
        self.assertEqual(self.status(keys["fresh"]), "available")
        before = self.g.store.ids()
        with self.assertRaises(DiagnosticError) as caught:
            bindings.run_file(self.g, warm, "add", "out.json", scope=self.other)
        self.assertEqual(caught.exception.code, "occurrence_discredited")
        self.assertEqual(self.g.store.ids(), before)
        with self.assertRaises(Error):
            bindings.run_file(self.g, cold, "add", "missing.json", scope=self.scope)

    def test_preview_lists_limits_and_refuses_drift_before_submission(self):
        plan = self.plan([self.stage(self.capture()["id"])], jobs=1, stage_seconds=30)
        info = bindings.preview(plan)
        self.assertTrue(info["launchable"])
        self.assertEqual(info["limits"]["jobs"], 1)
        self.assertEqual(info["limits"]["stage_seconds"], 30)
        stage = info["stages"][0]
        self.assertEqual(stage["reuse"], "content")
        self.assertTrue(stage["executable"]["digest_matches"])
        self.assertEqual({s["path"] for s in stage["sources"]}, {"add.py"})
        self.assertEqual(info["history"], [])
        before = self.g.store.ids()
        with patch.object(bindings.capture, "_executable", return_value=(sys.executable, "0" * 64)):
            self.assertFalse(bindings.preview(plan)["launchable"])
            with self.assertRaises(DiagnosticError) as caught:
                bindings.launch(plan, "drift")
        self.assertEqual(caught.exception.code, "experiment_drift")
        self.assertEqual(caught.exception.diagnostics["submissions"], [])
        self.assertEqual(self.g.store.ids(), before)

    def test_effects_follow_original_cache_producer_and_byte_only_occurrences(self):
        p = client.open(self.g.store.root, study="bench")
        a, b = self.capture("a"), self.capture("b")
        cold = self.plan([self.stage(a["artifact"])])
        warm = self.plan([self.stage(b["id"])])
        p.launch(cold.id, "cold")
        reused = p.launch(warm.id, "warm")
        output = reused.file("add", "out.json")
        self.assertTrue(reused.launch.nodes.add.cached)
        pin = p.snapshot()
        withdraw = p.preview_change(client.Retraction(a["id"], "labels"), snapshot=pin)
        self.assertEqual(withdraw.stage_effects, [])
        change = client.Discredit(a["id"], "instrument")
        preview = p.preview_change(change, snapshot=pin)
        entries = {item.plan: item for item in preview.stage_effects}
        self.assertTrue(entries[cold.id].plan_blocked)
        self.assertFalse(entries[warm.id].plan_blocked)
        node = entries[warm.id].stages.add
        self.assertEqual(node.execution, reused.launch.nodes.add.execution)
        self.assertEqual(node.effect, "direct")
        self.assertEqual(node.inputs[0].via, "producer")
        self.assertEqual(node.inputs[0].source, a["artifact"])
        self.assertIn(output.id, preview.newly_blocked_interpretations)
        self.assertNotIn(warm.id, preview.lost_objects)

    def test_launch_contract_for_fresh_cached_and_recovered_work(self):
        plan = self.plan([self.stage(self.capture()["id"])])

        def launch(name):
            request = {
                "schema": client.SCHEMA,
                "operation": "launch",
                "args": {"root": plan.id, "name": name},
            }
            proc = cli_process(
                self.g.store.root, "--json", "--study", "bench", "api", body=json.dumps(request)
            )
            self.assertEqual(proc.returncode, 0, proc.stdout)
            return json.loads(proc.stdout)["result"]

        cold, warm, resumed = launch("cold"), launch("warm"), launch("cold")
        self.assertGreater(cold["fresh_timings_ns"]["add"], 0)
        self.assertNotEqual(cold["submission"], warm["submission"])
        self.assertEqual(cold["submission"], resumed["submission"])
        self.assertTrue(warm["cached"])
        self.assertFalse(warm["recovered"])
        self.assertTrue(resumed["recovered"])
        self.assertFalse(resumed["cached"])
        for run in (warm, resumed):
            self.assertEqual(run["fresh_timings_ns"], {})
            self.assertIsNone(run["nodes"]["add"]["elapsed_ns"])
            self.assertEqual(
                run["nodes"]["add"]["original_producer"]["submission"], cold["submission"]
            )
        self.assertEqual(len(View(self.g.store).by_kind["execution"]), 1)

    def test_lost_launch_response_keeps_identity_without_repeating_work(self):
        plan = self.plan([self.stage(self.capture()["id"])])
        p = client.open(self.g.store.root, study=self.g.study)
        request = {
            "schema": client.SCHEMA,
            "operation": "launch",
            "args": {"root": plan.id, "name": "submitted"},
        }
        wire = protocol._wire

        def convert(value):
            if isinstance(value, client.Run):
                raise TypeError("conversion")
            return wire(value)

        with patch.object(protocol, "_wire", side_effect=convert):
            reply = p.request(request)
        self.assertEqual(reply.causes[0].code, "unknown_outcome")
        self.assertEqual(reply.result.submission, plan.history()[0]["submission"])
        self.assertEqual([reply.result.id], plan.history()[0]["runs"])
        self.assertEqual(len(View(self.g.store).by_kind["execution"]), 1)

    def test_unreadable_launch_receipt_preserves_error_and_identity(self):
        plan = self.plan([self.stage(self.capture()["id"])])
        p = client.open(self.g.store.root, study=self.g.study)
        run = dispatch.Submission.run
        for code, status in (("io_error", 1), ("corrupt", 5)):
            with self.subTest(code=code):
                completed = []

                def lose_receipt(submission, *args, code=code, completed=completed, **kwargs):
                    completed.append(run(submission, *args, **kwargs)["id"])
                    raise Error(code, "Cannot read the completed run")

                with patch.object(dispatch.Submission, "run", lose_receipt):
                    reply = p.request({
                        "schema": client.SCHEMA,
                        "operation": "launch",
                        "args": {"root": plan.id, "name": code},
                    })
                self.assertEqual(len(completed), 1)
                self.assertEqual((reply.exit_code, reply.causes[0].code), (status, code))
                self.assertEqual(reply.result.outcome, "unknown_outcome")
                self.assertEqual(reply.result.runs, completed)
                saved = self.g.store.get(completed[0])
                self.assertEqual(reply.result.submission, saved["submission"])

    def test_published_run_keeps_identity_when_report_inspection_fails(self):
        plan = self.plan([self.stage(self.capture()["id"])])
        p = client.open(self.g.store.root, study=self.g.study)
        with patch.object(bindings, "_launch_receipt", side_effect=Error("corrupt", "receipt")):
            reply = p.request({
                "schema": client.SCHEMA,
                "operation": "launch",
                "args": {"root": plan.id, "name": "published"},
            })
        (saved,) = plan.history()
        self.assertEqual((reply.exit_code, reply.causes[0].code), (5, "corrupt"))
        self.assertEqual(reply.result.outcome, "published")
        self.assertEqual(reply.result.submission, saved["submission"])
        self.assertEqual([reply.result.id], saved["runs"])
        self.assertEqual(len(View(self.g.store).by_kind["execution"]), 1)

    def test_inspection_failure_cannot_mask_a_lost_manager_response(self):
        plan = self.plan([self.stage(self.capture()["id"])])
        p = client.open(self.g.store.root, study=self.g.study)
        with (
            patch.object(dispatch.Submission, "run", side_effect=Error("manager_failed", "lost")) as run,
            patch.object(bindings, "_diagnostics", side_effect=Error("io_error", "unreadable")),
        ):
            reply = p.request({
                "schema": client.SCHEMA,
                "operation": "launch",
                "args": {"root": plan.id, "name": "lost"},
            })
        run.assert_called_once()
        self.assertEqual(reply.causes[0].code, "manager_failed")
        self.assertEqual(reply.causes[0].diagnostics.inspection_error, "unreadable")
        self.assertEqual(reply.result.outcome, "unknown_outcome")
        self.assertEqual(reply.result.plan, plan.id)

    def test_unknown_launch_outcome_is_not_retried(self):
        plan = self.plan([self.stage(self.capture()["id"])])
        p = client.open(self.g.store.root, study=self.g.study)
        request = {
            "schema": client.SCHEMA,
            "operation": "launch",
            "args": {"root": plan.id, "name": "lost"},
        }
        with patch.object(
            dispatch.Submission, "run", side_effect=Error("manager_failed", "lost")
        ) as launch:
            reply = p.request(request)
        launch.assert_called_once()
        self.assertEqual(reply.causes[0].code, "unknown_outcome")
        self.assertEqual(reply.result.outcome, "unknown_outcome")
        self.assertEqual(reply.result.submission, plan.history()[0]["submission"])

    def test_manager_log_reads_only_the_regular_file_tail(self):
        log = self.home / "manager.log"
        with log.open("wb") as out:
            out.seek(100 << 20)
            out.write(b"\nlast line")
        with patch.object(os, "pread", wraps=os.pread) as read:
            excerpt = bindings._log_tail(log)
        self.assertEqual(read.call_args.args[1], bindings.LOG_LIMIT)
        self.assertEqual(excerpt["bytes"], log.stat().st_size)
        self.assertTrue(excerpt["truncated"])
        self.assertTrue(excerpt["excerpt"].endswith("last line"))
        link = self.home / "link"
        link.symlink_to(log)
        fifo = self.home / "pipe"
        os.mkfifo(fifo)
        for path in (link, fifo, self.home):
            with self.assertRaises(OSError):
                bindings._log_tail(path)

    def test_failed_launch_returns_structured_bounded_diagnostics(self):
        stage = dispatch.Stage(
            "bad",
            {"name": "bad", "argv": [*PYTHON, "fail.py"], "code": ["fail.py"], "outputs": ["x"]},
        )
        plan = self.plan([stage])
        with self.assertRaises(DiagnosticError) as caught:
            bindings.launch(plan, "broken")
        error = caught.exception
        self.assertEqual(error.code, "manager_failed")
        p = client.open(self.g.store.root, study=self.g.study)
        failed = p.request(
            {
                "schema": client.SCHEMA,
                "operation": "launch",
                "args": {"root": plan.id, "name": "another"},
            }
        )
        self.assertEqual((failed.exit_code, failed.causes[0].code), (1, "execution_failed"))
        self.assertEqual(failed.result.outcome, "execution_failed")
        self.assertEqual(failed.result.submission, failed.causes[0].diagnostics.submissions[0].id)
        json.dumps(error.diagnostics)
        [submission] = error.diagnostics["submissions"]
        self.assertTrue(submission["plan"])
        self.assertEqual(submission["runs"], [])
        [step] = submission["nodes"]["bad"]["steps"]
        self.assertEqual(step["status"], "failed")
        self.assertEqual(step["exit_code"], 3)
        stderr = step["stderr"]
        self.assertTrue(stderr["truncated"])
        self.assertLessEqual(len(stderr["excerpt"].encode()), bindings.LOG_LIMIT)
        self.assertIn("line of diagnostic output", stderr["excerpt"])
        view = View(self.g.store)
        with patch.object(view, "blob", side_effect=AssertionError("whole stream read")):
            self.assertEqual(bindings._stream(view, step["execution"], "stderr"), stderr)
        [failure] = submission["failures"]
        self.assertIn("log", failure)
        self.assertIn([failure["id"]], [row["failures"] for row in plan.history()])


class ReproduceTest(Base):
    def setUp(self):
        super().setUp()
        stage = dispatch.Stage(
            "tick",
            {
                "name": "tick",
                "argv": [*PYTHON, "clock.py"],
                "code": ["clock.py"],
                "outputs": ["clock", "fixed"],
            },
        )
        self.plan_ = self.plan([stage])
        self.cold = bindings.launch(self.plan_, "cold")

    @unittest.skipUnless(os.environ.get("PRAXIC_LEAN_TOOLCHAIN"), "needs Lean")
    def test_missing_sibling_explains_blocked_run(self):
        p = client.open(self.home / "lab", study="bench")
        fixed = p.run_file(self.cold, "tick", "fixed", scope=self.scope)
        sibling = p.run_file(self.cold, "tick", "clock", scope=self.scope)
        value = p.select(fixed, fields={"v": client.decimal("", unit="ticks", metric="fixed")})["v"]
        claim = p.state(
            "Seven", f"{client.readout(value)} = 7", scope=self.scope, language="restricted"
        )
        p.prove(claim, "h0", using=[value], toolchain=os.environ["PRAXIC_LEAN_TOOLCHAIN"])
        self.assertTrue(p.review(claim).supported)
        pin = p.snapshot()
        (self.g.store.path / "blobs" / sibling.record.sha256).unlink()
        with self.assertRaises(client.GateError) as caught:
            p.review(claim, snapshot=pin, require_support=True)
        self.assertEqual(caught.exception.exit_code, 5)
        evidence = caught.exception.result.evidence
        self.assertIn("sibling outputs", evidence.requirement)
        self.assertIn("clock", [f.path for f in evidence.files if f.state == "missing"])

    def test_fresh_run_on_a_copy_compares_each_output(self):
        warm = bindings.launch(self.plan_, "warm")
        snapshot = View(self.g.store).snapshot
        before = self.g.store.ids()
        result = bindings.reproduce(
            self.g, warm, self.home / "scratch", snapshot=snapshot, name="repeat"
        )
        json.dumps(result)
        self.assertTrue(result["fresh"])
        self.assertFalse(result["identical"])
        outputs = result["outputs"]["tick"]
        self.assertTrue(outputs["fixed"]["bytes_equal"])
        self.assertFalse(outputs["clock"]["bytes_equal"])
        producer = result["producers"]["tick"]
        self.assertTrue(producer["confirmed"])
        self.assertTrue(producer["original"]["cached"])
        self.assertNotEqual(producer["fresh"]["execution"], producer["original"]["execution"])
        self.assertEqual(self.g.store.ids(), before)
        copy = Science(result["root"])
        self.assertIn(result["run"], copy.store.ids())
        self.assertNotIn(result["run"], before)
        policy = copy.open_experiment(result["plan"]).record["policy"]
        self.assertEqual(policy["reuse"], {"*": {"mode": "fresh"}})
        self.assertEqual(
            parse(copy.store.blob(outputs["fixed"]["fresh"]["sha256"])),
            7,
        )

    def test_refuses_stale_pins_existing_paths_and_reused_names(self):
        snapshot = View(self.g.store).snapshot
        with self.assertRaises(Error) as caught:
            bindings.reproduce(self.g, self.cold, self.home / "a", snapshot="0" * 64, name="x")
        self.assertEqual(caught.exception.code, "snapshot_mismatch")
        self.assertFalse((self.home / "a").exists())
        (self.home / "taken").mkdir()
        with self.assertRaises(Error) as caught:
            bindings.reproduce(self.g, self.cold, self.home / "taken", snapshot=snapshot, name="x")
        self.assertEqual(caught.exception.code, "destination_exists")
        with self.assertRaises(Error):
            bindings.reproduce(
                self.g, self.cold, self.g.store.path / "inside", snapshot=snapshot, name="x"
            )
        with self.assertRaises(DiagnosticError) as caught:
            bindings.reproduce(self.g, self.cold, self.home / "b", snapshot=snapshot, name="cold")
        self.assertEqual(caught.exception.code, "run_conflict")
        self.assertEqual(View(self.g.store).snapshot, snapshot)
        raw = dispatch.prepare(
            self.g.store,
            "bench",
            "unplanned",
            [dispatch.Stage("tick", self.plan_.record["stages"][0]["step"])],
            cwd=self.work,
        ).run()["id"]
        with self.assertRaises(Error) as caught:
            bindings.reproduce(
                self.g, raw, self.home / "c", snapshot=View(self.g.store).snapshot, name="y"
            )
        self.assertEqual(caught.exception.code, "no_saved_plan")


if __name__ == "__main__":
    unittest.main()
