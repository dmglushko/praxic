"""Verify durable boundaries on either side of real launches and cache hits."""

import sqlite3
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from praxic_evidence import capture, flow_cache, worker, workflow
from praxic_evidence.graph import View
from praxic_evidence.store import Error, Store


class FlowBoundaries(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.store = Store(self.root)
        self.store.init()
        self.command = [sys.executable, "-c", "print(7)"]

    def controller(self, run_id, **kwargs):
        return workflow.Workflow(self.store, "local", run_id, cwd=self.root, **kwargs)

    def test_request_before_launch_and_request_before_hit_are_resumable(self):
        for module, name in [(worker, "launch"), (flow_cache, "hit")]:
            with self.subTest(name=name):
                flow = self.controller(name)
                with (
                    patch.object(module, name, side_effect=KeyboardInterrupt),
                    self.assertRaises(KeyboardInterrupt),
                ):
                    flow.step("test", self.command, cache="use")
                report = workflow.status(self.store, "local", name)
                self.assertEqual(report["status"], "not_started")
                self.assertEqual(report["budget"]["launches"], 0)
                result = flow.step("test", self.command, cache="use")
                self.assertEqual(result["status"], "succeeded")
                self.assertEqual(result["request"], report["steps"][0]["request"])
                self.assertEqual(result["cached"], name == "hit")
                self.assertTrue(result["duplicate"])
        view = View(self.store)
        self.assertEqual(len(view.by_kind["request"]), 2)
        self.assertEqual(len(view.by_kind["attempt"]), 1)
        self.assertEqual(len(view.by_kind["cache_hit"]), 1)

    def test_interrupted_receipt_rolls_back_artifacts_and_binding_together(self):
        flow = self.controller("recover")
        original = self.store.add

        def stop_before_receipt(kind, *args, **kwargs):
            if kind == "step_result":
                raise KeyboardInterrupt
            return original(kind, *args, **kwargs)

        with (
            patch.object(self.store, "add", side_effect=stop_before_receipt),
            self.assertRaises(KeyboardInterrupt),
        ):
            flow.step("test", self.command, cache="use")
        self.assertEqual(workflow.status(self.store, "local", "recover")["status"], "needs_resume")
        incomplete = View(self.store)
        self.assertFalse(incomplete.by_kind["artifact"])
        self.assertFalse(incomplete.by_kind["cache_binding"])
        result = flow.step("test", self.command, cache="use")
        binding = self.store.get(result["binding"])
        self.assertEqual(result["stdout"], binding["artifacts"]["stdout"])
        self.assertEqual(result["stderr"], binding["artifacts"]["stderr"])
        view = View(self.store)
        self.assertEqual(len(view.by_kind["artifact"]), 2)
        self.assertEqual(len(view.by_kind["attempt"]), 1)
        self.assertEqual(len(view.by_kind["cache_binding"]), 1)

    def test_wall_limit_caps_attempt_and_prevents_further_launch(self):
        flow = self.controller("short", wall_seconds=1)
        step = flow.step("slow", [sys.executable, "-c", "import time; time.sleep(10)"])
        self.assertEqual(step["status"], "timeout")
        self.assertEqual(self.store.get(step["attempt"])["timeout_ms"], 1000)
        budget = workflow.status(self.store, "local", "short")["budget"]
        self.assertEqual(budget["remaining_ms"], 0)
        self.assertGreater(budget["launches_left"], 0)
        with self.assertRaises(Error) as err:
            flow.step("more", self.command)
        self.assertEqual(err.exception.code, "budget_exceeded")
        self.assertEqual(len(View(self.store).by_kind["attempt"]), 1)

    def test_disk_full_during_cache_publication_resumes_without_relaunch(self):
        flow = self.controller("full")
        previous = self.store.put_blob(b"previous result")
        original = self.store.add

        def publish(kind, study, fields, **kwargs):
            if kind == "cache_binding":
                # Cap this transaction at the current database size and force a page allocation.
                with self.store.connection() as db:
                    db.execute("PRAGMA max_page_count=1")
                    fields = {**fields, "padding": "x" * 1024**2}
                    return original(kind, study, fields, **kwargs)
            return original(kind, study, fields, **kwargs)

        with patch.object(self.store, "add", side_effect=publish), self.assertRaises(Error) as err:
            flow.step("test", self.command, cache="use")
        self.assertEqual(err.exception.code, "io_error")
        self.assertEqual(err.exception.__cause__.sqlite_errorcode, sqlite3.SQLITE_FULL)
        self.assertEqual(self.store.blob(previous), b"previous result")
        view = View(self.store)
        self.assertFalse(view.by_kind["cache_binding"])
        self.assertFalse(view.by_kind["step_result"])
        (execution,) = view.by_kind["execution"]
        result = flow.step("test", self.command, cache="use")
        self.assertEqual(result["execution"], execution["id"])
        recovered = View(self.store)
        self.assertEqual(len(recovered.by_kind["attempt"]), 1)
        self.assertEqual(len(recovered.by_kind["cache_binding"]), 1)

    def test_total_staging_limit_includes_upstream_artifacts(self):
        flow = self.controller("limits")
        result = flow.step("first", self.command)
        (self.root / "file").write_bytes(b"abc")
        with patch.object(capture, "MAX_TOTAL_FILE_BYTES", 4), self.assertRaises(Error) as err:
            flow.step("second", self.command, files=["file"], inputs={"more": result["stdout"]})
        self.assertEqual(err.exception.code, "file_too_large")
        self.assertEqual(len(View(self.store).by_kind["attempt"]), 1)
