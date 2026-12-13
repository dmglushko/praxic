"""Code-hash invalidation for compiled stages: the executable's bytes and the shared libraries it
links directly are part of the request key; a rebuild that writes the same output still lets
downstream stages hit. Builds tiny C fixtures (`tests/fixtures/native/`) with the host compiler."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent / "fixtures"))

from praxic import Artifact, Cache, RunContext, Stage, run_experiment
from stagekit import (
    NATIVE_DIR,
    StageKit,
    build_shared_library,
    compile_c,
    native_toolchain,
    setup_kit,
    statuses,
)


@pytest.fixture
def kit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> StageKit:
    return setup_kit(tmp_path, monkeypatch)

pytestmark = pytest.mark.skipif(native_toolchain() is not None, reason=str(native_toolchain()))


class NativeBuild:
    """Builds `bin/stage_main` linked against libraries in `lib/` (found through its rpath)."""

    def __init__(self, root: Path) -> None:
        self.lib_dir = root / "lib"
        self.lib_dir.mkdir()
        self.exe = root / "bin" / "stage_main"
        self.log = root / "native.log"

    def lib(self, name: str, *flags: str) -> Path:
        return build_shared_library(NATIVE_DIR / f"{name}.c", self.lib_dir / f"{name}.so", *flags)

    def executable(self, link: str = "fx", *flags: str) -> Path:
        staged = self.exe.with_name("stage_main.new")
        compile_c([NATIVE_DIR / "stage_main.c"], staged, f"-L{self.lib_dir}", f"-l{link}",
                  f"-Wl,-rpath,{self.lib_dir}", *flags)
        os.replace(staged, self.exe)
        return self.exe

    def stage(self, **options) -> Stage:
        log = self.log
        return Stage(
            name="native",
            executable=self.exe,
            output_specs={"out": ".txt"},
            build_command=lambda c: [str(c.executable), str(c.outputs["out"]), str(c.settings["tag"]), str(log)],
            **options,
        )

    def runs(self) -> int:
        return len(self.log.read_text().splitlines()) if self.log.exists() else 0


@pytest.fixture
def native(kit: StageKit) -> NativeBuild:
    return NativeBuild(kit.root)


def _pipe(native_stage: Stage, down: Stage):
    def pipe(run: RunContext) -> dict[str, Artifact]:
        n = run.run_stage(native_stage, settings={"tag": "t"})
        return {"native": n, "down": run.run_stage(down, inputs={"inp": n}, settings={"tag": "down"})}

    return pipe


def test_direct_libraries_are_tracked_and_os_libraries_are_not(native: NativeBuild) -> None:
    native.lib("libfx")
    native.executable()
    libs = dict(native.stage().tracked_shared_libs())
    assert set(libs) == {"libfx.so"}, libs  # libc and the dynamic loader are left out
    assert libs["libfx.so"].resolve() == (native.lib_dir / "libfx.so").resolve()
    assert native.stage(track_shared_libs=False).tracked_shared_libs() == []


def test_rebuilt_executable_invalidates_its_stage_but_not_identical_downstream(
    kit: StageKit, native: NativeBuild
) -> None:
    cache = Cache(kit.root / "cache")
    native.lib("libfx")
    native.executable("fx", "-DSTAGE_VARIANT=1")
    down = kit.stage("down")

    r1 = run_experiment(_pipe(native.stage(), down), cache=cache)
    assert statuses(r1) == [["MISS", "MISS"]]
    assert r1.branches[0].outputs["native"].path.read_text() == "t:fx\n"
    assert statuses(run_experiment(_pipe(native.stage(), down), cache=cache)) == [["HIT", "HIT"]]

    old_bytes = native.exe.read_bytes()
    native.executable("fx", "-DSTAGE_VARIANT=2")
    assert native.exe.read_bytes() != old_bytes
    r2 = run_experiment(_pipe(native.stage(), down), cache=cache)
    assert statuses(r2) == [["MISS", "HIT"]]
    assert native.runs() == 2 and kit.tags("down") == ["down"]
    assert r1.branches[0].stages[0].request_key != r2.branches[0].stages[0].request_key


def test_same_bytes_reinstalled_executable_keeps_hits(kit: StageKit, native: NativeBuild) -> None:
    cache = Cache(kit.root / "cache")
    native.lib("libfx")
    native.executable()
    stage = native.stage()
    pipe = lambda run: run.run_stage(stage, settings={"tag": "t"})
    assert statuses(run_experiment(pipe, cache=cache)) == [["MISS"]]
    copy = native.exe.with_name("copy")
    copy.write_bytes(native.exe.read_bytes())
    copy.chmod(0o755)
    os.replace(copy, native.exe)
    assert statuses(run_experiment(pipe, cache=cache)) == [["HIT"]]
    assert native.runs() == 1


def test_rebuilt_direct_library_invalidates_the_stage(kit: StageKit, native: NativeBuild) -> None:
    cache = Cache(kit.root / "cache")
    native.lib("libfx", "-DFX_SALT=1")
    native.executable()
    down = kit.stage("down")
    pipe = _pipe(native.stage(), down)
    assert statuses(run_experiment(pipe, cache=cache)) == [["MISS", "MISS"]]

    # Library rebuilt with different bytes but the same behavior: the stage reruns (its code
    # hash changed although the executable did not), the downstream stage hits.
    exe_bytes = native.exe.read_bytes()
    native.lib("libfx", "-DFX_SALT=2")
    r2 = run_experiment(pipe, cache=cache)
    assert native.exe.read_bytes() == exe_bytes
    assert statuses(r2) == [["MISS", "HIT"]]
    assert native.runs() == 2

    # Library rebuilt with new behavior: both rerun and see the new output.
    native.lib("libfx", "-DFX_SALT=2", '-DFX_VALUE="fy"')
    r3 = run_experiment(pipe, cache=cache)
    assert statuses(r3) == [["MISS", "MISS"]]
    assert r3.branches[0].outputs["down"].path.read_text() == "t:fy\n>down"

    # Going back to an earlier library build hits that build's entries again.
    native.lib("libfx", "-DFX_SALT=1")
    assert statuses(run_experiment(pipe, cache=cache)) == [["HIT", "HIT"]]
    assert native.runs() == 3


def test_untracked_libraries_do_not_invalidate(kit: StageKit, native: NativeBuild) -> None:
    cache = Cache(kit.root / "cache")
    native.lib("libfx", "-DFX_SALT=1")
    native.executable()
    stage = native.stage(track_shared_libs=False)
    pipe = lambda run: run.run_stage(stage, settings={"tag": "t"})
    assert statuses(run_experiment(pipe, cache=cache)) == [["MISS"]]
    native.lib("libfx", "-DFX_SALT=2")
    assert statuses(run_experiment(pipe, cache=cache)) == [["HIT"]]


def test_only_direct_dependencies_are_tracked(kit: StageKit, native: NativeBuild) -> None:
    cache = Cache(kit.root / "cache")
    native.lib("libinner", "-DINNER_SALT=1")
    native.lib("libouter", f"-L{native.lib_dir}", "-linner", f"-Wl,-rpath,{native.lib_dir}")
    native.executable("outer")
    stage = native.stage()
    assert set(dict(stage.tracked_shared_libs())) == {"libouter.so"}
    pipe = lambda run: run.run_stage(stage, settings={"tag": "t"})
    r1 = run_experiment(pipe, cache=cache)
    assert statuses(r1) == [["MISS"]]
    assert r1.branches[0].stages[0].outputs["out"].path.read_text() == "t:inner\n"

    # A transitive dependency is not part of the code hash (documented limit).
    native.lib("libinner", "-DINNER_SALT=2")
    assert statuses(run_experiment(pipe, cache=cache)) == [["HIT"]]
    # The direct dependency is.
    native.lib("libouter", f"-L{native.lib_dir}", "-linner", f"-Wl,-rpath,{native.lib_dir}", "-DUNUSED_SALT=1",
               "-g")
    assert statuses(run_experiment(pipe, cache=cache)) == [["MISS"]]
