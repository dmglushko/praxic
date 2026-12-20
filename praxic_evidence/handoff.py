"""Copy a complete, idle evidence store for review, excluding caches and launch logs."""

import tempfile
from pathlib import Path

from . import lineage
from .graph import View
from .records import require
from .science import Science
from .store import Store


def _write(path, content):
    path.write_bytes(content)
    path.chmod(0o400)


def export(source, key, destination, *, snapshot):
    """Keep the original inventory, including withdrawals and failed proofs."""
    return rebuild(source, destination, snapshot=snapshot, key=key, require_conclusion=True)


def rebuild(source, destination, *, snapshot, key=None, require_conclusion=False):
    """Check all record and blob IDs and publish a fresh, self-contained copy."""
    project = source if isinstance(source, Store) else Store(source)
    target = Path(destination).absolute()
    require(snapshot, "Supply the trusted inventory pin")
    require(
        not target.exists() and not target.is_symlink(),
        "Choose a new destination",
        "destination_exists",
    )
    require(
        not target.resolve().is_relative_to(project.path.resolve()),
        "Choose a location outside .praxic",
        "invalid_argument",
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        copy = Store(Path(tmp) / "copy")
        copy.root.mkdir(mode=0o700)
        copy.init()
        with project.copying(copy, snapshot):
            names = {entry.name for entry in (project.path / "blobs").iterdir()}
            for name in names:
                project.transfer_blob(name, copy)
                (copy.path / "blobs" / name).chmod(0o400)
            view = View(copy)
            lineage.check_archive(lineage.references(view), names)
            result = {
                "snapshot": snapshot,
                "records": view.records.count,
                "blobs": len(names),
            }
            if key is None:
                result["destination"] = str(target)
            else:
                status = Science(copy).status(key, snapshot=snapshot)
                if require_conclusion:
                    require(status["role"] == "Conclusion", "Select a checked conclusion")
                else:
                    require(status["kind"] == "science_statement", "Select a statement")
                _write(copy.root / "conclusion.id", (key + "\n").encode())
                result.update(conclusion=key, status=status["status"])
                for folder in ("tmp", "locks"):
                    (copy.path / folder).rmdir()
        require(not target.exists() and not target.is_symlink(), "Destination changed")
        copy.root.rename(target)
    return result
