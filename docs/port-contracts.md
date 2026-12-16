# File port contracts

Use an optional `contract` on a module input, module output or external workflow input to describe the data in each file. Praxic checks the declarations before running a workflow. The author is responsible for making the declarations true. Praxic does not read the payload to verify properties, convert units, cast values, reshape arrays or transform coordinates.

For example, a producer can declare 60 velocity vectors in a laboratory frame in its `module.json` output.

```json
{
  "outputs": {
    "velocity": {
      "type": "array/npy",
      "ext": ".npy",
      "contract": {"unit": "m/s", "dtype": "float64", "shape": [60, 3], "frame": "lab"}
    }
  }
}
```

A consumer can accept any number of rows and require three components per row.

```json
{
  "inputs": {
    "vectors": {
      "type": "array",
      "contract": {"unit": "m/s", "dtype": "float64", "shape": [null, 3], "frame": "lab"}
    }
  }
}
```

## Matching rules

The usual file type rule still applies. An output can feed the same type, a slash-separated parent type or `file`. Even a `file` input can require a contract.

Omit `contract` for type-only matching on an input. Where present it must be a nonempty JSON object containing only the following optional keys.

| Key | Meaning | Example |
| --- | --- | --- |
| `unit` | Physical unit | `"m/s"` |
| `dtype` | Data type including precision | `"float64"` |
| `shape` | Ordered array dimensions | `[60, 3]` |
| `frame` | Coordinate frame identifier | `"lab"` |
| `properties` | Required subset of domain properties | `{"mesh.dimension": 3, "mesh.element": "tet"}` |

Properties form a nonempty object. Use lowercase identifiers separated by dots.
Values are strings, integers or booleans. Each required value must match the
source in both type and value. For example, `true` differs from `1`. Extra
source properties are allowed. The producer must declare every required key.

Text values must be nonempty and printable without surrounding whitespace. They are case-sensitive labels. Agree on spellings with collaborators. For example, `m/s` and `km/h` differ, as do `float64` and `double`. Praxic has no registry of units, types or frames.

Each shape dimension must be a positive JSON integer or `null`. An empty array describes a scalar. Ranks must match. A target `null` accepts any size on that axis, including an unknown source size. A source `null` cannot satisfy a fixed size. Even a target shape of `[null]` requires a declared one-dimensional shape.

Every property required by the target must be present on the source. Extra source properties are allowed. Each member of a multiple input is checked separately. Optional inputs may still be left unbound.

## External files and Python

Declare an external file in the `inputs` section of `workflow.json` and bind it as `inputs.measured`.

```json
{
  "inputs": {
    "measured": {
      "path": "data/velocity.npy",
      "type": "array/npy",
      "contract": {"unit": "m/s", "dtype": "float64", "shape": [60, 3], "frame": "lab"}
    }
  }
}
```

The same declaration works in a draft. With the consumer already added as node `analysis`, the following checks and binds the file.

```python
from praxic.modules import port_mismatch

draft.add_input("measured", "data/velocity.npy", "array/npy",
                contract={"unit": "m/s", "dtype": "float64", "shape": [60, 3], "frame": "lab"})
source = draft.data["inputs"]["measured"]
target = draft.modules["analysis"].inputs["vectors"]
reason = port_mismatch(source, target)
if reason is not None:
    raise ValueError(reason)
draft.connect("analysis", "vectors", "inputs.measured")
```

`port_mismatch(source, target)` accepts a validated output `Port` or external input dictionary and an input `Port`. It returns the first mismatch as text, or `None` on success. `draft.sources` also excludes cycles. `check_connection(source_module, output_name, target_module, input_name)` raises `ModuleError` on failure. The two-string `compatible` helper checks file types only.

When chaining modules in Python, pass the returned artifacts from `Module.run` or `run_module(..., cache=cache)` directly. They carry the current producer declaration in memory, including on a cache hit. Bare paths, raw cache artifacts and artifacts obtained through lower-level stage calls lack that declaration and cannot satisfy required properties. For an external file with required properties, use a workflow input.

Version 1 module packs and project archives retain the declarations. Inspection exposes them under each port's `contract` when present. Impact snapshots fingerprint module and external input contracts, so changing a declaration can flag consumers even if the file bytes and computation cache keys stay the same.
