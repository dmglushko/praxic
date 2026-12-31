"""Random work in two studies, where one keeps importing parts of the other.

Both sides change the same few names: values, files, statements, judgments, rules, templates, withdrawals,
operations, their outputs, and what a name stands for. After each import these must hold:

- A refused import leaves every record and stored file as it was. What its message asks for helps.
- A declaration changed here stays, and is reported if theirs differs. Any other one is as it is there.
  Nothing disappears unless the report names it. This also holds for results of runs.
- What was withdrawn here stays withdrawn until it is restored here.
- A judgment counts only for the statement it was made for, and so does a rule that names a claim as its reason.
- Every current result has the contents that its declaration gives.
- Everything that is still declared has all it names, and `status`, `verify` and `plan` work.
- Every withdrawal that ended is in the report.
- Tags made here stay as they are, and are named if their data go. Tags from there are as they are there,
  apart from those taken off here. An import never changes what a tag here means or hides.

The test reads the tables itself and keeps its own list of what was brought, so it shares no code with imports.
"""

import json
import os
import random
import re
import tempfile
import unittest
from pathlib import Path

import praxic
from praxic import Error
from praxic.store import digest

SCRIPT = 'test SALT != bad || exit 3; printf "SALT-%s" "$(cat {a:path})" > {o}; printf "%s+%s" "$(cat {o})" {n:value} > {side}'
SEEDS = int(os.environ.get("PRAXIC_TEST_HISTORIES", 20))
NAMES = [f"n{i}" for i in range(6)]
OPS = ["A", "B", "n0"]


