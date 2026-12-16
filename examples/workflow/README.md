# Cooling in discrete steps

Run from the repository root on Linux with Python 3.11 or newer. The static
plan uses `/usr/bin/python3`. Both examples start 128 millikelvin above ambient
and halve the difference once per simulated half-life.

## Static CLI plan

```sh
project=$(mktemp -d)
praxic_demo() { python3 -B -m praxic_evidence --root "$project" --json "$@"; }
praxic_demo init
plan=examples/workflow/plan.json
praxic_demo flow plan "$plan"
praxic_demo flow run "$plan" --run-id fixed
praxic_demo flow status fixed
praxic_demo flow run "$plan" --run-id repeat
```

The second step reads the first step's `next.json` as `state.json`, taking
64 mK down to 32 mK. Compare the execution IDs and `cached` fields between
runs. Repeat the command with the same run ID to inspect resume behavior.

## Adaptive Python run

In the same shell, run the adaptive controller and keep its JSON summary
alongside the project store for handoff.

```sh
python3 -B -m examples.workflow.adaptive "$project" > "$project/ids.json"
cat "$project/ids.json"
claim=$(python3 -c 'import json, sys; print(json.load(sys.stdin)["claim"])' < "$project/ids.json")
praxic_demo use "$claim"
praxic_demo trace "$claim"
praxic_demo --study cooling flow status adaptive
```

After the first half-life the controller advances two half-lives when the
measured difference exceeds 8 mK and one otherwise. Follow the measurements
through 64, 16, 4 and 2 mK. Each new decision cites the preceding measurement.
The final claim checks that the last file reports exactly 2 mK. The separate
`stop` note records why the simulation ended. Run again with `--run-id replay`
to inspect reuse under a new run ID.
