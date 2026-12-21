"""The same evidence must be readable in differently configured interpreters."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from praxic_evidence import json_codec, measurements, poisson_check, selection
from praxic_evidence.store import Error, Store, canonical, parse


class EvidenceLimits(unittest.TestCase):
    def test_integer_round_trip_across_process_limits(self):
        with tempfile.TemporaryDirectory() as root:
            store = Store(Path(root))
            store.init()
            extreme = measurements.scaled(b"9" * 1024 + b"e2048", "", 10**1024, "exact")
            row = store.add("probe", "limits", {"numbers": [extreme, -(10**4299)]})
            script = """
import sys
from pathlib import Path
from praxic_evidence.store import Store, canonical, parse
from praxic_evidence.science_lean import clause

store = Store(Path(sys.argv[1]))
row = store.get(sys.argv[2])
assert parse(canonical(row)) == row
assert len(clause({"kind":"result", "id":row["id"], "value":row["numbers"][0]})) > 4096
assert sys.get_int_max_str_digits() == int(sys.argv[3])
"""
            for digits in ("640", "0"):
                subprocess.run(
                    [sys.executable, "-c", script, root, row["id"], digits],
                    env={**os.environ, "PYTHONINTMAXSTRDIGITS": digits},
                    check=True,
                )

    def test_integer_contract_applies_to_reader_and_writer(self):
        for sign in (-1, 1):
            largest = sign * (json_codec.INTEGER_BOUND - 1)
            self.assertEqual(parse(canonical(largest)), largest)
            with self.assertRaisesRegex(Error, "4300"):
                canonical(sign * json_codec.INTEGER_BOUND)
            with self.assertRaisesRegex(Error, "4300"):
                parse(("-" if sign < 0 else "") + "9" * 4301)

    def test_depth_counts_containers_and_ignores_escaped_text(self):
        text = '[{\\"' * 300
        encoded = "[" * 256 + json.dumps(text) + "]" * 256
        self.assertEqual(canonical(parse(encoded)), encoded.encode())
        with self.assertRaisesRegex(Error, "nested"):
            canonical([parse(encoded)])
        for depth in (257, 2000):
            document = ("[" * depth + "0" + "]" * depth).encode()
            for reader in (
                parse,
                measurements.numeric_document,
                poisson_check._native,
                lambda raw: selection._parse_json(raw, "Roster"),
            ):
                with (
                    self.subTest(depth=depth, reader=reader),
                    self.assertRaisesRegex(ValueError, "256"),
                ):
                    reader(document)

    def test_depth_guard_runs_before_decoder_on_a_small_stack(self):
        subprocess.run(
            [
                sys.executable,
                "-c",
                """
from concurrent.futures import ThreadPoolExecutor
import threading
from praxic_evidence.store import Error, parse
threading.stack_size(256 * 1024)
with ThreadPoolExecutor(1) as pool:
    try:
        pool.submit(parse, "[" * 2000 + "1" + "]" * 2000).result()
    except Error as exc:
        assert "256" in str(exc)
    else:
        raise AssertionError("excessive nesting accepted")
""",
            ],
            check=True,
        )
