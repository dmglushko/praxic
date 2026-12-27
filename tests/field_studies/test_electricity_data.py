"""Offline checks for the synthetic forecasting library and independent scoring."""

import csv
import shutil
import tempfile
import unittest
from pathlib import Path

from examples.field_studies import electricity


class ElectricityData(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls._library = Path(tmp.name) / "electricity"
        electricity.generate(cls._library)

    def setUp(self):
        self.library = Path(self.enterContext(tempfile.TemporaryDirectory())) / "electricity"
        shutil.copytree(self._library, self.library)
        self.inputs = self.library / "input"
        self.truth = self.library / "release/truth.csv"

    def test_pins_correction_and_non_overwrite(self):
        electricity.verify(self.library)
        with self.assertRaises(FileExistsError):
            electricity.generate(self.library)
        with (self.inputs / "history.csv").open() as stream:
            history = list(csv.DictReader(stream))
        self.assertEqual(len(history), 730 * 24)
        self.assertEqual(history[-1]["date"], "2023-12-31")
        raw = electricity._read(self.inputs / "outlook.csv", electricity.WEATHER)
        fixed = electricity._read(self.library / "release/corrected.csv", electricity.WEATHER)
        self.assertEqual(len(raw), 672)
        self.assertNotEqual(raw, fixed)
        for (day, hour), temp in raw.items():
            source = (hour + 6) % 24 if day.startswith("2024-07") else hour
            self.assertEqual(fixed[day, source], temp)

    def test_reject_bad_forecasts(self):
        lines = self.truth.read_text().splitlines()
        path = self.library / "forecast.csv"
        for bad in (
            lines[:-1],
            lines + [lines[1]],
            ["date,hour,kw"] + lines[1:],
            *([lines[0], "2024-01-08,0," + value] + lines[2:] for value in ("nan", "-1", "inf")),
        ):
            with self.subTest(row=bad[1]):
                path.write_text("\n".join(bad))
                with self.assertRaises(ValueError):
                    electricity.validate(path, self.inputs)

    def test_only_weather_can_change_during_corrected_week(self):
        rows = self.truth.read_text().splitlines()
        for folder in ("inherited", "handoff"):
            root = self.library / "third" / folder
            root.mkdir(parents=True)
            for name in ("calendar.csv", "weather.csv"):
                (root / name).write_text("\n".join(rows))
        july = next(i for i, row in enumerate(rows) if row.startswith("2024-07"))
        rows[july] = "2024-07-08,0,0"
        (root / "weather.csv").write_text("\n".join(rows))
        result = electricity.check(self.library, self.library)
        self.assertEqual(result["weather"]["changed_hours"], 1)
        (root / "calendar.csv").write_text("\n".join(rows))
        with self.assertRaisesRegex(ValueError, "Unexpected calendar"):
            electricity.check(self.library, self.library)
        (root / "calendar.csv").write_bytes(self.truth.read_bytes())
        rows[1] = "2024-01-08,0,0"
        (root / "weather.csv").write_text("\n".join(rows))
        with self.assertRaisesRegex(ValueError, "Unexpected weather"):
            electricity.check(self.library, self.library)

    def test_peak_error_uses_daily_maxima(self):
        truth = {key: 100.0 for key in electricity.validate(self.truth, self.inputs)}
        prediction = dict(truth)
        prediction["2024-01-08", 0] = 60
        prediction["2024-01-08", 1] = 120
        result = electricity.score(prediction, truth)
        self.assertEqual(result["overall"]["mae_mw"], 60 / 672)
        self.assertEqual(result["overall"]["daily_peak_mae_mw"], 20 / 28)
        self.assertEqual(result["2024-01"]["daily_peak_mae_mw"], 20 / 7)
        self.assertEqual(result["2024-07"]["mae_mw"], 0)
