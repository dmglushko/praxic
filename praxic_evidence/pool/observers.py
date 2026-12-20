"""Probe only the selected task on the allocation. Readers use its saved observation."""

from __future__ import annotations

import os
import re
from pathlib import Path

from .. import worker
from ..policy import Policy
from ..records import nonempty, require
from ..store import canonical, parse

PER_TASK = {"libraries", "spack", "hwloc"}


def selected(policy, task):
    probes = task.probes or {}
    return {k for k in policy.record if k == "hwloc" or probes.get(k)}


def collect(names, task, cpus, programs, *, blobs=None):
    """Rebind for hwloc. Restore the allocation mask before the next task or fork."""
    previous = os.sched_getaffinity(0)
    try:
        policy = Policy(record=sorted(names - {"spack"}), placement={"cpus": cpus})
        facts = policy.observe(task.probes)
        observation = {"facts": facts}
        if "spack" in names:
            from ..instruments import spack

            path, binary = task.probes["spack"]
            record = spack.collect(Path(path), Path(binary), include_lock=True)
            lock = record.pop("spack_lock")
            observation["spack_lock"] = lock
            facts["spack"] = record
        verify(observation, names, task, cpus, programs)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        message = worker._describe(exc)
        if isinstance(exc, OSError) and exc.filename:
            message += f" ({exc.filename})"
        return {"error": message[:2048]}
    finally:
        os.sched_setaffinity(0, previous)
    if "spack" in names and blobs is not None:
        # A claim is publishable only after the referenced bytes are durable.
        observation["spack_lock"] = blobs.put_blob(canonical(lock))
    return observation


def verify(observation, names, task, cpus, programs, *, blobs=None):
    """Check all declared observations against the assignment without opening probe paths."""
    require(isinstance(observation, dict), "Missing task observations", "corrupt")
    if "error" in observation:
        require(
            observation.keys() == {"error"} and nonempty(observation["error"]),
            "Malformed probe failure",
            "corrupt",
        )
        return
    fields = {"facts", "spack_lock"} if "spack" in names else {"facts"}
    facts = observation["facts"]
    require(
        observation.keys() == fields and isinstance(facts, dict) and facts.keys() == names,
        "Inconsistent task observers",
        "corrupt",
    )
    if "libraries" in names:
        libraries = facts["libraries"]
        require(
            isinstance(libraries, dict)
            and libraries.keys() == task.probes["libraries"].keys()
            and all(re.fullmatch("[0-9a-f]{64}", v) for v in libraries.values()),
            "Inconsistent library fingerprints",
            "corrupt",
        )
    if "hwloc" in names:
        from ..instruments import hwloc

        record = facts["hwloc"]
        expected = hwloc.binding(record["topology"], cpus, record["version"])
        require(
            nonempty(record["version"]) and canonical(record) == canonical(expected),
            "Inconsistent task topology or CPU mask",
            "corrupt",
        )
    if "spack" in names:
        from ..instruments import spack

        record = facts["spack"]
        manifest = {k: record[k] for k in ("schema", "spec_digest", "help_probe", "observed")}
        lock = observation["spack_lock"]
        if blobs is not None:
            require(lock == record["lock_digest"], "Inconsistent Spack lock reference", "corrupt")
            lock = parse(blobs.blob(lock))
        manifest["spack_lock"] = lock
        program = programs.get(task.probes["spack"][1])
        require(
            canonical(record) == canonical(spack.describe(manifest))
            and (
                not program
                or record["observed"]["executable_digest"] == program["executable_digest"]
            ),
            "Inconsistent Spack evidence or pinned executable",
            "corrupt",
        )


def assignment(wid, name, cpus, devices):
    """This process may wait on multiple shared computations on distinct masks."""
    return wid, name, tuple(cpus), tuple(devices)


def changed_while_waiting(state, event, result):
    """Poll remote ownership with a saved observation, then recheck before accepting."""
    if "observation" not in event:
        return False
    key = assignment(event["worker"], event["task"], event["cpus"], event["devices"])
    if result is None:
        state.hints.waiting_probes[key] = event["observation"]
        return False
    saved = state.hints.waiting_probes.pop(key, None)
    if saved is None:
        return False
    task = state.tasks[event["task"]]
    current = collect(
        selected(state.policy, task),
        task,
        event["cpus"],
        state.manifest["programs"],
        blobs=state.observation_blobs,
    )
    return current != saved
