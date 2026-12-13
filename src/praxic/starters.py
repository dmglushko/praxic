"""Create portable, editable workflow projects without running module code."""

from __future__ import annotations

import json
from pathlib import Path

from ._starters import EXPERIMENTS
from .config import new_config, validate_config
from .presets import preset_catalog, preset_protocol

_RUN = "praxic workflow run workflow.json --out run"
_REVIEW = "praxic review run --protocol review.json"

_MAIN = '''

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", required=True)
    parser.add_argument("--method", required=True)
    parser.add_argument("--checkpoint", type=int, required=True)
    parser.add_argument("--result", required=True)
    parser.add_argument("--info")
    args = parser.parse_args()
    with open(args.data, encoding="utf-8") as file:
        data = json.load(file)
    result = measure(data, args.method, args.checkpoint)
    for path in (args.result, args.info):
        if path:
            with open(path, "w", encoding="utf-8") as file:
                json.dump(result, file, allow_nan=False)


if __name__ == "__main__":
    main()
'''


def create_project(destination: str | Path, *, preset: str | None = None, profile: str | None = None,
                   library: str | Path | None = None, starter: str | None = None,
                   sha256: str | None = None) -> dict:
    """Write a new project directory. Refuse existing paths, including empty directories."""
    root = Path(destination)
    if any(value is not None for value in (library, starter, sha256)):
        if library is None or starter is None or sha256 is None:
            raise ValueError("provide --library, --starter ID@VERSION and --sha256 together")
        if preset is not None or profile is not None:
            raise ValueError("a library starter cannot override --preset or --profile")
        from .starter_library import _read_starter

        entry = _read_starter(library, starter, sha256, root)
        return {"status": "created", "directory": str(root), "starter": starter, "sha256": sha256,
                "title": entry["title"], "publisher_verified": False,
                "files": [record["path"] for record in entry["files"]], "run": _RUN, "review": _REVIEW}
    preset = "generic" if preset is None else preset
    profile = "research" if profile is None else profile
    config = validate_config({**new_config(), "preset": preset, "profile": profile})
    experiment = EXPERIMENTS[preset]
    doc = preset_catalog()[preset]
    case = {key: experiment.data[key] for key in doc["match"]}
    metrics = doc["metrics"]
    progress = metrics["progress"]["column"]
    units = {role: metric["unit"] for role, metric in metrics.items()}
    protocol = preset_protocol(doc, baseline=experiment.methods[0], candidate=experiment.methods[1],
                               cases=[case], units=units, budget=experiment.budget)
    manifest = {
        "praxic_module": 1, "name": preset, "version": "1.0.0", "description": doc["title"],
        "runtime": "python", "entry": "experiment.py",
        "inputs": {"data": {"type": "file/json"}},
        "outputs": {"result": {"type": "report/json", "ext": ".json"}},
        "settings": {
            "method": {"type": "str", "choices": experiment.methods},
            "checkpoint": {"type": "int", "min": experiment.checkpoints[0],
                           "max": experiment.checkpoints[1], "description": metrics["progress"]["description"]},
        },
        "metrics": {
            metrics[role]["column"]: {"unit": units[role], "direction": (
                "maximize" if metrics[role]["direction"] == "higher" else "minimize")}
            for role in ("quality", "cost")
        },
    }
    workflow = {
        "praxic_workflow": 1,
        "inputs": {"data": {"path": "data.json", "type": "file/json"}},
        "sweeps": {"method": experiment.methods, progress: experiment.checkpoints},
        "nodes": {"experiment": {
            "module": "experiment", "inputs": {"data": "inputs.data"},
            "settings": {"method": {"sweep": "method"}, "checkpoint": {"sweep": progress}},
        }},
        "labels": {**case, **{column: units[role] for role, column in protocol["unit_columns"].items()}},
        "artifacts": {"result": "experiment.result"},
        "metrics": {key: f"experiment.{key}" for key in manifest["metrics"]},
    }
    cost = ("Times are local perf_counter seconds. Cached results reuse the original timing. "
            "These tiny timings are noisy." if units["cost"] == "s" else
            f"{metrics['cost']['description']} Cost does not measure elapsed time.")
    readme = f"""# {doc['title']}

From this directory with Praxic installed, run the workflow and review it.

```sh
{_RUN}
{_REVIEW}
```

{experiment.notes}

Review selects the best observed {metrics['quality']['column']} for each method
within {experiment.budget} {units['cost']}. Each checkpoint starts from scratch.
{cost} This is one toy case.

Edit data.json or experiment/experiment.py and run again with a fresh output
directory. Use that directory in both commands. Adjust sweeps in workflow.json
and setting limits in experiment/module.json together. If the case changes,
update its labels in workflow.json and its match values in review.json.
"""
    files = {
        "workflow.json": workflow, "praxic.json": config, "review.json": protocol,
        "data.json": experiment.data, "experiment/module.json": manifest,
        "experiment/experiment.py": "import argparse\nimport json\n\n\n" + experiment.source + _MAIN,
        "README.md": readme,
    }
    root.mkdir(parents=True, exist_ok=False)
    (root / "experiment").mkdir()
    for name, value in files.items():
        with (root / name).open("x", encoding="utf-8") as file:
            file.write(value if isinstance(value, str) else json.dumps(value, indent=2, allow_nan=False) + "\n")
    return {"status": "created", "directory": str(root), "preset": preset, "profile": profile,
            "files": list(files), "run": _RUN, "review": _REVIEW}
