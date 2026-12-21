"""Render project-supplied values safely in terminal and handoff reports."""

import re

from . import json_codec

# Characters that can hide, reorder or overwrite neighbouring text: C0 and C1
# controls, bidirectional controls, line and paragraph separators, invisible
# operators, tags and lone surrogates. The set is explicit rather than taken
# from unicodedata so that HANDOFF.md derives identically on every Python.
_HIDDEN = (
    r"\x00-\x1f\x7f-\x9f\u00ad\u061c\u180e\u200b\u200e\u200f\u2028-\u202e"
    r"\u2060-\u2064\u2066-\u206f\ufeff\ufff9-\ufffb\ud800-\udfff\U000e0000-\U000e007f"
)
_HIDDEN_CHAR = re.compile(f"[{_HIDDEN}]")
# Source keeps its tabs and line endings and escapes everything else.
_HIDDEN_SOURCE = re.compile(
    r"\r(?!\n)|[\x00-\x08\x0b\x0c\x0e-\x1f" + _HIDDEN.removeprefix(r"\x00-\x1f") + "]"
)
_NAMED = {"\n": r"\n", "\t": r"\t", "\r": r"\r"}
# Inline Markdown, HTML, entity, table, strikethrough and math delimiters.
_MARKUP = re.compile(r"([\\`*_\[\]<&|~$])")
_BLOCK = re.compile(r"[-+=>#]|(\d{1,9})[.)]")


def _escape(match):
    char = match.group()
    if char in _NAMED:
        return _NAMED[char]
    code = ord(char)
    if code < 0x100:
        return f"\\x{code:02x}"
    return f"\\u{code:04x}" if code < 0x10000 else f"\\U{code:08x}"


def plain(value):
    """Supplied text on one line, with each hidden or control character shown as an escape."""
    if isinstance(value, (dict, list, tuple, bool)) or value is None:
        value = json_codec.dumps(value, ensure_ascii=False)
    if type(value) is int:
        return json_codec.integer_text(value)
    return _HIDDEN_CHAR.sub(_escape, str(value))


def support_label(item):
    """The support a reader may rely on. A recorded label never outranks the live result."""
    support = plain(item.support)
    if support == "supported" and item.get("supported") is not True:
        return "not supported"
    return support


def _text(value):
    """Supplied prose that renders as itself and cannot start a block or carry markup."""
    text = _MARKUP.sub(r"\\\1", plain(value).strip())
    # Keep bare URLs and email addresses inert in autolink-enabled renderers.
    text = re.sub(r"(:(?=//)|@|(?<=\w)\.(?=[^\W\d_]))", lambda m: "\\" + m[0], text)
    block = _BLOCK.match(text)
    if block and block[1]:
        return text[: block.end() - 1] + "\\" + text[block.end() - 1 :]
    return "\\" + text if block else text


def _code(value):
    """A code span longer than any run of backticks in the supplied value."""
    text = plain(value)
    if not text:
        return "(empty)"
    ticks = "`" * (1 + max(map(len, re.findall("`+", text)), default=0))
    if text[0] in "` " or text[-1] in "` ":
        text = f" {text} "
    return ticks + text + ticks


def _lean(source):
    """Fence source verbatim apart from escaped hidden characters, which are announced."""
    shown, hidden = _HIDDEN_SOURCE.subn(_escape, source)
    fence = "~" * max(3, 1 + max(map(len, re.findall("~+", shown)), default=0))
    notice = []
    if hidden:
        notice = [
            (
                f"{hidden} hidden or control characters in this source are shown as escapes. "
                "The archived source is unchanged."
            ),
            "",
        ]
    return [*notice, fence + "lean", shown, fence]
