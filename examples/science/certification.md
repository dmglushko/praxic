# Certification times by mesh

The pinned case inventory lists 42 mapped meshes and the trial numbers.
The trial table has one row per arm, mesh and trial.

```json
{
  "delimiter": ",",
  "keys": [
    {"column": "mode", "type": "string"},
    {"column": "case", "type": "string"},
    {"column": "n", "type": "integer"},
    {"column": "rows", "type": "integer"},
    {"column": "trial", "type": "integer"}
  ],
  "filters": [{"column": "mode", "in": ["original", "mapped"]}],
  "require": [
    {"column": "method", "in": ["Q4-mapped"]},
    {"column": "degree", "in": ["4"]}
  ],
  "roster": {
    "file": "<file Result ID of the case inventory>",
    "pointer": "/cases",
    "columns": ["case", "geometry", "n", "rows"],
    "filters": [{"column": "geometry", "in": ["mapped"]}],
    "product": [
      {"column": "mode", "values": ["original", "mapped"]},
      {"column": "trial", "pointer": "/trial_ids"}
    ]
  },
  "order": [{"column": "mode", "values": ["original", "mapped"]}],
  "group": ["mode", "case", "n", "rows"]
}
```

Save that description as `selection.json`. The client can translate each
ordered group into a Lean triple.

```python
import json
from pathlib import Path
from praxic_evidence import client as px

p = px.open("project", study="q4")
scope = "H100 mapped certification"
trials = p.capture("trials.csv", scope=scope, origin="outside run")
inventory = p.capture("q4-inventory.json", scope=scope)
spec = json.loads(Path("selection.json").read_text())
spec["roster"]["file"] = inventory
chosen = p.select(
    trials, csv=spec, fields={"certify": px.column("certify", unit="ns", scale=10**9)}
)
bindings = p.lean.aliases(chosen)
groups = {
    arm: [g.members.certify for g in bindings.groups if g.key.mode == arm]
    for arm in ("original", "mapped")
}
p.lean.export("Proof", names=bindings.names, groups=groups)
```

The timer column records seconds. Multiplying by $10^9$ gives exact integer
nanoseconds. To check the sums, save the following as `Proof/Study.lean`.
Each equality used by `rw` is derived from the individual readings.

```lean
import Praxic
open Praxic

def median (t : Int × Int × Int) : Int :=
  let (a, b, c) := t
  max (min a b) (min (max a b) c)

def total (xs : List (Int × Int × Int)) : Int := (xs.map median).sum

theorem sums :
    total original = 444559325 ∧ total mapped = 292968290 ∧
    0 < total original ∧ 5 * total mapped < 4 * total original := by
  rw [original_eq, mapped_eq]
  decide
```

For these trusted sources, set `PRAXIC_LEAN_TOOLCHAIN` to the Lean 4.37.0
release directory. Import the theorem, export the evidence and replay
that particular proof from the recipient's copy.

```python
import os
from praxic_evidence import client as px

lean = os.environ["PRAXIC_LEAN_TOOLCHAIN"]
p = px.open("project", study="q4")
checked = p.lean.import_project("Proof", toolchain=lean)
proof = checked.proofs["sums"].id
target = checked.statements["sums"].id
p.note(
    "Sums of the 42 per-mesh medians of the recorded certification times. "
    "The table alone cannot establish which device ran the trials.",
    about=[target],
)
pin = p.snapshot()
p.pack(proof, "copy", snapshot=pin)
review = px.open("copy").verify(
    proof, target=target, snapshot=pin, handoff=True, toolchain=lean, require_fresh=True, include="paths"
)
assert len(review.paths[0].reading_roles.readings) == 252
```

Against the H100 table this selects 252 readings in 84 trial triples, with
complete coverage. The sums of the per-mesh medians are 444,559,325 ns for
the original arm and 292,968,290 ns for the mapped arm. These equal the
values in the earlier field review. Deleting one trial row gives
`incomplete_coverage` naming `["mapped","bilayer",20,8379,1]`. Appending a
copy of that row gives `duplicate_key` with rows 86 and 640. Changing a
trial number to 3 reports both the missing key and the extra row.

A roster checks the shape of the selection. Exchanging the `certify` and
`seconds` columns still yields exact nanosecond values. These are different
readings with different IDs. Supply `expected_sha256` to detect different
input bytes, or use a separate analysis or Lean condition to check the
relationship between the timers. Likewise a valid table
does not establish that trials were independent or that the timer was
honest. Keep such conditions in the analysis or in ordinary Lean.
