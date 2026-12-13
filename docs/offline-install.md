# Install Praxic or take it offline

Use Python 3.11 or newer with `venv` and `ensurepip` available. Run these commands
from the root of a trusted Praxic checkout or unpacked **full** source distribution.
The installer uses only the standard library and the pip bundled with Python.
You can run it as an ordinary user without activating an environment.

## Use the setup window

On a desktop with Python and Tk, open the installer before installing
any Praxic package. A terminal installation works without Tk.

```sh
python tools/install.py gui
```

![Select the full runner or a single component and its optional features](images/setup.png)

Choose **Install here**, **Build offline kit** or **Use offline kit**.
The full runner starts with Studio selected in this window. Clear it for
a headless install. Smaller components enable only the features they
support. Choose an absent or empty destination directory. **Review setup**
shows the terminal command, checks the selection and verifies an offline
kit before any installation. Confirm to proceed. Keep the window open
until the dependency and import checks finish.

To restore from a trusted kit on another computer, open the copied
folder and run `python install.py gui`. You can also use
`python tools/install.py gui --kit PATH` from your own checkout.
The window pins the previewed manifest, so any change before installation
requires a new review. The equivalent terminal flag is
`restore --expect-manifest HASH`, where the hash is the SHA-256 of
`manifest.json`. This check does not authenticate the publisher.

## Pick one package

| `--component` | Package | Optional flags |
| --- | --- | --- |
| `full` (default) | `praxic` | `--agents`, `--dataframe`, `--studio` |
| `cache` | `praxic-cache` | None |
| `resident` | `praxic-resident` (Python API only) | None |
| `review` | `praxic-review` | `--agents` |

Full includes cache, resident and review functionality. On the command line, extras are opt-in.
Agents adds MCP support, dataframe adds pandas and Studio adds PySide6-Essentials
for the full package. Resident and base Review use only
the standard library at runtime. Resident keeps live CPU or GPU objects in one
process. Your code supplies any GPU library.

Preview a Cache install, then run it. A dry run checks your selection and paths
without writing files, contacting PyPI or resolving versions.

```sh
python tools/install.py install --component cache --venv .venv-cache --dry-run
python tools/install.py install --component cache --venv .venv-cache
.venv-cache/bin/praxic-cache --help
```

For a different selection, choose a fresh destination.

```sh
python tools/install.py install --component resident --venv .venv-resident
.venv-resident/bin/python -c "from praxic_resident import ResidentSession"
python tools/install.py install --component review --agents --venv .venv-review
python tools/install.py install --agents --dataframe --studio --venv .venv-full
```

On Windows use `Scripts` in place of `bin`. Check the package's platform support
before choosing it. A successful import does not exercise OS features or open a GUI.

## Take a kit to another machine

On a connected machine matching the target, run one build per selection.
The same component and extra flags work for both `install` and `build-kit`.

```sh
python tools/install.py build-kit --component resident --output resident-kit
python tools/install.py build-kit --component review --output review-kit
python tools/install.py build-kit --component full --dataframe --output full-kit
python full-kit/install.py verify
```

The installer stages sources in a temporary directory, builds the selected
Praxic wheel in isolation and downloads binary wheels for its runtime dependencies
from PyPI. It ignores pip configuration and `PIP_*` environment settings.
If no matching binary wheel exists, preparation fails. The direct `install`
command uses a temporary kit and follows the same restore steps.

Transfer the entire chosen directory. It contains `install.py`, `_install_gui.py`, `manifest.json`
and `wheelhouse/`. On the disconnected machine, after authenticating the files,
run the following from the directory containing the copied kit.

```sh
python full-kit/install.py verify
python full-kit/install.py restore --venv .venv-praxic --dry-run
python full-kit/install.py restore --venv .venv-praxic
.venv-praxic/bin/praxic --help
```

For the single-wheel Resident kit, use the Python interpreter in the new environment.

```sh
python resident-kit/install.py restore --venv .venv-resident
.venv-resident/bin/python -c "from praxic_resident import ResidentSession"
```

You can also use a trusted checkout's `python tools/install.py restore --kit full-kit
--venv .venv-praxic`. Restore checks compatibility, the installer hash, the exact
wheel list and every SHA-256 digest before creating the venv. It installs the
listed files with pip's hash checking enabled, indexes and dependency resolution
disabled, then runs `pip check` and imports the selected package and extras.
Even a restore dry run reads and verifies the kit.

Kit and venv destinations must be absent or empty. Choose a new directory after
a failed attempt. The installer leaves partial output for inspection and never
updates an existing environment.

## Reproducibility and trust

- Use the same Python implementation, major/minor version, ABI, platform and
  architecture. Linux libc identification and version must also match exactly.
  This conservative check may reject a compatible host. Use matching Python
  patch versions and OS images where possible. System libraries, Python itself
  and its bundled pip are supplied by the target.
- Keep the original kit to repeat an installation. A later online build can
  resolve newer dependencies. Wheel filenames and digests capture this build's
  selection without freezing your live environment or recording local project
  paths in the manifest. Use a clean source tree and inspect local changes before
  sharing because the Praxic wheel contains your source.
- Trust the source, build dependencies and wheels as executable code. Hashes
  detect corruption. Anyone who can replace the kit can replace the manifest
  and verifier too. Authenticate the transfer independently, for example by
  comparing the digest of the complete archive with a value received through
  a trusted channel **before running its installer**.
