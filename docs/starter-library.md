# Share a working starter offline

A starter is a self-contained Praxic project archive with a preset and a planned
review. A contributor chooses an ID and version. The SHA-256 pin identifies the
exact archive bytes. A library is an ordinary directory that you can copy to
another machine. Praxic never searches a default library, downloads a project,
installs dependencies or runs a module to inspect or create a starter.

## From Studio

In the workflow window, use **Share** and include the input files, preset
and review protocol for a project you can redistribute. Check the inventory
before exporting. A complete starter includes the input data itself.

In `praxic configure`, choose **Workflows** and **Starter library**. Select
a library directory, or create an empty one first. Choose **Add archive**
to register your archive under a new ID and version. Select the version
to see the included files and comparison. Paste the SHA-256 you received
from the contributor through a trusted channel. Use the local digest only
for an archive you have checked yourself. Choose a new directory inside
an existing folder and select **Create and open**.

![A numerical starter with its seven declared files and the expected archive digest](images/library.png)

## Contribute the decay experiment

Start in a checkout with Praxic installed. This example uses the
[decay contribution](../examples/contributions/decay/README.md) and its two
synthetic rates. The first command runs the example's protocol writer, so read
that short script before using it. If you already have review JSON, skip that
step. The library only needs the packed archive.

```sh
example=examples/contributions/decay
python "$example/protocol.py" > decay-review.json
praxic project pack "$example" --preset "$example/preset.json" --protocol decay-review.json --include-inputs --dry-run
```

Check the proposed file list and review permissions for the input data.
Here the sole raw input is the synthetic rates file. Pack it explicitly,
calculate the digest, then add the archive to a local directory.

```sh
praxic project pack "$example" --preset "$example/preset.json" --protocol decay-review.json --include-inputs -o decay.praxic
pin=$(sha256sum decay.praxic | cut -d ' ' -f 1)
praxic starter add starters decay@1.0.0 decay.praxic --sha256 "$pin"
praxic starter list starters
```

Share the entire directory and give recipients the ID, version and digest
through a trusted channel. A digest from an untrusted library cannot establish
who wrote the code. Simulate moving the directory, inspect the preset, protocol
and inventory, then create an editable project.

```sh
mv starters received
praxic starter show received decay@1.0.0 --sha256 "$pin"
praxic starter verify received decay@1.0.0 --sha256 "$pin"
praxic new my-decay --library received --starter decay@1.0.0 --sha256 "$pin"
cd my-decay
cat modules/decay/module.json modules/decay/solve.py rates.json workflow.json preset.json review.json
```

Only run code you trust. Execution is separate and requires a suitable local
runtime. This example uses Python's standard library.

```sh
praxic workflow run workflow.json --out run
praxic review run --protocol review.json
```

Expect 12 observations and two comparable cases. At the eight-call budget,
review selects eight Euler steps and four Heun steps for each rate. Edit
`rates.json` in your copy and use a fresh output directory to try other rates
within the solver's documented limits.

## Library contract

- Use lowercase IDs matching `[a-z0-9][a-z0-9._-]{0,63}` and three numeric
  version components such as `1.0.0` (up to 64 characters). Each
  `ID@VERSION/` holds exactly one `<sha256>.praxic` file. Add creates the
  library if needed. Existing versions and project directories are never
  replaced. Use a new version for edits.
- List checks every entry against its local digest. Add, show, verify and new
  require the full expected lowercase SHA-256. All commands support `--json`.
  Show includes the declarations and per-file hashes. Verification checks
  declarations and bytes. It cannot establish scientific validity or ensure
  that the code runs successfully.
- Pack with `--preset` and `--protocol`. Include every declared input explicitly.
  If data cannot be shared, use a regular project handoff with omitted inputs.
  Keep the top-level `run` path free. Optional project settings may specify
  a profile and a built-in preset identical to the packed definition. Omit
  `--settings` for custom presets with unrelated built-in defaults. Library
  creation preserves the packed files and accepts no preset or profile overrides.
- Use a protocol from `preset_protocol` with the preset's roles, direction,
  constraints and units. Supply the standard unit labels in the workflow.
  Sweep both named methods and distinct numeric progress values. Match every
  other varying axis, declaring exactly the cases from labels and sweeps.
  Reference columns are unsupported. Expose distinct quality and cost metrics
  with units and directions declared in the module. Constraints can use
  progress or exposed metrics.

The Python functions in `praxic.starter_library` are
`add_starter(library, starter, archive, *, sha256)`, `list_starters(library)`,
`show_starter(library, starter, *, sha256)` and
`verify_starter(library, starter, *, sha256)`. Pass the same `ID@VERSION`
string to `praxic.starters.create_project(destination, library=library, starter=starter, sha256=pin)`.
