"""Frozen worker-side decisions for the dynamic and adaptive payloads."""

from praxic_evidence.pool import Task


def _child(task, name, *, expand=False):
    argv = task.step["argv"].copy()
    argv[argv.index("--name") + 1] = name
    if "--parent" in argv:
        argv[argv.index("--parent") + 1] = task.id
    else:
        argv.extend(["--parent", task.id])
    inputs = {task.id: {"step": task.id, "output": "out"}}
    return Task(
        name,
        {**task.step, "name": name, "argv": argv, "inputs": inputs},
        repeatable=task.repeatable,
        expand=expand,
    )


def expand(task, outputs):
    first_byte = outputs["out"][0]
    if task.id.startswith("probe"):
        index = task.id.removeprefix("probe")
        return [_child(task, f"task{index}_{j}") for j in range(2 + first_byte % 4)]

    limits = task.step["conditions"]
    next_step = int(task.id.removeprefix("step")) + 1
    if first_byte % limits["target_mod"] == 0 or next_step >= limits["max_steps"]:
        return []
    return [_child(task, f"step{next_step}", expand=True)]
