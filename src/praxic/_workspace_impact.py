"""Trace recorded dependencies without following paths supplied by evidence."""

from __future__ import annotations

from collections import defaultdict
from hashlib import sha256
from pathlib import Path

from ._evidence import check_saved_report, coverage_flags, load_json, workflow_issue
from ._format import _validate_hex64
from .bundle import _walk_artifacts, descriptor_object_name
from .figures import _stored_declaration
from .hashing import blake3_bytes
from .study import _validate as _validate_study
from .tables import _canonical, _stored_columns
from .workspace import read_item

_MAX_ROWS = 10000
_MAX_DIAGNOSTICS = 256


class _Full(Exception):
    pass


class _Trace:
    def __init__(self, report, root, index):
        self.root = root
        self.items = defaultdict(list)
        for item in index["items"]:
            self.items[item["kind"]].append(item)
        self.review = []
        self.result = {key: index[key] for key in ("scanned", "truncated", "skipped_count", "diagnostics_omitted")}
        self.result.update(review=self.review, diagnostics=list(index["diagnostics"]))
        self.files = {}  # SHA-256 to a representative review row for identical copies.
        self.runs = {}
        self.reports_seen = set()
        self.verification_ids = {}
        self.tables = {}
        self.companions = {}  # Lexical hints only. Never open paths from a study or a run.
        self.missing_sources = set()

        old, changes, affected = report["original"], report["changes"], report["affected"]
        self.snapshot = old["id"]
        self.inputs = {}
        for name in changes["inputs"]:
            if name in old["inputs"]:
                digest = old["inputs"][name]["sha256"]
                if digest != report["current"]["inputs"].get(name, {}).get("sha256"):
                    self.inputs.setdefault(digest, name)
        self.nodes = set(affected["nodes"])
        self.outputs = set(affected["metrics"] + affected["artifacts"] + changes["labels"])
        self.original = set().union(*(old[k] for k in ("metrics", "artifacts", "sweeps", "labels")))
        # A change in the branch set or order can change even an independent column.
        self.rows_changed = bool(changes["sweeps"] or changes["sweep_order"])

    def issue(self, item, code, message):
        problems = self.result["diagnostics"]
        if len(problems) < _MAX_DIAGNOSTICS:
            problems.append(dict(path=item["path"], code=code, message=message))
        else:
            self.result["diagnostics_omitted"] += 1
            self.result["truncated"] = True

    def documents(self, kind, visit):
        for item in self.items[kind]:
            try:
                raw = read_item(self.root, item)
            except (OSError, ValueError):
                self.issue(item, "changed", "Cannot reopen the scanned document unchanged.")
                continue
            try:
                visit(item, load_json(raw), raw)
            except (ValueError, KeyError, TypeError, RecursionError, OverflowError):
                self.issue(item, "invalid_link", "Invalid document or evidence link.")

    def add(self, item, kind, via=(), **details):
        if len(self.review) >= _MAX_ROWS:
            self.result["truncated"] = True
            self.issue(item, "review_limit", "Review list limit reached.")
            raise _Full
        number = len(self.review)
        self.review.append(dict(kind=kind, path=item["path"], via=list(via), **details))
        if "entry_id" not in details:
            self.files.setdefault(item["sha256"], number)
        return number

    def companion_names(self, item, doc, *, evaluation=False):
        if Path(item["path"]).name != "report.json" or not self.items["study"]:
            return set()
        names = {"report.csv", "report_long.csv"}
        for branch in doc["branches"]:
            outputs = branch.get("outputs")
            if not isinstance(outputs, dict):
                continue
            for alias, value in outputs.items():
                if evaluation or self.rows_changed or alias in self.outputs:
                    for desc in _walk_artifacts(value):
                        if name := descriptor_object_name(desc):
                            names.add("objects/" + name)
        return names

    def link_run(self, item, kind, names, via=()):
        row = self.add(item, kind, via)
        self.runs.setdefault(item["sha256"], row)
        folder = Path(item["path"]).parent
        for name in names:
            self.companions[folder / name] = row

    def reports(self):
        # A derived report can sort before its source. Index the source
        # digests first, including ancestry when an intermediate run is absent.
        evaluations = []

        def run(item, doc, raw):
            check_saved_report(doc, Path(item["path"]))
            flags = coverage_flags(doc)
            if workflow_issue(doc):
                raise ValueError
            key = item["sha256"]
            self.reports_seen.add(key)
            self.verification_ids[blake3_bytes(raw)] = key
            if item.get("snapshot_id") == self.snapshot:
                self.link_run(item, "run", self.companion_names(item, doc))
            elif "evaluation_sources" in doc:
                sources = [s["report_sha256"] for s in doc["evaluation_sources"]]
                evaluations.append((item, sources, self.companion_names(item, doc, evaluation=True)))
            elif "legacy evaluation" in flags:
                self.issue(item, "legacy_evaluation", "The evaluation has no recorded source digests.")

        self.documents("run", run)
        if not self.runs:
            self.issue({"path": "."}, "no_matching_run",
                       "No saved run in this scan records this snapshot. Use --record-impact for future runs.")
        # Each evaluation appends one source. Prefer the nearest known
        # predecessor, even if the notebook was moved without every run.
        for item, sources, names in sorted(evaluations, key=lambda pair: len(pair[1])):
            parent = next((self.runs[k] for k in reversed(sources) if k in self.runs), None)
            if parent is not None:
                self.link_run(item, "evaluation", names, [parent])
            if any(k not in self.reports_seen for k in sources):
                self.issue(item, "missing_report", "Some evaluation sources are missing from this scan.")

    def matches(self, run, source):
        # Evaluators can read any source value. Their output names have
        # no implied relationship to the original workflow's aliases.
        if self.rows_changed or self.review[run]["kind"] == "evaluation":
            return True
        if not isinstance(source, dict):
            raise ValueError
        if "stage" in source:
            return source["stage"] in self.nodes
        route = source.get("output", source.get("artifact"))
        if isinstance(route, list) and route:
            route = route[0]
        if not isinstance(route, str):
            raise ValueError
        return route in self.outputs or route not in self.original

    def source_run(self, item, digest):
        if not _validate_hex64(digest):
            raise ValueError
        if digest not in self.reports_seen and digest not in self.missing_sources:
            self.missing_sources.add(digest)
            self.issue(item, "missing_report", "Source report changed, was skipped or is outside this scan.")
        return self.runs.get(digest)

    def exported(self, item, doc, raw):
        run = self.source_run(item, item.get("report_sha256"))
        if run is None:
            return
        kind = item["kind"].split("-")[0]
        if kind == "citation":
            if self.matches(run, {"output": doc["output"]}):
                self.add(item, kind, [run])
            return
        digest = doc[kind]["sha256"]
        if not _validate_hex64(digest):
            raise ValueError
        parent = run
        if kind == "table":
            declared = _stored_columns(doc)
            if sha256(_canonical(declared)).hexdigest() != doc["transformation"]["declaration_sha256"]:
                raise ValueError
            columns = {c["name"]: self.matches(run, c["source"]) for c in declared}
            self.tables[item["sha256"]] = run, columns
            if not any(columns.values()):
                return
        else:
            definition = _stored_declaration(doc)
            if sha256(_canonical(definition)).hexdigest() != doc["transformation"]["declaration_sha256"]:
                raise ValueError
            table = item.get("table_provenance_sha256")
            names = [definition["x"], definition["y"], *definition["series"]]
            match = self.tables.get(table)
            if match and match[0] == run and all(n in match[1] for n in names):
                if not any(match[1][n] for n in names):
                    return
                parent = self.files[table]
            else:
                self.issue(item, "missing_table", "Check this figure manually. Its source columns could not be traced.")
        row = self.add(item, kind, [parent])
        self.files.setdefault(digest, row)

    def verification(self, item, doc, raw):
        digest = doc["report"]["content_id"]
        if not _validate_hex64(digest):
            raise ValueError
        if digest not in self.verification_ids:
            self.issue(item, "missing_report", "Source report changed, was skipped or is outside this scan.")
            return
        run = self.runs.get(self.verification_ids[digest])
        if run is not None and any(self.matches(run, check["measure"]) for check in doc["checks"]):
            self.add(item, "verification", [run])

    def notebook(self, item, doc, raw):
        order = _validate_study(doc, Path(item["path"]).name)
        if doc.get("scope") == "excerpt":
            self.issue(item, "excerpt", "Study excerpt. Incoming observations or contradictions may be missing.")
        entries = {entry["id"]: entry for entry in doc["entries"]}
        linked = {}
        folder = Path(item["path"]).parent
        warned = False
        for key in order:
            entry = entries[key]
            digests = {f["sha256"] for f in entry["files"]}
            inputs = sorted({self.inputs[d] for d in digests if d in self.inputs})
            via = {self.files[d] for d in digests if d in self.files}
            via.update(linked[dep] for dep in entry["depends_on"] if dep in linked)
            # A report has BLAKE3 output IDs and no digests for its two CSVs.
            # A study stores SHA-256. Flag exact sibling names for manual review
            # without equating those paths with a verified content match.
            possible = {row for f in entry["files"]
                        if (row := self.companions.get(folder / f["path"])) is not None} - via
            extra = {}
            if possible:
                extra["path_only"] = sorted(possible)
                via.update(possible)
                if not warned:
                    self.issue(item, "path_only", "Some notes match a run output by path only. Check the cited files.")
                    warned = True
            if inputs or via:
                linked[key] = self.add(item, entry["kind"], sorted(via), entry_id=key, inputs=inputs, **extra)

    def collect(self):
        try:
            if self.rows_changed or self.nodes or self.outputs:
                self.reports()
                for kind in ("citation", "table-provenance", "figure-provenance"):
                    self.documents(kind, self.exported)
                self.documents("verification-evidence", self.verification)
            if self.inputs or self.files:
                self.documents("study", self.notebook)
        except _Full:
            pass
        return self.result


