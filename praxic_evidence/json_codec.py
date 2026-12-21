"""Bounds shared by evidence writers and readers, independent of interpreter settings."""

import json
import re
import sys
from decimal import Decimal

MAX_DEPTH = 256
# Covers the largest scaled measurement and the usual Python integer range.
MAX_DIGITS = 4300
INTEGER_BOUND = 10**MAX_DIGITS
_STRUCTURAL = re.compile(r'\\.|["{}\[\]]')


def integer_text(value):
    """Decimal(int) and its fixed-point format are exact at any context precision."""
    if not -INTEGER_BOUND < value < INTEGER_BOUND:
        raise ValueError(f"Integer exceeds {MAX_DIGITS} digits")
    return format(Decimal(value), "f")


def parse_integer(token):
    if len(token) > MAX_DIGITS + token.startswith("-"):
        raise ValueError(f"Integer exceeds {MAX_DIGITS} digits")
    # Python always permits conversions of up to 640 digits.
    return int(token) if len(token) <= 640 else int(Decimal(token))


def loads(text, *, parse_int=parse_integer, **options):
    """Reject excessive nesting before the platform JSON parser uses its stack."""
    if text.count("[") + text.count("{") > MAX_DEPTH:
        depth = 0
        quoted = False
        for match in _STRUCTURAL.finditer(text):
            token = match[0]
            if token == '"':
                quoted = not quoted
            elif not quoted and token in ("[", "{"):
                depth += 1
                if depth > MAX_DEPTH:
                    raise ValueError(f"JSON exceeds {MAX_DEPTH} nested containers")
            elif not quoted and token in ("]", "}"):
                depth -= 1
    return json.loads(text, parse_int=parse_int, **options)


def dumps(value, **options):
    """Use compact output for large integers if the host refuses pretty printing."""
    try:
        return json.dumps(value, **options)
    except ValueError:
        if not 0 < sys.get_int_max_str_digits() < MAX_DIGITS:
            raise

    # This fallback preserves the canonical separators, ordering and UTF-8 bytes.
    comma, colon = options.get("separators", (", ", ": "))

    def encode(item):
        if type(item) is int:
            return integer_text(item)
        if isinstance(item, (list, tuple)):
            return "[" + comma.join(map(encode, item)) + "]"
        if isinstance(item, dict):
            keys = sorted(item) if options.get("sort_keys") else item
            return "{" + comma.join(encode(k) + colon + encode(item[k]) for k in keys) + "}"
        return json.dumps(item, **options)

    return encode(value)
