"""`@python_stage`: a plain Python function run as a cached stage in its own process, its code
hash (the package's source files), value and file outputs, and dry-run behavior."""

from __future__ import annotations

import importlib
import os
import py_compile
import subprocess
import sys
import textwrap
import uuid
from pathlib import Path
from types import ModuleType

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent / "fixtures"))

from stagekit import StageKit, child_env, setup_kit, statuses

from praxic import (
    Cache,
    CacheMissError,
    DryRunPlaceholderError,
    RunContext,
    compare,
    load_value,
    run_experiment,
)


@pytest.fixture
def kit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> StageKit:
    return setup_kit(tmp_path, monkeypatch)

STAGES_SOURCE = """
from pathlib import Path

from praxic import python_stage

CALLS = Path({calls!r})


def _note(name):
    with CALLS.open("a") as fh:
        fh.write(name + "\\n")


@python_stage
def count_words(inputs, *, scale, info):
    _note("count_words")
    words = inputs["text"].read_text().split()
    info["words"] = len(words)
    return {{"words": len(words) * scale}}


@python_stage
def echo(inputs, *, value=1):
    _note("echo")
    return [value, type(value).__name__]


@python_stage(outputs={{"table": ".csv", "total": ".txt"}})
def tabulate(inputs, outputs, *, rows):
    _note("tabulate")
    outputs["table"].write_text("".join(f"{{i}},{{i * i}}\\n" for i in range(rows)))
    outputs["total"].write_text(str(sum(i * i for i in range(rows))))


@python_stage
def broken(inputs):
    return float("nan")
"""


