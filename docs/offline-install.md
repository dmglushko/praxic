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
| `review` | `praxic-review` | `--verify`, `--agents` |

Full includes cache, resident and review functionality. On the command line, extras are opt-in.
Agents adds MCP support and dataframe adds pandas. The full package includes
web Studio. The Studio checkbox makes the installer offer to open it. Resident and base Review use only
the standard library at runtime. Resident keeps live CPU or GPU objects in one
process. Your code supplies any GPU library.

For Review, select **Evidence verification** or pass `--verify` to check BLAKE3
evidence without installing MCP. Review's **Agent tools** already include
verification. The separate `verify` command checks the integrity of a kit.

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
python tools/install.py build-kit --component review --verify --output review-verify-kit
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

## Replace the Praxic wheel offline

Use `refresh` from a trusted current checkout on a machine matching the kit.
It works with format 1 kits from Praxic 0.8.0, including kits without a setup
window. It keeps the component, extras and dependency wheels. To change the
selection or supply new dependencies, build a fresh kit online.

Authenticate both the old kit and the local replacement wheel independently.
Run `verify` and compare the printed manifest SHA-256 with your trusted record.
Use that same digest for the preview and the actual refresh. You can also
bind both commands to the replacement wheel with `--expect-wheel`. Obtain
its SHA-256 from the producer or another trusted record.

```sh
python -I tools/install.py verify --kit review-verify-kit
PIN='replace-with-reviewed-manifest-sha256'
WHEEL='dist/praxic_review-0.9.0.dev1-py3-none-any.whl'
WHEEL_PIN='replace-with-reviewed-wheel-sha256'
python -I tools/install.py refresh --kit review-verify-kit --expect-manifest "$PIN" \
  --wheel "$WHEEL" --expect-wheel "$WHEEL_PIN" --output refreshed-kit --dry-run
python -I tools/install.py refresh --kit review-verify-kit --expect-manifest "$PIN" \
  --wheel "$WHEEL" --expect-wheel "$WHEEL_PIN" --output refreshed-kit
python -I tools/install.py verify --kit refreshed-kit
```

Choose a **new** directory outside the old kit, with an existing parent.
Even an empty output directory is refused. Both runs print the replacement
wheel's SHA-256 and recheck all copied wheels in private temporary storage.
The manifest pin covers the old kit. The optional wheel pin covers the
replacement. The preview removes temporary copies on exit. The actual
refresh publishes the verified directory in one rename.

Refresh reads wheel metadata without installing or importing the payloads.
It uses the packaging library bundled with Python's `ensurepip` wheel, so no
installed pip or network access is needed. It checks Python and platform tags,
dependency versions, environment markers and required extras for every wheel.
Direct references and multiple versions of one project are refused. The new
kit includes the current installer and setup window. Save its new manifest
digest and test a restore in a fresh environment before transferring it.
Keep the old kit for rollback.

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
