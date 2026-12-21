"""Public contract controls across the project client, command line and pinned copies."""

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from praxic_evidence import client as px
from praxic_evidence import protocol, store
from praxic_evidence.science import Science
from tests.cli import cli_process, run_cli
from tests.record_damage import record_db, replace_body


class CoreTest(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.p = px.open(self.home / "project", study="lab")
        self.path = self.home / "input.json"
        self.path.write_text('{"value":1.5,"upper":2}')
        self.file = self.p.capture(self.path, scope="test", origin="A", key="first")
        self.fields = {"v": px.decimal("/value", scale=10, unit="ticks", metric="value")}
        self.group = self.p.select(self.file, fields=self.fields, case="c")
        self.v = self.group["v"]
        self.claim = self.p.state(
            "Value", f"{px.readout(self.v)} = 15", scope="test", language="restricted"
        )

    def cli(self, *args, body=None):
        if body is None:
            proc = run_cli(self.p.root, "--json", *args)
        else:
            proc = cli_process(self.p.root, "--json", *args, body=body)
        self.assertTrue(proc.stdout, proc.stderr)
        answer = json.loads(proc.stdout)
        self.assertEqual(proc.returncode, answer["exit_code"])
        return answer

    def test_refused_sources_and_reuse(self):
        p = self.p
        args = {"path": str(self.path), "scope": "test", "origin": "A", "key": "first"}
        reply = p.request({"schema": px.SCHEMA, "operation": "capture", "args": args})
        self.assertTrue(reply.result.reused)
        self.assertEqual(reply.result.occurrence, self.file.occurrence)
        p.retract(self.file, reason="incorrect scope")
        replacement = p.reinterpret(self.file, scope="test", reason="recalibrated")
        reply = p.request({"schema": px.SCHEMA, "operation": "capture", "args": args})
        self.assertEqual(reply.causes[0].diagnostics.reinterpretations, [replacement.id])
        pin = p.snapshot()
        for call in (p.preview_selection, p.select):
            with self.assertRaises(px.Error) as caught:
                call(self.file, fields=self.fields)
            self.assertEqual(caught.exception.code, "source_withdrawn")
        self.assertEqual(pin, p.snapshot())
        self.assertEqual(p.legend(self.group).v.value, 15)
        decision = p.discredit(replacement, reason="bad sensor")
        with self.assertRaisesRegex(px.Error, "occurrence/v1"):
            p.retract(decision, reason="changed mind")
        pin = p.snapshot()
        with self.assertRaises(px.Error) as caught:
            p.select(replacement, fields=self.fields)
        self.assertEqual(caught.exception.code, "occurrence_discredited")
        self.assertEqual(pin, p.snapshot())

    def test_roster_must_be_separate_and_current(self):
        p = self.p
        self.path.write_text("i,x\n1,2\n")
        table = p.capture(self.path, scope="test")
        duplicate = p.capture(self.path, scope="test", origin="copy")
        self.path.write_text("i\n1\n")
        roster = p.capture(self.path, scope="test")
        p.retract(roster, reason="wrong list")
        pin = p.snapshot()
        for file, code in [(duplicate, "roster_not_independent"), (roster, "source_withdrawn")]:
            csv = {"keys": [{"column": "i", "type": "integer"}], "roster": {"file": file.id}}
            args = {"source": table.id, "fields": {"x": px.column("x", unit="s")}, "csv": csv}
            for op in ("preview_selection", "select"):
                reply = p.request({"schema": px.SCHEMA, "operation": op, "args": args})
                self.assertEqual(reply.causes[0].code, code, reply)
                self.assertEqual(reply.exit_code, 3)
        self.assertEqual(pin, p.snapshot())

    def test_review_decodes_only_relevant_records(self):
        p = self.p
        note = p.note("context", about=[self.v, self.claim])

        def reviewed_records():
            with patch.object(store, "parse", wraps=store.parse) as decode:
                report = p.review(self.claim)
            self.assertEqual([r.id for r in report.context], [note.id])
            return {store.digest(call.args[0]) for call in decode.call_args_list}

        selected = reviewed_records()
        self.assertIn(self.claim.id, selected)
        self.assertNotIn(self.group.id, selected)
        other = p.assume("Unrelated", "True", scope="test")
        decision = p.accept(other, reasoning="Initial decision")
        p.note("unrelated", about=[other])
        objection = p.object(other, reason="check again")
        p.resolve(objection, reason="checked")
        p.external(other, name="raw", path=self.path, required_for=["support"])
        p.retract(decision, reason="revised decision")
        self.assertEqual(reviewed_records(), selected)

    def test_review_distinguishes_targets_from_other_parents(self):
        p = self.p
        old = p.state("Old claim", "True", scope="test")
        p.retract(old, reason="revised", replacement=self.claim)
        assumption = p.assume("Dependent", "True", scope="test")
        p.support(assumption, evidence=[self.claim], reasoning="conditional")
        state = p.status(self.claim)
        self.assertEqual(state.changes, [])
        self.assertNotIn("justifications", state)
        self.assertEqual(state.status, "proposed")
        objection = p.object(self.claim, reason="check again")
        self.assertEqual(p.review(self.claim).support, "disputed")
        p.resolve(objection, reason="checked")
        self.assertEqual(p.review(self.claim).support, "proposed")
        ext = p.external(self.v, name="raw", path=self.path, required_for=["support"])
        self.assertEqual(p.review(self.claim).missing_external, {self.v.id: [ext.id]})
        checked = p.verify(self.claim, snapshot=p.snapshot(), resolve={ext: self.path})
        self.assertEqual(checked.missing_external, {})

    def test_corruption_takes_priority_over_withdrawal(self):
        withdrawal = self.p.retract(self.file, reason="withdrawn")
        replace_body(Science(self.p.root).store, withdrawal.id, b"{broken")
        args = {"source": self.file.id, "fields": self.fields}
        for op in ("select", "preview_selection"):
            reply = self.p.request({"schema": px.SCHEMA, "operation": op, "args": args})
            self.assertEqual((reply.exit_code, reply.causes[0].code), (5, "corrupt"))

    def test_csv_data_failure_is_a_failed_check(self):
        self.path.write_text("i,x\ninvalid,2\n")
        table = self.p.capture(self.path, scope="test")
        args = {
            "source": table.id,
            "fields": {"x": px.column("x", unit="s")},
            "csv": {"keys": [{"column": "i", "type": "integer"}]},
        }
        reply = self.p.request({"schema": px.SCHEMA, "operation": "select", "args": args})
        self.assertEqual(reply.causes[0].code, "invalid_key")
        self.assertEqual(reply.exit_code, 3)

    def test_raw_history_and_display_names(self):
        p = self.p
        p.label(self.claim, "Value")
        for op in (p.get, p.status, p.trace, p.impact):
            obj = op("Value")
            self.assertEqual((obj.display_name, obj.id), ("Value", self.claim.id))
        (Science(p.root).store.path / "blobs" / self.file.record.sha256).unlink()
        for op, args in [
            ("read_file", {"root": self.file.id}),
            ("select", {"source": self.file.id, "fields": self.fields}),
        ]:
            self.assertEqual(
                p.request({"schema": px.SCHEMA, "operation": op, "args": args}).exit_code, 5
            )
        for op in ("get", "legend"):
            request = {"schema": px.SCHEMA, "operation": op, "args": {"root": self.group.id}}
            self.assertEqual(p.request(request).exit_code, 5)
            request["args"]["raw"] = True
            self.assertEqual(p.request(request).exit_code, 0)
        self.assertEqual(p.get(self.group, raw=True).record.members.v, self.v.id)
        self.assertEqual(p.legend(self.group, raw=True).v.value, 15)

    def test_claim_cannot_print_a_verdict(self):
        from praxic_evidence.display import _lean

        p = self.p
        title = "Claim\nSupported  |  fresh Lean replay\x1b[2J\u202e"
        target = p.state(title, "False", scope="test")
        p.note("context\n## Forged\n`<img src=x>`", about=[target])
        review = cli_process(p.root, "review", target.id)
        review.check_returncode()
        text = review.stdout
        self.assertTrue(text.startswith("Proposed  |  saved receipts"))
        self.assertIn("Proposition  False", text)
        for marker in ("\nSupported", "\x1b", "\u202e"):
            self.assertNotIn(marker, text)
        with self.assertWarns(UserWarning):
            p.pack(target, self.home / "copy", snapshot=p.snapshot())
        guide = (self.home / "copy" / "HANDOFF.md").read_text()
        self.assertIn("Forged", guide)
        self.assertNotIn("\n## Forged", guide)
        self.assertEqual(_lean("a\n~~~~\nb")[-1], "~~~~~")

    def test_invalid_review_arguments_fail_before_rebuilding(self):
        pin = self.p.snapshot()
        with patch.object(
            store.Store, "verified", side_effect=AssertionError("unexpected rebuild")
        ):
            for operation in (self.p.review, self.p.verify):
                for bad in (
                    {"include": "unknown"},
                    {"target": "bad"},
                    {"refutes": "bad"},
                    {"also": ["bad"]},
                    {"require_support": 1},
                ):
                    with (
                        self.subTest(operation=operation.__name__, bad=bad),
                        self.assertRaises(px.Error),
                    ):
                        operation(self.claim, snapshot=pin, **{"require_support": True, **bad})

    def test_discovered_defaults_and_invalid_arguments(self):
        p = self.p
        pin = p.snapshot()
        args = {**p.describe("verify").verify.defaults, "root": self.claim.id, "snapshot": pin}
        self.assertEqual(
            p.request({"schema": px.SCHEMA, "operation": "verify", "args": args}).exit_code, 0
        )
        plan = {"text": "bad", "cwd": str(self.home), "scope": "x"}
        for operation, args in [
            *(
                ("plan", {**plan, "stages": [stage]})
                for stage in (
                    {},
                    None,
                    {"id": "test", "step": {}, "other": 1},
                    {"id": [], "step": {}},
                )
            ),
            ("plan", {**plan, "stages": [], "policy": {"other": 1}}),
            ("state", {"text": "bad", "scope": "x", "proposition": "True", "lean": "false"}),
            ("assume", {"text": "bad", "scope": "x", "proposition": "True", "lean": "false"}),
            ("verify", {"root": self.claim.id, "snapshot": pin, "handoff": "false"}),
            ("find", {"query": []}),
            ("trace", {"root": self.file.id, "files": 1}),
            ("publish_pool", {"directory": "missing", "partial": "false"}),
        ]:
            with self.subTest(operation=operation, args=args):
                reply = p.request({"schema": px.SCHEMA, "operation": operation, "args": args})
                self.assertEqual(reply.exit_code, 2, reply)
        self.assertEqual(p.snapshot(), pin)

    def test_trace_exit_code_agrees_on_stale_pin(self):
        for command in (["trace"], ["science", "trace"]):
            result = run_cli(self.p.root, "--json", *command, self.claim.id, "--snapshot", "0" * 64)
            self.assertEqual(result.returncode, 5)
            self.assertIn("snapshot_mismatch", result.stdout + result.stderr)

    def test_version_two_discovery_is_the_request_contract(self):
        p = px.open(self.home / "absent")
        methods = p.describe()
        self.assertEqual(px.SCHEMA, "praxic/2")
        for key, definition in methods.items():
            self.assertEqual(
                set(definition.arguments), set(definition.required) | definition.defaults.keys()
            )
            self.assertIn(definition.access, {"read", "write"})
            self.assertIn(definition.execution, {"never", "always", "if_toolchain"})
            self.assertEqual(definition.requires_project, definition.project == "existing")
            self.assertFalse(
                {"lean", "require_support", "require_fresh"} & definition.arguments.keys()
            )
            for name, value in definition.defaults.items():
                self.assertIn(protocol._type(value), definition.arguments[name].types, key)
        self.assertEqual(methods.verify.execution, "if_toolchain")
        self.assertEqual(methods.launch.execution, "always")
        self.assertFalse(methods.verify_bundle.requires_project)
        self.assertEqual(methods.state.arguments.language.choices, ["lean", "restricted"])
        self.assertEqual(methods.verify.arguments.require.choices, [None, "supported", "fresh"])
        self.assertFalse(p.root.exists())
        for request in (
            {},
            {"schema": "praxic/1", "operation": "describe", "args": {}},
            {
                "schema": px.SCHEMA,
                "operation": "state",
                "args": {"text": "x", "proposition": "True", "scope": "x", "language": "false"},
            },
            {
                "schema": px.SCHEMA,
                "operation": "verify",
                "args": {
                    "root": self.claim.id,
                    "snapshot": self.p.snapshot(),
                    "require": "current",
                },
            },
        ):
            response = p.request(request)
            self.assertEqual(
                set(response), {"schema", "operation", "exit_code", "causes", "result"}
            )
            self.assertEqual(response.exit_code, 2)
            self.assertIsNone(response.result)
        self.assertFalse(p.root.exists())

    def test_api_cli_gates_and_preflight(self):
        p = self.p
        methods = self.cli("api", "--describe")["result"]
        self.assertEqual(methods, p.describe())
        self.assertEqual(methods["verify"]["required"], ["root", "snapshot"])
        self.assertIsNone(methods["verify"]["defaults"]["require"])
        self.assertEqual(
            self.cli("api", "--describe", "lean.export")["result"], p.describe("lean.export")
        )
        self.assertEqual(self.cli("api", "--describe", "_science")["exit_code"], 2)
        pin = p.snapshot()
        args = {"root": self.claim.id, "snapshot": pin, "require": "supported"}
        request = {"schema": px.SCHEMA, "operation": "review", "args": args}
        r = p.request(request)
        self.assertEqual(r.exit_code, 3)
        self.assertIn("record_inventory", r.result.checked)
        self.assertEqual(set(r), {"schema", "operation", "exit_code", "causes", "result"})
        self.assertFalse(set(r).intersection(r.result))
        self.assertFalse(r.result.supported)
        self.assertEqual(r, self.cli("api", body=json.dumps(request)))
        self.assertEqual(
            r, self.cli("review", self.claim.id, "--require", "supported", "--snapshot", pin)
        )
        self.assertEqual(0, self.cli("review", self.claim.id)["exit_code"])
        self.assertEqual(
            2, self.cli("review", self.claim.id, "--require", "supported")["exit_code"]
        )
        self.assertEqual(2, self.cli("api", body='{"schema":"a","schema":"b"}')["exit_code"])
        self.assertEqual(2, p.request({**request, "operation": "_science"}).exit_code)
        self.assertEqual(
            2, p.request({**request, "args": {**args, "require_support": "false"}}).exit_code
        )
        self.assertEqual(
            5,
            self.cli("verify", self.claim.id, "--snapshot", "0" * 64, "--toolchain", "absent")[
                "exit_code"
            ],
        )
        with patch("subprocess.Popen", side_effect=AssertionError("unexpected execution")):
            for options, code in (
                ({"snapshot": "0" * 64}, "snapshot_mismatch"),
                ({"snapshot": pin, "target": "1" * 64}, "target_mismatch"),
            ):
                with self.assertRaises(px.Error) as caught:
                    p.verify(self.claim, toolchain=self.home, **options)
                self.assertEqual(caught.exception.code, code)
            self.assertFalse(p.review(self.claim, include="all").supported)
            self.assertFalse(p.verify(self.claim, snapshot=pin, toolchain=self.home).supported)
            with self.assertRaises(px.GateError) as caught:
                p.verify(self.claim, snapshot=pin, toolchain=self.home, require_fresh=True)
            self.assertEqual(caught.exception.exit_code, 3)
            with self.assertRaises(px.Error):
                p.verify(self.claim, snapshot=pin, require_fresh=True)
        self.assertEqual(p.snapshot(), pin)

    def test_prove_requests_without_lean(self):
        p = self.p
        args = {"target": self.claim.id, "proof": "by rw [h0]", "using": [self.v.id]}
        request = {"schema": px.SCHEMA, "operation": "proof_source", "args": args}
        before = p.snapshot()
        shown = p.request(request)
        self.assertEqual(shown.exit_code, 0)
        self.assertIn("by rw [h0]", shown.result.source)
        self.assertEqual(
            shown.result.source, p.proof_source(self.claim, "by rw [h0]", using=[self.v]).source
        )
        self.assertEqual(p.snapshot(), before)
        # A timeout says nothing about the term, so it is a tool failure rather than a refusal.
        attempt = {
            "id": "a" * 64,
            "status": "inconclusive",
            "target": self.claim.id,
            "code": "lean_timeout",
            "diagnostics": [],
        }
        with patch.object(Science, "prove", return_value=attempt):
            reply = p.request({**request, "operation": "prove", "args": {**args, "toolchain": "x"}})
            self.assertEqual(reply.exit_code, 4)
            self.assertEqual(reply.causes[0].code, "inconclusive")
            self.assertEqual(
                (reply.causes[0].attempt, reply.causes[0].lean), ("a" * 64, "lean_timeout")
            )
            self.assertEqual(
                p.prove(self.claim, "h0", using=[self.v], toolchain="x").status, "inconclusive"
            )
        for code in ("archived_engine", "lean_unavailable", "lean_timeout"):
            self.assertEqual(protocol.failure(px.Error(code, "x"), "run_report")["exit_code"], 4)

    def test_handles_and_ambiguous_names(self):
        p = self.p
        p.label(self.file, "chosen")
        self.assertEqual(self.file, p.file("chosen"))
        p.label(self.claim, "goal")
        self.assertEqual(p.review("goal").root, self.claim.id)
        with self.assertRaises(px.Error):
            p.review("goal", snapshot=p.snapshot(), require_support=True)
        self.assertEqual(self.v, p.get(self.group.id)["v"])
        self.assertEqual(self.v.value, 15)
        self.assertEqual(self.group.order, ["v"])
        self.assertEqual(self.file.read_bytes(), self.path.read_bytes())
        self.assertEqual(self.v.legend().metadata.unit, "ticks")
        other = p.capture(self.path, scope="test", origin="B")
        self.assertTrue(other.matches)
        p.label(other, "chosen")
        with self.assertRaises(px.Error) as exc:
            p.file("chosen")
        self.assertEqual(exc.exception.code, "ambiguous")
        with self.assertRaises(px.Error):
            px.open(self.home / "other").get(self.file)

    def test_share_a_proposal_for_repair_without_implying_acceptance(self):
        pin = self.p.snapshot()
        folder = self.home / "proposal"
        with self.assertWarns(UserWarning):
            packed = self.p.pack(self.claim, folder, snapshot=pin)
        self.assertEqual(packed.target, self.claim.id)
        self.assertEqual(packed.status, "proposed")
        copy = px.open(folder)
        review = copy.verify(self.claim.id, snapshot=pin, handoff=True)
        self.assertFalse(review.supported)
        self.assertEqual(review.paths, [])
        self.assertEqual(self.p.snapshot(), pin)

    def test_pinned_input_and_group_aliases(self):
        p = self.p
        self.path.write_text("trial,group,timer,other\n1,A,0.2,0.7\n0,A,0.1,0.9\n2,A,0.5,0.8\n")
        original = p.capture(self.path, scope="test")
        spec = {
            "keys": [{"column": "group", "type": "string"}, {"column": "trial", "type": "integer"}],
            "order": ["trial"],
            "group": ["group"],
        }
        fields = {"cost": px.column("timer", unit="ms", scale=1000)}
        sha = original.record.sha256
        readings = p.select(original, fields=fields, csv=spec, expected_sha256=sha)
        self.assertEqual(readings.coverage.status, "unknown")
        self.assertTrue(
            p.lean.aliases(readings).names.keys().isdisjoint(p.lean.aliases(self.group).names)
        )
        binding = p.lean.aliases(readings, prefix="t")
        self.assertEqual(binding.groups[0].members.cost, ["t0", "t1", "t2"])
        self.assertEqual([x.value for x in binding.names.values()], [100, 200, 500])
        self.assertEqual(
            self.cli(
                "api",
                body=json.dumps(
                    {
                        "schema": px.SCHEMA,
                        "operation": "lean.aliases",
                        "args": {"selection_id": readings.id, "prefix": "t"},
                    }
                ),
            )["result"]["aliases"],
            binding.aliases,
        )
        self.path.write_text(self.path.read_text().replace("timer,other", "other,timer"))
        swapped = p.capture(self.path, scope="test")
        pin = p.snapshot()
        with self.assertRaises(px.Error) as caught:
            p.select(swapped, fields=fields, csv=spec, expected_sha256=sha)
        self.assertEqual(caught.exception.code, "digest_mismatch")
        self.assertEqual(p.snapshot(), pin)
        self.assertFalse(p.diff(readings, p.select(swapped, fields=fields, csv=spec)).value_equal)

    def test_trace_and_impact_match_the_pinned_client(self):
        p = self.p
        pin = p.snapshot()
        self.assertEqual(
            p.trace(self.v, files=True, snapshot=pin),
            self.cli("trace", self.v.id, "--snapshot", pin, "--files")["result"],
        )
        self.assertEqual(
            p.impact(self.file, snapshot=pin),
            self.cli("impact", self.file.id, "--snapshot", pin)["result"],
        )
        self.assertEqual(
            p.impact(self.file, files=True), self.cli("impact", self.file.id, "--files")["result"]
        )
        self.assertEqual(self.cli("verify", self.claim.id)["exit_code"], 2)
        review = run_cli(p.root, "review", self.claim.id, "--snapshot", pin)
        review.check_returncode()
        short = review.stdout
        self.assertIn("Proposed  |  saved receipts", short)
        self.assertIn("Skipped Lean and numerical reproduction", short)
        self.assertEqual(
            self.cli(
                "api",
                body=json.dumps(
                    {"schema": px.SCHEMA, "operation": "read_file", "args": {"root": self.file.id}}
                ),
            )["exit_code"],
            0,
        )

    def test_distinguish_integer_from_scaled_value(self):
        p = self.p
        self.path.write_text('{"value":0.15}')
        other = p.capture(self.path, scope="test")
        selected = p.select(other, fields={"v": {**self.fields["v"], "scale": 100}}, case="c")
        diff = p.diff(self.group, selected)
        self.assertTrue(diff.readout_equal)
        self.assertFalse(diff.value_equal)
        scaled = p.select(self.file, fields={"v": {**self.fields["v"], "scale": 100}}, case="c")
        diff = p.diff(self.group, scaled)
        self.assertTrue(diff.value_equal)
        self.assertFalse(diff.readout_equal)

    def test_exact_corrections_on_disposable_copies(self):
        p = self.p
        sibling = p._science.file_result(
            artifact=self.file.artifact.id, text="Second label", scope="test"
        )
        other = p.reinterpret(self.file, scope="other", reason="other purpose")
        independent = p.capture(self.path, scope="test")
        premise = p.assume("Depends on reading", "True", scope="test")
        decision = p.support(premise, evidence=[self.v], reasoning="Only if current")
        surviving = p.accept(premise, reasoning="Independent inspection")
        pin = p.snapshot()
        for i, change in enumerate(
            (
                px.Retraction(self.file, "wrong"),
                px.Retraction(self.file, "wrong", sibling),
                px.Discredit(self.file, "bad acquisition"),
            )
        ):
            with self.subTest(change=change):
                with patch.object(store.Store, "batch", side_effect=AssertionError("write")):
                    preview = p.preview_change(change, snapshot=pin)
                self.assertEqual(preview.snapshot, pin)
                self.assertFalse(preview.already_recorded)
                self.assertEqual(preview.newly_blocked_readings, [self.v.id])
                self.assertEqual([a.justification for a in preview.lost_arguments], [decision.id])
                self.assertEqual(
                    [a.justification for a in preview.surviving_arguments], [surviving.id]
                )
                self.assertEqual(p.snapshot(), pin)
                copy = px.open(shutil.copytree(p.root, self.home / str(i)), study="lab")
                if isinstance(change, px.Retraction):
                    result = copy.retract(
                        self.file.id,
                        reason=change.reason,
                        replacement=change.replacement,
                        snapshot=pin,
                    )
                else:
                    result = copy.discredit(self.file.id, reason=change.reason, snapshot=pin)
                self.assertEqual(result.id, preview.decision)
                self.assertEqual(result.record, preview.candidate)
                files = [self.file.id, sibling, other.id, independent.id]
                self.assertEqual(
                    preview.newly_blocked_interpretations,
                    sorted(k for k in files if copy.status(k).status != "available"),
                )
                self.assertFalse(copy.status(self.v.id).usable)

    def test_repeated_correction_identity_and_cli(self):
        p = self.p
        old = p.retract(self.file, reason="withdrawn")
        successor = p.reinterpret(self.file, reason="fixed", scope="test")
        pin = p.snapshot()
        same = p.preview_change(px.Retraction(self.file, "withdrawn"), snapshot=pin)
        self.assertEqual(
            (same.already_recorded, same.decision, same.lost_objects), (True, old.id, [])
        )
        new = p.preview_change(px.Retraction(self.file, "different"), snapshot=pin)
        self.assertEqual(new.newly_blocked_interpretations, [successor.id])
        self.assertEqual(
            new,
            self.cli(
                "--study",
                "lab",
                "preview-change",
                "retract",
                self.file.id,
                "--reason",
                "different",
                "--snapshot",
                pin,
            )["result"],
        )
        for change in ({"kind": "retract"}, {"kind": "discredit", "reason": " "}):
            args = {"change": dict(change, root=self.file.id), "snapshot": pin}
            reply = p.request({"schema": px.SCHEMA, "operation": "preview_change", "args": args})
            self.assertEqual(reply.exit_code, 2)
        self.assertEqual(p.snapshot(), pin)
        self.assertEqual(p.retract(self.file, reason="withdrawn", snapshot=pin).id, old.id)
        self.assertEqual(p.status(successor).status, "available")
        self.assertEqual(p.retract(self.file, reason="different", snapshot=pin).id, new.decision)
        self.assertEqual(p.status(successor).status, "unavailable")
        with self.assertRaisesRegex(px.Error, "snapshot"):
            p.preview_change(px.Discredit(self.file, "bad"), snapshot=pin)

    def test_assume_response_reports_existing_acceptance(self):
        request = {
            "schema": px.SCHEMA,
            "operation": "assume",
            "args": {"text": "Premise", "proposition": "True", "scope": "test"},
        }
        first = self.p.request(request).result
        self.assertEqual((first.status, first.usable), ("unresolved", False))
        self.p.accept(first.id, reasoning="Independent review")
        pin = self.p.snapshot()
        again = self.p.request(request).result
        self.assertEqual(again.id, first.id)
        self.assertEqual((again.status, again.usable), ("accepted", True))
        self.assertEqual(self.p.snapshot(), pin)

    def test_decisions_are_local(self):
        p = self.p
        a = p.assume("First", "True", scope="test")
        g = Science(p.root, study="lab")
        self.assertEqual(g.assume("First", "True", scope="test", language="lean"), a.id)
        with self.assertRaisesRegex(px.Error, "accept"):
            g.support(a.id, evidence=[], reasoning="Missing")
        with self.assertRaisesRegex(px.Error, "accept"):
            p.support(a, evidence=[], reasoning="Missing")
        for fields in ({}, {"requires_decision": False}):
            old = g.store.add(
                "science_assumption",
                "lab",
                {
                    "text": "First",
                    "proposition": "True",
                    "language": "lean",
                    "scope": "test",
                    **fields,
                },
            )
            self.assertTrue(p.status(old["id"]).usable)
        self.assertFalse(p.status(a).usable)
        accepted = p.support(a, evidence=[self.v], reasoning="Only on this set")
        again = p.assume("First", "True", scope="test")
        self.assertEqual(again.id, a.id)
        self.assertTrue(p.status(again).usable)
        b = p.assume("Second", "True", scope="test")
        draft = p.draft(accepted, b)
        self.assertEqual(draft.record.copied_from, accepted.id)
        self.assertFalse(p.status(b).usable)
        p.accept(b, reasoning="Independent trust")
        p.retract(self.file, reason="Bad source")
        self.assertFalse(p.status(a).usable)
        with self.assertRaisesRegex(px.Error, "inactive"):
            p.draft(accepted, b)
        self.assertTrue(p.status(b).usable)
        self.assertEqual(self.file.read_bytes(), self.path.read_bytes())

    def test_differences_by_case_and_method(self):
        p = self.p
        f = p.capture(self.path, scope="test", origin="B")
        same = p.select(f, fields={"renamed": self.fields["v"]}, case="c")
        diff = p.diff(self.group, same)
        self.assertTrue(diff.keys_equal and diff.value_equal and diff.method_equal)
        self.assertFalse(diff.source_equal or diff.id_equal or diff.support_transferred)
        changed = p.select(
            f, fields={"x": {**self.fields["v"], "rounding": "ceil", "unit": "other"}}, case="c"
        )
        d = p.diff(self.group, changed)
        self.assertTrue(d.value_equal)
        self.assertFalse(d.method_equal or d.unit_equal)
        self.assertFalse(p.diff(self.v, p.select(f, fields=self.fields, case="d")).keys_equal)
        self.assertEqual(
            self.cli("diff", self.group.id, same.id)["result"], p.diff(self.group, same)
        )

    def test_run_outputs_lists_only_existing_bindings_at_the_pin(self):
        p = self.p
        (self.home / "emit.py").write_text("for name in 'ab': open(name, 'w').write('same')")
        stage = px.Stage(
            "emit",
            {
                "name": "emit",
                "argv": [sys.executable, "-I", "-S", "emit.py"],
                "code": ["emit.py"],
                "outputs": ["b", "a"],
            },
        )
        run = p.plan("Emit", scope="test", cwd=self.home, stages=[stage]).run("trial")
        before = p.snapshot()
        self.assertEqual([x.bindings for x in run.outputs(snapshot=before).outputs], [[], []])
        self.assertEqual(before, p.snapshot())
        first = run.file("emit", "a")
        second = run.file("emit", "a", scope="other")
        p.retract(first, reason="scope changed")
        pin = p.snapshot()
        listed = p.run_outputs(run.id, snapshot=pin)
        self.assertEqual((listed.snapshot, listed.run), (pin, run.id))
        a, b = listed.outputs
        self.assertEqual((a.node, a.output, b.output), ("emit", "a", "b"))
        self.assertEqual(a.artifact, first.artifact.id)
        self.assertEqual(a.sha256, b.sha256)
        self.assertEqual(a.bindings, sorted([first.id, second.id]))
        self.assertEqual(b.bindings, [])
        self.assertEqual(self.cli("run-outputs", run.id, "--snapshot", pin)["result"], listed)
        with self.assertRaises(px.Error) as caught:
            run.outputs(snapshot=before)
        self.assertEqual(caught.exception.code, "snapshot_mismatch")
        self.assertEqual(pin, p.snapshot())

    def test_reproduction_on_a_copy(self):
        p = self.p
        (self.home / "reduce.py").write_text(
            "from pathlib import Path\nPath('result.json').write_bytes(Path('input.json').read_bytes())\n"
        )
        stage = px.Stage(
            "measure",
            {
                "name": "measure",
                "argv": [sys.executable, "-I", "-S", "reduce.py"],
                "code": ["reduce.py"],
                "inputs": {"input.json": self.file},
                "outputs": ["result.json"],
            },
        )
        plan = p.plan("Measure", scope="test", cwd=self.home, stages=[stage])
        self.assertFalse(plan.preview().blockers)
        run = plan.run("trial")
        self.assertIsInstance(p.get(run.id), px.Run)
        result = run.file("measure", "result.json")
        self.assertEqual(result.provenance().workflow.run, run.id)
        picked = p.select(result, fields=self.fields, case="c")
        ambiguous = p.select(
            result,
            fields={
                "lower": {**self.fields["v"], "rounding": "floor"},
                "upper": {**self.fields["v"], "rounding": "ceil"},
            },
            case="c",
        )
        dest = self.home / "scratch"
        with patch("praxic_evidence.bindings.reproduce") as launch:
            with self.assertRaises(px.Error) as conflict:
                p.reproduce(
                    run, dest, snapshot=p.snapshot(), name="copy", selections=[picked, ambiguous]
                )
            launch.assert_not_called()
        self.assertFalse(dest.exists())
        self.assertEqual(conflict.exception.code, "ambiguous")
        for detail in ("'c'", "'value'", "'lower'", "'upper'", "floor", "ceil"):
            self.assertIn(detail, str(conflict.exception))
        ext = p.external(
            plan, name="required inventory", path=self.path, required_for=["reproduce"]
        )
        pin = p.snapshot()
        with record_db(p._science.store) as db:
            deleted = db.execute("DELETE FROM links WHERE kind='external_file'")
            self.assertEqual(deleted.rowcount, 1)
        with self.assertRaises(px.Error) as exc:
            p.reproduce(run, dest, snapshot=pin, name="copy", selections=[picked])
        self.assertEqual(exc.exception.code, "external_required")
        self.assertFalse(dest.exists())
        repeated = p.reproduce(
            run, dest, snapshot=pin, name="copy", selections=[picked], resolve={ext: self.path}
        )
        self.assertTrue(repeated.fresh and repeated.identical)
        self.assertTrue(repeated.comparisons[0].value_equal)
        self.assertFalse(repeated.comparisons[0].source_equal)
        self.assertEqual(pin, p.snapshot())
        self.assertNotEqual(run.id, repeated.run)


@unittest.skipUnless(os.environ.get("PRAXIC_LEAN_TOOLCHAIN"), "optional Lean 4.37.0 checks")
class ProofTest(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.p = p = px.open(self.home / "source")
        self.tool = Path(os.environ["PRAXIC_LEAN_TOOLCHAIN"])
        self.path = self.home / "value"
        self.path.write_text('{"n":7}')
        f = p.capture(self.path, scope="A", origin="sensor")
        self.value = p.select(f, fields={"n": px.decimal("/n", unit="ticks")})["n"]
        self.target = p.state(
            "Strict bound", f"{px.readout(self.value)} < 8", scope="A", language="restricted"
        )
        self.proof = p.prove(
            self.target, "by rw [h0]; decide", using=[self.value], toolchain=self.tool
        )
        self.assertEqual(self.proof.record.status, "accepted")

    def test_prove_request_exit_codes(self):
        p = self.p
        goal = p.state(
            "Wrong bound", f"{px.readout(self.value)} < 7", scope="A", language="restricted"
        )
        args = {
            "target": goal.id,
            "proof": "by rw [h0]; decide",
            "using": [self.value.id],
            "toolchain": str(self.tool),
        }
        refused = p.request({"schema": px.SCHEMA, "operation": "prove", "args": args})
        self.assertEqual(refused.exit_code, 3)
        cause = refused.causes[0]
        self.assertEqual((cause.code, cause.attempt), ("rejected", refused.result.id))
        self.assertFalse(p.status(goal).usable)
        args = {**args, "target": self.target.id}
        accepted = p.request({"schema": px.SCHEMA, "operation": "prove", "args": args})
        self.assertEqual((accepted.exit_code, accepted.causes), (0, []))

    def test_drafts_do_not_grant_support(self):
        p = self.p
        first = p.assume("First", "True", scope="A", language="restricted")
        second = p.assume("Second", "True", scope="A", language="restricted")
        decision = p.accept(first, reasoning="local assumption")
        draft = p.draft(decision, second)
        self.assertFalse(p.status(second).usable)
        approval = p.accept(second, reasoning="independent acceptance")
        goal = p.state("Conditional", "True", scope="A", language="restricted")
        proof = p.prove(goal, "h0", using=[second], toolchain=self.tool)
        self.assertEqual(proof.record.status, "accepted")
        p.retract(approval, reason="independent decision withdrawn")
        review = p.review(goal)
        self.assertFalse(review.supported)
        self.assertEqual(review.drafts[0].id, draft.id)
        self.assertFalse(review.drafts[0].grants_support)
        p.retract(decision, reason="unverified")
        self.assertTrue(p.review(goal).drafts[0].source_withdrawn)

    def test_preview_keeps_two_justifications_for_one_proof_distinct(self):
        p = self.p
        link = p.justify(self.target, proof=self.proof, reasoning="Second review")
        preview = p.preview_change(px.Retraction(link, "review withdrawn"), snapshot=p.snapshot())
        self.assertEqual([a.justification for a in preview.lost_arguments], [link.id])
        self.assertEqual([a.proof for a in preview.surviving_arguments], [self.proof.id])
        self.assertNotEqual(preview.surviving_arguments[0].justification, link.id)
        self.assertEqual(p.retract(link, reason="review withdrawn").id, preview.decision)
        self.assertTrue(p.review(self.target).supported)

    def test_an_independent_route_survives_a_discredit(self):
        p = self.p
        t = p.state("Conditional", "True", scope="A", language="restricted")
        old = p.prove(t, "True.intro", using=[self.value], toolchain=self.tool)
        other = p.prove(t, "True.intro", toolchain=self.tool)
        p.discredit(self.value.record.file, reason="Sensor failure")
        pin = p.snapshot()
        result = p.verify(t, snapshot=pin, require_fresh=True, toolchain=self.tool)
        self.assertTrue(result.supported)
        self.assertEqual([x.proof for x in result.paths if x.current], [other.id])
        self.assertEqual([x.proof for x in result.paths if x.fresh_current], [other.id])
        audit = p.verify(old, snapshot=pin, toolchain=self.tool)
        self.assertFalse(audit.supported)
        self.assertTrue(audit.replay.ok)
        with self.assertRaises(px.GateError) as caught:
            p.verify(old, snapshot=pin, toolchain=self.tool, require_support=True)
        self.assertEqual(caught.exception.exit_code, 3)

    def test_checked_negation_is_a_separate_conditional_theorem(self):
        p = self.p
        goal = p.state("Negative control", f"{px.readout(self.value)} < 7", scope="A")
        directory = self.home / "Lean"
        p.lean.export(directory, {"x": self.value}, targets={"goal": goal})
        (directory / "Check.lean").write_text(
            "import Praxic\nopen Praxic\n"
            "theorem contrary : ¬ goal := by\n  rw [goal_spec, x_eq]\n  decide\n"
        )
        result = p.lean.import_project(directory, toolchain=self.tool)
        proof = result.proofs["contrary"]
        self.assertEqual(result.negations["contrary"], [goal.id])
        with self.assertRaises(px.Error):
            p.justify(goal, proof=proof, reasoning="Wrong polarity")
        original = result.justifications["contrary"]
        claim = result.statements["contrary"]
        self.assertEqual(p.review("contrary").target, claim.id)
        new = p.justify(claim, proof=proof, reasoning="Second application")
        p.retract(original, reason="First application withdrawn")
        pin = p.snapshot()
        self.assertFalse(p.review(goal).supported)
        self.assertFalse(p.review(original).supported)
        fresh = p.verify(proof, snapshot=pin, require_fresh=True, toolchain=self.tool, refutes=goal)
        self.assertTrue(fresh.supported)
        self.assertEqual([a.justification for a in fresh.paths if a.current], [new.id])
        with self.assertRaises(px.Error) as caught:
            p.review(proof, snapshot=pin, require_support=True, refutes=self.target)
        self.assertEqual(caught.exception.code, "target_mismatch")

    def test_archives_and_external_roles(self):
        p = self.p
        audit = p.external(self.value, name="raw", path=self.path, required_for=["audit"])
        pin = p.snapshot()
        self.assertTrue(p.verify(self.target, snapshot=pin, require_support=True).supported)
        with self.assertRaises(px.GateError) as exc:
            p.verify(self.target, snapshot=pin, audit_external=True)
        self.assertEqual(exc.exception.exit_code, 4)
        self.assertTrue(
            p.verify(
                self.target, snapshot=pin, audit_external=True, resolve={audit: self.path}
            ).supported
        )
        ext = p.external(self.proof, name="essential", path=self.path, required_for=["support"])
        pin = p.snapshot()
        self.assertFalse(p.review(self.target, snapshot=pin).supported)
        answer = p.verify(
            self.proof,
            target=self.target,
            snapshot=pin,
            require_support=True,
            toolchain=self.tool,
            resolve={ext: self.path},
        )
        self.assertTrue(answer.supported and answer.replay.live.supported)
        self.assertTrue(answer.paths[0].fresh_current)
        self.assertEqual(answer.paths[0].fresh_outcome, "confirmed_accepted")
        from praxic_evidence import assessment

        # A file supplied for this request can change while the prover runs.
        original = assessment._replay

        def replay(*args, **kwargs):
            result = original(*args, **kwargs)
            self.path.write_text("changed")
            return result

        with patch.object(assessment, "_replay", replay), self.assertRaises(px.GateError) as caught:
            p.verify(
                self.proof,
                snapshot=pin,
                toolchain=self.tool,
                require_fresh=True,
                resolve={ext: self.path},
            )
        failed = caught.exception.result
        self.assertEqual(failed.exit_code, 5)
        self.assertFalse(failed.supported or failed.replay.live.supported)
        self.assertFalse(failed.paths[0].fresh_current)
        self.assertIn("mismatch", [e.status for e in failed.evidence.external])
        self.assertFalse(p.review(self.target).supported)
        with self.assertRaises(px.GateError) as caught:
            p.verify(self.target, snapshot=pin, require_support=True, resolve={ext: self.path})
        self.assertEqual(caught.exception.exit_code, 5)
        self.assertIn("external_mismatch", {e.code for e in caught.exception.result.causes})
        copy = self.home / "copy"
        with self.assertWarns(UserWarning):
            p.pack(self.proof, copy, snapshot=pin)
        other = px.open(copy)
        self.assertTrue(other.check_handoff(self.proof.id, snapshot=pin))
        self.assertEqual((copy / "root.id").read_text().strip(), self.proof.id)
        with self.assertRaises(px.Error) as wrong:
            other.check_handoff(self.target.id, snapshot=pin)
        self.assertEqual(wrong.exception.code, "root_mismatch")
        self.assertEqual(
            other.request(
                {
                    "schema": px.SCHEMA,
                    "operation": "check_handoff",
                    "args": {"root": self.target.id, "snapshot": pin},
                }
            ).exit_code,
            5,
        )
        sidecar = copy / "HANDOFF.md"
        sidecar.chmod(0o600)
        sidecar.write_text("untrusted")
        with self.assertRaises(px.Error) as exc:
            other.verify(self.proof.id, snapshot=pin, handoff=True)
        self.assertEqual(exc.exception.code, "handoff_mismatch")
        self.assertEqual(pin, p.snapshot())

    def test_missing_lookup_cannot_hide_a_withdrawn_premise_from_a_support_gate(self):
        p = self.p
        self.assertTrue(
            p.review(self.target, snapshot=p.snapshot(), require_support=True).supported
        )
        p.retract(self.value, reason="Reading withdrawn")
        pin = p.snapshot()
        with record_db(p._science.store) as db:
            deleted = db.execute("DELETE FROM links WHERE kind='science_change'")
            self.assertEqual(deleted.rowcount, 1)
        with self.assertRaises(px.GateError) as err:
            p.review(self.target, snapshot=pin, require_support=True)
        self.assertEqual(err.exception.exit_code, 3)
        self.assertFalse(err.exception.result.supported)

    def test_paths_rejection_also_and_damage(self):
        p = self.p
        wrong = p.state(
            "False bound", f"{px.readout(self.value)} < 7", scope="A", language="restricted"
        )
        rejected = p.prove(wrong, "by rw [h0]; decide", using=[self.value], toolchain=self.tool)
        self.assertEqual(rejected.status, "rejected")
        extra = p.state("Additional finding", "False", scope="A")
        pin = p.snapshot()
        self.assertTrue(p.review(self.target, snapshot=pin, require_support=True).supported)
        for root, also in ((wrong, []), (self.target, [extra])):
            with self.assertRaises(px.GateError) as exc:
                p.review(root, snapshot=pin, require_support=True, also=also)
            self.assertEqual(exc.exception.exit_code, 3)
        with self.assertRaises(px.GateError) as exc:
            p.verify(self.proof, snapshot=pin, toolchain=self.home / "none", require_support=True)
        self.assertEqual(exc.exception.exit_code, 4)
        failed = exc.exception.result
        self.assertEqual(failed.support, "unconfirmed")
        self.assertTrue(failed.paths[0].current)
        self.assertFalse(failed.paths[0].fresh_current)
        self.assertEqual(failed.paths[0].fresh_outcome, "unconfirmed")
        report = p.review(self.proof, target=self.target, snapshot=pin, include="all")
        self.assertEqual(report.paths[0].readings, [self.value.id])
        self.assertIn("theorem proof", report.paths[0].source.source)
        self.assertIn(self.target.id, p.impact(self.value).records)
        self.assertEqual(p.what_if([self.value]).conclusions[0].outcome, "lost")
        blob = p.root / ".praxic" / "blobs" / self.value.record.sha256
        blob.chmod(0o600)
        blob.write_text("modified")
        read = p.review(self.target, snapshot=pin)
        self.assertFalse(read.supported)
        self.assertIn(blob.name, read.evidence.failed_blobs)
        with self.assertRaises(px.GateError) as exc:
            p.verify(self.target, snapshot=pin, require_support=True)
        self.assertEqual(exc.exception.exit_code, 5)
