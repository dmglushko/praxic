"""Copy a complete, idle evidence store for review, excluding caches and launch logs."""

import tempfile
from pathlib import Path

from .graph import View
from .records import require
from .science import Science
from .store import Store, canonical


def _write(path, content):
    path.write_bytes(content)
    path.chmod(0o400)


def export(source, key, destination, *, snapshot):
    """Keep the original inventory, including withdrawals and failed proofs."""
    return copy_inventory(source, key, destination, snapshot=snapshot, require_conclusion=True)


def copy_inventory(source, key, destination, *, snapshot, require_conclusion):
    """A review package can also select a proposal or a rejected control."""
    project = source if isinstance(source, Store) else Store(source)
    target = Path(destination).resolve()
    require(
        not target.exists() and not Path(destination).is_symlink(), "Use a new handoff directory"
    )
    require(not target.is_relative_to(project.path.resolve()), "Choose a location outside .praxic")
    view = View(project)
    view.require_complete()
    require(view.snapshot == snapshot, "Unexpected source inventory")
    before = Science(project).status(key, snapshot=snapshot)
    if require_conclusion:
        require(before["role"] == "Conclusion", "Select a checked conclusion")
    else:
        require(before["kind"] == "science_statement", "Select a statement")
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        copy = Store(Path(tmp) / "copy")
        copy.root.mkdir(mode=0o700)
        for folder in ("records", "blobs"):
            (copy.path / folder).mkdir(parents=True)
        ids = project.ids()
        for record_id in ids:
            data = project.get(record_id)
            del data["id"]
            _write(copy.path / "records" / f"{record_id}.json", canonical(data))
        names = [entry.name for entry in (project.path / "blobs").iterdir()]
        for name in names:
            _write(copy.path / "blobs" / name, project.blob(name))
        require(
            Science(copy).status(key, snapshot=snapshot) == before
            and ids == project.ids()
            and View(project).snapshot == snapshot,
            "The project changed during export",
        )
        _write(copy.root / "conclusion.id", (key + "\n").encode())
        copy.root.rename(target)
    return {
        "snapshot": snapshot,
        "conclusion": key,
        "status": before["status"],
        "records": len(ids),
        "blobs": len(names),
    }
