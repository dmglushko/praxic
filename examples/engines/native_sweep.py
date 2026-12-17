"""Worker entry point for one whole archived Poisson sweep in a fresh staging area."""

import hashlib
import json
import os
import sys
import zipfile
from pathlib import Path


def main():
    root = Path.cwd()
    build = root / "build"
    for program in build.iterdir():
        if program.name != "libpoisson_blake3.so":
            program.chmod(0o700)
    home = root / "home"
    home.mkdir()
    os.environ.update(
        HOME=str(home),
        PATH=f"{build}:/usr/bin:/bin",
        POISSON_BUILD_DIR=str(build),
        POISSON_BLAKE3_LIB=str(build / "libpoisson_blake3.so"),
        POISSON_CACHE_DIR=str(root / "aux-cache"),
        OMP_NUM_THREADS="1",
        OPENBLAS_NUM_THREADS="1",
        MKL_NUM_THREADS="1",
    )
    sys.path[:0] = [str(root / "python"), str(root)]
    from native_parallel import run_trial

    directory = root / "sweep"
    directory.mkdir()
    trial = run_trial(directory, int(sys.argv[1]))
    if (root / "python/poisson_runner/__init__.py") != Path(trial.pop("runner")).resolve():
        raise ValueError("Expected the archived runner in this stage")
    summary = {"case_id": "four-p2-meshes", **trial.pop("result"), **trial}
    (root / "reading.json").write_text(json.dumps(summary, allow_nan=False) + "\n")
    # Keep both complete native bundles. Also expose the field artifacts directly
    # so a later analysis can use their IDs without knowing the native file layout.
    wanted = {
        row["sha256"][name]: f"{name}-{i}.h5"
        for i, row in enumerate(trial["rows"])
        for name in ("mesh", "solution")
    }

    with zipfile.ZipFile(root / "poisson.zip", "x", compression=zipfile.ZIP_STORED) as archive:
        for folder in ("run", "analysis"):
            for path in sorted((directory / folder).rglob("*")):
                if not path.is_file() or path.name.endswith(".lock"):
                    continue
                archive.write(path, path.relative_to(directory))
                if folder == "run" and path.suffix == ".h5":
                    content = path.read_bytes()
                    label = wanted.pop(hashlib.sha256(content).hexdigest(), None)
                    if label:
                        (root / label).write_bytes(content)
    if wanted:
        raise ValueError("Unbundled native field artifacts")


if __name__ == "__main__":
    main()
