"""Generate the *trusted* side of a scientific Lean comparison.

Only a small vocabulary of terms can appear in the challenge. Proofs may use
Lean tactics, but are only ever inserted into the separate, untrusted solution.
"""

import re
from textwrap import indent

from .records import nonempty, require
from .store import canonical, digest

PROTOCOL = "science-lean/v1"
LIMIT = 1 << 20
_ID = r"[0-9a-f]{64}"
_SYMBOL = re.compile(rf"(readout|quantity|fact)_({_ID})")
# Re-tokenize and re-emit, never splice a proposition into the challenge.
# No comments, command syntax, escaped identifiers, quotes, macros or tactics.
_TOKEN = re.compile(
    r"\s+|[A-Za-z_][A-Za-z0-9_.]*|[0-9]+|<->|->|<=|>=|!=|"
    r"[()∀∃,:+*/%^<>=≤≥≠∧∨¬→↔∣-]"
)
_WORD = re.compile(
    r"[A-Za-z][0-9]*|Int|Nat|Prop|True|False|Int\.(?:natAbs|ofNat|toNat)|"
    r"Nat\.(?:succ|gcd|lcm)|min|max"
)
_OPERATORS = {"->": "→", "<->": "↔", "<=": "≤", ">=": "≥", "!=": "≠"}


def _id(key):
    require(type(key) is str and re.fullmatch(_ID, key), "Expected a result ID")
    return key


def readout(result: str) -> str:
    """The integer recorded for this exact result."""
    return "readout_" + _id(result)


def quantity(result: str) -> str:
    """An interpreted integer quantity. Relate it to the readout explicitly."""
    return "quantity_" + _id(result)


def fact(name: str) -> str:
    """An uninterpreted atomic proposition with a stable name."""
    require(nonempty(name), "Supply a fact name")
    return "fact_" + digest(name.encode())


def proposition(text: str) -> tuple[str, list[str]]:
    """Return Lean syntax and all referenced result IDs. Lean checks the types."""
    require(nonempty(text) and len(text) <= 16384, "Supply a bounded formal proposition")
    tokens, references = [], set()
    offset = depth = 0
    while offset < len(text):
        match = _TOKEN.match(text, offset)
        require(match, f"Unexpected proposition syntax at character {offset}")
        offset = match.end()
        token = match.group()
        if token.isspace():
            continue
        if symbol := _SYMBOL.fullmatch(token):
            name, key = symbol.groups()
            if name != "fact":
                references.add(key)
            token = f"({name} {int(key, 16)})"
        elif token[0].isalpha() or token[0] == "_":
            require(_WORD.fullmatch(token), f"Unsupported identifier {token!r}")
        elif token == "(":
            depth += 1
        elif token == ")":
            depth -= 1
        require(0 <= depth <= 128, "Unbalanced or deeply nested proposition")
        tokens.append(_OPERATORS.get(token, token))
    require(depth == 0, "Unbalanced proposition")
    return " ".join(tokens), sorted(references)


def statement(target: dict, premises: list[dict]) -> str:
    """Pin ordered IDs even when two papers or results assert equal values."""
    tag = int(digest(canonical([PROTOCOL, target["id"], [row["id"] for row in premises]])), 16)
    clauses = []
    for row in [*premises, target]:
        if row["kind"] == "result":
            require(type(row["value"]) is int, "A result must contain an exact integer")
            text = f"{readout(row['id'])} = {row['value']}"
        else:
            text = row["proposition"]
        term, _ = proposition(text)
        clauses.append(f"(({term}) : Prop)")
    implication = " →\n    ".join(clauses)
    # The comparator's fixed entry point is named calibrate. A reflexive
    # conjunct commits the full binding without assuming anything about it.
    return (
        "set_option autoImplicit false\n"
        "theorem calibrate (readout quantity : Nat → Int) (fact : Nat → Prop) :\n"
        f"    ({tag} : Nat) = {tag} ∧\n"
        f"    ({implication}) :=\n"
    )


def challenge(header: str) -> str:
    source = header + "  by sorry\n"
    require(len(source.encode()) <= LIMIT, "Challenge exceeds 1 MiB")
    return source


def _proof_term(proof: str):
    # The comparator audits the dependencies of its entry point. Do not let
    # a proof close the surrounding term and add unrelated declarations,
    # which would be outside that audit. Keep delimiters literal by excluding
    # comments, strings, escaped identifiers and quotations.
    require(nonempty(proof) and len(proof) <= LIMIT, "Supply a bounded Lean proof term")
    require(
        not any(token in proof for token in ("'", '"', "`", "«", "»", "#", "--", "/-", "-/"))
        and all(c.isprintable() or c in "\n\t" for c in proof),
        "Expected a proof term without comments, quotations or commands",
    )
    depth = 0
    for token in re.finditer(r"[()]", proof):
        if token.group() == "(":
            depth += 1
        else:
            depth -= 1
        require(depth >= 0, "A proof cannot close its enclosing term")
    require(depth == 0, "Unbalanced proof term")


def has_placeholder(proof: str) -> bool:
    """Also reject discarded holes that might never reach the exported theorem."""
    return bool(re.search(r"\b(?:sorry|sorryAx|admit|axiom|axioms)\b", proof))


def solution(header: str, count: int, proof: str) -> str:
    _proof_term(proof)
    names = " ".join(f"h{i}" for i in range(count))
    binder = f"fun {names} =>" if count else ""
    source = header + f"  And.intro rfl ({binder}\n" + indent(proof, "    ") + "\n  )\n"
    require(len(source.encode()) <= LIMIT, "Solution exceeds 1 MiB")
    return source
