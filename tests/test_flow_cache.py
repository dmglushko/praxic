import os
import tempfile
import unittest

from praxic_evidence import capture, flow_cache
from praxic_evidence.graph import View
from praxic_evidence.store import Error, Store, canonical, digest
from tests.record_damage import record_db, remove_record, replace_body

STUDY = "s1"


class FlowCacheTest(unittest.TestCase):
    def setUp(self):
        self.store = Store(self.enterContext(tempfile.TemporaryDirectory()))
        self.store.init()
        self.run_id = self.store.add("workflow_run", STUDY, {"run": "r1"})["id"]
        self.clock = 0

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
            "output_limit": None,
            "stream_limit": capture.MAX_STREAM_BYTES,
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

    def produce(self, request, *, truncated_artifact=None, **changes):
        study = request["study"]
        self.clock += 1
        attempt = self.store.add(
            "attempt",
            study,
            {"request": request["id"], "started_ns": self.clock, "nonce": str(self.clock)},
            parents=[request["id"]],
        )
        outputs = {name: self.store.put_blob(b"42" + name.encode()) for name in request["outputs"]}
        execution = {
            "request": request["id"],
            "attempt": attempt["id"],
            "status": "succeeded",
            "exit_code": 0,
            "signal": None,
            "error": None,
            "finished_ns": self.clock + 5,
            "outputs": outputs,
        }
        for name in capture.STREAMS:
            data = name.encode() + b"42"
            execution[name + "_blob"] = self.store.put_blob(data)
            execution[name + "_bytes"] = len(data)
            execution[name + "_truncated"] = False
        execution.update(changes)
        execution["elapsed_ns"] = execution["finished_ns"] - attempt["started_ns"]
        execution = self.store.add(
            "execution", study, execution, parents=[request["id"], attempt["id"]]
        )
        # Check each artifact independently of its execution flag.
        artifacts = {}
        streams = {name: execution[name + "_blob"] for name in capture.STREAMS}
        for name, blob in (streams | outputs).items():
            artifacts[name] = self.store.add(
                "artifact",
                study,
                {
                    "origin": "captured",
                    "execution": execution["id"],
                    "stream": name if name in streams else "file",
                    "source": None if name in streams else name,
                    "blob": blob,
                    "truncated": name == truncated_artifact,
                    "imported_ns": None,
                },
                parents=[execution["id"]],
            )["id"]
        return execution, artifacts

    def publish(self, request, execution, artifacts):
        return flow_cache.publish(self.store, self.view(), request, execution, artifacts)

    def bind(self, request, **kwargs):
        execution, artifacts = self.produce(request, **kwargs)
        binding = self.publish(request, execution, artifacts)
        return binding, execution, artifacts

    def path(self, sub, name):
        return self.store.path / sub / name

    # Identity ---------------------------------------------------------------

    def test_identity_ignores_non_computational_fields(self):
        a = self.fields("a", outputs=["one", "two"])
        a["code"].append({"path": "extra.py", "blob": "c" * 64})
        a["inputs"].append({"path": "more.csv", "blob": "e" * 64})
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
            inputs=[a["inputs"][1], dict(a["inputs"][0], artifact="d" * 64)],
            code=a["code"][::-1],
            outputs=a["outputs"][::-1],
        )
        self.assertEqual(flow_cache.identity(a), flow_cache.identity(b))
        self.assertEqual(flow_cache.key(a), flow_cache.key(b))
        for field, value in [
            ("argv", ["/usr/bin/python3", "other.py"]),
            ("executable", "/usr/local/bin/python3"),
            ("executable_digest", "b" * 64),
            ("executable_target", "/usr/bin/python3.12"),
            ("environment", {"LC_ALL": "C"}),
            ("conditions", {"seed": 2}),
            ("inputs", [dict(a["inputs"][0], blob="f" * 64), a["inputs"][1]]),
            ("code", [dict(a["code"][0], path="renamed.py"), a["code"][1]]),
            ("outputs", ["other.dat"]),
            ("timeout_ms", 2000),
            ("output_limit", 10),
            ("stream_limit", 10),
        ]:
            with self.subTest(field=field):
                self.assertNotEqual(flow_cache.key(a), flow_cache.key({**a, field: value}))
        self.assert_error("invalid_argument", flow_cache.identity, {"argv": []})

    # Content key -----------------------------------------------------------

    def test_single_limit_receipt_retains_its_original_content_address(self):
        fields = self.fields("first", output_limit=16 << 20, cache_name="old")
        del fields["stream_limit"], fields["study"]
        req = self.store.add("request", STUDY, fields, parents=[self.run_id])
        original = {k: req[k] for k in flow_cache.IDENTITY if k != "stream_limit"}
        binding, _, _ = self.bind(req)
        self.assertEqual(binding["key"], digest(canonical(original)))
        self.assertEqual(flow_cache.lookup(self.view(), req)["drift"], [])
        match = flow_cache.lookup(self.view(), self.fields("second", cache_name="old"))
        self.assertEqual(match["drift"], ["output_limit", "stream_limit"])
        self.assert_error("invalid_argument", flow_cache.identity, dict(req, output_limit=None))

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
        again = self.publish(first, execution, artifacts)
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
        self.assertIsNone(flow_cache.lookup(self.view(), self.fields("x", cache_name="other")))
        wrong = self.fields("x", cache_name="baseline", outputs=["other.dat"])
        self.assert_error("cache_incompatible", flow_cache.lookup, self.view(), wrong)

    def test_hit_rejects_forged_match(self):
        binding, _, _ = self.bind(self.request("first", cache_name="n"))
        second = self.request("second", cache_name="n", conditions={"seed": 9})
        match = flow_cache.lookup(self.view(), second)
        for change in ({"drift": []}, {"artifacts": {}}):
            with self.subTest(change=change):
                self.assert_error(
                    "invalid_argument", flow_cache.hit, self.store, second, match | change
                )
        refresh = self.request(
            "refresh",
            cache="refresh",
            cache_name="n",
            refresh_reason="rerun",
            conditions=second["conditions"],
        )
        self.assert_error("invalid_argument", flow_cache.hit, self.store, refresh, match)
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
        # Equal finish timestamps are possible. Only an older producer is stale.
        new, _, _ = self.bind(refresh, finished_ns=old_execution["finished_ns"])
        self.assertEqual((new["supersedes"], new["reason"]), (old["id"], "new data"))
        self.assertEqual(
            flow_cache.lookup(self.view(), self.fields("c", cache_name="n"))["binding"]["id"],
            new["id"],
        )
        replay = self.publish(self.store.get(old["request"]), old_execution, old_artifacts)
        self.assertEqual(replay["id"], old["id"])
        self.assertEqual(
            flow_cache.lookup(self.view(), self.fields("c", cache_name="n"))["binding"]["id"],
            new["id"],
        )

    def test_use_never_supersedes_and_stale_refresh_refused(self):
        self.bind(self.request("a", cache_name="n"))
        late = self.request("b", cache_name="n")
        self.assert_error("binding_exists", self.publish, late, *self.produce(late))
        # A refresh that finished before the current head must not replace it.
        slow = self.request("c", cache_name="n", cache="refresh", refresh_reason="r1")
        slow_result = self.produce(slow)
        self.bind(self.request("d", cache_name="n", cache="refresh", refresh_reason="r2"))
        self.assert_error("stale_producer", self.publish, slow, *slow_result)
        blank = self.request("e", cache_name="n", cache="refresh", refresh_reason=" ")
        self.assert_error("invalid_argument", self.publish, blank, *self.produce(blank))
        for mode in ("off", "read_only"):
            request = self.request("f" + mode, cache=mode)
            self.assert_error("invalid_argument", self.publish, request, *self.produce(request))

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
        for change in (
            {"status": "failed", "exit_code": 1},
            {"status": "failed"},
            {"exit_code": 1},
            {"stdout_truncated": True},
            {"stderr_truncated": True},
            {"truncated_artifact": "stdout"},
            {"stdout_truncated": True, "truncated_artifact": "stdout"},
        ):
            with self.subTest(change=change):
                request = self.request("bad")
                self.assert_error(
                    "corrupt", self.publish, request, *self.produce(request, **change)
                )
        request = self.request("partial")
        execution, artifacts = self.produce(request)
        del artifacts["result.dat"]
        self.assert_error("corrupt", self.publish, request, execution, artifacts)
        other = self.request("other")
        self.assert_error("corrupt", self.publish, other, execution, artifacts)

    def test_cache_hit_is_never_a_producer(self):
        _, execution, artifacts = self.bind(self.request("a"))
        reused = self.request("b")
        flow_cache.hit(self.store, reused, flow_cache.lookup(self.view(), reused))
        self.assert_error("cache_hit_producer", self.publish, reused, execution, artifacts)
        # Artifacts re-materialized under the hit are not the original capture.
        request = self.request("c", cache_name="m")
        fresh, originals = self.produce(request)
        copy = self.store.get(originals["result.dat"])
        fields = {k: v for k, v in copy.items() if k not in {"id", "schema", "kind", "study"}}
        del fields["parents"]
        hit_id = self.view().by_kind["cache_hit"][0]["id"]
        rebound = self.store.add("artifact", STUDY, fields, parents=[fresh["id"], hit_id])
        self.assert_error(
            "corrupt", self.publish, request, fresh, {**originals, "result.dat": rebound["id"]}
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