class Side:
    """Somebody who works in a study, on names with this prefix."""

    def __init__(self, study, rng, who, pre=""):
        self.study, self.rng, self.who, self.pre = study, rng, who, pre
        self.withdrawn = {}  # {name: reason}, of what was withdrawn here and not restored

    def name(self):
        return self.pre + self.rng.choice(NAMES)

    def of(self, kind):
        found = [n for n in self.study.names() if n.startswith(self.pre) and self.study.data(n)["kind"] == kind]
        return self.rng.choice(found) if found else self.name()

    def value(self):
        self.study.value(self.name(), self.rng.randrange(3))

    def file(self):
        name = self.name()
        path = self.study.root / f"{self.who}-{name.replace('/', '-')}.txt"
        path.write_text(str(self.rng.randrange(3)))
        self.study.file(name, path)

    def claim(self):
        name = self.rng.choice([self.name(), self.of("claim")])
        self.study.claim(name, f"Statement {self.rng.randrange(4)}", lean=self.rng.choice([None, None, "0 < 1"]),
                         about=self.rng.choice([None, self.who]))

    def reword(self):
        self.study.claim(self.of("claim"), f"Statement {self.rng.randrange(4, 8)}")

    def judge(self):
        self.study.judge(self.of("claim"), evidence=self.name(), who=self.who, reasoning=f"Reason {self.rng.randrange(3)}")

    def confirm(self):
        self.study.confirm(self.of("claim"), who=self.who)

    def take_judgment_back(self):
        self.study.remove(f"judge:{self.of('claim')}")

    def withdraw(self):
        # Few names and reasons, so that both sides often have the same doubt.
        name, reason = self.pre + self.rng.choice(NAMES[:2]), self.rng.choice(["Doubt", "Doubt", self.who])
        self.study.withdraw(name, reason)
        self.withdrawn[name] = reason

    def restore(self):
        for name in self.rng.sample(self.study.names(), len(self.study.names())):
            if self.study.data(name)["withdrawn"]:
                self.study.restore(name)
                self.withdrawn.pop(name, None)
                return

    def use(self):
        """Declare an operation, perhaps in place of another one, with other inputs or with other names for its outputs."""
        s, name = self.study, self.pre + self.rng.choice(OPS)
        outputs = dict(zip(("o", "side"), self.rng.sample([self.pre + n for n in NAMES], 2)))
        old = s.records.ops.get(name)
        if old and self.rng.random() < 0.5:
            outputs = old["outputs"]
        elif self.rng.random() < 0.5 and (others := s.operations("execute")):
            if (other := self.rng.choice(others))["name"].startswith(self.pre) and other["outputs"].keys() == outputs.keys():
                outputs = other["outputs"]  # this one makes them from now on
        with s.edit():
            port = f"{name}.n"
            for gone in outputs.values() if not old or old["outputs"] != outputs else ():
                if s._find(gone):
                    s.remove(gone, cascade=True, include_hidden=True)
                    self.forget_removed()
            if name not in s.records.ops and s._find(port):
                s.remove(port, cascade=True, include_hidden=True)
            s.use(self.pre + self.rng.choice("TU"), name=name, outputs=outputs,
                  inputs={"a": self.name(), "n": self.rng.randrange(3)})

    def result(self):
        """Some result, so that work often rests on imported ones."""
        made = [d for op in self.study.operations("execute") for d in op["outputs"].values() if d.startswith(self.pre)]
        return self.rng.choice(made) if made else self.name()

    def judge_result(self):
        self.study.judge(self.of("claim"), evidence=self.result(), who=self.who, reasoning=f"Reason {self.rng.randrange(3)}")

    def again(self, change):
        """Declare one of the operations again, with this change to its inputs and outputs."""
        s = self.study
        ops = [op for op in s.operations("execute") if op["name"].startswith(self.pre) and op["does"] != "template own"]
        if ops:
            op = self.rng.choice(ops)
            inputs, outputs = change(dict(op["inputs"]), dict(op["outputs"]))
            with s.edit():
                for gone in set(op["outputs"].values()) - set(outputs.values()):
                    if s._find(gone):
                        s.remove(gone, cascade=True, include_hidden=True)
                        self.forget_removed()
                if s._find(inputs["n"]) is None:
                    inputs["n"] = 1
                s.use(op["does"].removeprefix("template "), name=op["name"], inputs=inputs, outputs=outputs)

    def point_to_result(self):
        self.again(lambda inputs, outputs: ({**inputs, "a": self.result()}, outputs))

    def rename_output(self):
        free = [n for n in (self.pre + n for n in NAMES) if not self.study._find(n)] or [self.name()]
        self.again(lambda inputs, outputs: (inputs, {**outputs, self.rng.choice(["o", "side"]): self.rng.choice(free)}))

    def template(self):
        self.study.template(self.pre + self.rng.choice("TU"),
                            ["sh", "-c", SCRIPT.replace("SALT", self.rng.choice(["x", "y", "z", "bad"]))], outputs=["o", "side"])

    def rule(self):
        s, claim = self.study, self.of("claim")
        where = {"template": self.pre + self.rng.choice("TU")} if self.rng.random() < 0.3 else {
            "operation": self.pre + self.rng.choice(OPS)}
        match self.rng.randrange(4):
            case 0:
                s.depend("n", outputs=["o"], **where)
            case 1 if "operation" in where:
                s.inherit("n", **where)
            case _:
                s.ignore("n", because=claim, given={}, outputs=["o"], **where)

    def rule_on_judgment(self):
        s = self.study
        if ops := [op for op in s.operations("judgment") if op["name"].startswith(f"judge:{self.pre}")]:
            op = self.rng.choice(ops)
            port = self.rng.choice([p for p in op["inputs"]])
            s.ignore(port, because=self.of("claim"), given={}, operation=op["name"])

    def tag(self):
        """Both sides use the same words. Here also those that an import brought."""
        words = ["final", "old", *(self.pre + t for t in ("final", "old") if self.pre)]
        self.study.tag(self.rng.choice(words), self.name(), hide=self.rng.choice([None, True, False]),
                       about=self.rng.choice([None, self.who]))

    def untag(self):
        tags = self.study.records.tags
        if tags:
            tag = self.rng.choice(sorted(tags))
            if self.rng.random() < 0.2:
                self.study.remove_tag(tag)
            else:
                self.study.untag(tag, *[n for n in self.study.names() if self.rng.random() < 0.5] or [self.name()])

    def run(self):
        s = self.study
        if made := [d for op in s.operations("execute") for d in op["outputs"].values()]:
            s.run(self.rng.choice(made), fresh=self.rng.random() < 0.3)

    def remove(self):
        self.study.remove(self.name(), cascade=True, include_hidden=True)

    def local(self):
        """Something of one's own that rests on imported data."""
        s, name = self.study, f"own{self.rng.randrange(2)}"
        s.template("own", "cp {x:path} {y}", outputs=["y"])
        s.use("own", name=name, inputs={"x": self.name()}, outputs={"y": f"{name}.y"})
        if self.rng.random() < 0.5:
            s.ignore("x", because=self.of("claim"), given={}, operation=name)

    def work(self, history, step=None):
        steps = [self.value, self.file, self.claim, self.claim, self.judge, self.judge, self.confirm, self.take_judgment_back,
                 self.withdraw, self.withdraw, self.restore, self.restore, self.use, self.use, self.template, self.rule, self.rule, self.run, self.run,
                 self.remove, self.point_to_result, self.judge_result, self.rename_output, self.rule_on_judgment,
                 self.tag, self.tag, self.untag]
        step = step or self.rng.choice(steps + [self.local] * bool(self.pre))
        withdrawn = dict(self.withdrawn)
        try:
            step()
            history.append(f"{self.who} {step.__name__}")
        except Error:
            self.withdrawn = withdrawn  # it makes no sense at the moment
        self.forget_removed()

    def forget_removed(self):
        self.withdrawn = {n: r for n, r in self.withdrawn.items() if self.study._find(n)}