class Package:
    def __init__(self, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.name = f"praxic_pstest_{uuid.uuid4().hex[:8]}"
        self.dir = root / "src" / self.name
        self.dir.mkdir(parents=True)
        self.calls = root / "calls.log"
        (self.dir / "__init__.py").write_text("")
        (self.dir / "stages.py").write_text(textwrap.dedent(STAGES_SOURCE.format(calls=str(self.calls))))
        (self.dir / "helpers.py").write_text("VALUE = 1\n")
        monkeypatch.syspath_prepend(str(root / "src"))
        importlib.invalidate_caches()
        self.mod: ModuleType = importlib.import_module(f"{self.name}.stages")

    def calls_of(self, name: str) -> int:
        if not self.calls.exists():
            return 0
        return self.calls.read_text().splitlines().count(name)

    def unload(self) -> None:
        for mod in [m for m in sys.modules if m == self.name or m.startswith(self.name + ".")]:
            del sys.modules[mod]


@pytest.fixture
def pkg(kit: StageKit, monkeypatch: pytest.MonkeyPatch):
    package = Package(kit.root, monkeypatch)
    yield package
    package.unload()


def test_value_stage_is_cached_and_reports_info(kit: StageKit, pkg: Package) -> None:
    cache = Cache(kit.root / "cache")
    text = kit.root / "text.txt"
    text.write_text("one two three")

    def pipe(run: RunContext) -> dict[str, object]:
        art = pkg.mod.count_words(run, inputs={"text": text}, scale=2)
        return {"value": load_value(art), "art": art}

    first = run_experiment(pipe, cache=cache)
    branch = first.branches[0]
    assert branch.ok, branch.error
    assert branch["value"] == {"words": 6}
    assert branch.stages[0].status == "MISS"
    assert branch.stages[0].info["words"] == 3
    assert isinstance(branch.stages[0].info["time"], float)
    assert branch["art"].path.suffix == ".json"

    second = run_experiment(pipe, cache=cache)
    assert statuses(second) == [["HIT"]]
    assert second.branches[0]["value"] == {"words": 6}
    assert pkg.calls_of("count_words") == 1

    text.write_text("one two")  # input contents are part of the key
    assert run_experiment(pipe, cache=cache).branches[0]["value"] == {"words": 4}
    assert pkg.calls_of("count_words") == 2


def test_settings_types_and_package_sources_select_the_entry(kit: StageKit, pkg: Package) -> None:
    cache = Cache(kit.root / "cache")

    def value(v):
        report = run_experiment(lambda run: {"v": load_value(pkg.mod.echo(run, value=v))}, cache=cache)
        return report.branches[0]["v"], report.branches[0].stages[0].status

    assert value(1) == ([1, "int"], "MISS")
    assert value(1) == ([1, "int"], "HIT")
    assert value(1.0) == ([1.0, "float"], "MISS")  # a function can tell 1 from 1.0
    # Any source file of the function's package is part of its code hash.
    (pkg.dir / "helpers.py").write_text("VALUE = 2\n")
    assert value(1) == ([1, "int"], "MISS")
    assert value(1) == ([1, "int"], "HIT")
    assert pkg.calls_of("echo") == 3


def test_python_settings_preserve_signed_zero(kit: StageKit, pkg: Package) -> None:
    cache = Cache(kit.root / "cache")
    for n, status in ((-0.0, "MISS"), (0.0, "MISS"), (-0.0, "HIT")):
        report = run_experiment(lambda run: {"v": load_value(pkg.mod.echo(run, value=[n]))}, cache=cache)
        assert repr(report.branches[0]["v"][0][0]) == repr(n)
        assert report.branches[0].stages[0].status == status


@pytest.mark.parametrize("as_script", [False, True])
def test_sibling_helper_edits_across_processes(kit: StageKit, as_script: bool) -> None:
    project = kit.root / "project"
    project.mkdir()
    stage = """\
from helper import scale
from praxic import python_stage

@python_stage
def compute(inputs, *, n):
    return scale(n)
"""
    if not as_script:
        (project / "stages_mod.py").write_text(stage)
        stage = "from stages_mod import compute\n"
    script = project / "experiment.py"
    script.write_text(stage + """
if __name__ == "__main__":
    from praxic import Cache, load_value, run_experiment

    report = run_experiment(lambda run: {"answer": load_value(compute(run, n=3))}, cache=Cache("cache"))
    branch = report.branches[0]
    print(branch.stages[0].status, branch["answer"])
""")
    helper = project / "helper.py"
    helper.write_text("def scale(x): return x * 2\n")
    # Leave a valid-looking timestamp-based pyc, even with PYTHONDONTWRITEBYTECODE.
    py_compile.compile(str(helper), doraise=True, invalidation_mode=py_compile.PycInvalidationMode.TIMESTAMP)
    original = helper.stat()

    def invoke() -> str:
        return subprocess.check_output(
            [sys.executable, script], cwd=kit.root, env=child_env(PRAXIC_NO_CONFIG="1"), text=True, timeout=30
        ).strip()

    assert invoke() == "MISS 6"
    (project / "unrelated.py").write_text("raise AssertionError()\n")
    assert invoke() == "HIT 6"
    helper.write_text("def scale(x): return x * 4\n")
    os.utime(helper, ns=(original.st_atime_ns, original.st_mtime_ns))
    assert invoke() == "MISS 12"
    assert invoke() == "HIT 12"
    helper.write_text("def scale(x): return x * 100\n")
    assert invoke() == "MISS 300"


def test_transitive_imports_are_discovered_without_running_them(kit: StageKit, pkg: Package) -> None:
    # This second package is beside the stage's package, outside its whole-package hash.
    tools = pkg.dir.parent / "local_tools"
    tools.mkdir()
    marker = kit.root / "imported"
    init = tools / "__init__.py"
    init.write_text(f"from pathlib import Path\nPath({str(marker)!r}).touch()\n")
    ops = tools / "ops"
    ops.mkdir()
    (ops / "__init__.py").write_text("from .calc import scale\n")
    (ops / "calc.py").write_text("from .. import constants\ndef scale(x): return x * constants.factor\n")
    constants = tools / "constants.py"
    constants.write_text("import local_tools.ops\nfactor = 2\n")  # cycle
    (pkg.dir / "lazy.py").write_text("""\
from praxic import python_stage

@python_stage
def compute(inputs):
    import local_tools.ops as ops
    return ops.scale(3)
""")
    compute = importlib.import_module(f"{pkg.name}.lazy").compute
    cache = Cache(kit.root / "cache")

    def pipe(run):
        return {"result": compute(run)}

    assert statuses(run_experiment(pipe, cache=cache, dry_run=True)) == [["WOULD_RUN"]]
    with pytest.raises(CacheMissError):
        run_experiment(pipe, cache=cache, require_cached=True)
    assert not marker.exists()
    first = run_experiment(pipe, cache=cache)
    assert marker.exists()
    assert load_value(first.branches[0]["result"]) == 6
    marker.unlink()
    assert statuses(run_experiment(pipe, cache=cache, require_cached=True)) == [["HIT"]]
    assert not marker.exists()
    constants.write_text("import local_tools.ops\nfactor = 4\n")
    assert statuses(run_experiment(pipe, cache=cache, dry_run=True)) == [["WOULD_RUN"]]
    assert not marker.exists()
    second = run_experiment(pipe, cache=cache)
    assert statuses(second) == [["MISS"]]
    assert load_value(second.branches[0]["result"]) == 12
    init.write_text("raise RuntimeError('must not import during discovery')\n")
    with pytest.raises(CacheMissError):
        run_experiment(pipe, cache=cache, require_cached=True)


def test_wildcard_import_tracks_submodules_exported_by_all(kit: StageKit, pkg: Package) -> None:
    name = f"tools_{pkg.name}"
    tools = pkg.dir.parent / name
    tools.mkdir()
    (tools / "__init__.py").write_text('__all__ = ["scale"]\n')
    scale = tools / "scale.py"
    scale.write_text("factor = 2\n")
    (pkg.dir / "wildcard.py").write_text(f"""
from praxic import python_stage
from {name} import *

@python_stage
def compute(inputs):
    return scale.factor * 3
""")
    try:
        compute = importlib.import_module(f"{pkg.name}.wildcard").compute
        cache = Cache(kit.root / "cache")

        def pipe(run):
            return {"result": compute(run)}

        assert load_value(run_experiment(pipe, cache=cache).branches[0]["result"]) == 6
        assert statuses(run_experiment(pipe, cache=cache, require_cached=True)) == [["HIT"]]
        scale.write_text("factor = 100\n")
        assert statuses(run_experiment(pipe, cache=cache, dry_run=True)) == [["WOULD_RUN"]]
        current = run_experiment(pipe, cache=cache)
        assert statuses(current) == [["MISS"]]
        assert load_value(current.branches[0]["result"]) == 300
    finally:
        sys.modules.pop(f"{name}.scale", None)
        sys.modules.pop(name, None)


def test_symlink_import_needs_explicit_tracking(kit: StageKit, pkg: Package) -> None:
    helpers = kit.root / "external"
    helpers.mkdir()
    (helpers / "__init__.py").write_text("")
    helper = helpers / "helper.py"
    helper.write_text("answer = 123\n")
    (pkg.dir.parent / "linked").symlink_to(helpers, target_is_directory=True)
    (pkg.dir / "linked_stage.py").write_text(f"""\
from praxic import python_stage

def compute(inputs):
    from linked.helper import answer
    return answer

auto = python_stage(compute)
explicit = python_stage(compute, hash_package=False, code_files=[{str(helpers)!r}])
""")
    mod = importlib.import_module(f"{pkg.name}.linked_stage")
    cache = Cache(kit.root / "cache")
    with pytest.raises(ValueError, match="symlink.*code_files"):
        run_experiment(lambda run: mod.auto(run), cache=cache, dry_run=True)

    def pipe(run):
        return {"value": load_value(mod.explicit(run))}

    assert run_experiment(pipe, cache=cache).branches[0]["value"] == 123
    (pkg.dir / "unrelated.py").write_text("x = 1\n")
    assert statuses(run_experiment(pipe, cache=cache)) == [["HIT"]]
    helper.write_text("answer = 456\n")
    assert run_experiment(pipe, cache=cache).branches[0]["value"] == 456


def test_file_stage_writes_every_declared_output(kit: StageKit, pkg: Package) -> None:
    cache = Cache(kit.root / "cache")

    def pipe(run: RunContext) -> dict[str, object]:
        rows = compare("rows", [3, 4])
        return {"files": pkg.mod.tabulate(run, rows=rows)}

    report = run_experiment(pipe, cache=cache)
    assert all(b.ok for b in report.branches), [b.error for b in report.branches]
    files = report.branches[1]["files"]
    assert set(files) == {"table", "total"}
    assert files["table"].path.read_text().splitlines() == ["0,0", "1,1", "2,4", "3,9"]
    assert files["total"].path.read_text() == "14"
    assert files["table"].path.parent == cache.objects_dir
    assert statuses(run_experiment(pipe, cache=cache)) == [["HIT"], ["HIT"]]
    assert pkg.calls_of("tabulate") == 2


def test_invalid_values_fail_and_are_not_stored(kit: StageKit, pkg: Package) -> None:
    cache = Cache(kit.root / "cache")
    report = run_experiment(lambda run: pkg.mod.broken(run), cache=cache, continue_on_error=True)
    assert not report.branches[0].ok
    assert cache.stats().request_count == 0


def test_settings_are_checked_before_anything_runs(kit: StageKit, pkg: Package) -> None:
    cache = Cache(kit.root / "cache")
    with pytest.raises(TypeError):
        run_experiment(lambda run: pkg.mod.echo(run, nope=1), cache=cache)
    with pytest.raises(TypeError):
        run_experiment(lambda run: pkg.mod.echo(run, value=kit.root), cache=cache)  # a path is not a setting
    assert pkg.calls_of("echo") == 0


def test_dry_run_value_is_a_placeholder(kit: StageKit, pkg: Package) -> None:
    cache = Cache(kit.root / "cache")

    def guarded(run: RunContext) -> dict[str, object]:
        art = pkg.mod.echo(run, value=3)
        return {"v": None if run.dry_run else load_value(art)}

    dry = run_experiment(guarded, cache=cache, dry_run=True)
    assert statuses(dry) == [["WOULD_RUN"]] and dry.branches[0]["v"] is None
    assert pkg.calls_of("echo") == 0

    # Reading the value without the guard stops the dry-run branch cleanly at that read.
    unguarded = run_experiment(lambda run: {"v": load_value(pkg.mod.echo(run, value=3))}, cache=cache,
                               dry_run=True)
    assert unguarded.branches[0].ok
    assert "echo" in unguarded.branches[0].dry_run_stopped
    raised: list[BaseException] = []

    def capture(run: RunContext) -> None:
        try:
            load_value(pkg.mod.echo(run, value=3))
        except BaseException as exc:  # noqa: BLE001
            raised.append(exc)

    run_experiment(capture, cache=cache, dry_run=True)
    assert len(raised) == 1 and isinstance(raised[0], DryRunPlaceholderError)
    assert pkg.calls_of("echo") == 0

    run_experiment(guarded, cache=cache)
    assert statuses(run_experiment(guarded, cache=cache, dry_run=True)) == [["HIT"]]


def test_choices_driven_by_a_stage_value(kit: StageKit, pkg: Package) -> None:
    """A value stage decides how many options a later `compare()` has; a parallel run finds
    them while running (its planning dry run stops at the value read)."""

    def pipe(run: RunContext) -> dict[str, object]:
        n = load_value(pkg.mod.echo(run, value=3))[0]
        rows = compare("rows", list(range(1, n + 1)))
        return {"total": pkg.mod.tabulate(run, rows=rows)["total"]}

    seq = run_experiment(pipe, cache=Cache(kit.root / "seq"))
    par = run_experiment(pipe, cache=Cache(kit.root / "par"), cores=2)
    for report in (seq, par):
        assert [(b.index, b.choice_labels) for b in report.branches] == [
            (0, {"rows": "1"}), (1, {"rows": "2"}), (2, {"rows": "3"})]
        assert [b["total"].path.read_text() for b in report.branches] == ["0", "1", "5"]
    dry = run_experiment(pipe, cache=Cache(kit.root / "dry"), dry_run=True)
    assert len(dry.branches) == 1 and dry.branches[0].dry_run_stopped
