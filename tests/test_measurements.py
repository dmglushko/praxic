import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from praxic_evidence.capture import import_file
from praxic_evidence.measurements import measure, read_measurement
from praxic_evidence.store import Error, Store


class MeasurementTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.store = Store(self.root)
        self.store.init()
        self.labels = {"subject": "estimate", "case": "A", "unit": "mm", "date": "2024-02-29"}

    def artifact(self, data):
        path = self.root / "source"
        path.write_bytes(data)
        return import_file(self.store, "original", path)

    def measure(self, **fields):
        return measure(self.store, "study", **(self.labels | fields))

    def test_extract_from_import(self):
        artifact = self.artifact(b'{"a/b":{"~1":[-3,102]}}')["id"]
        record = self.measure(artifact=artifact, pointer="/a~1b/~01/1")
        self.assertEqual(record["parents"], [artifact])
        self.assertEqual(record["extractor"], "json-pointer/v1")
        self.assertEqual(record["value"], 102)
        self.assertEqual(read_measurement(self.store, self.store.get(record["id"])), 102)

    def test_empty_pointer_and_empty_key(self):
        for data, pointer in [(b"0", ""), (b'{"":0}', "/"), (b'{"01":0}', "/01")]:
            with self.subTest(pointer=pointer):
                artifact = self.artifact(data)["id"]
                record = self.measure(artifact=artifact, pointer=pointer, value=0)
                self.assertEqual(record["extractor"], "json-pointer/v1")
                self.assertEqual(read_measurement(self.store, record), 0)

    def test_reject_wrong_transcription_on_write_and_read(self):
        artifact = self.artifact(b'{"A":102}')["id"]
        fields = {"artifact": artifact, "pointer": "/A", "value": 101}
        before = self.store.ids()
        with self.assertRaises(Error) as error:
            self.measure(**fields)
        self.assertEqual(error.exception.code, "measurement_mismatch")
        self.assertEqual(self.store.ids(), before)

        # A valid record hash alone cannot verify the reported number.
        forged = self.labels | fields | {"extractor": "json-pointer/v1"}
        bad = self.store.add("measurement", "study", forged, parents=[artifact])
        with self.assertRaisesRegex(Error, "101.*102"):
            read_measurement(self.store, self.store.get(bad["id"]))

    def test_declared_value_with_optional_citation(self):
        plain = self.measure(value=-2)
        self.assertEqual(plain["parents"], [])
        self.assertEqual(read_measurement(self.store, plain), -2)
        artifact = self.artifact(b"table on paper")
        cited = self.measure(value=100, artifact=artifact["id"])
        self.assertIsNone(cited["extractor"])
        self.assertIsNone(cited["pointer"])
        self.assertEqual(cited["parents"], [artifact["id"]])
        self.assertEqual(read_measurement(self.store, cited), 100)
        (self.root / ".praxic" / "blobs" / artifact["blob"]).unlink()
        with self.assertRaises(Error):
            read_measurement(self.store, cited)

    def test_corruption_after_first_read(self):
        artifact = self.artifact(b"102")
        record = self.measure(artifact=artifact["id"], pointer="")
        self.assertEqual(read_measurement(self.store, record), 102)
        blob = self.root / ".praxic" / "blobs" / artifact["blob"]
        blob.unlink()
        blob.write_bytes(b"102\n")
        with self.assertRaises(Error):
            read_measurement(self.store, record)

    def test_invalid_inputs(self):
        for fields in [
            {},
            {"pointer": ""},
            {"value": True},
            {"value": 1.0},
            {"value": "1"},
            {"value": 1, "date": "2023-02-29"},
            {"value": 1, "date": "20240229"},
            {"value": 1, "date": "2024-W01-1"},
            {"value": 1, "unit": " "},
            {"value": 1, "case": None},
            {"value": 1, "subject": 5},
            {"value": 1, "artifact": "a" * 64},
        ]:
            with self.subTest(fields=fields), self.assertRaises(Error):
                self.measure(**fields)

    def test_invalid_pointers_and_indices(self):
        artifact = self.artifact(b'{"rows":[1], "~2":2, "~":3}')["id"]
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
                self.measure(artifact=artifact, pointer=pointer)

    def test_requires_single_strict_json_document_and_integer(self):
        for data in [
            b"",
            b"1 2",
            b"false",
            b"null",
            b"1.0",
            b"1e0",
            b'"1"',
            b"[]",
            b'{"a":1,"a":2}',
            b'{"a":1,"b":1.5}',
        ]:
            artifact = self.artifact(data)["id"]
            pointer = "/a" if data.startswith(b"{") else ""
            with self.subTest(data=data), self.assertRaises(Error):
                self.measure(artifact=artifact, pointer=pointer)

    def test_invalid_measurement_record(self):
        record = self.measure(artifact=self.artifact(b"1")["id"], pointer="")
        for fields in [
            {"kind": "note"},
            {"parents": []},
            {"value": True},
            {"value": None},
            {"pointer": None},
            {"extractor": None},
            {"extractor": "module:function"},
        ]:
            with self.subTest(fields=fields), self.assertRaises(Error):
                read_measurement(self.store, record | fields)
        del record["extractor"]
        with self.assertRaises(Error):
            read_measurement(self.store, record)