def tag_tables(study):
    """({tag: (hidden, about)}, {(data, tag): sources}), straight from the database"""
    db, found = study.records.db, {}
    for r in db.execute("SELECT * FROM tagged"):
        found.setdefault((r["data"], r["tag"]), set()).add(r["source"])
    return {r["name"]: (r["hidden"], r["about"]) for r in db.execute("SELECT * FROM tag")}, found


def tables(study, pre=""):
    """{name: what is declared under it}, straight from the database, with names as they are after an import."""
    db = study.records.db

    def new(name):
        for kind in ("template ", "judge:"):
            if name.startswith(kind):
                return kind + pre + name.removeprefix(kind)
        return pre + name

    def ports(text):
        return {p: ["inline", new(d["inline"])] if isinstance(d, dict) else new(d) for p, d in json.loads(text).items()}

    runs = {r["id"]: digest(json.dumps([r["does"], r["inputs"], r["outputs"], json.loads(r["happened"])["finished"]]))
            for r in db.execute("SELECT * FROM operation WHERE happened IS NOT NULL")}
    rules, ops, found = {}, {}, {}
    for r in db.execute("SELECT * FROM rule"):
        rules.setdefault(new(r["owner"]), []).append(str([
            r["output"], r["input"], r["depends"], r["claim"] and new(r["claim"]), ports(r["given"]), r["pinned"]]))
    makers = {}
    for r in db.execute("SELECT * FROM operation WHERE happened IS NULL"):
        does = new(r["does"]) if r["does"].startswith("template ") else r["does"]
        ops[new(r["name"])] = [does, ports(r["inputs"]), ports(r["outputs"]), sorted(rules.get(new(r["name"]), []))]
        makers |= {d: (new(r["name"]), p) for p, d in ports(r["outputs"]).items()}
    for r in db.execute("SELECT * FROM data"):
        name, made = new(r["name"]), makers.get(new(r["name"]))
        file = r["path"] and [Path(r["path"]).name, (study.root / r["path"]).read_text()]
        entry = {"withdrawn": r["withdrawn"], "about": r["about"], "run": runs.get(r["run"]), "content": r["content"], "lean": r["lean"]}
        if r["kind"] == "template":
            entry["is"] = ["template", r["command"], sorted(rules.get(name, []))]
        elif r["kind"] == "claim":
            entry["is"] = ["claim", r["content"], r["lean"], made and [made[0], ops[made[0]], entry["run"]]]
        else:
            entry["is"] = ["result", *made] if made else ["file", file, r["content"]]
        found[name] = entry
    for name, op in ops.items():
        if op[0].startswith("template "):
            assert name not in found
            found[name] = {"is": ["operation", *op]}
    return found


