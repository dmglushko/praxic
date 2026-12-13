"""Pack only explicitly declared files and snapshot the same bytes we check."""

from __future__ import annotations

import json
import os
import stat
from contextlib import ExitStack, contextmanager
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Iterable, Iterator

from ._format import _validate_hex64
from ._evidence import load_json
from .reproduction import _index
from .verification import verify

_FORMAT = "praxic-replay"
_VERSION = 1
_File = str | os.PathLike[str]


def _relative(value: str) -> str:
    """Require one unambiguous relative POSIX name, including in an imported manifest."""
    if (not isinstance(value, str) or not value or value.startswith("/") or "\\" in value
            or any(c in value for c in ("\0", "\n", "\r"))
            or any(part in {"", ".", ".."} for part in value.split("/"))):
        raise ValueError(f"Expected a relative file name without traversal, got {value!r}")
    return value


@contextmanager
def _publish(destination: Path) -> Iterator[Path]:
    """Only publish a completed directory. Never merge with an existing run."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    if os.path.lexists(destination):
        raise FileExistsError(f"Choose a new directory, {destination} already exists")
    with TemporaryDirectory(prefix=".praxic-", dir=destination.parent) as temp:
        work = Path(temp)
        yield work
        if os.path.lexists(destination):
            raise FileExistsError(f"{destination} appeared during publication")
        work.rename(destination)


def _copy_file(root: Path, name: str, dest: Path, *, executable: bool | None = None) -> tuple[str, bool]:
    """Pin each component, reject special files and hash bytes while copying."""
    parts = _relative(name).split("/")
    with ExitStack() as stack:
        def opened(path: Path | str, flags: int, parent: int | None = None) -> int:
            fd = os.open(path, flags | os.O_NOFOLLOW, dir_fd=parent)
            stack.callback(os.close, fd)
            return fd

        parent = opened(root, os.O_DIRECTORY)
        for part in parts[:-1]:
            parent = opened(part, os.O_DIRECTORY, parent)
        fd = opened(parts[-1], os.O_RDONLY | os.O_NONBLOCK, parent)
        mode = os.fstat(fd).st_mode
        if not stat.S_ISREG(mode):
            raise ValueError(f"Expected a regular file for {name!r}")
        if executable is None:
            executable = bool(mode & 0o111)
        dest.parent.mkdir(parents=True, exist_ok=True)
        digest = sha256()
        with dest.open("xb") as out:
            while chunk := os.read(fd, 1024 * 1024):
                digest.update(chunk)
                out.write(chunk)
        dest.chmod(0o700 if executable else 0o600)
        return digest.hexdigest(), executable


def _validate(manifest: Any) -> None:
    if (not isinstance(manifest, dict)
            or set(manifest) != {"format", "version", "script", "baseline_sha256", "protocol_sha256", "files"}
            or manifest["format"] != _FORMAT or type(manifest["version"]) is not int
            or manifest["version"] != _VERSION):
        raise ValueError("Invalid or unsupported replay manifest")
    if not all(_validate_hex64(manifest[k]) for k in ("baseline_sha256", "protocol_sha256")):
        raise ValueError("Invalid replay digest")
    if not isinstance(manifest["files"], list):
        raise ValueError("Expected replay file list")
    names: set[str] = set()
    for entry in manifest["files"]:
        if (not isinstance(entry, dict) or set(entry) != {"path", "executable", "sha256"}
                or type(entry["executable"]) is not bool or not _validate_hex64(entry["sha256"])):
            raise ValueError("Invalid replay file declaration")
        name = _relative(entry["path"])
        if name in names:
            raise ValueError(f"Duplicate replay file {name!r}")
        names.add(name)
    if _relative(manifest["script"]) not in names:
        raise ValueError("The replay script must be one of the declared files")


def _summary(snapshot: Path, manifest: dict[str, Any], digest: str) -> dict[str, Any]:
    baseline = snapshot / "baseline.json"
    _index(baseline.read_bytes())  # Require a full baseline that can be compared by branch.
    checks = verify(baseline, snapshot / "protocol.json")
    return {
        "status": "ready", "manifest_sha256": digest, "script": manifest["script"],
        "baseline_sha256": manifest["baseline_sha256"], "protocol_sha256": manifest["protocol_sha256"],
        "baseline_status": checks["status"], "files": manifest["files"],
    }


def pack_replay(
    baseline: _File,
    destination: _File,
    *,
    script: _File,
    protocol: _File,
    inputs: Iterable[_File] = (),
    root: _File = ".",
) -> dict[str, Any]:
    """Snapshot a saved report, independent checks and explicit project files. No code runs."""
    if isinstance(inputs, (str, os.PathLike)):
        raise TypeError("Pass inputs as a sequence of file names")
    supplied_root = Path(root).absolute()
    project = supplied_root.resolve(strict=True)

    def relative(path: _File) -> str:
        value = Path(path)
        if value.is_absolute():
            # Only resolve the root the caller chose. Never follow links in a
            # file name, even if a link happens to point inside the project.
            value = value.relative_to(supplied_root if value.is_relative_to(supplied_root) else project)
        return _relative(value.as_posix())

    script_name = relative(script)
    names = [script_name, *(relative(file) for file in inputs)]
    if len(set(names)) != len(names):
        raise ValueError("Every project file should be declared once")
    report = Path(baseline)
    if report.is_dir():
        report /= "report.json"
    spec = Path(protocol)
    with _publish(Path(destination)) as work:
        baseline_hash, _ = _copy_file(report.parent.resolve(strict=True), report.name,
                                      work / "baseline.json", executable=False)
        protocol_hash, _ = _copy_file(spec.parent.resolve(strict=True), spec.name,
                                      work / "protocol.json", executable=False)
        files = []
        for name in sorted(names):
            digest, executable = _copy_file(project, name, work / "files" / name)
            files.append({"path": name, "sha256": digest, "executable": executable})
        manifest = {
            "format": _FORMAT, "version": _VERSION, "script": script_name, "files": files,
            "baseline_sha256": baseline_hash, "protocol_sha256": protocol_hash,
        }
        raw = (json.dumps(manifest, sort_keys=True, indent=2) + "\n").encode()
        (work / "manifest.json").write_bytes(raw)
        return _summary(work, manifest, sha256(raw).hexdigest())


def _snapshot(directory: Path, snapshot: Path, expected_sha256: str | None) -> dict[str, Any]:
    """Check all declared files as they enter a private, initially empty snapshot."""
    directory = directory.resolve(strict=True)
    manifest_file = snapshot / "manifest.json"
    digest, _ = _copy_file(directory, "manifest.json", manifest_file, executable=False)
    if expected_sha256 is not None and digest != expected_sha256:
        raise ValueError("Replay manifest does not match the expected SHA-256")
    manifest = load_json(manifest_file.read_bytes())
    _validate(manifest)
    for name in ("baseline", "protocol"):
        filename = f"{name}.json"
        actual, _ = _copy_file(directory, filename, snapshot / filename, executable=False)
        if actual != manifest[f"{name}_sha256"]:
            raise ValueError(f"SHA-256 mismatch for {filename}")
    for entry in manifest["files"]:
        name = f"files/{entry['path']}"
        actual, _ = _copy_file(directory, name, snapshot / name, executable=entry["executable"])
        if actual != entry["sha256"]:
            raise ValueError(f"SHA-256 mismatch for {name}")
    return _summary(snapshot, manifest, digest)


def check_replay(directory: _File, *, expected_sha256: str | None = None) -> dict[str, Any]:
    """Validate a replay package without running its code. Reject any digest mismatch."""
    with TemporaryDirectory(prefix="praxic-check-") as temp:
        return _snapshot(Path(directory), Path(temp), expected_sha256)