def trace(report: dict, root: Path, index: dict) -> dict:
    """Return possible review targets in dependency order, relative to a pinned root."""
    return _Trace(report, root, index).collect()


def describe(row, review):
    """Human-readable labels for both the command line and the desktop."""
    target = row["path"]
    if "entry_id" in row:
        target += " #" + row["entry_id"]
    reasons = ["Input " + name for name in row.get("inputs", [])]
    for i in row["via"]:
        parent = review[i]
        label = parent.get("entry_id") or f"{parent['kind'].capitalize()} {i + 1}"
        reasons.append(label + (" (path only)" if i in row.get("path_only", ()) else ""))
    return row["kind"].capitalize(), target, ", ".join(reasons) or "Workflow snapshot"


def scan_summary(evidence):
    n = len(evidence["review"])
    issues = len(evidence["diagnostics"]) + evidence["diagnostics_omitted"]
    parts = [f"{n} item{'s' if n != 1 else ''} to review", f"{evidence['scanned']} JSON files scanned"]
    if evidence["skipped_count"]:
        parts.append(f"{evidence['skipped_count']} skipped")
    if issues:
        parts.append(f"{issues} warning{'s' if issues != 1 else ''}")
    if evidence["truncated"]:
        parts.append("Scan limit reached")
    return "  ·  ".join(parts)
