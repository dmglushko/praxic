# Praxic commands

Use `praxic --help` to find a command by task and `praxic COMMAND --help`
to see its arguments. You can also use `python -m praxic`.
`praxic --version` reports the installed Praxic distribution version, or
`unknown` when no distribution metadata is available.

## Plan and run an experiment

Both commands execute Python code without sandboxing. Use trusted scripts
that call `experiment_main`. From the repository root, try a single branch
of the quadrature example.

```sh
praxic plan examples/quadrature.py --max-branches 1
praxic run examples/quadrature.py --max-branches 1 --out first-run
praxic inspect first-run
```

Planning estimates new work. Adaptive choices can leave the estimate
incomplete. Choose a fresh output directory for each run. Repeat
`--select NAME=LABEL` to select choices. To limit new stage requests, use
`run --max-new-stage-executions N`. Each request can include warmups and
repeats.

## Check and preserve a run

```sh
praxic run status first-run --stages
praxic run bundle first-run --stages
praxic run status first-run --stages --verify
```

By default, these commands check or bundle final outputs. Add `--stages`
to include intermediate artifacts. Bundling links or copies available
artifacts into the run directory. Verification checks their BLAKE3 digests.
For scripts literally named `status` or `bundle`, use a path such as
`./status` to distinguish the script from a saved-run command.

## Find related commands

| Task | Commands |
| --- | --- |
| Run a cached executable or schedule work | `exec`, `queue`, `slurm` |
| Build and share workflows | `new`, `starter`, `module`, `conformance`, `workflow`, `catalog`, `project`, `impact`, `approval` |
| Investigate and reproduce results | `explain`, `measurements`, `verify`, `replay` |
| Compare results and report findings | `compare`, `review`, `uncertainty`, `table`, `study`, `preset` |
| Manage files and cached results | `hash`, `cache`, `exchange` |
| Check the installation and change settings | `doctor`, `config`, `configure` |

## Use commands in scripts

Check command help for JSON support. Place `--json` on the command that
accepts it, as in `praxic plan experiment.py --json`. A usage error exits
with code 2. With `--json`, it writes one object to stdout with
`"status": "error"` and a human-readable `error` string. Without it, usage
errors go to stderr. Check the exit code and fields instead of matching the
wording of the message.
