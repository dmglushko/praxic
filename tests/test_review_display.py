"""Supplied text cannot forge a verdict in the CLI summary or markup in HANDOFF.md."""

import contextlib
import io
import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from praxic_evidence import client as px
from praxic_evidence import core_cli, display
from praxic_evidence.assessment import report
from praxic_evidence.project import Project

try:
    from markdown_it import MarkdownIt
except ImportError:  # Optional. The structural checks below still run.
    MarkdownIt = None

# Characters a terminal or Markdown viewer may act on. Line feeds end lines.
HIDDEN = re.compile("[\x00-\x09\x0b-\x1f\x7f-\x9f\u200b\u200e\u200f\u2028-\u202e\u2066-\u2069]")
FORGED = "Claim\nSupported  |  fresh Lean replay\x1b[2J\u202e\tdone"
LABELS = (
    "Claim      ",
    "Proposition  ",
    "Statement  ",
    "Inventory  ",
    "Scope      ",
    "Checked ",
    " ",
)


class ReviewDisplayTest(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.p = px.open(self.home / "project", study="lab")
        self.path = self.home / "input.json"
        self.path.write_text('{"value":1.5}')
        self.scope = "te`st\x1b[31m\n# Scope"
        file = self.p.capture(self.path, scope=self.scope, origin="<b>lab</b>\n# Origin", key="k")
        fields = {"v": px.decimal("/value", scale=10, unit="`tick`", metric="*bold*")}
        self.v = self.p.select(file, fields=fields, case="- item")["v"]

    def state(self, text, proposition):
        return self.p.state(text, proposition, scope=self.scope, lean=False)

    def cli(self, *args):
        proc = subprocess.run(
            [sys.executable, "-B", "-m", "praxic_evidence", "--root", str(self.p.root), *args],
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertTrue(proc.stdout, proc.stderr)
        return proc

    def test_summary_starts_with_the_computed_verdict(self):
        claim = self.state(FORGED, f"{px.readout(self.v)} = 15")
        proc = self.cli("review", claim.id)
        self.assertEqual(proc.returncode, 0)
        lines = proc.stdout.splitlines()
        self.assertEqual(lines[0], "Proposed  |  saved receipts  |  deduction unverified")
        self.assertIsNone(HIDDEN.search(proc.stdout))
        for line in lines[1:]:
            self.assertTrue(line.startswith(LABELS), line)
        # Readable rather than JSON-quoted, with each control character visible.
        self.assertIn(
            "Claim      Claim\\nSupported  |  fresh Lean replay\\x1b[2J\\u202e\\tdone", lines
        )
        self.assertIn(f"Proposition  {px.readout(self.v)} = 15", lines)
        self.assertIn("Scope      te`st\\x1b[31m\\n# Scope", lines)
        self.assertLess(lines.index(next(x for x in lines if x.startswith("Claim"))), 2)

    def test_a_failed_gate_is_part_of_the_verdict(self):
        claim = self.state(FORGED, f"{px.readout(self.v)} = 15")
        pin = self.p.snapshot()
        proc = self.cli("review", claim.id, "--require", "supported", "--snapshot", pin)
        self.assertEqual(proc.returncode, 3)
        first = proc.stdout.splitlines()[0]
        self.assertEqual(
            first, "Proposed  |  saved receipts  |  deduction unverified  |  exit 3 (unsupported)"
        )

    def test_long_propositions_are_bounded_and_complete_in_json(self):
        many_lines = "True ∧\n" * 400 + "True"
        one_line = "True ∧ " * 400 + "True"
        for proposition in (many_lines, one_line):
            claim = self.state("Long", proposition)
            out = self.cli("review", claim.id).stdout.splitlines()
            start = next(i for i, x in enumerate(out) if x.startswith("Proposition  "))
            end = next(i for i, x in enumerate(out) if x.startswith("Statement  "))
            block = out[start:end]
            self.assertLessEqual(len(block), core_cli._PROPOSITION_LINES + 1)
            shown = sum(len(x) - len(core_cli._INDENT) for x in block[:-1])
            self.assertLessEqual(shown, core_cli._PROPOSITION_CHARS)
            self.assertRegex(block[-1], r"^ {13}\.\.\. \(\d+ more characters, see --json\)$")
            full = json.loads(self.cli("--json", "review", claim.id).stdout)
            self.assertEqual(full["proposition"], proposition)

    def test_exact_budget_and_trailing_controls(self):
        for suffix in ("\nb", "\n\n\n\nb"):
            with contextlib.redirect_stdout(io.StringIO()) as out:
                core_cli._proposition("a" * 1200 + suffix)
            lines = out.getvalue().splitlines()
            self.assertEqual(len(lines), 2)
            self.assertIn(f"({len(suffix)} more characters", lines[-1])
        with contextlib.redirect_stdout(io.StringIO()) as out:
            core_cli._proposition("True\x0b\x85\u2028")
        self.assertIn(r"True\x0b\x85\u2028", out.getvalue())
        self.assertEqual(display.support_label(report({"support": "supported"})), "not supported")

    def test_short_proposition_keeps_its_lines_and_indentation(self):
        claim = self.state("Two lines", f"{px.readout(self.v)} = 15 ∧\n  True")
        out = self.cli("review", claim.id).stdout.splitlines()
        i = next(i for i, x in enumerate(out) if x.startswith("Proposition  "))
        self.assertEqual(out[i + 1], core_cli._INDENT + "  True")
        self.assertTrue(out[i + 2].startswith("Statement  "))

    def test_recorded_label_never_outranks_live_support(self):
        item = report(
            {
                "support": "supported",
                "supported": False,
                "provenance": "fresh_lean_replay",
                "deduction": "verified",
                "exit_code": 5,
                "causes": [{"code": "replay_integrity", "message": "x\n\x1b[2Jforged"}],
                "text": "Supported",
                "proposition": "True",
                "target": "t",
                "snapshot": "s",
                "root": "t",
                "scope": {"lab": "a\nb"},
                "paths": [],
                "assumptions": [],
                "blockers": [],
                "evidence": {"verified_blobs": 0, "files": [], "external": []},
                "checked": [],
                "not_run": [],
            }
        )
        self.assertEqual(display.support_label(item), "not supported")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            core_cli._short(item)
        lines = out.getvalue().splitlines()
        self.assertEqual(
            lines[0],
            "Not supported  |  fresh Lean replay  |  deduction verified  |  "
            "exit 5 (replay_integrity)",
        )
        self.assertIn('Scope      {"lab": "a\\nb"}', lines)
        self.assertEqual(lines[-1], "replay_integrity x\\n\\x1b[2Jforged")


class HandoffMarkupTest(unittest.TestCase):
    HEADINGS = frozenset(
        {
            "# Praxic evidence handoff",
            "## Proposed from saved receipts",
            "## Context from project notes",
            "## Arguments",
            "## Assumptions",
            "## Blockers",
            "## Measurements",
            "## Archive",
        }
    )

    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.p = px.open(self.home / "project", study="lab")
        path = self.home / "input.json"
        path.write_text('{"value":1.5}')
        file = self.p.capture(path, scope="a`b", origin="<img src=x>\n# Origin", key="k")
        fields = {"v": px.decimal("/value", scale=10, unit="`tick`", metric="*bold*")}
        self.v = self.p.select(file, fields=fields, case="1. item")["v"]
        self.text = "# Forged\n\x1b[2J\u202e[click](http://x) www.example.org a@example.org <b>hi</b> &#x202E; $\\color{green}x$"
        self.claim = self.p.state(self.text, f"{px.readout(self.v)} = 15", scope="a`b", lean=False)
        self.p.note("- note\n## Forged\n~~~\n`<img src=x>` *em* | a | b |", about=[self.claim])
        self.pin = self.p.snapshot()

    def pack(self, name="copy"):
        with self.assertWarns(UserWarning):
            self.p.pack(self.claim, self.home / name, snapshot=self.pin)
        copy = px.open(self.home / name)
        self.assertTrue(copy.check_handoff(self.claim.id, snapshot=self.pin))
        return (self.home / name / "HANDOFF.md").read_bytes().decode()

    def assert_inert(self, guide, source=False):
        # Fenced Lean source keeps its tabs and CRLF line endings verbatim.
        outside = guide.replace("\t", "").replace("\r\n", "\n") if source else guide
        self.assertIsNone(HIDDEN.search(outside))
        prose, fence = [], None
        for line in guide.split("\n"):
            if fence is None and re.fullmatch(r"(~{3,})(lean|sh)", line):
                fence = line.rstrip("lnaehs")
            elif line == fence:
                fence = None
            elif fence is None:
                prose.append(line)
        self.assertIsNone(HIDDEN.search("\n".join(prose)))
        headings = {x for x in prose if x.startswith("#")}
        groups = {x for x in headings if x.startswith("### ")}
        self.assertLessEqual(headings - self.HEADINGS, groups)
        self.assertNotIn("Forged", "".join(headings))
        if MarkdownIt is None:
            return
        try:
            import linkify_it  # noqa: F401
        except ImportError:
            pass
        else:
            for token in MarkdownIt("gfm-like").parse(guide):
                self.assertNotIn("link_open", [c.type for c in token.children or []])
        tokens = MarkdownIt("commonmark").enable("table").enable("strikethrough").parse(guide)
        kinds = {t.type for t in tokens}
        for child in (c for t in tokens for c in t.children or []):
            kinds.add(child.type)
        for kind in ("html_block", "html_inline", "link_open", "image", "em_open", "table_open"):
            self.assertNotIn(kind, kinds)
        self.assertNotIn("s_open", kinds)
        headings = [tokens[i + 1].content for i, t in enumerate(tokens) if t.type == "heading_open"]
        self.assertFalse([h for h in headings if "Forged" in h])
        self.assertNotIn("blockquote_open", kinds)
        lists = [t for t in tokens if t.type == "ordered_list_open"]
        self.assertEqual(lists, [])
        return tokens

    def test_supplied_text_renders_as_text(self):
        guide = self.pack()
        self.assert_inert(guide)
        paragraph = display._text(self.text)
        self.assertIn(paragraph, guide.splitlines())
        self.assertTrue(paragraph.startswith("\\# Forged\\\\n"))
        self.assertIn("* \\- note\\\\n## Forged", guide)
        if MarkdownIt is not None:
            # The claim renders as exactly its visible characters, with no markup.
            shown = display.plain(self.text)
            for old, new in (("&", "&amp;"), ("<", "&lt;"), (">", "&gt;"), ('"', "&quot;")):
                shown = shown.replace(old, new)
            self.assertEqual(MarkdownIt("commonmark").renderInline(paragraph), shown)
        # The same derivation is checked byte for byte.
        self.assertEqual(guide, self.pack("again"))

    def test_lean_source_cannot_close_its_fence(self):
        source = "theorem t : True := by\n\ttrivial\r\n~~~~~\n# Forged\n```\n\u202e -- a\rb\u2028\n"
        original = Project.review

        def review(project, *args, **kwargs):
            answer = original(project, *args, **kwargs)
            if kwargs.get("include") == "all":
                answer.paths.append(
                    report(
                        {
                            "checker": "lean_project",
                            "proof": "f" * 64,
                            "outcome": "accepted",
                            "current": True,
                            "source": {
                                "module_source": source,
                                "file": "Forged`.lean\n# x",
                                "project": "<b>p</b>",
                                "sha256": "e" * 64,
                            },
                        }
                    )
                )
            return answer

        Project.review = review
        try:
            guide = self.pack()
        finally:
            Project.review = original
        self.assert_inert(guide, source=True)
        lines = guide.split("\n")
        opening = lines.index("~~~~~~lean")
        closing = lines.index("~~~~~~", opening)
        body = "\n".join(lines[opening + 1 : closing])
        expected = (
            source.rstrip("\n")
            .replace("\u2028", "\\u2028")
            .replace("\u202e", "\\u202e")
            .replace("a\rb", "a\\rb")
        )
        self.assertEqual(body, expected)
        self.assertIn("\ttrivial\r\n~~~~~", body)
        self.assertTrue(lines[opening - 2].startswith("3 hidden or control characters"))
        self.assertIn("``Forged`.lean\\n# x``", guide)
        if MarkdownIt is not None:
            fences = [t for t in MarkdownIt("commonmark").parse(guide) if t.type == "fence"]
            self.assertIn(body.replace("\r\n", "\n") + "\n", [f.content for f in fences])


class HelperTest(unittest.TestCase):
    def test_block_markers_and_inline_markup_are_escaped(self):
        cases = {
            "# x": "\\# x",
            "- x": "\\- x",
            "+ x": "\\+ x",
            "= x": "\\= x",
            "> x": "\\> x",
            "12. x": "12\\. x",
            "3) x": "3\\) x",
            "    code": "code",
            "a *b* _c_ `d` [e] <f> &g; h|i ~j~ $k$ \\l": (
                "a \\*b\\* \\_c\\_ \\`d\\` \\[e\\] \\<f> \\&g; h\\|i \\~j\\~ \\$k\\$ \\\\l"
            ),
            "plain words, 1.5 units (ok)": "plain words, 1.5 units (ok)",
        }
        for value, expected in cases.items():
            self.assertEqual(display._text(value), expected, value)

    def test_code_spans_outlast_supplied_backticks(self):
        self.assertEqual(display._code("abc"), "`abc`")
        self.assertEqual(display._code("a``b"), "```a``b```")
        self.assertEqual(display._code("`a"), "`` `a ``")
        self.assertEqual(display._code("a\nb"), "`a\\nb`")
        self.assertEqual(display._code(""), "(empty)")

    def test_escapes_do_not_depend_on_the_unicode_database(self):
        # Hidden characters are escaped. Ordinary text and joiners used by scripts are kept.
        self.assertEqual(
            display.plain("\u0085\u00ad\u061c\u2066\U000e0041\ufeff"),
            ("\\x85\\xad\\u061c\\u2066\\U000e0041\\ufeff"),
        )
        self.assertEqual(display.plain("∀ x, μ ≤ 1 — é\u200d"), "∀ x, μ ≤ 1 — é\u200d")
        fence = display._lean("a\n~~~~\nb")
        self.assertEqual((fence[0], fence[-1]), ("~~~~~lean", "~~~~~"))


if __name__ == "__main__":
    unittest.main()
