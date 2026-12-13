"""How the tests wrap `stage_program.py` as a `praxic.Stage` (standard library + praxic only, so
child processes such as `run_pipeline.py` and pool experiment scripts build the identical stage,
with the same code hash, as the test process)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from praxic import Stage

# Every setting the stage program understands, and its flag.
SETTING_FLAGS = {
    "tag": "--tag",
    "payload": "--payload",
    "sleep": "--sleep",
    "fail": "--fail",
    "skip_out": "--skip-out",
    "mutate_in": "--mutate-in",
    "done_at": "--done-at",
    "rendezvous": "--rendezvous",
    "peers": "--peers",
}


def cli_stage(bin_dir: Path, name: str, **options: Any) -> Stage:
    """`Stage.from_cli` around `<bin_dir>/<name>_bin`, with one `.txt` output `out`."""
    return Stage.from_cli(
        name,
        binary=Path(bin_dir) / f"{name}_bin",
        input_flags={"inp": "--in"},
        setting_flags=SETTING_FLAGS,
        output_flags={"out": "--out"},
        output_specs={"out": ".txt"},
        info_flag="--info-out",
        **options,
    )
