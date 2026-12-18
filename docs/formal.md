# Check a calibration argument with Lean

This guide uses the calibration commands. For your own theorems, start with
[ordinary Lean projects](lean-projects.md). To submit a proof term for a
fixed scientific hypothesis, see the [science guide](science.md).

Lean can check the deduction behind one to sixteen absolute-error claims.
For each case, suppose the estimate and reference readings equal the recorded
integers $x$ and $r$, and the unknown truth $t$ satisfies $|r-t| \le b$.
If $|x-r| + b \le L$, the triangle inequality gives $|x-t| \le L$.
The theorem joins these implications for all selected cases. It leaves the
readings, units, case assignments and reference guarantees as empirical
premises. Review those separately.

## Fix the target

Run these commands in one shell from the repository root with Python 3.11+.
The demo runs a trusted synthetic generator. Its audits affect the primary
reference in A, so choose the secondary reference for A and the primary for B.

```sh
work=$(mktemp -d)
python3 -B examples/calibration/demo.py "$work/project" > "$work/ids.json"
praxic_demo() {
    python3 -B -m praxic_evidence --root "$work/project" --study review --json "$@"
}
json_field() {
    python3 -c 'import json, sys; print(json.load(sys.stdin)[sys.argv[1]])' "$1"
}
a=$(json_field second_argument < "$work/ids.json")
b=$(json_field argument_B < "$work/ids.json")
target=$(praxic_demo lean-target "$a" "$b" \
    --reason "Check A against secondary and B against primary" | json_field id)
praxic_demo lean-inputs "$target" > "$work/inputs.json"
python3 -m json.tool "$work/inputs.json"
```

`lean-target` takes one currently sufficient justification ID per distinct
claim. It fixes the ordered premise table and the theorem statement before
any proof submission. Inspect the IDs, readings, bounds and audits in
`table`. The `sorry` in `challenge` marks the statement to prove.
`solution` contains the generated proof.

## Verify the proof

Use a trusted, unpacked official Lean 4.37.0 Linux x86_64 release. Replace
the example path with its root containing `bin` and `lib`. Run as a non-root
user with working unprivileged user namespaces, nested Bubblewrap sandboxes,
`/usr/bin/bwrap`, `/usr/bin/prlimit`, Git, `which`, `env` and `/bin/sh`.
Of the calibration commands, only `verify-lean` launches Lean. It checks the
release version and runs Lake's paranoid comparator in a fresh project
without network access.
Trust the toolchain's provenance separately from its version string.

```sh
praxic_demo verify-lean "$target" --toolchain /path/to/lean-4.37.0-linux
praxic_demo use "$target"
```

To submit files yourself, export the JSON array and Lean source separately.
You may replace the proof of `calibrate` in `Solution.lean`. Each file is
limited to 1 MiB.

```sh
python3 -c 'import json, sys; json.dump(json.load(sys.stdin)["table"], sys.stdout)' \
    < "$work/inputs.json" > "$work/table.json"
json_field solution < "$work/inputs.json" > "$work/Solution.lean"
praxic_demo verify-lean "$target" --toolchain /path/to/lean-4.37.0-linux \
    --table "$work/table.json" --solution "$work/Solution.lean"
```

Both flags are optional. Neither changes the target. Praxic compares the
supplied table with the sealed rows and current evidence before launching
Lean. Even substituting a different reading ID with the same value fails.
Verification exits with 0 for acceptance, 1 for a recorded rejection and
2 for an error such as an unavailable sandbox.

## Reassess after an audit

After acceptance, expect `deduction` to be `verified` and `status` to be
`supported`. Now widen the reference bound for A.

```sh
praxic_demo audit --subject secondary --case A --unit u --bound 4 \
    --reason "Revised uncertainty for the secondary reference"
praxic_demo use "$target"
```

The original implication remains `verified`. The overall status becomes
`unknown`, and `applications` identifies A as the affected case. A revised
set of premises needs a new target and proof check. Inspection checks
stored reports and digests against the local project. It runs no Lean,
experiment or control commands. Anyone able to replace the entire store
can also replace its reports.