class BothSides(unittest.TestCase):
    TURNS = 7

    def study(self, folder, **options):
        study = praxic.open_study(folder, **options)
        self.addCleanup(study.close)
        return study

    def follow(self, seed):
        self.rng, self.history = random.Random(seed), [f"seed {seed}"]
        self.away = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        there = Side(self.study(self.away / "there", create=True), self.rng, "Ada")
        self.here = here = Side(self.study(self.away / "here", create=True), self.rng, "Bob", "b/")
        for salt, name in zip("xy", "TU"):
            there.study.template(name, ["sh", "-c", SCRIPT.replace("SALT", salt)], outputs=["o", "side"])
        for name in NAMES[:4]:
            there.study.value(name, 0)
        there.study.claim("n4", "Statement 0")
        self.brought, self.parts, self.brought_tags = {}, [], {}
        if self.rng.random() < 0.5:
            for name, port in (("A", "n0"), ("B", "n1")):
                there.study.use("T", name=name, inputs={"a": port, "n": 1}, outputs={p: f"{name}.{p}" for p in ("o", "side")})
        for turn in range(self.TURNS):
            if turn and self.rng.random() < 0.3:
                pairs = [  # they rename a result, and somebody here has just begun to use it
                    ((here, here.point_to_result), (there, there.rename_output)),
                    ((here, here.judge_result), (there, there.rename_output)),
                    # A claim gets another text here, and there it becomes the reason of a rule about a judgment.
                    ((here, here.reword), (there, there.judge), (there, there.rule_on_judgment))]
                for side, step in self.rng.choice(pairs):
                    side.work(self.history, step)
                self.bring(there.study, turn, whole=True)
                continue
            for _ in range(self.rng.randrange(3, 9)):
                there.work(self.history)
            if turn:
                for _ in range(self.rng.randrange(0, 6)):
                    here.work(self.history)
            if self.rng.random() < 0.2:  # go on in a part of this study
                self.history.append("move")
                here.study = self.study(here.study.extract(self.away / f"moved{turn}")["folder"])
            self.bring(there.study, turn)

    def bring(self, there, turn, whole=False):
        names = None if whole or self.rng.random() < 0.5 or not there.names() else self.rng.sample(there.names(), min(3, len(there.names())))
        if names and self.rng.random() < 0.4:  # claims without the operations that rely on them
            names = [n for n in there.names() if there.data(n)["kind"] == "claim"] or names
        if self.parts and not whole and self.rng.random() < 0.1:
            part = self.rng.choice(self.parts)
        else:
            part = self.study(there.extract(self.away / f"part{turn}", names)["folder"])
            self.parts.append(part)
        self.history.append(f"import {part.root.name} {names}")
        theirs = tables(part, "b/")
        for _ in range(40):
            before, files = self.everything()
            tags = tag_tables(self.here.study)
            try:
                report = self.here.study.import_study(part.root, "b")
            except Error as exc:
                self.assertIn("Nothing was imported", str(exc), self.history)
                self.assertEqual(self.everything(), (before, files), self.history)
                self.refusals += 1
                self.history.append(str(exc))
                self.give_way(str(exc))
            else:
                self.imports += 1
                after = tables(self.here.study)
                self.compare(before[0], theirs, after, report)
                return self.tags(tags, tag_tables(part), tag_tables(self.here.study), before[0], theirs, after, report)
        self.fail(f"No way out: {self.history}")

    def everything(self):
        study = self.here.study
        rows = [tuple(r) for t in ("operation", "rule", "failure", "imported", "tag", "tagged") for r in study.records.db.execute(f"SELECT * FROM {t}")]
        return (tables(study), rows), {p.name: p.read_bytes() for d in ("blobs", "logs") for p in (study.home / d).glob("*")}

    def give_way(self, message):
        """Do what the message says."""
        study = self.here.study
        if "Restore it" in message:
            name = re.match("'(.*?)'", message)[1]
            study.restore(name)
            return self.here.withdrawn.pop(name, None)
        if found := re.search("praxic remove (judge:[^ .]*(?:[.][^ .]+)*)[.]", message):
            names = [found[1]]
        elif "does not fit" in message:
            names = re.findall("'(.*?)'", message.partition("does not fit")[2])
        elif found := re.search("(?:Remove|changed) '([^']*)'", message):
            names = [found[1]]
        elif "Nothing can depend on itself" in message:
            names = [n for n in re.findall(r"[^\s]+", message) if n in self.here.study.records.makers][:1]
        else:
            names = [re.match("'(.*?)'", message)[1]]
        for name in names:
            if name in study.templates():
                for op in study.operations("execute"):
                    if op["does"] == f"template {name}" and op["name"] in study.records.ops:
                        study.remove(op["name"], cascade=True, include_hidden=True)
                if name in study.templates():
                    study.remove_template(name)
            elif study._find(name) or name in study.records.ops:
                study.remove(name, cascade=True, include_hidden=True)
        self.here.forget_removed()

    def compare(self, before, theirs, after, report):
        note = lambda name: (name, self.history, report)  # noqa: E731
        reported = {*report["released"], *report["kept_from_here"], *report["came_back"], *report["replaced_results"]}
        brought = self.brought
        for name, was in before.items():
            plain = name.removeprefix("template ")
            now, base = after.get(name), brought.get(name)
            touched = base is None or was["is"] != base["is"]
            if name not in theirs:
                if now is None:
                    # Only what lost its maker or its last use can go, and only if nobody changed it here.
                    self.assertFalse(touched, note(name))
                    self.assertTrue(name in report["released"] or was["is"][0] in ("operation", "template"), note(name))
                elif now["is"] != was["is"]:
                    self.assertFalse(touched, note(name))
                    self.assertIn(name, report["released"].values(), note(name))
                else:
                    self.assertEqual(now, was, note(name))
                continue
            new = theirs[name]
            lacks_judgment = was["is"][0] == "claim" and base and base["is"][0] == "claim" and (
                was["is"][3] is None and was["is"][:3] == base["is"][:3])
            if touched and not lacks_judgment:
                self.assertEqual(now["is"], was["is"], note(name))
                if new["is"] != was["is"] and was["is"][0] != "result":
                    self.assertTrue({plain, *new["is"][1:2 if new["is"][0] == "result" else 1]} & reported, note(name))
        for name, new in theirs.items():
            was, now, base = before.get(name), after.get(name), brought.get(name)
            plain = name.removeprefix("template ")
            if now is None:  # an output of an operation that was changed here
                self.assertIn(new["is"][1], report["kept_from_here"], note(name))
                continue
            if now["is"] != new["is"]:
                self.assertTrue(was and (base is None or was["is"] != base["is"]), note(name))
                self.assertTrue(plain in reported or new["is"][0] == "result" and new["is"][1] in reported, note(name))
            if was is None and base is not None:
                self.assertIn(plain, reported, note(name))
            if new["is"][0] == "result" and now["is"] == new["is"]:
                if after[now["is"][1]] == theirs[now["is"][1]]:
                    self.result(name, was, now, new, base, report)
                else:  # my operation, so my results
                    self.assertEqual(now["run"], was["run"], note(name))
            if "withdrawn" in new and "withdrawn" in now:
                if name in self.here.withdrawn:
                    self.assertEqual(now["withdrawn"], self.here.withdrawn[name], note(name))
                elif was and not was.get("withdrawn") and base and base.get("withdrawn") == new["withdrawn"]:
                    self.assertIsNone(now["withdrawn"], note(name))
                else:
                    self.assertEqual(now["withdrawn"], new["withdrawn"], note(name))
        self.brought = {n: b for n, b in brought.items() if n in after or n not in before} | theirs
        for maker in report["released"].values():
            if maker in after and maker not in theirs:
                self.brought[maker] = after[maker]
        self.here.withdrawn = {n: r for n, r in self.here.withdrawn.items() if n in after}
        self.judgments(before, theirs, after)
        self.reasons(before, theirs, after)
        self.complete(after)
        self.contents(after)
        ended = {n for n, was in before.items() if was.get("withdrawn") and not after.get(n, {}).get("withdrawn")}
        self.assertEqual(ended, set(report["no_longer_withdrawn"]), self.history)

    def complete(self, after):
        for name, entry in after.items():
            match entry["is"]:
                case ["operation", does, inputs, outputs, _] | ["claim", _, _, [_, [does, inputs, outputs, _], _]]:
                    used = [d[1] if isinstance(d, list) else d for d in (*inputs.values(), *outputs.values())]
                    self.assertLessEqual({*used, *([does] if does.startswith("template ") else [])}, after.keys(),
                                         (name, self.history))
        study = self.here.study
        for look in (study.status, study.verify, study.plan):
            try:
                look()
            except Exception as exc:
                self.fail((look.__name__, repr(exc), self.history))

    def tags(self, before, there, now, rows, theirs, after, report):
        (meant, had), (_, on_there), (means, has), kept = before, there, now, set(report["kept_tags"])
        for tag, (hidden, about) in meant.items():
            self.assertEqual(means[tag][0], hidden, (tag, self.history))
            self.assertTrue(means[tag][1] == about or not about, (tag, self.history))
        for (name, tag), sources in had.items():
            if "" in sources:
                self.assertTrue("" in has.get((name, tag), ()) if name in after else tag in report["lost_tags"][name],
                                (name, tag, self.history))
        wanted = {("b/" + name, "b/" + tag) for name, tag in on_there}
        for key in wanted | {key for key, sources in has.items() if "b" in sources}:
            name, tag = key
            if name not in after:
                continue
            if name not in theirs:
                expected = "b" in had.get(key, ())
            else:
                taken_off = name in rows and key in self.brought_tags.get(name, ()) and "b" not in had.get(key, ())
                expected = key in wanted and not taken_off
                if key in wanted and key not in has:
                    self.assertIn(tag, kept, self.history)
            self.assertEqual("b" in has.get(key, ()), expected, (key, self.history))
        self.brought_tags |= {name: {key for key in wanted if key[0] == name} for name in theirs}

    def result(self, name, was, now, new, base, report):
        """A run that was made here goes only if a newer one takes its place, and then the report says so."""
        ran_here = was and was["is"] == now["is"] and was["run"] and was["run"] not in (new["run"], base and base.get("run"))
        if not ran_here:
            if was and was["is"] == now["is"]:
                self.assertEqual(now["run"], new["run"], (name, self.history))
        elif now["run"] != was["run"]:
            self.assertEqual(now["run"], new["run"], (name, self.history))
            self.assertIn(name, report["replaced_results"], (name, self.history))
        else:
            self.assertTrue({name, now["is"][1]} & {*report["kept_from_here"]}, (name, self.history))

    def judgments(self, before, theirs, after):
        def fits(entry, study_runs):
            made = entry["is"][3]
            return not made or made[2] is None or study_runs.get(made[2]) == (entry["content"], entry["lean"])

        judged = self.judged
        for db in (self.here.study, *self.parts[-1:]):
            for r in db.records.db.execute("SELECT * FROM operation WHERE does = 'judgment' AND happened IS NOT NULL"):
                key = digest(json.dumps([r["does"], r["inputs"], r["outputs"], json.loads(r["happened"])["finished"]]))
                judged[key] = json.loads(r["outputs"])["claim"]
        for name, entry in after.items():
            if entry["is"][0] != "claim" or not entry["is"][3] or not (key := judged.get(entry["is"][3][2])):
                continue
            text = entry["content"]
            if entry["lean"]:
                text = digest(self.here.study.blobs.read(entry["content"]).decode() + f"\n{entry['lean']}")
            if key != text:  # only if somebody did that inside one study
                self.assertIn(entry["is"], [side[name]["is"] for side in (before, theirs) if name in side], (name, self.history))

    def reasons(self, before, theirs, after):
        """No rule goes on with a claim that says something else than where the rule was made."""
        def rules(shape):
            if shape[0] == "claim":
                return shape[3][1][-1] if shape[3] else ()
            return shape[-1] if shape[0] in ("template", "operation") else ()

        def said(side):
            return {(owner, rule, claim, side[claim]["content"], side[claim]["lean"])
                    for owner, entry in side.items() for rule in rules(entry["is"])
                    for claim in re.findall(r"^\['[^']*', '[^']*', \d, '([^']*)'", rule)}

        for owner, *what in said(after) - said(before) - said(theirs):
            self.fail((owner, what, self.history))

    def contents(self, after):
        study = self.here.study
        states = study.states(study.names())

        def value(name):
            entry = after[name]
            if entry["is"][0] != "result":
                return study.read(name).decode() + (f"\n{entry['lean']}" if entry["lean"] else "")
            _, op, port = entry["is"]
            _, does, inputs, *_ = after[op]["is"]
            if does == "template own":
                return value(inputs["x"])
            salt = re.search("test (.*?) !=", after[does]["is"][1])[1]
            o = f"{salt}-{value(inputs['a'])}".rstrip("\n")
            n = inputs["n"] if isinstance(inputs["n"], str) else inputs["n"][1]
            return o if port == "o" else f"{o}+{value(n)}"

        for name, entry in after.items():
            if entry["is"][0] == "result" and after[entry["is"][1]]["is"][1:2] == ["template own"] and after[entry["is"][1]]["is"][4]:
                continue  # a claim excuses this copy, whatever it says
            if entry["is"][0] == "result" and states[name]["state"] == "current" and study.show(name)["bytes_available"]:
                self.current += 1
                self.assertEqual(study.read(name).decode(), value(name), (name, self.history))

    def histories(self, seeds):
        self.imports = self.refusals = self.current = 0
        for seed in seeds:
            self.judged = {}
            with self.subTest(seed):
                self.follow(seed)
        self.assertGreater(min(self.imports, self.refusals, self.current), 4)


for number in range(5):
    setattr(BothSides, f"test_histories_{number}", lambda self, first=number * 1000: self.histories(range(first, first + SEEDS)))


if __name__ == "__main__":
    unittest.main()
