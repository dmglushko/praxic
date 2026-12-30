"""The one language for choosing data, in Python and on the command line.

    final and out-of-date
    (pilot or dead-end) and not failed
    template:solve and input:panels=160 and name:"solution 4*"

A bare word is a tag or a state. Nothing here knows the graph. It parses a
condition and decides it for one datum from the answers to its single terms.
"""

import json
import re
from typing import NamedTuple

from ..store import Error

KINDS = ("name", "template", "input")
HIDDEN = "hidden"  # carries a tag that is hidden by default
_OPERATORS = {"and", "or", "not"}
_TOKEN = re.compile(r'\s*(?:([()])|((?:"(?:[^"\\]|\\.)*"|[^\s()"])+))', re.DOTALL)
_QUOTED = re.compile(r'"(?:[^"\\]|\\.)*"', re.DOTALL)
_TAG = re.compile(r"\w[\w.+/-]*")


class Term(NamedTuple):
    kind: str  # "word" for a tag or a state, otherwise one of KINDS
    value: str
    port: str | None = None


class Condition(NamedTuple):
    text: str
    tree: tuple  # a Term, or ("not", tree), or ("and" / "or", [trees])

    def terms(self, *kinds):
        todo, found = [self.tree], {}
        while todo:
            node = todo.pop()
            if isinstance(node, Term):
                if not kinds or node.kind in kinds:
                    found[node] = None
            else:
                todo += node[1]
        return list(found)[::-1]


def word_of(state):
    """How a state is written in a condition: ``out of date`` becomes ``out-of-date``."""
    return state.replace(" ", "-")


def check_tag(name, reserved):
    if not isinstance(name, str) or not _TAG.fullmatch(name):
        raise Error(f"Invalid tag {name!r}. Use letters, digits and . _ - + / without spaces")
    if name.lower() in _OPERATORS | {HIDDEN, *reserved}:
        raise Error(f"{name!r} has a meaning of its own in a condition. Choose another word for the tag")
    return name


def parse(text):
    if not isinstance(text, str) or not text.strip():
        raise Error("The condition is empty. Write for example 'final and out-of-date'")
    tokens, at, end = [], 0, len(text.rstrip())
    while at < end:
        found = _TOKEN.match(text, at)
        if not found:
            raise Error(f"Cannot read {text[at:].strip()!r} in the condition. A quote is not closed")
        tokens.append(found.group(1) or found.group(2))
        at = found.end()
    try:
        tree, rest = _any(tokens, 0, text)
    except RecursionError:
        raise Error("The condition is nested too deeply") from None
    if rest < len(tokens):
        raise Error(f"There is a ')' without '(' in {text!r}")
    return Condition(text, tree)


def _any(tokens, at, text):
    """Terms joined by the same operator. Mixing two needs parentheses, so nobody has to know which goes first."""
    node, at = _one(tokens, at, text)
    parts, joined = [node], None
    while at < len(tokens) and tokens[at] != ")":
        operator = tokens[at].lower()
        if operator not in ("and", "or"):
            raise Error(f"Write 'and' or 'or' before {tokens[at]!r} in {text!r}")
        if joined not in (None, operator):
            raise Error(f"{text!r} mixes 'and' with 'or'. Add parentheses, like 'a and (b or c)'")
        joined = operator
        node, at = _one(tokens, at + 1, text)
        parts.append(node)
    return (joined, parts) if joined else node, at


def _one(tokens, at, text):
    if at == len(tokens) or tokens[at] == ")" or tokens[at].lower() in ("and", "or"):
        where = f"before {tokens[at]!r} in" if at < len(tokens) else "at the end of"
        raise Error(f"Something is missing {where} {text!r}")
    if tokens[at].lower() == "not":
        node, at = _one(tokens, at + 1, text)
        return ("not", [node]), at
    if tokens[at] == "(":
        node, at = _any(tokens, at + 1, text)
        if at == len(tokens):
            raise Error(f"A '(' is not closed in {text!r}")
        return node, at + 1
    return _term(tokens[at]), at + 1


def _term(token):
    kind, mark, rest = token.partition(":")
    if not mark or '"' in kind:
        return Term("word", _plain(token))
    if kind not in KINDS:
        raise Error(f"Unknown condition {token!r}. Tags and states are written alone, like final or "
                    "out-of-date. The others are name:PATTERN, template:NAME and input:PORT=TEXT")
    rest = _plain(rest)
    if kind != "input":
        if not rest:
            raise Error(f"Say which {kind}, like {kind}:solve")
        return Term(kind, rest)
    port, mark, value = rest.partition("=")
    if not mark or not port:
        raise Error(f"Write {token!r} as input:PORT=TEXT, like input:panels=160")
    return Term(kind, value, port)


def _plain(token):
    """Take off quotes, which are JSON strings and can stand anywhere in a word."""
    def text(found):
        try:
            return json.loads(found.group(), strict=False)
        except ValueError:
            raise Error(f"{found.group()} is not a JSON string. Write a backslash as \\\\") from None
    return _QUOTED.sub(text, token)


def decide(node, truth):
    """True, False, or None as long as ``truth`` does not know some term that matters."""
    if isinstance(node, Term):
        return truth(node)
    operator, parts = node
    if operator == "not":
        answer = decide(parts[0], truth)
        return None if answer is None else not answer
    settles, unknown = operator == "or", False
    for part in parts:
        answer = decide(part, truth)
        if answer is settles:
            return settles
        unknown = unknown or answer is None
    return None if unknown else not settles
