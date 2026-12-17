"""Allocation constraints and optional observations are checked on each worker."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from praxic_evidence.dispatch import Stage
from praxic_evidence.instruments import slurm
from praxic_evidence.policy import Policy
from praxic_evidence.science import Science
from praxic_evidence.store import Error


class SlurmPolicyTest(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.g = Science(self.home)
        self.job = {
            "SLURM_JOB_ID": "146",
            "SLURM_CLUSTER_NAME": "fixture",
            "SLURM_JOB_PARTITION": "short",
            "SLURM_CPUS_PER_TASK": "2",
            "SLURM_JOB_NUM_NODES": "1",
            "SLURM_MEM_PER_NODE": "2048",
        }
        self.fields = {
            "cluster": "fixture",
            "partition": "short",
            "cpus_per_task": 2,
            "nodes": 1,
            "memory_per_node_mb": 2048,
        }
        self.policy = Policy(
            record=["slurm"], placement={"slurm": self.fields}, reuse={"*": {"mode": "content"}}
        )

    def test_requirements_apply_independently_of_recording(self):
        with patch.dict(os.environ, {**self.job, "SLURM_SUBMIT_DIR": "private"}, clear=True):
            self.assertEqual(self.policy.observe(), {"slurm": {**self.fields, "job_id": 146}})
            self.assertEqual(self.policy.override(record=[]).observe(), {})
            with self.assertRaisesRegex(Error, "cpus_per_task"):
                self.policy.override(placement={"slurm": {"cpus_per_task": 3}}).observe()
            with self.assertRaisesRegex(Error, "tasks"):
                self.policy.override(placement={"slurm": {"tasks": 2}}).observe()
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(Policy(record=["slurm"]).observe(), {})
            with self.assertRaisesRegex(Error, "Slurm worker"):
                self.policy.observe()

    def test_missing_ambiguous_and_invalid_fields(self):
        for req in (
            None,
            {"partition": None},
            {"cluster": ""},
            {"cpus_per_task": True},
            {"nodes": 0},
            {"mem": 4},
            {"memory_per_node_mb": 1024, "memory_per_cpu_mb": 2048},
        ):
            with self.subTest(req=req), self.assertRaises(Error):
                Policy(placement={"slurm": req})
        for value in ("0", "job", "1.1", "1;2", "-1"):
            with (
                patch.dict(os.environ, {"SLURM_JOB_ID": value}, clear=True),
                self.assertRaises(Error),
            ):
                slurm.collect()

    def test_recovery_keeps_both_allocations_and_one_producer(self):
        plan = self.g.plan(
            "Copy",
            scope="trial",
            cwd=self.home,
            policy=self.policy,
            stages=[Stage("one", {"name": "one", "argv": ["/usr/bin/true"]})],
        )

        def launch(name, i):
            run = plan.run(name, env={**self.job, "SLURM_JOB_ID": str(i)})
            return plan.report(run)["nodes"]["one"]

        a, b, c = launch("one", 146), launch("one", 147), launch("two", 148)
        self.assertTrue(a["fresh"] and b["duplicate"] and c["cached"])
        for i, node in enumerate((a, b, c), 146):
            self.assertEqual(node["allocation"]["slurm"]["job_id"], i)
            self.assertEqual(node["facts"]["slurm"]["job_id"], 146)
            self.assertEqual(node["worker"], a["worker"])
        self.assertIsNone(b["elapsed_ns"])
        self.assertIsNone(c["elapsed_ns"])

    def test_job_identity_can_be_required_for_reuse(self):
        policy = self.policy.override(reuse={"*": {"mode": "content", "match": ["slurm.job_id"]}})
        plan = self.g.plan(
            "Count",
            scope="trial",
            cwd=self.home,
            policy=policy,
            stages=[Stage("one", {"name": "one", "argv": ["/usr/bin/true"]})],
        )
        first = plan.run("same", env=self.job)
        with self.assertRaisesRegex(Error, "exited"):
            plan.run("same", env={**self.job, "SLURM_JOB_ID": "147"})
        next_run = plan.run("other", env={**self.job, "SLURM_JOB_ID": "147"})
        self.assertNotEqual(
            plan.report(first)["nodes"]["one"]["execution"],
            plan.report(next_run)["nodes"]["one"]["execution"],
        )
