"""Spell Praxic propositions in Lean and wrap a short proof term in an ordinary module.

Only a small vocabulary of terms can appear in a proposition. A proof term may
use Lean tactics, but it is only ever placed inside one theorem of a generated
module that Praxic imports like any other Lean project.
"""

import re
from textwrap import indent

from .json_codec import integer_text
from .records import nonempty, require
from .store import digest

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


def clause(row: dict) -> str:
    """The Lean proposition a premise or target contributes, over PraxicData symbols."""
    if row["kind"] == "result":
        require(type(row["value"]) is int, "A result must contain an exact integer")
        text = f"{readout(row['id'])} = {integer_text(row['value'])}"
    else:
        text = row["proposition"]
    term, _ = proposition(text)
    return term


def _proof_term(proof: str):
    # The generated module holds exactly one theorem. Do not let a proof close
    # the surrounding term and add declarations or commands of its own. Keep
    # delimiters literal by excluding comments, strings, escaped identifiers
    # and quotations.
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


def proof_module(module: str, export: str, target: dict, premises: list[dict], term: str) -> str:
    """One theorem ``module.proof`` of ``export.goal`` from the exported premises ``export.p<i>``.

    The term sees each premise as ``h<i>`` with its proposition spelled out,
    exactly as the target and premises were recorded. Lean checks that the
    theorem's type is the exported target.
    """
    _proof_term(term)
    require(
        not has_placeholder(term), "A proof cannot contain sorry or axioms", "inadmissible_proof"
    )
    binders = " ".join(f"(h{i} : ({clause(row)}))" for i, row in enumerate(premises))
    facts = " ".join(
        f"{export}.p{i}_eq" if row["kind"] == "result" else f"{export}.p{i}"
        for i, row in enumerate(premises)
    )
    body = f"(show ({clause(target)}) from (\n{indent(term, '      ')}\n    ))"
    if premises:
        body = f"(fun {binders} =>\n    {body}) {facts}"
    source = (
        f"import {export}\n"
        "set_option autoImplicit false\n"
        f"namespace {module}\n"
        "open PraxicData in\n"
        f"theorem proof : {export}.goal :=\n"
        f"  {body}\n"
        f"end {module}\n"
    )
    require(len(source.encode()) <= LIMIT, "Proof module exceeds 1 MiB")
    return source
