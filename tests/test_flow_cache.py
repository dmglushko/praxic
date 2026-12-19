import os
import tempfile
import unittest
from pathlib import Path

from praxic_evidence import capture, flow_cache
from praxic_evidence.graph import View
from praxic_evidence.store import Error, Store
from tests.record_damage import record_db, remove_record, replace_body

STUDY = "s1"


class FlowCacheTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name))
        self.store.init()
        self.run_id = self.store.add("workflow_run", STUDY, {"run": "r1"})["id"]
        self.clock = 0

    def tearDown(self):
        self.tmp.cleanup()

    def assert_error(self, code, fn, *args):
        with self.assertRaises(Error) as caught:
            fn(*args)
        self.assertEqual(caught.exception.code, code, str(caught.exception))

    def view(self):
        return View(self.store)

    def fields(self, step, study=STUDY, **changes):
        fields = {
            "argv": ["/usr/bin/python3", "model.py"],
            "cwd": "/source",
            "executable": "/usr/bin/python3",
            "executable_target": "/usr/bin/python3.11",
            "executable_digest": "a" * 64,
            "environment": dict(capture.ENVIRONMENT),
            "code": [{"path": "model.py", "blob": self.store.put_blob(b"print(1)")}],
            "inputs": [{"path": "data.csv", "blob": self.store.put_blob(b"1,2")}],
            "conditions": {"seed": 1},
            "timeout_ms": 1000,
            "output_limit": capture.MAX_OUTPUT_BYTES,
            "token": None,
            "nonce": None,
            "retry_of": None,
            "workflow": self.run_id,
            "step": step,
            "outputs": ["result.dat"],
            "cache": "use",
            "cache_name": None,
            "refresh_reason": None,
            "about": [],
            "reason": None,
        }
        fields.update(changes)
        fields["study"] = study
        return fields

    def request(self, step, study=STUDY, **changes):
        fields = self.fields(step, study, **changes)
        del fields["study"]
        return self.store.add("request", study, fields, parents=[self.run_id])

    def produce(self, request, *, status="succeeded", truncated=False, data=b"42"):
        study = request["study"]
        self.clock += 1
        attempt = self.store.add(
            "attempt",
            study,
            {"request": request["id"], "started_ns": self.clock, "nonce": str(self.clock)},
            parents=[request["id"]],
        )
        outputs = {name: self.store.put_blob(data + name.encode()) for name in request["outputs"]}
        execution = {
            "request": request["id"],
            "attempt": attempt["id"],
            "status": status,
            "exit_code": 0 if status == "succeeded" else 1,
            "signal": None,
            "error": None,
            "elapsed_ns": 5,
            "finished_ns": self.clock,
            "outputs": outputs,
        }
        for name in capture.STREAMS:
            execution[name + "_blob"] = self.store.put_blob(name.encode() + data)
            execution[name + "_bytes"] = 4
            execution[name + "_truncated"] = truncated
        execution = self.store.add(
            "execution", study, execution, parents=[request["id"], attempt["id"]]
        )
        artifacts = capture._artifacts(self.store, study, execution, {})
        for name, blob in outputs.items():
            artifacts[name] = self.store.add(
                "artifact",
                study,
                {
                    "origin": "captured",
                    "execution": execution["id"],
                    "stream": "file",
                    "source": name,
                    "blob": blob,
                    "truncated": False,
                    "imported_ns": None,
                },
                parents=[execution["id"]],
            )["id"]
        return execution, artifacts

    def bind(self, request, **kwargs):
        execution, artifacts = self.produce(request, **kwargs)
        binding = flow_cache.publish(self.store, self.view(), request, execution, artifacts)
        return binding, execution, artifacts

    def path(self, sub, name):
        return self.store.path / sub / name

    # Identity ---------------------------------------------------------------

    def test_identity_ignores_non_computational_fields(self):
        a = self.fields("a")
        b = self.fields(
            "b",
            cwd="/elsewhere",
            cache="refresh",
            cache_name="x",
            refresh_reason="r",
            about=["c" * 64],
            reason="why",
            token="t",
            nonce="n",
            inputs=[dict(a["inputs"][0], artifact="d" * 64)],
            code=list(reversed(a["code"])),
        )
        self.assertEqual(flow_cache.identity(a), flow_cache.identity(b))
        self.assertEqual(flow_cache.key(a), flow_cache.key(b))
        for field, value in [
            ("argv", ["/usr/bin/python3", "other.py"]),
            ("executable_digest", "b" * 64),
            ("executable_target", "/usr/bin/python3.12"),
            ("environment", {"LC_ALL": "C"}),
            ("conditions", {"seed": 2}),
            ("inputs", [{"path": "data.csv", "blob": "e" * 64}]),
            ("code", [{"path": "renamed.py", "blob": a["code"][0]["blob"]}]),
            ("outputs", ["other.dat"]),
            ("timeout_ms", 2000),
            ("output_limit", 10),
        ]:
            with self.subTest(field=field):
                self.assertNotEqual(flow_cache.key(a), flow_cache.key({**a, field: value}))
        self.assert_error("invalid_argument", flow_cache.identity, {"argv": []})

    # Content key -----------------------------------------------------------

    def test_content_miss_publish_hit_and_replay(self):
        first = self.request("first")
        self.assertIsNone(flow_cache.lookup(self.view(), self.fields("first")))
        binding, execution, artifacts = self.bind(first)
        self.assertEqual(binding["kind"], "cache_binding")
        self.assertEqual(
            (binding["execution"], binding["artifacts"], binding["supersedes"]),
            (execution["id"], artifacts, None),
        )
        self.assertEqual(set(artifacts), {"stdout", "stderr", "result.dat"})

        second = self.request("second")
        match = flow_cache.lookup(self.view(), second)
        self.assertEqual(
            (match["binding"]["id"], match["drift"], match["artifacts"]),
            (binding["id"], [], artifacts),
        )
        record = flow_cache.hit(self.store, second, match)
        self.assertEqual(
            (record["kind"], record["execution"], record["binding"], record["drift"]),
            ("cache_hit", execution["id"], binding["id"], []),
        )
        self.assertEqual(record["parents"], sorted([binding["id"], second["id"], execution["id"]]))
        self.assertNotIn("elapsed_ns", record)
        self.assertEqual(flow_cache.hit(self.store, second, match)["id"], record["id"])
        # A crash after publish: replaying it on resume returns the same binding.
        again = flow_cache.publish(self.store, self.view(), first, execution, artifacts)
        self.assertEqual(again["id"], binding["id"])
        self.assertEqual(len(self.view().by_kind["cache_binding"]), 1)

    def test_no_false_positive_after_input_or_study_change(self):
        self.bind(self.request("first"))
        changed = self.fields("x", inputs=[{"path": "data.csv", "blob": "f" * 64}])
        self.assertIsNone(flow_cache.lookup(self.view(), changed))
        self.assertIsNone(flow_cache.lookup(self.view(), self.fields("x", study="other")))
        self.assertIsNone(flow_cache.lookup(self.view(), self.fields("x", cache_name="alias")))
        self.assert_error(
            "invalid_argument", flow_cache.lookup, self.view(), self.fields("x", trial={"a": 1})
        )

    # Named bindings ----------------------------------------------------------

    def test_named_hit_discloses_drift(self):
        binding, _, _ = self.bind(self.request("first", cache_name="baseline"))
        changed = self.request(
            "second",
            cache_name="baseline",
            inputs=[{"path": "data.csv", "blob": self.store.put_blob(b"9,9")}],
            conditions={"seed": 3},
        )
        match = flow_cache.lookup(self.view(), changed)
        self.assertEqual(match["binding"]["id"], binding["id"])
        self.assertEqual(match["drift"], ["conditions", "inputs"])
        self.assertEqual(flow_cache.hit(self.store, changed, match)["drift"], match["drift"])
        # The named binding is not a content binding.
        self.assertIsNone(flow_cache.lookup(self.view(), self.fields("third")))
        wrong = self.fields("x", cache_name="baseline", outputs=["other.dat"])
        self.assert_error("cache_incompatible", flow_cache.lookup, self.view(), wrong)

    def test_hit_rejects_forged_match(self):
        binding, _, _ = self.bind(self.request("first", cache_name="n"))
        second = self.request("second", cache_name="n", conditions={"seed": 9})
        match = flow_cache.lookup(self.view(), second)
        self.assert_error(
            "invalid_argument", flow_cache.hit, self.store, second, {**match, "drift": []}
        )
        other = self.request("third")
        self.assert_error("invalid_argument", flow_cache.hit, self.store, other, match)
        forged = {**match, "binding": {**binding, "execution": "0" * 64}}
        self.assert_error("record_mismatch", flow_cache.hit, self.store, second, forged)

    def test_named_hit_needs_the_original_code_and_inputs(self):
        producer = self.request("original", cache_name="saved")
        self.bind(producer)
        current = self.fields("new", cache_name="saved", code=[], inputs=[])
        for field in ("code", "inputs"):
            with self.subTest(field=field):
                sha = producer[field][0]["blob"]
                data = self.store.blob(sha)
                self.path("blobs", sha).unlink()
                self.assert_error("corrupt", flow_cache.lookup, self.view(), current)
                self.store.put_blob(data)
        self.assertEqual(flow_cache.lookup(self.view(), current)["drift"], ["code", "inputs"])

    # Refresh and heads ---------------------------------------------------------

    def test_refresh_supersedes_and_replay_does_not_rebind(self):
        old, old_execution, old_artifacts = self.bind(self.request("a", cache_name="n"))
        refresh = self.request("b", cache_name="n", cache="refresh", refresh_reason="new data")
        new, _, _ = self.bind(refresh)
        self.assertEqual((new["supersedes"], new["reason"]), (old["id"], "new data"))
        self.assertEqual(
            flow_cache.lookup(self.view(), self.fields("c", cache_name="n"))["binding"]["id"],
            new["id"],
        )
        replay = flow_cache.publish(
            self.store, self.view(), self.store.get(old["request"]), old_execution, old_artifacts
        )
        self.assertEqual(replay["id"], old["id"])
        self.assertEqual(
            flow_cache.lookup(self.view(), self.fields("c", cache_name="n"))["binding"]["id"],
            new["id"],
        )

    def test_use_never_supersedes_and_stale_refresh_refused(self):
        self.bind(self.request("a", cache_name="n"))
        late = self.request("b", cache_name="n")
        execution, artifacts = self.produce(late)
        self.assert_error(
            "binding_exists",
            flow_cache.publish,
            self.store,
            self.view(),
            late,
            execution,
            artifacts,
        )
        # A refresh that finished before the current head must not replace it.
        slow = self.request("c", cache_name="n", cache="refresh", refresh_reason="r1")
        slow_result = self.produce(slow)
        self.bind(self.request("d", cache_name="n", cache="refresh", refresh_reason="r2"))
        self.assert_error(
            "stale_producer", flow_cache.publish, self.store, self.view(), slow, *slow_result
        )
        blank = self.request("e", cache_name="n", cache="refresh", refresh_reason=" ")
        self.assert_error(
            "invalid_argument",
            flow_cache.publish,
            self.store,
            self.view(),
            blank,
            *self.produce(blank),
        )
        for mode in ("off", "read_only"):
            request = self.request("f" + mode, cache=mode)
            self.assert_error(
                "invalid_argument",
                flow_cache.publish,
                self.store,
                self.view(),
                request,
                *self.produce(request),
            )

    def test_competing_heads_are_refused(self):
        root, _, _ = self.bind(self.request("a", cache_name="n"))
        for step in ("b", "c"):
            request = self.request(step, cache_name="n", cache="refresh", refresh_reason=step)
            execution, artifacts = self.produce(request)
            fields = {
                "key": flow_cache.key(request),
                "cache_name": "n",
                "request": request["id"],
                "execution": execution["id"],
                "artifacts": artifacts,
                "supersedes": root["id"],
                "reason": step,
            }
            parents = [request["id"], execution["id"], root["id"], *artifacts.values()]
            self.store.add("cache_binding", STUDY, fields, parents=parents)
        self.assert_error(
            "ambiguous_binding", flow_cache.lookup, self.view(), self.fields("x", cache_name="n")
        )

    # Producer verification and tampering -------------------------------------------

    def test_publish_refuses_unsuitable_producers(self):
        cases = {
            "failed": {"status": "failed"},
            "truncated": {"truncated": True},
        }
        for label, kwargs in cases.items():
            with self.subTest(label):
                request = self.request(label)
                execution, artifacts = self.produce(request, **kwargs)
                self.assert_error(
                    "corrupt",
                    flow_cache.publish,
                    self.store,
                    self.view(),
                    request,
                    execution,
                    artifacts,
                )
        request = self.request("partial")
        execution, artifacts = self.produce(request)
        del artifacts["result.dat"]
        self.assert_error(
            "corrupt", flow_cache.publish, self.store, self.view(), request, execution, artifacts
        )
        other = self.request("other")
        self.assert_error(
            "corrupt", flow_cache.publish, self.store, self.view(), other, execution, artifacts
        )

    def test_cache_hit_is_never_a_producer(self):
        _, execution, artifacts = self.bind(self.request("a"))
        reused = self.request("b")
        flow_cache.hit(self.store, reused, flow_cache.lookup(self.view(), reused))
        self.assert_error(
            "cache_hit_producer",
            flow_cache.publish,
            self.store,
            self.view(),
            reused,
            execution,
            artifacts,
        )
        # Artifacts re-materialized under the hit are not the original capture.
        request = self.request("c", cache_name="m")
        fresh, originals = self.produce(request)
        copy = self.store.get(originals["result.dat"])
        fields = {k: v for k, v in copy.items() if k not in {"id", "schema", "kind", "study"}}
        del fields["parents"]
        hit_id = self.view().by_kind["cache_hit"][0]["id"]
        rebound = self.store.add("artifact", STUDY, fields, parents=[fresh["id"], hit_id])
        self.assert_error(
            "corrupt",
            flow_cache.publish,
            self.store,
            self.view(),
            request,
            fresh,
            {**originals, "result.dat": rebound["id"]},
        )

    def test_tampered_or_missing_bytes_refuse_lookup(self):
        _, execution, _ = self.bind(self.request("a"))
        blob = execution["outputs"]["result.dat"]
        target = self.path("blobs", blob)
        os.chmod(target, 0o644)
        target.write_bytes(b"forged")
        self.assert_error("corrupt", flow_cache.lookup, self.view(), self.fields("b"))
        target.unlink()
        self.assert_error("corrupt", flow_cache.lookup, self.view(), self.fields("b"))
        self.store.put_blob(b"42result.dat")
        self.assertIsNotNone(flow_cache.lookup(self.view(), self.fields("b")))
        stderr = self.path("blobs", execution["stderr_blob"])
        stderr.unlink()
        self.assert_error("corrupt", flow_cache.lookup, self.view(), self.fields("b"))

    def test_missing_or_unreadable_records_refuse_lookup(self):
        old, _, _ = self.bind(self.request("a", cache_name="n"))
        refresh = self.request("b", cache_name="n", cache="refresh", refresh_reason="why")
        new, _, _ = self.bind(refresh)
        reused = self.request("c", cache_name="n")
        flow_cache.hit(self.store, reused, flow_cache.lookup(self.view(), reused))
        with record_db(self.store) as db:
            (data,) = db.execute("SELECT body FROM records WHERE id = ?", (new["id"],)).fetchone()
        replace_body(self.store, new["id"], data.replace(b"why", b"who"))
        self.assert_error(
            "corrupt", flow_cache.lookup, self.view(), self.fields("d", cache_name="n")
        )
        replace_body(self.store, new["id"], data)
        match = flow_cache.lookup(self.view(), self.fields("d", cache_name="n"))
        self.assertEqual(match["binding"]["id"], new["id"])
        self.assertNotEqual(old["id"], new["id"])
        # Losing the newest binding must not silently resurrect the superseded one.
        remove_record(self.store, new["id"])
        self.assert_error(
            "corrupt", flow_cache.lookup, self.view(), self.fields("d", cache_name="n")
        )

    def test_missing_artifact_record_refuses_lookup(self):
        _, _, artifacts = self.bind(self.request("a"))
        remove_record(self.store, artifacts["stdout"])
        self.assert_error("corrupt", flow_cache.lookup, self.view(), self.fields("b"))


if __name__ == "__main__":
    unittest.main()
