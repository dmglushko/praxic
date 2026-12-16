"""Generate a closed Lean challenge and its proof for bounded-reference cases."""

import re

from .records import require
from .store import canonical, digest

MAX_CASES = 16

_LEMMA = """theorem boundedReference {x r t a b : Int} {bound limit : Nat}
    (hx : x = a) (hr : r = b) (hb : (r - t).natAbs ≤ bound)
    (h : (a - b).natAbs + bound ≤ limit) : (x - t).natAbs ≤ limit := by
  calc
    (x - t).natAbs = (x - r + (r - t)).natAbs := by
      rw [← Int.add_sub_assoc, Int.sub_add_cancel]
    _ ≤ (x - r).natAbs + (r - t).natAbs := Int.natAbs_add_le _ _
    _ ≤ (x - r).natAbs + bound := Nat.add_le_add_left hb _
    _ ≤ limit := by
      rw [hx, hr]
      exact h

"""
_APPLICATION = "fun hx hr hb => boundedReference hx hr hb (by decide)"


def _reading(reading):
    require(isinstance(reading, dict), "Expected a reading")
    key, value = reading.get("id"), reading.get("value")
    require(isinstance(key, str) and re.fullmatch("[0-9a-f]{64}", key), "Invalid reading ID")
    require(type(value) is int, "Expected an integer reading")
    return int(key, 16), value


def _case(row):
    require(isinstance(row, dict), "Expected a calibration case")
    estimate, x = _reading(row.get("estimate"))
    reference, r = _reading(row.get("reference"))
    bound, limit = row.get("reference_error"), row.get("limit")
    require(type(bound) is int and bound >= 0, "Invalid reference error")
    require(type(limit) is int and limit >= 0, "Invalid limit")
    # Bind the full premise table without inserting any project text into Lean.
    case = int(digest(canonical(row)), 16)
    return (
        f"    (readout {estimate} = {x} →\n"
        f"     readout {reference} = {r} →\n"
        f"     (readout {reference} - truth {case}).natAbs ≤ {bound} →\n"
        f"     (readout {estimate} - truth {case}).natAbs ≤ {limit})"
    )


def sources(rows: list[dict]) -> tuple[str, str]:
    """Conjoin the cases in order. Lean decides each concrete arithmetic obligation."""
    require(1 <= len(rows) <= MAX_CASES, f"Expected 1 to {MAX_CASES} calibration cases")
    cases = " ∧\n".join(_case(row) for row in rows)
    statement = f"theorem calibrate (readout truth : Nat → Int) :\n{cases} :=\n"
    proof = _APPLICATION
    if len(rows) > 1:
        proof = "⟨" + ",\n   ".join([_APPLICATION] * len(rows)) + "⟩"
    return statement + "  by sorry\n", _LEMMA + statement + f"  {proof}\n"
