"""Measure after every half-life or every second half-life until the threshold is met."""

import json

from praxic_evidence.pool import Task


def expand(task, outputs):
    if json.loads(outputs["next.json"])["excess"] <= task.step["conditions"]["stop_at"]:
        return
    if task.id == "seed":
        intervals, index = [1, 2], 1
    else:
        intervals = [int(task.step["argv"][-1])]
        index = int(task.id.split("_")[-1]) + 1
    for interval in intervals:
        step = {
            "name": "cool",
            "argv": [*task.step["argv"][:-1], str(interval)],
            "code": ["cool.py"],
            "inputs": {"state.json": {"step": task.id, "output": "next.json"}},
            "outputs": ["next.json"],
            "conditions": task.step["conditions"],
        }
        yield Task(f"every{interval}_{index}", step, task.resources, repeatable=True, expand=True)
