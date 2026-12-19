"""Validate a local workflow without executing any of its programs."""

from pathlib import Path

from . import capture, worker
from .records import nonempty, require, typed
from .store import canonical, digest, parse

DEFAULT_STEPS = 100
# Records a step may cite to explain why it was chosen.
EXPLANATIONS = {"note", "artifact", "file_result", "result"}
DEFAULT_SECONDS = 3600
_OPTIONS = {
    "name",
    "argv",
    "code",
    "files",
    "inputs",
    "outputs",
    "conditions",
    "observed",
    "timeout",
    "cache",
    "cache_name",
    "refresh_reason",
    "about",
    "reason",
}


class _Snapshot:
    """Apply one staging limit across local files and upstream artifacts, even at preview."""

    def __init__(self, store):
        self.store = store
        self.size = 0

    def charge(self, size):
        self.size += size
        require(
            self.size <= capture.MAX_TOTAL_FILE_BYTES,
            "Staged inputs exceed 256 MiB",
            "file_too_large",
        )

    def put_blob(self, data):
        self.charge(len(data))
        return digest(data) if self.store is None else self.store.put_blob(data)


def _paths(step, key):
    items = step.get(key, [])
    require(
        isinstance(items, list) and all(nonempty(i) for i in items),
        f"{key} must be a list of nonempty strings",
        "invalid_plan",
    )
    return items


def limits(max_steps, wall_seconds):
    for field, value in (("max_steps", max_steps), ("wall_seconds", wall_seconds)):
        require(
            type(value) is int and value > 0, f"{field} must be a positive integer", "invalid_plan"
        )


def validate(step, previous=None):
    """Check all syntax and backward references before launching the first static step."""
    require(
        isinstance(step, dict) and step.keys() <= _OPTIONS, "Unknown step fields", "invalid_plan"
    )
    require(nonempty(step.get("name")), "A step needs a name", "invalid_plan")
    argv = capture._argv(step.get("argv"))
    require(
        Path(argv[0]).is_absolute(), "A workflow needs an absolute runtime path", "invalid_plan"
    )
    code, files, outputs = (_paths(step, k) for k in ("code", "files", "outputs"))
    inputs = step.get("inputs", {})
    require(isinstance(inputs, dict), "inputs maps staged paths to artifacts", "invalid_plan")
    worker.check_paths(code, [*files, *inputs], outputs)
    for source in inputs.values():
        if isinstance(source, dict) and previous is not None:
            require(
                set(source) == {"step", "output"}
                and nonempty(source["step"])
                and nonempty(source["output"])
                and source["output"] in previous.get(source["step"], ()),
                "Expected the declared output of an earlier step",
                "invalid_plan",
            )
        else:
            require(nonempty(source), "Expected an input artifact ID", "invalid_plan")
    require(isinstance(step.get("conditions", {}), dict), "conditions must be a JSON object")
    require(isinstance(step.get("observed", {}), dict), "observed must be a JSON object")
    timeout = step.get("timeout", DEFAULT_SECONDS)
    require(
        type(timeout) is int and 0 < timeout <= 2**31 - 1, "timeout must be positive whole seconds"
    )
    mode = step.get("cache", "off")
    require(mode in ("use", "read_only", "refresh", "off"), "Unknown cache mode", "invalid_plan")
    if mode != "off":
        for token in argv[1:]:
            path = Path(token.split("=", 1)[-1] if token.startswith("-") else token)
            require(
                not path.is_absolute() and ".." not in path.parts,
                "Cacheable steps require staged paths after argv[0]. Declare code and files "
                "relative to the step directory, or set cache to off.",
                "invalid_plan",
            )
    if step.get("cache_name") is not None:
        require(nonempty(step["cache_name"]) and mode != "off", "Set a cache mode for this name")
    if mode == "refresh":
        require(nonempty(step.get("refresh_reason")), "Explain this cache refresh")
    else:
        require(step.get("refresh_reason") is None, "refresh_reason requires refresh mode")
    if _paths(step, "about") or step.get("reason") is not None:
        require(nonempty(step.get("reason")), "Explain the decision behind this step")
    canonical(step)


def load(path):
    plan = parse(capture._read_file(str(path), 1 << 20))
    require(
        isinstance(plan, dict)
        and plan.keys() <= {"max_steps", "wall_seconds", "steps"}
        and isinstance(plan.get("steps"), list)
        and plan["steps"],
        "Expected a workflow with a nonempty steps array",
        "invalid_plan",
    )
    limits(plan.get("max_steps", DEFAULT_STEPS), plan.get("wall_seconds", DEFAULT_SECONDS))
    previous = {}
    for step in plan["steps"]:
        validate(step, previous)
        require(step["name"] not in previous, "Duplicate step name", "invalid_plan")
        previous[step["name"]] = {*capture.STREAMS, *step.get("outputs", [])}
    return plan


def resolve(step, available):
    """Substitute already-known upstream artifacts. Never execute to fill in a gap."""
    values = {}
    for path, src in step.get("inputs", {}).items():
        if isinstance(src, dict):
            if src["step"] not in available:
                return None
            src = available[src["step"]][src["output"]]
        values[path] = src
    return {**step, "inputs": values}


def prepare(view, cwd, step, *, preview):
    """Record the exact inputs to stage, separately from the step's submission identity."""
    files, code = step.get("files", []), step.get("code", [])
    for name in files + code:
        source = cwd / name
        require(
            source.resolve(strict=True) == source,
            f"Symlink in declared input {name}",
            "unsafe_path",
        )
    snapshot = _Snapshot(view.store if not preview else None)
    fields = capture.prepare(
        snapshot,
        step["argv"],
        cwd=cwd,
        code=code,
        inputs=files,
        conditions=step.get("conditions", {}),
        timeout=step.get("timeout", DEFAULT_SECONDS),
    )
    # These are worker observations, deliberately outside flow_cache.identity.
    if "observed" in step:
        fields["observed"] = step["observed"]
    for name, key in sorted(step.get("inputs", {}).items()):
        parent = typed(view, key, "artifact")
        data = capture.read_artifact(view, parent)
        require(len(data) <= capture.MAX_FILE_BYTES, "Upstream file too large", "file_too_large")
        snapshot.charge(len(data))
        fields["inputs"].append({"path": name, "blob": parent["blob"], "artifact": key})
    fields.update(
        step=step["name"],
        outputs=sorted(step.get("outputs", [])),
        cache=step.get("cache", "off"),
        cache_name=step.get("cache_name"),
        refresh_reason=step.get("refresh_reason"),
        about=step.get("about", []),
        reason=step.get("reason"),
        nonce=None,
        token=None,
        retry_of=None,
    )
    for key in fields["about"]:
        require(
            view.get(key)["kind"] in EXPLANATIONS,
            "Use a note, artifact, file Result or Result to explain the choice",
        )
    return fields
