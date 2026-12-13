# Preview a project import

Run these commands from the project directory.

```sh
praxic config diff portable.json
praxic config diff portable.json --json
```

Both commands read the proposed project document and the destination that
`config import` would write. They create no files or directories. A missing
destination starts with no project overrides. The preview applies machine
defaults, environment overrides and ceilings to both sides. With
`PRAXIC_NO_CONFIG=1`, it skips automatic machine loading and still compares
the explicit import destination. Machine documents cannot be imported.

Switching from quick to publication changes the profile declaration and can
also turn off caching and set three measured repetitions. Conversely, changing
a request from four cores to eight on a machine capped at one leaves the
effective value at one. The preview shows both requests and the ceiling.

## In Studio

Choose **Import** in the project settings window. Review the current and
proposed values. Select an affected row to see its declaration and limiting
source. In this example a project requests 12 cores on a machine that allows
four. Studio retains the portable request and shows the effective value.

![A settings import with the CPU ceiling applied](images/configuration.png)

Choose **Use as draft**, then save or revert. If the machine or project file
changes after the preview, reload it and compare again. The active project
cannot serve as its own import source.

## Confirm a reviewed preview

Copy the 64 hexadecimal characters shown after `--expect-diff` or returned
as `diff_sha256` in JSON. Substitute them for `SHA256` below.

```sh
praxic config import portable.json --replace --expect-diff SHA256
```

The command checks the project and machine file revisions, the exact proposal
bytes and both resolved configurations again. Even a whitespace edit to a file
invalidates the token. If the check fails, review a fresh preview. The save
also checks the destination revision under lock. The machine and proposal
files are snapshots taken during confirmation and are never written.
Omitting the token keeps the usual import behavior. Replacing an existing
project still requires `--replace`.

## Python

```python
from praxic.config import new_config
from praxic.config_compare import compare_settings

preview = compare_settings(new_config(profile="quick"),
                           new_config(profile="publication"), env={})
assert preview["effective"]["execution.repeats"] == {"before": None, "after": 3}
```

`compare_settings(current, proposed, *, machine=None, env=None)` takes project
documents and an optional machine document. Use `current=None` for a missing
project. The environment defaults to the process environment. Pass `env={}`
to ignore it. The function reads no config files and returns five mappings
keyed by portable field name.

| Mapping | Contents |
| --- | --- |
| `declared` | Explicit project changes as `{before, after}`. A null side means omitted. |
| `effective` | Changed resolved values as `{before, after}`. A null value leaves the choice to the caller. |
| `unchanged` | The single resolved value for affected fields whose value stays the same. |
| `sources` | Source labels as `{before, after}` for every affected field, including changes in source or limit alone. |
| `limits` | For affected fields limited on either side, `{before, after}` with each side null or `{requested, source, limit}`. |

The CLI adds `diff_sha256` because it has the original file bytes. Neither
interface lists machine paths or unrelated environment variables.
