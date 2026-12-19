"""JSON Pointer resolution and strict decimal parsing behind every file reading."""

import unittest

from praxic_evidence.measurements import scaled
from praxic_evidence.store import Error


class PointerTests(unittest.TestCase):
    def test_escaped_keys_and_empty_pointer(self):
        self.assertEqual(scaled(b'{"a/b":{"~1":[-3,102]}}', "/a~1b/~01/1", 1, "exact"), 102)
        for data, pointer in [(b"0", ""), (b'{"":0}', "/"), (b'{"01":0}', "/01")]:
            with self.subTest(pointer=pointer):
                self.assertEqual(scaled(data, pointer, 1, "exact"), 0)

    def test_invalid_pointers_and_indices(self):
        data = b'{"rows":[1], "~2":2, "~":3}'
        for pointer in [
            "rows/0",
            "#/rows/0",
            "/~2",
            "/~",
            "/missing",
            "/rows/0/0",
            "/rows/",
            "/rows/-",
            "/rows/01",
            "/rows/+0",
            "/rows/-1",
            "/rows/1",
            "/rows/٠",
            "/rows/" + "9" * 5000,
            0,
        ]:
            with self.subTest(pointer=pointer), self.assertRaises(Error):
                scaled(data, pointer, 1, "exact")

    def test_requires_a_single_strict_json_document(self):
        for data in [b"", b"1 2", b"false", b"null", b"[]", b'{"a":1,"a":2}', b"NaN"]:
            pointer = "/a" if data.startswith(b"{") else ""
            with self.subTest(data=data), self.assertRaises(Error):
                scaled(data, pointer, 1, "exact")


if __name__ == "__main__":
    unittest.main()
