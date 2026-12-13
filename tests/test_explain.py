import json
import sys

import pytest

from praxic import Cache, Stage, explain, load_run, run_experiment
from praxic.cli import main


def test_changed_generator_same_bytes(tmp_path, capsys):
    cache = Cache(tmp_path / "cache")
    script = tmp_path / "generate.py"
    script.write_text("import sys\nopen(sys.argv[2], 'w').write('12')\n")
    producer = Stage.from_cli("generate", binary=sys.executable, extra_args=[str(script)], code_files=[script])
    reader = Stage.from_cli("double", binary=sys.executable, input_flags={"source": "--source"},
                            extra_args=["-c", "import sys;open(sys.argv[4], 'w').write(str(2*int(open(sys.argv[2]).read())))"])

    def pipeline(run):
        data = run.run_stage(producer)
        out = run.run_stage(reader, inputs={"source": data})
        return {"source": data, "value": int(out.path.read_text())}

    first = run_experiment(pipeline, cache=cache).save(tmp_path / "first")
    script.write_text(script.read_text() + "# different program, identical output\n")
    second = run_experiment(pipeline, cache=cache).save(tmp_path / "second")
    cache.clean(all_entries=True)
    assert load_run(second).one()["value"] == 24
    calls = explain(second, against=first)["branches"][0]["stages"]
    assert calls[0]["status"] == "MISS"
    assert calls[0]["previous"]["changed"] == ["executable or code files"]
    assert calls[0]["previous"]["same_outputs"]
    assert calls[1]["status"] == "HIT"
    assert calls[1]["previous"]["changed"] == []
    assert calls[1]["identity"]["inputs"]["source"] == calls[0]["content_ids"]["out"]
    assert main(["explain", str(second), "--against", str(first), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["branches"][0]["stages"] == calls
    assert main(["compare", str(first), str(second), "--match", "source",
                 "--metric", "value", "--better", "lower", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["pairs"][0]["direction"] == "unchanged"


def test_repeats_cannot_inherit_a_missing_output(tmp_path):
    cache = Cache(tmp_path / "cache")
    marker = tmp_path / "marker"
    script = """import sys
from pathlib import Path
marker = Path(sys.argv[1])
if not marker.exists():
    Path(sys.argv[3]).write_text('first run')
    marker.touch()
"""
    stage = Stage.from_cli("flaky", binary=sys.executable, extra_args=["-c", script, str(marker)])
    with pytest.raises(RuntimeError, match="expected output"):
        run_experiment(lambda run: run.run_stage(stage), cache=cache, repeats=2)
    assert not cache.inspect()
