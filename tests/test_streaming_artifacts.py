"""Large declared files move independently of the bounded diagnostic streams."""

import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from praxic_evidence import capture, dispatch, worker, workflow
from praxic_evidence.pool import prepare
from praxic_evidence.pool.journal import Spool
from praxic_evidence.store import Error, Store, digest
from tests.test_native_evidence import CONTENT
from tests.test_native_pool import CPU, task

SIZE = (16 << 20) + 1
WRITE = f"open('out','wb').truncate({SIZE})"


class StreamingArtifacts(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = Store(self.root)
        self.store.init()

    def pool(self, name, *tasks, **options):
        return prepare(
            self.store,
            "large",
            name,
            tasks,
            cwd=self.root,
            directory=self.root / name,
            classes=[CPU],
            allocation_limit=1,
            policy=CONTENT,
            **options,
        )

    def test_large_ordered_plan_and_many_declared_paths(self):
        from praxic_evidence import flow_spec

        names = [f"file{i}" for i in range(1025)]
        for name in names:
            (self.root / name).touch()
        prepared = capture.prepare(None, ["/bin/true"], cwd=self.root, inputs=names)
        self.assertEqual(len(prepared["inputs"]), len(names))
        worker.check_paths([], names, ["out"])
        plan = self.root / "plan.json"
        plan.write_bytes(b" " * (1 << 20) + b'{"steps":[{"name":"a","argv":["/bin/true"]}]}')
        self.assertEqual(flow_spec.load(plan)["steps"][0]["name"], "a")

    def test_large_producer_staging_reuse_and_offline_verification(self):
        tasks = (
            task("first", WRITE),
            task(
                "second",
                f"import os; assert os.stat('first').st_size == {SIZE}; open('out','wb').write(b'ok')",
                deps=["first"],
            ),
        )
        cold = self.pool("cold", *tasks, max_storage_bytes=SIZE + 2)
        result = cold.run_local(timeout=30)
        self.assertEqual(result["status"], "succeeded", result["failures"])
        self.assertEqual(result["budget"]["storage_used_bytes"], SIZE + 2)
        key = cold.collect()["tasks"]["first"]["outputs"]["out"]
        original = self.store.blob

        def small_only(sha):
            self.assertNotEqual(sha, key, "whole artifact requested")
            return original(sha)

        with patch.object(self.store, "blob", side_effect=small_only):
            report = cold.publish(self.store)
            warm = self.pool("warm", *tasks)
            self.assertEqual(warm.run_local(timeout=30)["status"], "succeeded")
            hit = warm.publish(self.store)
            self.assertTrue(all(node["cached"] for node in hit["nodes"].values()))
            self.assertEqual(dispatch.inspect_run(self.store, report["id"]), report)
            self.assertEqual(dispatch.inspect_run(self.store, hit["id"]), hit)
        file = self.store.path / "blobs" / key
        file.chmod(0o600)
        with file.open("r+b") as output:
            output.seek(SIZE - 1)
            output.write(b"x")
        with self.assertRaises(Error):
            dispatch.inspect_run(self.store, report["id"])

    def test_one_capture_grant_covers_all_outputs_and_both_streams(self):
        producer = task(
            "many",
            "import sys; print('ok'); print('!',file=sys.stderr); "
            "open('out','w').write('a'); open('other','w').write('bb')",
        )
        producer.step["outputs"].append("other")
        pool = self.pool("exact", producer, max_storage_bytes=8)
        report = pool.run_local(timeout=20)
        self.assertEqual(report["status"], "succeeded")
        self.assertEqual(report["budget"]["storage_used_bytes"], 8)
        grants = [event for event in pool._read().history if event.get("unit") == "bytes"]
        self.assertEqual([event["amount"] for event in grants], [8])
        denied = self.pool("denied", producer, max_storage_bytes=7)
        self.assertEqual(denied.run_local(timeout=20)["status"], "budget_exhausted")
        self.assertEqual(denied._read().budget.used_bytes, 0)
        (finish,) = [event for event in denied._read().history if event["op"] == "finish"]
        self.assertIs(finish["result"]["storage_exhausted"], True)

    def test_a_file_cannot_grow_after_its_byte_grant(self):
        output = self.root / "out"
        output.write_bytes(b"a")
        sizes, error = worker._capture(None, self.root, {"outputs": ["out"]})
        self.assertIsNone(error)
        output.write_bytes(b"ab")
        with patch.object(self.store, "put_stream", side_effect=AssertionError("unapproved")):
            outputs, error = worker._capture(
                self.store, self.root, {"outputs": ["out"]}, sizes=sizes
            )
        self.assertFalse(outputs)
        self.assertIn("size changed", error)

    def test_stream_size_change_is_an_output_failure_but_io_errors_propagate(self):
        output = self.root / "out"
        put = self.store.put_stream
        request = capture.prepare(
            None, [sys.executable, "-c", "open('out','wb').write(b'xy')"], cwd=self.root
        )
        request.update(id="request", outputs=["out"], environment=capture.worker_environment())
        attempt = {"id": "attempt", "timeout_ms": 10000}

        for changed in (b"x", b"xyz"):
            with self.subTest(changed=changed):

                def resize(source, *, size, changed=changed):
                    self.assertEqual(size, 2)
                    output.write_bytes(changed)
                    return put(source, size=size)

                with (
                    patch.object(worker, "_block_signals"),
                    patch.object(self.store, "put_stream", side_effect=resize),
                ):
                    run = worker._run(self.store, request, attempt, self.root)
                self.assertEqual(run["status"], "output_error")
                self.assertEqual(run["exit_code"], 0)
                self.assertEqual(run["outputs"], {})
                self.assertIn("out", run["error"])
                self.assertIn("during capture", run["error"])
                self.assertFalse((self.store.path / "blobs" / digest(changed)).exists())
        with (
            patch.object(self.store, "put_stream", side_effect=Error("io_error", "disk full")),
            self.assertRaisesRegex(Error, "disk full"),
        ):
            worker._capture(self.store, self.root, {"outputs": ["out"]})

    def test_only_historical_requests_can_omit_the_diagnostic_limit(self):
        request = capture.prepare(None, [sys.executable, "-c", "pass"], cwd=self.root)
        request.update(outputs=[], environment=capture.worker_environment())
        del request["stream_limit"]
        with self.assertRaisesRegex(Error, "diagnostic"):
            worker._check_request(request)
        worker._check_request(dict(request, output_limit=16 << 20))
        with self.assertRaisesRegex(Error, "diagnostic"):
            worker._check_request(dict(request, output_limit=16 << 20, stream_limit=None))

    def test_over_budget_file_never_enters_the_queue(self):
        pool = self.pool("limited", task("big", WRITE), max_storage_bytes=SIZE - 1)
        before = set((pool.directory / "blobs").iterdir())
        report = pool.run_local(timeout=30)
        self.assertEqual(report["status"], "budget_exhausted")
        self.assertEqual(report["budget"]["storage_used_bytes"], 0)
        self.assertEqual(report["budget"]["storage_reserved_bytes"], 0)
        self.assertEqual(set((pool.directory / "blobs").iterdir()), before)
        self.assertEqual(pool.publish(self.store)["status"], "budget_exhausted")

    def test_large_import_and_combined_input_preview(self):
        path = self.root / "source"
        size = (64 << 20) + 1
        with path.open("wb") as file:
            file.truncate(size)
        key = capture.import_file(self.store, "large", path)["blob"]
        self.assertEqual(self.store.blob_size(key), size)
        names = [f"input{i}" for i in range(4)]
        for name in names:
            (self.root / name).hardlink_to(path)
        fields = capture.prepare(None, [sys.executable, "-c", "pass"], cwd=self.root, inputs=names)
        self.assertEqual([entry["blob"] for entry in fields["inputs"]], [key] * 4)

    def test_ordered_large_output_and_upstream(self):
        flow = workflow.Workflow(self.store, "local", "trial", cwd=self.root)
        run = flow.step("first", [sys.executable, "-c", WRITE], outputs=["out"])
        key = run["outputs"]["out"]
        self.assertEqual(capture.verify_artifact(self.store, self.store.get(key)), SIZE)
        result = flow.step(
            "again",
            [sys.executable, "-c", "import os; print(os.stat('data').st_size)"],
            inputs={"data": key},
        )
        self.assertEqual(
            capture.read_artifact(self.store, self.store.get(result["stdout"])),
            f"{SIZE}\n".encode(),
        )

    def test_corruption_and_changed_length_cannot_publish_partial_files(self):
        spool = Spool(self.root / "queue")
        spool.create()
        for store, path in ((self.store, self.store.path), (spool, spool.directory)):
            with self.subTest(path=path):
                for size in (2, 4):
                    with self.assertRaisesRegex(Error, "during capture"):
                        store.put_stream(io.BytesIO(b"abc"), size=size)
                with self.assertRaises(Error):
                    store.put_stream(io.BytesIO(b"abc"), expected=digest(b"bad"))
                self.assertEqual(list((path / "blobs").iterdir()), [])
                self.assertEqual(list((path / "tmp").glob("*")), [])

    def test_expansion_can_copy_without_loading_a_large_output(self):
        decision = self.root / "choose.py"
        decision.write_text(
            "import tempfile\ndef expand(task, outputs):\n"
            "    assert 'out' in outputs\n"
            "    with tempfile.TemporaryFile() as f:\n"
            f"        assert outputs.copy_to('out', f) == f.tell() == {SIZE}\n"
            "    return []\n"
        )
        pool = self.pool("expand", task("first", WRITE, expand=True), expand=decision)
        self.assertEqual(pool.run_local(timeout=30)["status"], "succeeded")
        self.assertEqual(pool.publish(self.store)["status"], "succeeded")
