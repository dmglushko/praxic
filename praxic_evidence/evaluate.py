"""Pure claim evaluation. Saving a verdict is a separate, explicit operation."""

from functools import lru_cache
from pathlib import Path

from . import __version__, comparison, formal, lineage, rules
from .records import ALL, BOUND, EQUALS, FORMAL, SPEEDUP, require, typed
from .store import Error, canonical, digest


@lru_cache(maxsize=1)
def checker():
    # Fingerprint installed checker code, never files from the inspected project.
    package = Path(__file__).parent
    modules = {p.name: digest(p.read_bytes()) for p in sorted(package.glob("*.py"))}
    return {
        "version": __version__,
        "digest": digest(canonical(modules)),
        "rules_digest": modules["rules.py"],
        "comparison_digest": modules["comparison.py"],
    }


def failure(exc):
    integrity = {
        "corrupt": "corrupt",
        "not_found": "missing",
        "measurement_mismatch": "mismatch",
    }.get(exc.code, "unverified")
    return {
        "status": "unknown",
        "integrity": integrity,
        "issues": [{"code": exc.code, "message": str(exc)}],
    }


def review(view, result, *keys):
    disputes = view.disputes(*keys)
    if disputes:
        result["objections"] = disputes
        for dispute in disputes:
            if not dispute["resolutions"]:
                result["issues"].append({"code": "unresolved_objection", "id": dispute["id"]})
                result["status"] = "unknown"
    return result


class Evaluator:
    def __init__(self, view):
        self.view = view
        self._results = {}
        self._active = set()

    def use(self, key):
        if key in self._results:
            return self._results[key]
        require(key not in self._active, "Cycle in claim dependencies")
        claim = typed(self.view, key, "claim")
        self._active.add(key)
        try:
            result = self._evaluate(claim)
        except Error as exc:
            result = failure(exc)
        finally:
            self._active.remove(key)
        result = review(self.view, result, key)
        result.update(
            id=key,
            study=claim["study"],
            predicate=claim["predicate"],
            snapshot=self.view.snapshot,
            checker=checker(),
            visible_records=len(self.view.inventory),
        )
        result.setdefault("coverage", "unknown")
        result.setdefault("arguments", [])
        if self.view.by_kind["cache_hit"]:
            sources = set(self.view.walk(key)["records"])
            result["cache_drift"] = [
                {
                    "hit": row["id"],
                    "name": row["cache_name"],
                    "fields": row["drift"],
                    "execution": row["execution"],
                }
                for row in self.view.by_kind["cache_hit"]
                if row["id"] in sources and row["drift"]
            ]
        if self.view.errors:
            result["unreadable_records"] = sorted(self.view.errors)
            if result["status"] == "supported":
                # The record could be an applicable audit. Blob failures, in
                # contrast, are scoped to justifications that read that blob.
                result["status"] = "unknown"
                result["issues"].append({"code": "incomplete_audit_scan"})
        self._results[key] = result
        return result

    def _evaluate(self, claim):
        if claim["predicate"] == FORMAL:
            return formal.evaluate(self.view, claim)
        if claim["predicate"] == SPEEDUP:
            result = comparison.evaluate(self.view, claim)
            return review(self.view, result, *sorted(self.view.dependencies[claim["id"]]))
        if claim["predicate"] == ALL:
            requirements = claim["requirements"]
            require(
                requirements and sorted(requirements) == claim["parents"],
                "Expected the exact set of required claims",
            )
            children = []
            for key in requirements:
                try:
                    child = self.use(key)
                except Error as exc:
                    child = failure(exc)
                children.append({"id": key, "status": child["status"], "issues": child["issues"]})
            states = {c["status"] for c in children}
            status = next((s for s in ("refuted", "unknown", "open") if s in states), "supported")
            issues = [
                {"code": "requirement_not_supported", "id": c["id"], "status": c["status"]}
                for c in children
                if c["status"] != "supported"
            ]
            return {"status": status, "requirements": children, "issues": issues}
        if claim["predicate"] == EQUALS:
            reading = rules.observation(self.view, claim["measurement"])
            require(type(claim["value"]) is int, "Expected integer")
            matches = reading["value"] == claim["value"]
            return review(
                self.view,
                {
                    "status": "supported" if matches else "refuted",
                    "measurement": reading,
                    "expected": claim["value"],
                    "integrity": "verified",
                    "issues": [] if matches else [{"code": "unequal"}],
                },
                reading["id"],
            )
        require(claim["predicate"] == BOUND, "Unsupported predicate")
        args = [self._argument(claim, a) for a in self.view.arguments[claim["id"]]]
        supports = [a["id"] for a in args if a["status"] == "supported"]
        if supports:
            status = "supported"
        elif any(a["status"] == "unknown" for a in args):
            status = "unknown"
        else:
            status = "open"
        return {
            "status": status,
            "arguments": args,
            "supports": supports,
            "measurement": claim["measurement"],
            "limit": claim["limit"],
            "issues": []
            if supports
            else [{"code": "no_sufficient_argument" if args else "no_argument"}],
        }

    def _argument(self, claim, argument):
        try:
            result = rules.triangle(self.view, claim, argument)
        except Error as exc:
            result = failure(exc)
        result.update(
            id=argument["id"],
            rule=argument["rule"],
            reference_id=argument["reference"],
            assumption=argument["assumption"],
        )
        return review(
            self.view,
            result,
            argument["id"],
            claim["measurement"],
            argument["reference"],
            argument["assumption"],
            *result.get("audits", ()),
        )

    def impact(self, key, before=None, *, by_digest=False):
        trace = self.view.walk(key, forward=True, by_digest=by_digest)
        claims = []
        for record_id in trace["records"]:
            if self.view.records.get(record_id, {}).get("kind") != "claim":
                continue
            current = self.use(record_id)
            change = {
                "id": record_id,
                "study": current["study"],
                "status": current["status"],
                "supports": current.get("supports", []),
            }
            if before is not None:
                old = before.use(record_id) if record_id in before.view.records else {}
                change.update(
                    previous=old.get("status"),
                    status_changed=old.get("status") != current["status"],
                    previous_supports=old.get("supports", []),
                )
            claims.append(change)
        return lineage.describe(self.view, {**trace, "claims": claims})

    def save(self, key):
        assessment = self.use(key)
        return self.view.store.add(
            "verdict",
            assessment["study"],
            {"assessment": assessment, "inventory": self.view.inventory},
            parents=[key],
        )
