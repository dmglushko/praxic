"""Optional stdio tools for saved Praxic evidence on Linux."""

import argparse
from contextlib import ExitStack, contextmanager
import hashlib
import os
from pathlib import Path
import stat
from tempfile import TemporaryDirectory
from typing import Any, Literal

from . import (
    citations, comparison, inspection, measurements, reproduction, review, study, uncertainty, verification,
)

# Study responses stay small enough to read in one tool call.
_NOTEBOOK_BYTES = 16 * 1024 * 1024
_ENTRIES = 50
_LINKS = 20
_ID = 128
_TEXT = 4000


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


def _notebook(root: int, name: str) -> tuple[str, dict[str, Any]]:
    """Read and validate one notebook in memory without opening its linked files."""
    with _evidence(root, name, protocol=True) as path:
        with path.open("rb") as stream:
            raw = stream.read(_NOTEBOOK_BYTES + 1)
        if len(raw) > _NOTEBOOK_BYTES:
            raise ValueError("Notebook too large")
        data = study._json(raw)
        study._validate(data, Path(name).name)
    return hashlib.sha256(raw).hexdigest(), data


def _clip(text: str) -> dict[str, Any]:
    return {"text": text[:_TEXT], "text_truncated": len(text) > _TEXT}


def _relations(links: dict[str, list[str]]) -> dict[str, Any]:
    return {kind: {"count": len(ids), "ids": ids[:_LINKS]} for kind, ids in links.items()}


def _study_summary(
    digest: str, data: dict[str, Any], entry_id: str | None, kind: str | None, text: bool,
) -> dict[str, Any]:
    entries = data["entries"]
    known = {item["id"]: item["kind"] for item in entries}
    if any(len(key) > _ID for key in known):
        raise ValueError(f"Entry IDs longer than {_ID} characters are not supported.")
    # Keep client-supplied values out of error messages.
    if entry_id is not None and entry_id not in known:
        raise ValueError("Unknown entry ID.")
    if entry_id is not None and kind is not None and known[entry_id] != kind:
        raise ValueError("The entry has a different kind.")
    selected = study._select(data, entry_id, kind)
    result = {
        "format_version": data["format_version"], "notebook_sha256": digest, "entry_count": len(entries),
        "kinds": {name: sum(item["kind"] == name for item in entries) for name in study.KINDS},
        "links": {name: sum(len(item[name]) for item in entries) for name in study._LINKS},
        "selected": len(selected), "truncated": len(selected) > _ENTRIES,
        "text": "shown" if text else "hidden", "entries": [],
    }
    if text:
        title = _clip(data["title"])
        result |= {"title": title["text"], "title_truncated": title["text_truncated"]}
    for item in selected[:_ENTRIES]:
        files: dict[str, int] = {}
        for record in item["files"]:
            files[record["kind"]] = files.get(record["kind"], 0) + 1
        summary = {
            "id": item["id"], "kind": item["kind"], "files": files,
            "outgoing": _relations({name: item[name] for name in study._LINKS}),
            "incoming": _relations(item["incoming"]),
        }
        if text:
            summary |= _clip(item["text"])
        result["entries"].append(summary)
    return result


def _server(root: int, *, study_text: bool = False):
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

    @server.tool(annotations=hints)
    def cite_result(run: str, branch: int, output: str | list[str | int]) -> dict[str, Any]:
        """Return a citation for one saved output by branch index and literal field path. Writes no file."""
        with _evidence(root, run) as report:
            return citations.cite_result(report, branch=branch, output=output)

    @server.tool(annotations=hints)
    def check_citation(run: str, citation: str | dict[str, Any]) -> dict[str, Any]:
        """Check a citation object, or a relative citation JSON file, against a relative run."""
        with ExitStack() as stack:
            report = stack.enter_context(_evidence(root, run))
            if isinstance(citation, str):
                citation = stack.enter_context(_evidence(root, citation, protocol=True))
            return citations.check_citation(report, citation)

    @server.tool(annotations=hints)
    def inspect_study(
        notebook: str, entry_id: str | None = None,
        kind: Literal["question", "hypothesis", "claim", "observation"] | None = None,
        include_text: bool = False,
    ) -> dict[str, Any]:
        """Summarize entry kinds, file counts and links in a relative study notebook.

        Note text, the title and file paths stay hidden. Linked files are never opened.
        include_text shows one entry's text with entry_id, if the server allows it.
        """
        if include_text and not study_text:
            raise ValueError("Note text is disabled. The operator can enable it with --allow-study-text.")
        if include_text and entry_id is None:
            raise ValueError("Select one entry with entry_id to include its text.")
        digest, data = _notebook(root, notebook)
        return _study_summary(digest, data, entry_id, kind, include_text)

    return server


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True, help="directory of shareable evidence")
    parser.add_argument("--allow-study-text", action="store_true",
                        help="let inspect_study return the text of one selected note on request")
    args = parser.parse_args()
    if not hasattr(os, "O_PATH") or not Path("/proc/self/fd").is_dir():
        parser.error("The evidence server requires Linux with /proc mounted.")
    try:
        root = os.open(args.root, os.O_PATH | os.O_DIRECTORY)
    except OSError:
        parser.error("--root must be an accessible directory")
    try:
        try:
            server = _server(root, study_text=args.allow_study_text)
        except ModuleNotFoundError as exc:
            if exc.name not in {"mcp", "mcp.server.fastmcp"}:
                raise
            parser.error("Install praxic[agents] or praxic-review[agents] to use the MCP server.")
        server.run(transport="stdio")
    finally:
        os.close(root)


if __name__ == "__main__":
    main()
