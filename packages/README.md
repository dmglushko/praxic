# Standalone components

`praxic-cache`, `praxic-resident` and `praxic-review` ship copies of modules
from `src/praxic` under their own import names (`praxic_cache`,
`praxic_resident`, `praxic_review`). Each one installs, imports and
uninstalls without the full `praxic` package or the other components.

## Module lists

Each `setup.py` names the modules its distribution copies, and `api.py`
becomes the package `__init__.py`. When building from a checkout,
`_component.py` stages these files under `_src/` and writes `LICENSE` and
`VERSION`. Building from an unpacked sdist skips this step because the sdist
already contains the staged copy.

To add a module to a component, add it to the tuple in `setup.py`, export
it from `api.py` if it is public, and run

```sh
python -m pytest -q tests/test_components.py
```

## Boundary checks

`tests/test_components.py` reads the module lists from `setup.py` and checks
that:

- relative imports resolve inside the component and nothing imports
  `praxic` or another component by absolute name. Imports under
  `if TYPE_CHECKING:` are ignored. The few lazy imports that leave a
  component on paths it never takes are listed in `OUTSIDE` with a reason.
- every third-party import is declared in the component's `pyproject.toml`.
- the staged package, every console command's `--help` and every module
  import with only the standard library and required dependencies. A module
  may fail only for want of a declared extra, such as `blake3` or `mcp` in
  Review.
- Resident declares no dependencies, extras or commands.
- Review declares no required dependencies, includes no Studio module and
  does not start processes (`subprocess`, `multiprocessing`, `os.system`,
  `os.exec*`, `os.spawn*`, `os.fork` and similar).
- distribution, import and command names do not collide, so each one can
  be removed on its own.

`tests/check_components.sh` builds and installs the distributions from a
full sdist and exercises them end to end.

## Generated files

Staging records the SHA-256 of each module it writes in
`_src/.generated.json`. When a module leaves the list, its copies in
`_src/<package>/` and setuptools' `build/lib/<package>/` are deleted if they
still match a recorded copy (or, without a usable record, the current source).
This keeps an old module out of the next wheel and does not block the build.
Any other unexpected `.py` file in those two folders stops the build with its
path and is left in place. Staging refuses linked parents and linked output
files. Each component wheel uses a fresh temporary build directory. This keeps
unrelated files and older copies with misleading timestamps out of the
distribution. Nothing outside the staging and build trees is deleted.
