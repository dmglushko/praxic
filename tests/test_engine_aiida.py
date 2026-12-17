import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

MODULE = "praxic_evidence.engines.aiida"
REPO = Path(__file__).resolve().parents[1]
ARGS = ["", "two words", "a\nb", "'\"\\", "Δ", "--", "$(exit 9); * $HOME"]
WORKER = """
import json, os, sys
with open(sys.argv[1], "a", encoding="utf-8") as log:
    print(json.dumps([os.environ.get("AIIDA_PATH"), *sys.argv[2:]]), file=log)
sys.exit(23 if sys.argv[2] == "fail" else 0)
"""


class OptionalEngineTest(unittest.TestCase):
    def test_invalid_plan_rejected_without_aiida(self):
        with tempfile.TemporaryDirectory() as directory:
            plan = Path(directory) / "plan.json"
            plan.write_text("{}", encoding="utf-8")
            run = subprocess.run(
                [sys.executable, "-B", "-S", "-m", MODULE, str(plan)],
                cwd=REPO,
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(run.returncode, 0)
            self.assertIn("Expected version", run.stderr)
            self.assertFalse((plan.parent / ".aiida").exists())


@unittest.skipUnless(os.environ.get("PRAXIC_TEST_AIIDA") == "1", "requires aiida-core")
class AiidaTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Isolate the reader in this test process too. Each manager invocation
        # uses its own profile in a separate Python process.
        reader = Path(cls.enterClassContext(tempfile.TemporaryDirectory()))
        (reader / ".aiida").mkdir()
        cls.enterClassContext(patch.dict(os.environ, AIIDA_PATH=str(reader)))

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.log = self.root / "worker log"
        self.existing = self.root / "user area"
        self.existing.mkdir()

    def command(self, name, *deps):
        argv = [sys.executable, "-c", WORKER, str(self.log), name, *ARGS]
        return {"id": name, "argv": argv, "deps": list(deps)}

    def launch(self, name, nodes):
        directory = self.root / name
        directory.mkdir()
        plan = directory / "plan.json"
        data = {"version": 1, "jobs": 3, "run_dir": str(directory), "nodes": nodes}
        plan.write_text(json.dumps(data), encoding="utf-8")
        result = subprocess.run(
            [sys.executable, "-B", "-m", MODULE, str(plan)],
            cwd=self.root,
            env={**os.environ, "PYTHONPATH": str(REPO), "AIIDA_PATH": str(self.existing)},
            check=False,
            capture_output=True,
            text=True,
            timeout=90,
        )
        self.assertEqual(list(self.existing.iterdir()), [])
        return directory, result

    def check_calls(self, *names):
        actual = [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(actual, [[str(self.existing), name, *ARGS] for name in names])

    def profiles(self, directory):
        from aiida.manage.configuration.config import Config
        from aiida.storage.sqlite_zip import SqliteZipBackend

        profile = Config.from_file(directory / ".aiida/config.json").get_profile()
        self.assertEqual(profile.storage_backend, "core.sqlite_dos")
        self.assertIsNone(profile.process_control_backend)
        self.assertTrue(Path(profile.storage_config["filepath"]).is_relative_to(directory))
        archive = directory / "provenance.aiida"
        self.assertEqual(archive.stat().st_mode & 0o077, 0)
        return profile, SqliteZipBackend.create_profile(archive)

    def check_graph(self, record, nodes):
        from aiida import orm
        from aiida.common.links import LinkType

        root = orm.load_node(uuid=record["workflow"]["uuid"])
        self.assertIsInstance(root, orm.WorkFunctionNode)
        self.assertTrue(root.is_finished_ok and root.is_sealed)
        self.assertEqual(root.pk, record["workflow"]["pk"])
        manifest = record["nodes"]
        for link_type, key, get_links in [
            (LinkType.INPUT_WORK, "command_uuid", root.base.links.get_incoming),
            (LinkType.RETURN, "receipt_uuid", root.base.links.get_outgoing),
        ]:
            self.assertCountEqual(
                [link.node.uuid for link in get_links(link_type=link_type).all()],
                [item[key] for item in manifest.values()],
            )
        calls = root.base.links.get_outgoing(link_type=LinkType.CALL_CALC).all()
        children = {link.node.label: link.node for link in calls}
        self.assertEqual(len(calls), len(nodes))
        self.assertEqual(set(children), set(manifest))
        for node in nodes:
            name = node["id"]
            child, info = children[name], manifest[name]
            self.assertIsInstance(child, orm.CalcFunctionNode)
            self.assertTrue(child.is_finished_ok and child.is_sealed)
            self.assertFalse(child.base.caching.is_created_from_cache)
            self.assertTrue(child.get_metadata_inputs()["metadata"]["disable_cache"])
            self.assertEqual((child.uuid, child.pk), (info["uuid"], info["pk"]))
            self.assertEqual(child.inputs.command.get_dict(), node)
            self.assertEqual(child.inputs.command.uuid, info["command_uuid"])
            self.assertIn("subprocess.run", child.get_source_code_function())
            output = child.outputs.result
            self.assertEqual(output.uuid, info["receipt_uuid"])
            self.assertEqual(output.get_dict(), {"id": name, "returncode": 0})
            links = child.base.links.get_incoming(link_type=LinkType.INPUT_CALC).all()
            expected = {"command": info["command_uuid"]}
            for index, dep in enumerate(node["deps"]):
                expected[f"parents_{index}"] = manifest[dep]["receipt_uuid"]
            self.assertEqual({link.link_label: link.node.uuid for link in links}, expected)

    def test_diamond_and_fresh_rerun(self):
        from aiida import __version__, profile_context

        nodes = [
            self.command("metadata", "b", "a__1"),
            self.command("a__1", "source_"),
            self.command("b", "source_"),
            self.command("source_"),
        ]
        roots = set()
        for name in ("run: Δ", "again"):
            directory, result = self.launch(name, nodes)
            self.assertEqual(result.returncode, 0, result.stderr)
            record = json.loads((directory / "engine.json").read_text(encoding="utf-8"))
            self.assertEqual((record["engine"], record["version"]), ("aiida", __version__))
            self.assertEqual(record["execution_storage"], "core.sqlite_dos")
            self.assertEqual(record["archive"], "provenance.aiida")
            roots.add(record["workflow"]["uuid"])
            for profile in self.profiles(directory):
                with profile_context(profile):
                    self.check_graph(record, nodes)
        self.assertEqual(len(roots), 2)
        self.check_calls(*(["source_", "a__1", "b", "metadata"] * 2))

    def test_sqlite_url_characters_in_path(self):
        from aiida import profile_context
        from aiida.manage.configuration.config import Config

        nodes = [self.command("single")]
        directory, result = self.launch("reserved?trial%3A", nodes)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.root / "reserved").exists())
        self.check_calls("single")
        record = json.loads((directory / "engine.json").read_text(encoding="utf-8"))
        self.assertEqual(record["execution_storage"], "core.sqlite_temp")
        profile = Config.from_file(directory / ".aiida/config.json").get_profile()
        self.assertEqual(profile.storage_backend, "core.sqlite_zip")
        with profile_context(profile):
            self.check_graph(record, nodes)

    def test_worker_still_runs_when_a_native_cache_hit_is_available(self):
        from aiida import orm, profile_context
        from aiida.engine import calcfunction, workfunction
        from aiida.manage.caching import enable_caching
        from aiida.storage.sqlite_temp import SqliteTempBackend

        from praxic_evidence.engines.aiida import run_command, run_commands

        with (
            profile_context(SqliteTempBackend.create_profile(filepath=self.root)),
            enable_caching(),
        ):
            command = orm.Dict(self.command("probe"))
            calculate = calcfunction(run_command)
            _, first = calculate.run_get_node(command)
            _, cached = calculate.run_get_node(command)
            self.assertEqual(cached.base.caching.get_cache_source(), first.uuid)
            self.assertEqual(len(self.log.read_text(encoding="utf-8").splitlines()), 1)

            _, root = workfunction(run_commands).run_get_node(
                command, metadata={"disable_cache": True}
            )
            (child,) = root.called
            self.assertEqual(child.base.caching.get_hash(), first.base.caching.get_hash())
            self.assertFalse(child.base.caching.is_created_from_cache)
            self.assertEqual(len(self.log.read_text(encoding="utf-8").splitlines()), 2)

    def test_failure_is_stored_and_stops_dependents(self):
        from aiida import orm, profile_context

        nodes = [self.command("blocked", "fail"), self.command("fail", "ok"), self.command("ok")]
        directory, result = self.launch("failure", nodes)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Worker fail returned 23", result.stderr)
        self.assertFalse((directory / "engine.json").exists())
        self.check_calls("ok", "fail")
        for profile in self.profiles(directory):
            with profile_context(profile):
                (root,) = orm.QueryBuilder().append(orm.WorkFunctionNode).all(flat=True)
                self.assertTrue(root.is_failed)
                calls = {child.label: child for child in root.called}
                self.assertEqual(set(calls), {"ok", "fail"})
                self.assertTrue(calls["ok"].is_finished_ok)
                self.assertTrue(calls["fail"].is_failed)
                self.assertEqual(root.exit_status, calls["fail"].exit_status)
                self.assertIn("23", calls["fail"].exit_message)

    def test_missing_executable(self):
        missing = {"id": "missing", "deps": [], "argv": [str(self.root / "absent")]}
        directory, result = self.launch("bad", [missing, self.command("blocked", "missing")])
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Could not start worker missing", result.stderr)
        self.assertFalse(self.log.exists())
        self.assertFalse((directory / "engine.json").exists())
