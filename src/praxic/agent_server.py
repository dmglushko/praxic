"""Optional stdio tools for saved Praxic evidence on Linux."""

import argparse
from contextlib import ExitStack, contextmanager
import os
from pathlib import Path
import stat
from tempfile import TemporaryDirectory
from typing import Any, Literal

from . import comparison, inspection, measurements, reproduction, review, uncertainty, verification


@contextmanager
def _evidence(root: int, name: str, *, csv=False, protocol=False):
    """Pin each component so path replacement cannot redirect a later read."""
    path = Path(name)
    if not name or path.is_absolute() or ".." in path.parts:
        raise ValueError("Expected a relative evidence path below the root.")

    with ExitStack() as stack:
        def child(parent, part):
            fd = os.open(part, os.O_PATH | os.O_NOFOLLOW, dir_fd=parent)
            stack.callback(os.close, fd)
            return fd

        try:
            fd = root
            for part in path.parts:
                fd = child(fd, part)
            if not protocol and stat.S_ISDIR(os.fstat(fd).st_mode):
                fd = child(fd, "report.json")
                path /= "report.json"
            suffix = path.suffix.lower()
            if not stat.S_ISREG(os.fstat(fd).st_mode) or not (
                suffix == ".json" or (csv and suffix == ".csv")
            ):
                raise ValueError("Expected a regular evidence file.")
            pinned = Path(f"/proc/self/fd/{fd}")
            if suffix == ".csv":
                # review_methods selects its parser by suffix. Keep the alias
                # private and never copy or change the source data.
                alias = Path(stack.enter_context(TemporaryDirectory())) / "source.csv"
                alias.symlink_to(pinned)
                pinned = alias
            yield pinned
        except (OSError, ValueError, RecursionError, OverflowError):
            raise ValueError("Invalid evidence, path or tool arguments.") from None


def _server(root: int):
    from mcp.server.fastmcp import FastMCP
    from mcp.types import ToolAnnotations

    server = FastMCP("Praxic")
    hints = ToolAnnotations(readOnlyHint=True, openWorldHint=False)

    @server.tool(annotations=hints)
    def inspect_run(run: str, stage: str | None = None) -> dict[str, Any]:
        """Summarize a relative run directory or JSON report, optionally tracing a stage."""
        with _evidence(root, run) as report:
            return inspection.inspect_run(report, stage=stage)

    @server.tool(annotations=hints)
    def compare_runs(
        baseline: str, candidate: str, metric: str, match: list[str], better: Literal["lower", "higher"],
    ) -> dict[str, Any]:
        """Compare a numeric output across two relative runs matched by named outputs."""
        with _evidence(root, baseline) as left, _evidence(root, candidate) as right:
            return comparison.compare_runs(left, right, metric=metric, match=match, better=better)

    @server.tool(annotations=hints)
    def review_methods(
        source: str, match: list[str], method: str, baseline: str, candidate: str,
        progress: str, quality: str, better: Literal["lower", "higher"], cost: str,
        target: int | float | None = None, budget: int | float | None = None,
    ) -> dict[str, Any]:
        """Review two methods in a relative run or CSV. Set one quality target or cost budget."""
        with _evidence(root, source, csv=True) as evidence:
            return review.review_methods(
                evidence, match=match, method=method, baseline=baseline, candidate=candidate,
                progress=progress, quality=quality, better=better, cost=cost, target=target, budget=budget,
            )

    @server.tool(annotations=hints)
    def review_protocol(source: str, protocol: str) -> dict[str, Any]:
        """Check declared cases, units and constraints before comparing observed results."""
        with _evidence(root, source, csv=True) as data, _evidence(root, protocol, protocol=True) as spec:
            return review.review_protocol(data, spec)

    @server.tool(annotations=hints)
    def compare_reproduction(
        baseline: str, reproduced: str, atol: float = 0.0, rtol: float = 0.0,
    ) -> dict[str, Any]:
        """Compare every recorded output by choice labels without running the experiment."""
        with _evidence(root, baseline) as left, _evidence(root, reproduced) as right:
            return reproduction.compare_reproduction(left, right, atol=atol, rtol=rtol)

    @server.tool(annotations=hints)
    def paired_uncertainty(
        source: str, protocol: str, replicate: str, confidence: float = 0.95,
        resamples: int = 10000, seed: int = 0,
    ) -> dict[str, Any]:
        """Summarize deltas by declared replicate, assuming independent exchangeable pairs."""
        with _evidence(root, source, csv=True) as data, _evidence(root, protocol, protocol=True) as spec:
            return uncertainty.paired_uncertainty(data, spec, replicate=replicate, confidence=confidence,
                                                  resamples=resamples, seed=seed)

    @server.tool(annotations=hints)
    def audit_measurements(runs: list[str]) -> dict[str, Any]:
        """Count fresh observations and flag contradictions without returning host metadata."""
        if not runs or len(runs) > 32:
            raise ValueError("Provide 1 to 32 saved runs.")
        with ExitStack() as stack:
            paths = [stack.enter_context(_evidence(root, run)) for run in runs]
            result = measurements.audit_measurements(*paths)
        return {key: result[key] for key in ("status", "counts", "issues", "flags", "reports")}

    @server.tool(annotations=hints)
    def verify(report_path: str, protocol_path: str) -> dict[str, Any]:
        """Summarize checks for a relative run and JSON verification protocol."""
        with _evidence(root, report_path) as report, _evidence(root, protocol_path, protocol=True) as protocol:
            result = verification.verify(report, protocol)
        return {
            "status": result["status"], "by_kind": result["by_kind"], "summary": result["summary"],
            "reasons": result["reasons"], "report_content_id": result["report"]["content_id"],
            "protocol_content_id": result["protocol"]["content_id"],
            "checks": [{k: check[k] for k in ("name", "kind", "status")} for check in result["checks"]],
        }

    return server


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True, help="directory of shareable evidence")
    args = parser.parse_args()
    if not hasattr(os, "O_PATH") or not Path("/proc/self/fd").is_dir():
        parser.error("The evidence server requires Linux with /proc mounted.")
    try:
        root = os.open(args.root, os.O_PATH | os.O_DIRECTORY)
    except OSError:
        parser.error("--root must be an accessible directory")
    try:
        try:
            server = _server(root)
        except ModuleNotFoundError as exc:
            if exc.name not in {"mcp", "mcp.server.fastmcp"}:
                raise
            parser.error("Install praxic[agents] or praxic-review[agents] to use the MCP server.")
        server.run(transport="stdio")
    finally:
        os.close(root)


if __name__ == "__main__":
    main()
