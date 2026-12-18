"""Render supplied text without granting it control of the surrounding report."""

import json
import re


def visible(text):
    return "".join(
        c if c.isprintable() else c.encode("unicode_escape").decode("ascii") for c in text
    )


def quoted(value):
    return visible(json.dumps(value, ensure_ascii=False))


def inline(value):
    """Use a Markdown code span longer than any run of backticks in its contents."""
    text = quoted(value)
    ticks = "`" * (1 + max(map(len, re.findall(r"`+", text)), default=0))
    return ticks + text + ticks


def lean_block(text):
    fence = "~" * (1 + max(2, max(map(len, re.findall("~+", text)), default=0)))
    return [fence + "lean", "\n".join(map(visible, text.split("\n"))), fence]
