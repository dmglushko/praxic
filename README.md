# Praxic

Praxic helps AI agents run experiments, trace results to their inputs and
build arguments that [Lean](https://lean-lang.org) can check.

Everything lives in one graph of **data** and **operations**. You describe how
to run something once, as a template, and then use it on real data. Praxic runs
what is needed, reuses what was already computed, and can tell you what a
conclusion rests on. See [the goal](docs/goal.md) and
[what Praxic promises](docs/promises.md).

Praxic is experimental. Interfaces and formats may change without backwards
compatibility.

## Try it

You need Linux and Python 3.11 or newer, and nothing else.

```bash
python3 -m venv venv && venv/bin/pip install .
venv/bin/python examples/rod/study.py /tmp/rod
venv/bin/praxic --root /tmp/rod view /tmp/rod/graph.html
```

The [example](examples/rod/study.py) asks whether a heated rod stays below its
temperature limit. It solves the heat equation on three meshes, judges the
solver from small cases and estimates the error. With Lean installed, it also
proves the conclusion from the numbers and the stated assumptions. Open the page
and click on a result to see what it rests on.

```bash
venv/bin/praxic --root /tmp/rod status
venv/bin/praxic --root /tmp/rod trace convergence
venv/bin/praxic --root /tmp/rod affects solver.py
```

## Documentation

- **[Guide](praxic/guide.md)**: how to use Praxic, from the first run to a proof
- [Let results choose the next steps](praxic/guide.md#let-results-choose-the-next-steps) and run them unattended
- **[Machine adapter prototype](examples/machines/README.md)** for trying a new scheduler or workstation
- **[Architecture](docs/architecture.md)**: how it works inside
- **[Decisions](docs/decisions.md)**: why it is this way
- **[What does not work yet](docs/limitations.md)**: limits and workarounds
- **[Agent feedback](docs/agent-feedback.md)** from real studies and independent reviews
- **[Contributing](CONTRIBUTING.md)**

A result is only as good as the assumptions that a trace shows. Praxic does not
sandbox the programs it runs, so run only programs you trust.
