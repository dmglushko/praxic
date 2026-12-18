"""One request selects many individually addressable readings, then reviews recheck each."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from praxic_evidence import selection
from praxic_evidence.graph import View
from praxic_evidence.science import Science, readout
from praxic_evidence.selection import column, decimal, legend, load, metric, preview, select
from praxic_evidence.store import METADATA, Error

TABLE = """mode,case,n,trial,certify,seconds,method
original,slab,16,0,0.018929629,3.8279094,Q4
original,slab,16,1,0.018511709,3.79665683,Q4
mapped,slab,16,0,0.012000001,3.1,Q4
mapped,slab,16,1,0.0115,3.2,Q4
tet,slab,16,0,9,9,P3
"""

ROSTER = """mode,case,n,trial
mapped,slab,16,0
mapped,slab,16,1
original,slab,16,0
original,slab,16,1
"""

KEYS = [
    {"column": "mode", "type": "string"},
    {"column": "case", "type": "string"},
    {"column": "n", "type": "integer"},
    {"column": "trial", "type": "integer"},
]


class SelectionTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.g = Science(self.root / "project")
        self.scope = {"study": "timers"}

    def file(self, name, text, scope=None, label=None):
        path = self.root / name
        path.write_text(text, newline="")
        return self.g.file_result(
            source=path, text=label or f"File {name}", scope=self.scope if scope is None else scope
        )

    def table(self, text=TABLE, **extra):
        spec = {
            "keys": KEYS,
            "filters": [{"column": "mode", "in": ["original", "mapped"]}],
            "require": [{"column": "method", "in": ["Q4"]}],
        }
        return spec | extra

    def roster(self, text=ROSTER):
        return {"file": self.file("roster.csv", text)}

    def certify(self, **extra):
        return {"certify": column("certify", unit="ns", scale=10**9, **extra)}

    def assertCode(self, code, call, *args, **kwargs):
        with self.assertRaises(Error) as caught:
            call(*args, **kwargs)
        self.assertEqual(caught.exception.code, code, str(caught.exception))
        return caught.exception

    # --- Named scalars -------------------------------------------------------

    def test_pointer_members_are_the_existing_measurements_and_names_do_not_matter(self):
        g = self.g
        f = self.file("loss.json", '{"baseline": {"total": "87.5"}, "candidate": {"total": 78}}')
        fields = {
            "baseline": decimal("/baseline/total", unit="loss ticks", scale=10),
            "candidate": decimal("/candidate/total", unit="loss ticks", metric="candidate_total"),
        }
        first = select(g, f, fields=fields, case="heldout")
        self.assertEqual(first["order"], ["baseline", "candidate"])
        named = {"basis": "fields", "status": "complete", "expected": 2}
        self.assertEqual(first["coverage"], named)
        same = g.measure(
            f,
            metric="/baseline/total",
            pointer="/baseline/total",
            unit="loss ticks",
            case="heldout",
            scale=10,
        )
        self.assertEqual(first["members"]["baseline"], same)
        self.assertEqual(g[same]["value"], 875)
        # A rename or reorder changes the group, never the readings.
        renamed = select(
            g, f, fields={"cand": fields["candidate"], "base": fields["baseline"]}, case="heldout"
        )
        self.assertEqual(renamed["order"], ["cand", "base"])
        self.assertEqual(set(renamed["members"].values()), set(first["members"].values()))
        self.assertNotEqual(renamed["id"], first["id"])
        for view in (g.store, View(g.store)):
            self.assertEqual(load(view, first["id"])["members"], first["members"])
        for key in first["members"].values():
            self.assertTrue(g.status(key)["usable"])
        info = legend(View(g.store), first["members"]["candidate"])
        self.assertEqual(info["value"], 78)
        self.assertEqual(info["metadata"]["metric"], "candidate_total")
        self.assertEqual(info["source"]["locator"], {"pointer": "/candidate/total"})
        self.assertEqual(info["source"]["origin"], "imported")
        self.assertEqual(info["unrecorded"], [])
        # Inexact, missing and duplicate readings fail before anything is written.
        before = len(g.store.ids())
        self.assertCode(
            "inexact_measurement", select, g, f, fields={"b": decimal("/baseline/total", unit="t")}
        )
        self.assertCode(
            "invalid_pointer", select, g, f, fields={"b": decimal("/missing", unit="t")}
        )
        self.assertCode(
            "invalid_selection",
            select,
            g,
            f,
            fields={"a": fields["baseline"], "b": fields["baseline"]},
        )
        self.assertEqual(len(g.store.ids()), before)

    def test_manifest_metrics_are_the_existing_results(self):
        g = self.g
        path = self.root / "manifest.json"
        path.write_text(
            json.dumps(
                {
                    "provenance": {"engine": "test"},
                    "metrics": [
                        {"case_id": "a", "loss": 7, "steps": 3},
                        {"case_id": "b", "loss": 9},
                    ],
                }
            )
        )
        exp = g.experiment(path, text="Two cases", scope=self.scope)
        fields = {"loss_a": metric("loss"), "loss_b": metric("loss", case="b")}
        chosen = select(g, exp, fields=fields, case="a")
        self.assertEqual(chosen["members"]["loss_a"], g.result(exp, "a", "loss"))
        self.assertEqual(g[chosen["members"]["loss_b"]]["value"], 9)
        self.assertEqual(load(g.store, chosen["id"])["id"], chosen["id"])
        info = legend(g.store, chosen["members"]["loss_b"])
        self.assertEqual(info["source"]["kind"], "experiment")
        self.assertEqual(info["source"]["locator"], {"index": 1, "case_id": "b"})
        self.assertEqual(info["unrecorded"], ["extractor", "rounding", "scale", "unit"])
        self.assertCode("missing_case", select, g, exp, fields={"x": metric("loss", case="c")})
        self.assertCode("invalid_record", select, g, exp, fields={"x": metric("steps", case="b")})
        self.assertCode("invalid_selection", select, g, exp, fields={"x": metric("loss")})
        self.assertCode(
            "invalid_selection", select, g, exp, fields={"x": decimal("/a", unit="u")}, case="a"
        )

    # --- Keyed CSV -----------------------------------------------------------

    def test_csv_without_roster_reports_unknown_coverage(self):
        g = self.g
        f = self.file("trials.csv", TABLE)
        chosen = select(g, f, fields=self.certify(), csv=self.table())
        self.assertEqual(chosen["coverage"], {"basis": "none", "status": "unknown", "slots": 4})
        self.assertEqual(len(chosen["members"]), 4)
        self.assertEqual(chosen["order"][0], 'certify["original","slab",16,0]')
        member = g[chosen["members"]['certify["mapped","slab",16,1]']]
        self.assertEqual(member["value"], 11_500_000)
        self.assertEqual(member["key"], {"mode": "mapped", "case": "slab", "n": 16, "trial": 1})
        self.assertEqual(
            (member["row"], member["coverage"], member["parents"]), (4, "unknown", [f])
        )
        self.assertTrue(g.status(member["id"])["usable"])
        self.assertEqual(
            legend(g.store, member["id"])["source"]["locator"],
            {"column": "certify", "key": member["key"], "row": 4},
        )
        self.assertEqual(load(View(g.store), chosen["id"])["slots"], chosen["slots"])

    def test_csv_roster_order_groups_and_rounding(self):
        g = self.g
        trials = self.file("trials.csv", TABLE)
        spec = self.table(
            roster=self.roster(),
            order=[{"column": "mode", "values": ["original", "mapped"]}],
            group=["mode", "case", "n"],
        )
        fields = {
            "certify": column("certify", unit="ns", scale=10**9),
            "wall_us": column("seconds", unit="us", scale=10**6, rounding="floor", metric="wall"),
        }
        chosen = select(g, trials, fields=fields, csv=spec)
        roster = spec["roster"]["file"]
        self.assertEqual(chosen["coverage"]["roster"], roster)
        self.assertEqual(chosen["coverage"]["status"], "complete")
        self.assertIn(roster, chosen["parents"])
        # Roster order within each listed mode, fields in their given order.
        self.assertEqual(
            chosen["order"][:4],
            [
                'certify["original","slab",16,0]',
                'wall_us["original","slab",16,0]',
                'certify["original","slab",16,1]',
                'wall_us["original","slab",16,1]',
            ],
        )
        self.assertEqual(
            chosen["groups"][1],
            {
                "key": {"mode": "mapped", "case": "slab", "n": 16},
                "members": {
                    "certify": ['certify["mapped","slab",16,0]', 'certify["mapped","slab",16,1]'],
                    "wall_us": ['wall_us["mapped","slab",16,0]', 'wall_us["mapped","slab",16,1]'],
                },
            },
        )
        values = {k: g[v]["value"] for k, v in chosen["members"].items()}
        self.assertEqual(values['wall_us["original","slab",16,0]'], 3_827_909)
        self.assertEqual(values['certify["mapped","slab",16,0]'], 12_000_001)
        for key in chosen["members"].values():
            self.assertEqual(g[key]["parents"], sorted([trials, roster]))
            self.assertTrue(g.status(key)["usable"])
        # Opposite rounding directions agree with exact integer arithmetic.
        signs = self.file("signs.csv", "k,v\na,-1.5\nb,1.5\n")
        for rounding, expected in (("floor", [-2, 1]), ("ceil", [-1, 2])):
            picked = select(
                g,
                signs,
                fields={"v": column("v", unit="u", rounding=rounding)},
                csv={"keys": [{"column": "k", "type": "string"}]},
            )
            self.assertEqual([g[picked["members"][a]]["value"] for a in picked["order"]], expected)
        self.assertCode(
            "inexact_measurement",
            select,
            g,
            signs,
            fields={"v": column("v", unit="u")},
            csv={"keys": [{"column": "k", "type": "string"}]},
        )

    def test_missing_extra_and_duplicate_slots_are_named(self):
        g = self.g
        roster = self.roster()
        missing = self.file("missing.csv", TABLE.replace("mapped,slab,16,1,0.0115,3.2,Q4\n", ""))
        error = self.assertCode(
            "incomplete_coverage",
            select,
            g,
            missing,
            fields=self.certify(),
            csv=self.table(roster=roster),
        )
        self.assertEqual(error.details, {"missing": ['["mapped","slab",16,1]'], "extra": []})
        extra = self.file("extra.csv", TABLE + "mapped,slab,16,2,0.1,1,Q4\n")
        error = self.assertCode(
            "incomplete_coverage",
            select,
            g,
            extra,
            fields=self.certify(),
            csv=self.table(roster=roster),
        )
        self.assertEqual(error.details["extra"], [{"key": '["mapped","slab",16,2]', "row": 6}])
        repeated = self.file("repeat.csv", TABLE + "original,slab,16,1,0.5,1,Q4\n")
        error = self.assertCode(
            "duplicate_key", select, g, repeated, fields=self.certify(), csv=self.table()
        )
        self.assertEqual(
            error.details["duplicates"], [{"key": '["original","slab",16,1]', "rows": [2, 6]}]
        )
        # Rows excluded by a filter cannot collide.
        self.assertTrue(
            select(
                g,
                self.file("other.csv", TABLE + "tet,slab,16,0,8,8,P3\n"),
                fields=self.certify(),
                csv=self.table(),
            )
        )
        error = self.assertCode(
            "duplicate_roster_key",
            select,
            g,
            missing,
            fields=self.certify(),
            csv=self.table(roster=self.roster(ROSTER + "mapped,slab,16,0\n")),
        )
        self.assertEqual(error.details["duplicates"], ['["mapped","slab",16,0]'])
        before = len(g.store.ids())
        self.assertCode(
            "incomplete_coverage",
            select,
            g,
            missing,
            fields=self.certify(),
            csv=self.table(roster=roster),
        )
        self.assertEqual(len(g.store.ids()), before)

    def test_invalid_keys_requirements_and_filters_are_diagnosed(self):
        g = self.g
        cases = {
            "invalid_key": [
                ("original,slab,16,0", "original,slab,016,0"),
                ("mapped,slab,16,0", " mapped,slab,16,0"),
                ("original,slab,16,1", "original,,16,1"),
            ],
            "requirement_failed": [("0.0115,3.2,Q4", "0.0115,3.2,P3")],
            "missing_value": [("0.0115,3.2", ",3.2")],
            "invalid_measurement": [("0.0115,3.2", "1.5e,3.2"), ("0.0115,3.2", "+1,3.2")],
            "invalid_csv": [("tet,slab,16,0,9,9,P3", "tet,slab,16,0,9,9")],
        }
        for code, edits in cases.items():
            for old, new in edits:
                with self.subTest(code=code, new=new):
                    f = self.file("bad.csv", TABLE.replace(old, new, 1), label=f"{code} {new}")
                    error = self.assertCode(
                        code, select, g, f, fields=self.certify(), csv=self.table()
                    )
                    self.assertTrue(error.details or code == "missing_value", error.details)
        bad = self.file("bad.csv", TABLE.replace("original,slab,016,0", "x"), label="filter")
        bad_filter = self.file("f.csv", TABLE.replace("tet,slab,16,0", "tet,slab,x,0"))
        self.assertTrue(select(g, bad_filter, fields=self.certify(), csv=self.table()))
        mode = self.file("m.csv", TABLE.replace("tet,", '"tet ",'))
        self.assertCode("invalid_key", select, g, mode, fields=self.certify(), csv=self.table())
        error = self.assertCode(
            "unmatched_filter",
            select,
            g,
            bad,
            fields=self.certify(),
            csv=self.table(filters=[{"column": "mode", "in": ["original", "maped"]}]),
        )
        self.assertEqual(error.details["unmatched_filters"], [{"column": "mode", "value": "maped"}])
        self.assertCode(
            "missing_column",
            select,
            g,
            bad,
            fields=self.certify(),
            csv=self.table(require=[{"column": "degree", "in": ["4"]}]),
        )
        self.assertCode(
            "missing_column",
            select,
            g,
            bad,
            fields={"x": column("absent", unit="u")},
            csv=self.table(),
        )
        dup_header = self.file("h.csv", "k,v,k\na,1,b\n")
        self.assertCode(
            "invalid_csv",
            select,
            g,
            dup_header,
            fields={"v": column("v", unit="u")},
            csv={"keys": [{"column": "k", "type": "string"}]},
        )

    def test_specifications_are_strict(self):
        g = self.g
        f = self.file("trials.csv", TABLE)
        bad_specs = [
            {"fields": {"1bad": column("certify", unit="u")}, "csv": self.table()},
            {"fields": {"a b": column("certify", unit="u")}, "csv": self.table()},
            {"fields": {"x": column("certify", unit="")}, "csv": self.table()},
            {"fields": {"x": column("certify", unit="u", scale=0)}, "csv": self.table()},
            {"fields": {"x": column("certify", unit="u", rounding="nearest")}, "csv": self.table()},
            {"fields": {"x": column("mode", unit="u")}, "csv": self.table()},
            {"fields": {"x": column("certify", unit="u")}},
            {"fields": {"x": decimal("/a", unit="u")}, "csv": self.table()},
            {"fields": {"x": column("certify", unit="u")}, "csv": self.table(), "case": "c"},
            {"fields": {"x": column("certify", unit="u")}, "csv": self.table(extra=1)},
            {
                "fields": {"x": column("certify", unit="u")},
                "csv": self.table(keys=[{"column": "n", "type": "float"}]),
            },
            {
                "fields": {"x": column("certify", unit="u")},
                "csv": self.table(filters=[{"column": "n", "in": ["16"]}]),
            },
            {
                "fields": {"x": column("certify", unit="u")},
                "csv": self.table(filters=[{"column": "method", "in": ["Q4"]}]),
            },
            {"fields": {"x": column("certify", unit="u")}, "csv": self.table(group=["method"])},
            {"fields": {"x": column("certify", unit="u") | {"extra": 1}}, "csv": self.table()},
            {"fields": {}, "csv": self.table()},
        ]
        for spec in bad_specs:
            with self.subTest(spec=spec):
                self.assertCode("invalid_selection", select, g, f, **spec)
        self.assertCode(
            "roster_not_independent",
            select,
            g,
            f,
            fields=self.certify(),
            csv=self.table(roster={"file": f}),
        )
        other = self.file("roster.csv", ROSTER, scope="another study")
        self.assertCode(
            "scope_mismatch",
            select,
            g,
            f,
            fields=self.certify(),
            csv=self.table(roster={"file": other}),
        )

    def test_json_roster_with_columns_filters_and_product(self):
        g = self.g
        inventory = self.file(
            "inventory.json",
            json.dumps(
                {
                    "trial_ids": [0, 1],
                    "cases": [["slab", "brick", 16, 1], ["slab", "mapped", 16, 2]],
                }
            ),
        )
        roster = {
            "file": inventory,
            "pointer": "/cases",
            "columns": ["case", "geometry", "n", None],
            "filters": [{"column": "geometry", "in": ["mapped"]}],
            "product": [
                {"column": "mode", "values": ["original", "mapped"]},
                {"column": "trial", "pointer": "/trial_ids"},
            ],
        }
        trials = self.file("trials.csv", TABLE)
        chosen = select(g, trials, fields=self.certify(), csv=self.table(roster=roster))
        self.assertEqual(chosen["coverage"]["expected"], 4)
        self.assertEqual(chosen["order"][0], 'certify["original","slab",16,0]')
        self.assertEqual(load(View(g.store), chosen["id"])["coverage"], chosen["coverage"])
        # The stored, normalized specification selects the same group again.
        spec = chosen["spec"]
        fields = {f["name"]: {k: v for k, v in f.items() if k != "name"} for f in spec["fields"]}
        again = select(g, trials, fields=fields, case=spec["case"], csv=spec["csv"])
        self.assertEqual(again["id"], chosen["id"])
        typed_string = self.file(
            "inv2.json", json.dumps({"trial_ids": ["0", "1"], "cases": [["slab", "mapped", 16, 2]]})
        )
        self.assertCode(
            "invalid_roster",
            select,
            g,
            trials,
            fields=self.certify(),
            csv=self.table(roster=roster | {"file": typed_string}),
        )
        clash = roster | {"columns": ["case", "geometry", "n", "trial"]}
        self.assertCode(
            "invalid_roster", select, g, trials, fields=self.certify(), csv=self.table(roster=clash)
        )

    # --- Review, interruption and forgery -------------------------------------

    def test_review_rechecks_each_member_and_depends_on_the_roster(self):
        g = self.g
        trials = self.file("trials.csv", TABLE)
        spec = self.table(roster=self.roster())
        chosen = select(g, trials, fields=self.certify(), csv=spec)
        member = chosen["members"]['certify["original","slab",16,0]']
        claim = g.hypothesis("Positive certification", f"0 < {readout(member)}", scope=self.scope)
        self.assertIn(member, g.trace(claim)["objects"])
        self.assertIn(member, g.impact(spec["roster"]["file"])["records"])
        with mock.patch.object(selection, "_table", wraps=selection._table) as parsed:
            catalog = g.catalog()
        self.assertEqual(parsed.call_count, 1)
        self.assertTrue(
            all(
                o.get("status") == "available"
                for o in catalog["objects"]
                if o["id"] in chosen["members"].values()
            )
        )
        g.retract(spec["roster"]["file"], reason="The roster was for another campaign")
        self.assertFalse(g.status(member)["usable"])
        self.assertEqual(load(g.store, chosen["id"])["id"], chosen["id"])

    def test_forged_values_keys_and_columns_are_rejected(self):
        g = self.g
        trials = self.file("trials.csv", TABLE)
        chosen = select(g, trials, fields=self.certify(), csv=self.table())
        row = g[chosen["members"]['certify["original","slab",16,0]']]
        fields = {k: v for k, v in row.items() if k not in METADATA}
        other = g[chosen["members"]['certify["original","slab",16,1]']]
        forgeries = {
            "value": fields | {"value": fields["value"] + 1},
            "key": fields | {"key": other["key"]},
            "swapped timer": fields | {"column": "seconds"},
            "row": fields | {"row": 2},
            "coverage": fields | {"coverage": "complete"},
            "requirement": fields
            | {"table": fields["table"] | {"require": [{"column": "method", "in": ["P3"]}]}},
            "filter": fields
            | {"table": fields["table"] | {"filters": [{"column": "mode", "in": ["mapped"]}]}},
        }
        for name, forged in forgeries.items():
            with self.subTest(name=name):
                key = g.store.add("result", "forged", forged, parents=row["parents"])["id"]
                state = g.status(key)
                self.assertFalse(state["usable"])
                self.assertIn("issue", state)
        # A weaker but self-consistent specification is a different, valid reading.
        weaker = fields | {"table": fields["table"] | {"require": []}}
        key = g.store.add("result", "weaker", weaker, parents=row["parents"])["id"]
        self.assertNotEqual(key, row["id"])
        self.assertTrue(g.status(key)["usable"])
        # The swapped column holds the seconds reading, which is a different record.
        swapped = select(
            g,
            trials,
            fields={"certify": column("seconds", unit="ns", scale=10**9, metric="certify")},
            csv=self.table(),
        )
        self.assertTrue(set(swapped["members"].values()).isdisjoint(chosen["members"].values()))

    def test_interrupted_publication_leaves_no_group(self):
        g = self.g
        trials = self.file("trials.csv", TABLE)
        add = g.store.add
        calls = []

        def failing(kind, *args, **kwargs):
            calls.append(kind)
            if len(calls) == 3:
                raise OSError("interrupted")
            return add(kind, *args, **kwargs)

        with mock.patch.object(g.store, "add", side_effect=failing), self.assertRaises(OSError):
            select(g, trials, fields=self.certify(), csv=self.table())
        self.assertEqual([r for r in View(g.store).by_kind[selection.KIND]], [])
        chosen = select(g, trials, fields=self.certify(), csv=self.table())
        self.assertEqual(len(View(g.store).by_kind["result"]), 4)
        # A group that omits a member is not the selection its specification describes.
        record = {k: v for k, v in g[chosen["id"]].items() if k not in METADATA}
        dropped = record["order"][-1]
        partial = record | {
            "order": record["order"][:-1],
            "members": {k: v for k, v in record["members"].items() if k != dropped},
        }
        forged = g.store.add(
            selection.KIND,
            "forged",
            partial,
            parents=sorted(set(chosen["parents"]) - {record["members"][dropped]}),
        )
        self.assertCode("selection_mismatch", load, g.store, forged["id"])
        renamed = record | {
            "members": dict(record["members"]) | {dropped: record["members"][record["order"][0]]}
        }
        forged = g.store.add(selection.KIND, "forged", renamed, parents=chosen["parents"])
        self.assertCode("result_mismatch", load, g.store, forged["id"])
        self.assertCode("invalid_record", load, g.store, chosen["members"][dropped])

    def test_equal_readings_from_two_instruments_stay_distinct(self):
        g = self.g
        first = self.file("a.csv", "k,v\nx,5\n", label="Timer A")
        second = self.file("b.csv", "k,v\nx,5\n", label="Timer B")
        spec = {"keys": [{"column": "k", "type": "string"}]}
        a = select(g, first, fields={"v": column("v", unit="ns")}, csv=spec)
        b = select(g, second, fields={"v": column("v", unit="ns")}, csv=spec)
        self.assertEqual(g[a["members"]['v["x"]']]["value"], g[b["members"]['v["x"]']]["value"])
        self.assertNotEqual(a["members"], b["members"])

    def test_preview_writes_nothing(self):
        g = self.g
        trials = self.file("trials.csv", TABLE)
        before = len(g.store.ids())
        shown = preview(View(g.store), trials, fields=self.certify(), csv=self.table())
        self.assertEqual(len(g.store.ids()), before)
        self.assertNotIn("members", shown)
        self.assertEqual(shown["readings"]['certify["original","slab",16,1]']["value"], 18_511_709)


if __name__ == "__main__":
    unittest.main()
