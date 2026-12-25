"""Declare work, run what is needed, and reuse what was already computed."""

import json
import re
import shlex
import shutil
import time
from pathlib import PurePosixPath

from . import engine, lean
from .graph import (
    CURRENT,
    NOT_RUN,
    OUT_OF_DATE,
    REVIEW,
    Graph,
    check_name,
    content_of,
    text_of,
)
from .store import Error, digest, dumps, hash_file

_HOLE = re.compile(r"\{([^{}\s]+)\}")
_RESOURCES = {"cores": 1, "memory": 0, "gpus": 0, "nodes": 1, "ranks": 1, "seconds": 3600}


def open_study(root=".", *, create=False):
    return Study(root, create=create)


def _check_amount(key, amount):
    least = 0 if key in ("memory", "gpus") else 1
    if type(amount) is not int or amount < least:
        raise Error(f"{key} must be a whole number from {least}, not {amount!r}")


def _file_name(name):
    path = PurePosixPath(name)
    if not name or path.is_absolute() or ".." in path.parts or str(path) != name:
        raise Error(f"Invalid file name {name!r}. Use a relative path without '..'")
    return name


class Study(Graph):
    # Execute ----------------------------------------------------------------

    def template(self, name, command, *, outputs, inputs=None, resources=None, about=""):
        """Describe how to run something, without saying on what.

        ``command`` is what you would type in a terminal, with ``{name}`` for
        each input and output. No shell interprets it. ``outputs`` names the
        files it creates: a list, or ``{output: file name}``. ``inputs`` lists
        what the command needs without naming it, as ``{input: file name}``,
        and can fix the file name of one it does name. Give None instead of a
        file name for an input that only tells runs apart, like a repetition.
        """
        check_name(name)
        argv = shlex.split(command) if isinstance(command, str) else list(command)
        if not argv:
            raise Error("Empty command")
        if not isinstance(outputs, dict):
            outputs = {o: o for o in outputs}
        if not outputs:
            raise Error("An operation needs at least one output")
        holes = dict.fromkeys(h for a in argv for h in _HOLE.findall(a))
        ports = {h: None for h in holes if h not in outputs} | dict(inputs or {})
        for port in (*ports, *outputs):
            check_name(port)
        if both := ports.keys() & outputs.keys():
            raise Error(f"Both an input and an output: {', '.join(sorted(both))}")
        files = [_file_name(f) for f in (*outputs.values(), *ports.values()) if f is not None]
        if len(set(files)) != len(files):
            raise Error("Two inputs or outputs share a file name")
        resources = dict(resources or {})
        for key, amount in resources.items():
            if key not in _RESOURCES:
                raise Error(f"Unknown resource {key!r}. Use {', '.join(_RESOURCES)}")
            if not isinstance(amount, str):
                _check_amount(key, amount)
            elif amount not in ports:
                raise Error(f"{key} takes its amount from an unknown input {amount!r}")
        with self.edit():
            for op in self._all("SELECT * FROM operation WHERE template = ?", name):
                used = self.inputs(op["id"]).keys(), self.outputs(op["id"]).keys()
                if used[0] != ports.keys() or not used[1] <= outputs.keys():
                    raise Error(f"{op['name']!r} uses other inputs or outputs of {name!r}")
            self.db.execute(
                "INSERT INTO template VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (name) DO UPDATE SET "
                "argv = excluded.argv, inputs = excluded.inputs, outputs = excluded.outputs, "
                "resources = excluded.resources, about = excluded.about",
                (name, dumps(argv), dumps(ports), dumps(outputs), dumps(resources), about),
            )
        return name

    def use(self, template, *, inputs=None, outputs=None, name=None):
        """Create a real operation: this template, on this data, producing that data.

        ``inputs`` names existing data. Anything that is not a string becomes
        a value of its own, so ``{"threads": 8}`` works. An output left out
        is called ``operation.output``. Using the same name again replaces
        the inputs, which puts the old results out of date.
        """
        spec = self.template_spec(template)
        inputs, outputs = dict(inputs or {}), dict(outputs or {})
        if name is None:
            if not outputs:
                raise Error("Give the operation a name, or name its outputs")
            name = f"{template}:{next(iter(outputs.values()))}"
        if missing := spec["inputs"].keys() - inputs.keys():
            raise Error(f"{template!r} also needs {', '.join(sorted(missing))}")
        if extra := (inputs.keys() - spec["inputs"].keys()) | (outputs.keys() - spec["outputs"].keys()):
            raise Error(f"{template!r} has no {', '.join(sorted(extra))}")
        with self.edit():
            for port, source in inputs.items():
                if not isinstance(source, str):
                    inputs[port] = self.value(f"{name}.{port}", source)
                self._check_source(template, spec, port, self.data(inputs[port]))
            made = {}
            for port in spec["outputs"]:
                made[port] = outputs.get(port, f"{name}.{port}")
                if self._find(made[port]) is None:
                    self._put(made[port], "file")
                elif self.data(made[port])["kind"] != "file":
                    raise Error(f"{made[port]!r} is not a file, so {template!r} cannot produce it")
            op, ids = self._connect(name, "execute", inputs, made, template=template)
            self._apply_rules(op, template)
            self._require_acyclic(ids)
        return {"operation": name, "inputs": inputs, "outputs": made}

    def clone(self, operation, name=None, *, inputs=None, outputs=None):
        """Use the same template again, with some inputs replaced."""
        op = self._operation(operation)
        if op["kind"] != "execute":
            raise Error(f"{operation!r} is a {op['kind']}. Only commands can be cloned")
        given = dict(inputs or {})
        for port, row in self.inputs(op["id"]).items():
            if port not in given:
                # A value made for this operation alone gets a copy of its own.
                own = row["name"] == f"{operation}.{port}" and row["kind"] == "value"
                value = json.loads(row["value"]) if own else None
                given[port] = row["name"] if not own or isinstance(value, str) else value
        return self.use(op["template"], name=name, inputs=given, outputs=outputs)

    def _check_source(self, template, spec, port, row):
        for key, amount in spec["resources"].items():
            if amount == port:
                if row["kind"] != "value":
                    raise Error(f"{template!r} takes {key} from {port!r}, so it must be a value")
                _check_amount(key, json.loads(row["value"]))

    # Judgment ---------------------------------------------------------------

    def judge(self, claim, text=None, *, reasoning, evidence, who, lean=None):
        """Record that someone concluded a claim from evidence, and why.

        The reasoning is an input like any other. Nothing produces it, so
        tracing the claim ends there. Repeating the call changes nothing. If
        the evidence changed since, look at it again and call ``confirm``.
        """
        for label, given in (("reasoning", reasoning), ("name of who judged", who)):
            if not isinstance(given, str) or not given.strip():
                raise Error(f"A judgment needs the {label}")
        evidence = [evidence] if isinstance(evidence, str) else list(evidence)
        name = f"judge:{claim}"
        with self.edit():
            if text is not None or self._find(claim) is None:
                self.claim(claim, text, lean=lean)
            row = self.data(claim)
            if row["kind"] != "claim":
                raise Error(f"{claim!r} is a {row['kind']}, not a claim")
            why = self.value(f"{claim}.reasoning", reasoning)
            old = self.producer(row["id"])
            before = old and (old["who"], self.run_of(row["id"]))
            op, ids = self._connect(
                name, "judgment", {"reasoning": why, **{e: e for e in evidence}},
                {"claim": claim}, who=who,
            )
            kept = self._uncover_evidence(row["id"])
            self._require_acyclic(ids)
        # Declared separately. If evidence must run first, that run now treats
        # it as evidence and does not rely on the claim.
        with self.edit():
            same = (
                before
                and before[1]
                and before[0] == who
                and before[1]["inputs"].keys() == self.inputs(op).keys()
                and before[1]["inputs"]["reasoning"] == digest(reasoning)
            )
            if not same:
                self._record_judgment(op, row, who)
        return {"claim": claim, "evidence_kept_exact": kept, **self._outcome(claim)}

    def confirm(self, claim, *, who):
        """Judge again with the evidence as it is now and the same reasoning."""
        row = self.data(claim)
        op = self.producer(row["id"])
        if op is None or op["kind"] != "judgment":
            raise Error(f"{claim!r} does not come from a judgment")
        with self.edit():
            self.db.execute("UPDATE operation SET who = ? WHERE id = ?", (who, op["id"]))
            self._record_judgment(op["id"], row, who)
        return {"claim": claim, **self._outcome(claim)}

    def _outcome(self, name):
        return self.states([(key := self.data(name)["id"])])[key]

    def _record_judgment(self, op, claim, who):
        inputs = self.inputs(op)
        states = self.states([r["id"] for r in inputs.values()])
        for row in inputs.values():
            state = states[row["id"]]["state"]
            if state != CURRENT:
                raise Error(
                    f"Cannot judge from {row['name']!r}, which is {state}. "
                    "Bring it up to date, then judge again"
                )
        used = {port: self._keep(row) for port, row in inputs.items()}
        run = self.record("judgment", used, {"claim": self._keep(claim)}, {"who": who})
        self.bind(claim["id"], run, "claim")

    # Running ----------------------------------------------------------------

    def _keep(self, row):
        """Save a copy of the current bytes and return their digest."""
        if row["path"]:
            known = self._file_digest(row["path"])
            if known is None:
                raise Error(f"No file at {self.root / row['path']}")
            return known if self.blobs.has(known) else self.blobs.put_file(self.root / row["path"])
        if row["kind"] != "claim" and (run := self.run_of(row["id"])):
            return run["digest"]
        return self.blobs.put(content_of(row))

    def _reusable(self, recipe, output, wanted, ignored, index):
        """A run of the same recipe with the same inputs, apart from ignored ones."""
        for skip in (frozenset(), ignored) if ignored else (frozenset(),):
            table = index.get((recipe, output, skip))
            if table is None:
                table = index[recipe, output, skip] = {}
                for row in self._all(
                    "SELECT id, inputs, outputs FROM run WHERE recipe = ? ORDER BY id", recipe
                ):
                    if output in (made := json.loads(row["outputs"])):
                        table[_key(json.loads(row["inputs"]), skip)] = row["id"], made[output]
            if found := table.get(_key(wanted, skip)):
                return found
        return None

    def plan(self, *targets, fresh=False):
        """Bind every result that can be reused, and say which operations must run."""
        if targets:
            goals = [self.data(t)["id"] for t in targets]
        else:
            goals = [r[0] for r in self._all(
                "SELECT o.data FROM output o JOIN operation p ON p.id = o.operation "
                "WHERE p.kind = 'execute'"
            )]
        order = self._order(self._upstream(goals)) if goals else []
        index, rerun = {}, {}
        while True:
            settled, found = self._settle(order, rerun, index, set(goals) if fresh else ())
            needed, demanded = self._needed(order, goals, settled)
            # One command makes all outputs of an operation, and all of them
            # will come from the new run. So none counts as settled before it.
            stale = [
                op for op in needed.values()
                if any(settled[r["id"]] for r in self.outputs(op["id"]).values() if r["id"] in settled)
            ]
            if not stale:
                break
            rerun |= {op["id"]: op for op in stale}
        reused = {}
        with self.edit():
            for key, (run, port) in found.items():
                old = self.run_of(key)
                if old is None or old["id"] != run:
                    self.bind(key, run, port)
                    reused[self._names([key])[key]] = run
        wanted = {
            op["name"]: [r["port"] for r in self._all(
                "SELECT port, data FROM output WHERE operation = ?", op["id"])
                if r["data"] in demanded]
            for op in needed.values()
        }
        return {
            "run": list(needed.values()),
            "wanted": wanted,
            "reused": reused,
            "fresh": {self.producer(k)["name"] for k in goals if fresh and self.producer(k)},
        }

    def _settle(self, order, rerun, index, fresh):
        """The digest each data will have if it needs no run, and the runs to take it from."""
        settled, found = {}, {}
        for key in order:
            op = self.producer(key)
            if op is None or op["kind"] != "execute":
                row = self._one("SELECT * FROM data WHERE id = ?", key)
                settled[key] = self.digest_of(row)
                continue
            settled[key] = None
            if op["id"] in rerun or key in fresh:
                continue
            edges = self._all("SELECT port, input, ignored FROM edge WHERE output = ?", key)
            now = {e["port"]: settled[e["input"]] for e in edges}
            ignored = frozenset(e["port"] for e in edges if e["ignored"])
            if any(now[p] is None for p in now.keys() - ignored):
                continue
            recipe, run = self.recipe(op), self.run_of(key)
            if (
                run
                and run["recipe"] == recipe
                and _key(run["inputs"], ignored) == _key(now, ignored)
            ):
                settled[key] = run["digest"]
            elif hit := self._reusable(recipe, op["port"], now, ignored, index):
                found[key] = hit[0], op["port"]
                settled[key] = hit[1]
        return settled, found

    def _needed(self, order, goals, settled):
        """The operations to run, inputs first, and the data they are run for.

        A settled result needs nothing above it, unless its bytes were deleted
        and a command has to read them.
        """
        wanted, needed = {k for k in goals if settled[k] is None}, {}
        for key in reversed(order):
            op = self.producer(key)
            if key not in wanted or op["id"] in needed:
                continue
            needed[op["id"]] = op
            for row in self.inputs(op["id"]).values():
                source = self.producer(row["id"])
                if source and source["kind"] == "execute":
                    known = settled[row["id"]]
                    if known is None or not self.blobs.has(known):
                        settled[row["id"]] = None
                        wanted.add(row["id"])
        place = {}
        for i, key in enumerate(order):
            if op := self.producer(key):
                place.setdefault(op["id"], i)
        return dict(sorted(needed.items(), key=lambda item: place[item[0]])), wanted

    def _tasks(self, plan):
        """Turn operations into commands on stored copies and on each other's outputs.

        Returns the commands, earlier results they may turn out to repeat, and
        ``{operation: other}`` for operations that need only what another makes.
        """
        running = {op["id"]: op["name"] for op in plan["run"]}
        tasks, reuse, same, twins = [], {}, {}, _Twins()
        for op in plan["run"]:
            spec = self.template_spec(op["template"])
            stage, names, values, counted, fixed = {}, dict(spec["outputs"]), {}, {}, {}
            wanted = plan["wanted"][op["name"]]
            outs = [r["id"] for p, r in self.outputs(op["id"]).items() if p in wanted]
            ignored = {
                r["port"]
                for r in self._all(
                    f"SELECT port FROM edge WHERE output IN ({','.join('?' * len(outs))}) "
                    "GROUP BY port HAVING MIN(ignored) = 1", *outs)
            }
            for port, row in self.inputs(op["id"]).items():
                source = self.producer(row["id"])
                if source and source["id"] in running:
                    maker = running[source["id"]]
                    ref = {"task": same.get(maker, maker), "output": source["port"]}
                else:
                    ref = {"blob": self._keep(row)}
                    fixed[port] = ref["blob"]
                target = spec["inputs"][port]
                if row["kind"] in ("value", "claim") and target is None:
                    values[port] = json.loads(row["value"])
                    names[port] = text_of(values[port])
                else:
                    names[port] = target or port + self._suffix(row, source)
                    stage[names[port]] = ref
                counted[port] = ref
            recipe = self.recipe(op)
            if twin := twins.find(recipe, counted, frozenset(ignored)):
                same[op["name"]] = twin
                continue
            twins.add(op["name"], recipe, counted)
            unused = {p for p, f in spec["inputs"].items() if f is None} - set(
                _HOLE.findall(" ".join(spec["argv"]))
            )
            for port in unused:
                stage.pop(names[port], None)
            files = [*stage, *spec["outputs"].values()]
            if len(set(files)) != len(files):
                raise Error(f"Two files of {op['name']!r} would share a name. Set them in the template")
            argv = [_HOLE.sub(lambda m, names=names: names.get(m[1], m[0]), a) for a in spec["argv"]]
            resources = {
                key: self._amount(op, amount) if isinstance(amount, str) else amount
                for key, amount in {**_RESOURCES, **spec["resources"]}.items()
            }
            program = argv[0] if argv[0] in stage else self._program(op, argv[0])
            tasks.append({
                "name": op["name"], "program": program, "argv": argv, "stage": stage,
                "outputs": spec["outputs"], "inputs": counted, "ignored": sorted(ignored),
                "wanted": wanted, "fresh": op["name"] in plan["fresh"],
                "recipe": recipe, "resources": resources,
            })
            if fixed.keys() != counted.keys():
                # The bytes of some inputs appear only during the run. Take along
                # earlier results that would fit, so unchanged bytes stop the rerun.
                for row in self._all("SELECT * FROM run WHERE recipe = ? ORDER BY id", recipe):
                    used, made = json.loads(row["inputs"]), json.loads(row["outputs"])
                    if (
                        used.keys() == counted.keys()
                        and made.keys() == spec["outputs"].keys()
                        and all(used[p] == k for p, k in fixed.items() if p not in ignored)
                        and all(map(self.blobs.has, made.values()))
                    ):
                        key = engine.reuse_key(recipe, used, ignored)
                        reuse[key] = {"run": row["id"], "outputs": made}
        return tasks, reuse, same

    def _amount(self, op, port):
        """A resource whose amount is one of the inputs."""
        return json.loads(self.inputs(op["id"])[port]["value"])

    @staticmethod
    def _program(op, name):
        if "/" in name and not name.startswith("/"):
            raise Error(f"{op['name']!r} runs {name!r}. Declare the program as an input, like {{program}}")
        path = shutil.which(name)
        if path is None:
            raise Error(f"{op['name']!r} runs {name!r}, which is not installed")
        return path

    def _suffix(self, row, source):
        if row["path"]:
            return PurePosixPath(row["path"]).suffix
        if source and source["kind"] == "execute":
            spec = self.template_spec(source["template"])
            return PurePosixPath(spec["outputs"][source["port"]]).suffix
        return ""

    def run(self, *targets, fresh=False, cores=None, memory=None):
        """Bring results up to date on this machine. Runs only what is needed.

        ``fresh`` runs the operations behind the named targets even if an
        earlier result fits. Use it to test whether a result repeats.
        """
        if fresh and not targets:
            raise Error("Name what to run afresh")
        self.collect()
        plan = self.plan(*targets, fresh=fresh)
        report = {"ran": [], "reused": sorted(plan["reused"]), "failed": {}, "blocked": []}
        if plan["run"]:
            batch = self._batch(plan)
            engine.work(batch, cores=cores, memory=memory)
            part = self._import(batch)
            for key in ("ran", "reused"):
                report[key] = [*report[key], *part[key]]
            report.update({k: part[k] for k in ("failed", "blocked")})
            if not part["failed"] and not part["unfinished"]:
                shutil.rmtree(batch)
        names = targets or [
            r[0] for r in self._all("SELECT d.name FROM output o JOIN data d ON d.id = o.data")
        ]
        state = self.check(*names) if names else {"current": True, "problems": {}}
        return {**report, "current": state["current"], "problems": state["problems"]}

    def _batch(self, plan):
        names = {op["name"] for op in plan["run"]}
        for other in engine.batches(self.home):  # collect() left only the live ones
            if both := names & (engine.load(other)["tasks"].keys() - engine.results(other).keys()):
                raise Error(
                    f"Batch {other.name} is still working on {', '.join(sorted(both))}. "
                    "Collect it later, or cancel it"
                )
        tasks, reuse, same = self._tasks(plan)
        twins = {name: {"of": twin, "wanted": plan["wanted"][name]} for name, twin in same.items()}
        return engine.create(self.home, tasks, reuse, twins=twins)

    def submit(self, *targets, jobs=1, **allocation):
        """Run on Slurm. The project must be on a filesystem the nodes share.

        Each job is a worker that takes operations until none are left. Call
        ``collect`` for the results. See ``slurm.submit`` for the options.
        """
        from . import slurm

        self.collect()
        plan = self.plan(*targets)
        if not plan["run"]:
            return {"batch": None, "reused": sorted(plan["reused"]), "jobs": []}
        batch = self._batch(plan)
        try:
            ids = slurm.submit(batch, jobs=jobs, **allocation)
        except BaseException:
            if not slurm.jobs_of(batch):
                shutil.rmtree(batch)
            raise
        return {
            "batch": batch.name,
            "reused": sorted(plan["reused"]),
            "operations": [op["name"] for op in plan["run"]],
            "jobs": ids,
        }

    def collect(self):
        """Import finished results of every batch, and clean up batches that ended."""
        from . import slurm

        report = {}
        for batch in engine.batches(self.home):
            # Ask first. A result that arrives in between must not be deleted.
            live = slurm.live(batch)
            running = bool(live) or engine.busy(batch)
            report[batch.name] = {**self._import(batch), "jobs": live, "running": running}
            if not running:
                shutil.rmtree(batch)
        return report

    def cancel(self, batch):
        from . import slurm

        folder = self.home / "batches" / batch
        if folder not in engine.batches(self.home):
            raise Error(f"There is no batch {batch!r}")
        engine.cancel(folder)
        slurm.cancel(folder)
        return {"cancelled": batch}

    def _import(self, batch):
        manifest = engine.load(batch)
        results = engine.results(batch)
        report = {"ran": [], "reused": [], "failed": {}, "blocked": [], "unfinished": []}
        runs = {}
        for name, task in manifest["tasks"].items():
            result = results.get(name)
            if result is None:
                report["unfinished"].append(name)
            elif result["status"] == "blocked":
                report["blocked"].append(name)
            elif result["status"] == "failed":
                report["failed"][name] = {k: result[k] for k in ("error", "log") if result.get(k)}
            else:
                made = result["outputs"]
                with self.edit():
                    if result["status"] == "reused":
                        run = result["run"]
                        made = {p: d for p, d in made.items() if p in task["wanted"]}
                    else:
                        run = self.record(
                            task["recipe"], result["inputs"], result["outputs"], result["facts"],
                            origin=f"{batch.name}/{name}", finished=result["finished"],
                        )
                    if self._bind_all(name, run, made):
                        report["ran" if result["status"] == "ran" else "reused"].append(name)
                runs[name] = run, result["outputs"]
        for name, twin in manifest["twins"].items():
            if twin["of"] in runs:
                run, made = runs[twin["of"]]
                with self.edit():
                    if self._bind_all(name, run, {p: made[p] for p in twin["wanted"]}):
                        report["reused"].append(name)
            else:
                kind = "unfinished" if twin["of"] in report["unfinished"] else "blocked"
                report[kind].append(name)
        return report

    def _bind_all(self, name, run, made):
        """Point results at a run, unless they already have one that fits better.

        The operation may have been changed or removed since the batch started.
        """
        op = self._one("SELECT * FROM operation WHERE name = ? AND kind = 'execute'", name)
        row = self._one("SELECT recipe, inputs FROM run WHERE id = ?", run)
        new = {"recipe": row["recipe"], "inputs": json.loads(row["inputs"])}
        changed = False
        for port, out in self.outputs(op["id"]).items() if op else ():
            old = self.run_of(out["id"])
            if port not in made or (old and old["id"] == run):
                continue
            if (
                old is None
                or not self.differences(out["id"], op, new)
                or self.differences(out["id"], op, old)
            ):
                self.bind(out["id"], run, port)
                changed = True
        return changed

    # Lean -------------------------------------------------------------------

    def lean_export(self, folder, names, *, imports=()):
        """Write results and claims as a Lean module. See ``lean.export``."""
        return lean.export(self, folder, names, imports=imports)

    def lean_check(self, folder, *, proves=None):
        """Check a Lean project and record its theorems. See ``lean.check``."""
        return lean.check(self, folder, proves=proves)

    # Looking at results --------------------------------------------------------

    def read(self, name):
        """The bytes of any data: a result, a file or a value."""
        row = self.data(name)
        key = self.digest_of(row)
        if key is None:
            raise Error(f"{name!r} has no result yet" if not row["path"] else f"{name!r} is missing")
        if row["path"]:
            return (self.root / row["path"]).read_bytes()
        if self.producer(row["id"]) and row["kind"] != "claim":
            return self.blobs.read(key)
        return text_of(json.loads(row["value"])).encode()

    def show(self, name):
        """Everything recorded about one piece of data, operation or template."""
        row = self._find(name)
        if row is None:
            if self._one("SELECT 1 FROM template WHERE name = ?", name):
                return {"template": self.template_spec(name)}
            op = self._operation(name)
            return {
                "operation": name,
                "kind": op["kind"],
                **({"template": self.template_spec(op["template"])} if op["template"] else {}),
                **({"who": op["who"]} if op["who"] else {}),
                "inputs": {p: r["name"] for p, r in self.inputs(op["id"]).items()},
                "outputs": {p: r["name"] for p, r in self.outputs(op["id"]).items()},
            }
        key, op = row["id"], self.producer(row["id"])
        result = {"data": name, "kind": row["kind"], **self.states([key])[key]}
        if row["kind"] != "file":
            result["value"] = json.loads(row["value"])
        for field in ("path", "lean", "about"):
            if row[field]:
                result[field] = row[field]
        result["digest"] = self.digest_of(row)
        result["used_by"] = sorted({r["name"] for r in self._all(
            "SELECT p.name FROM input i JOIN operation p ON p.id = i.operation WHERE i.data = ?", key
        )})
        if op:
            result["from"] = op["name"]
            if run := self.run_of(key):
                differs = self._ignored_differences(key, run)
                result["run"] = {
                    "inputs": {p: self._show_digest(d) for p, d in run["inputs"].items()},
                    **run["facts"],
                    "finished": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(run["finished"])),
                    **({"reused_despite": differs} if differs else {}),
                }
                result["bytes_available"] = self.blobs.has(run["digest"])
        return result

    def status(self):
        """Where the study stands, and what to do next."""
        check = self.check()
        bare = [a for a in self.assumptions() if a["kind"] == "claim" and "withdrawn" not in a]
        states = {entry["state"] for entry in check["problems"].values()}
        running = [b.name for b in engine.batches(self.home)]
        steps = []
        if running:
            steps.append("praxic collect")
        if states & {OUT_OF_DATE, NOT_RUN}:
            steps.append("praxic plan, then praxic run")
        for name, entry in check["problems"].items():
            if entry["state"] == REVIEW:
                steps.append(f"look at the evidence of {name}, then: praxic confirm {name} --who YOU")
        def count(table):
            return self._one(f"SELECT COUNT(*) FROM {table}")[0]

        return {
            "study": str(self.root),
            "size": {"data": count("data"), "operations": count("operation"),
                     "templates": count("template")},
            "running": running, "check": check, "unsupported_claims": bare, "next": steps,
        }

    def compare(self, a, b):
        """Where two results come from different steps or inputs. Follows real inputs."""
        first, second = self.data(a), self.data(b)
        found, seen, todo = [], set(), [(first, second, "")]
        while todo:
            x, y, at = todo.pop(0)
            if x["id"] == y["id"] or (x["id"], y["id"]) in seen:
                continue
            seen.add((x["id"], y["id"]))
            p, q = self.producer(x["id"]), self.producer(y["id"])
            if not p or not q or p["kind"] != q["kind"] or p["port"] != q["port"]:
                keys = self.digest_of(x), self.digest_of(y)
                if None in keys or keys[0] != keys[1]:
                    show = [f"{r['name']} ({self._show(r, k) or 'no result'})"
                            for r, k in zip((x, y), keys)]
                    found.append({"at": at or "result", "a": show[0], "b": show[1]})
                continue
            if self.recipe(p) != self.recipe(q):
                commands = [o["template"] or o["name"] for o in (p, q)]
                found.append({"at": f"{at}command", "a": commands[0], "b": commands[1]})
            if p["id"] == q["id"]:
                continue
            left, right = self.inputs(p["id"]), self.inputs(q["id"])
            for port in dict.fromkeys([*left, *right]):
                if port in left and port in right:
                    todo.append((left[port], right[port], f"{at}{port} "))
                else:
                    found.append({"at": f"{at}{port}", "a": left[port]["name"] if port in left else
                                  "none", "b": right[port]["name"] if port in right else "none"})
        for item in found:
            item["at"] = " > ".join(item["at"].split())
        keys = self.digest_of(first), self.digest_of(second)
        return {"a": a, "b": b, "differences": found,
                "same_content": None if None in keys else keys[0] == keys[1]}

    def verify(self):
        """Read every copy behind the present results and compare it with its digest."""
        copies = {}
        for row in self._all("SELECT d.id, d.name FROM result s JOIN data d ON d.id = s.data"):
            run = self.run_of(row["id"])
            copies.setdefault(run["digest"], row["name"])
            for port, key in run["inputs"].items():
                copies.setdefault(key, f"{port} of {row['name']}")
        damaged, deleted = [], []
        for key, name in copies.items():
            path = self.blobs.path(key)
            if not path.exists():
                deleted.append(name)
            elif hash_file(path) != key:
                damaged.append({"data": name, "copy": str(path)})
        return {"intact": not damaged, "checked": len(copies) - len(deleted),
                "damaged": damaged, "deleted": deleted}

    def _ignored_differences(self, key, run):
        """Where a reused result came from other inputs than the graph asks for."""
        found = []
        for edge in self._all("SELECT * FROM edge WHERE output = ? AND ignored", key):
            row = self._one("SELECT * FROM data WHERE id = ?", edge["input"])
            now, used = self.digest_of(row), run["inputs"].get(edge["port"])
            if now != used:
                because = self._one("SELECT name FROM data WHERE id = ?", edge["follows"])["name"]
                found.append({"input": row["name"], "used": self._show_digest(used),
                              "asked": self._show(row, now), "because": because})
        return found

    def drop(self, name):
        """Delete the bytes of a result. Its place in the graph and its digest stay."""
        row = self.data(name)
        run = self.run_of(row["id"])
        if run is None or row["kind"] == "claim":
            raise Error(f"{name!r} has no stored result")
        path = self.blobs.path(run["digest"])
        size = path.stat().st_size if path.exists() else 0
        path.unlink(missing_ok=True)
        return {"dropped": name, "bytes": size}

    def clean(self):
        """Forget runs that no result comes from, and copies that no run mentions."""
        if engine.batches(self.home):
            raise Error("Collect or cancel the unfinished batches first")
        with self.edit():
            runs = self.db.execute(
                "DELETE FROM run WHERE id NOT IN (SELECT run FROM result)"
            ).rowcount
            keep = set()
            for row in self._all("SELECT inputs, outputs FROM run"):
                for part in row:
                    keep.update(json.loads(part).values())
            freed = 0
            for path in self.blobs.directory.glob("*"):
                if path.name not in keep:
                    freed += path.stat().st_size
                    path.unlink()
        return {"runs": runs, "bytes": freed}


def _key(inputs, ignored):
    return dumps({p: d for p, d in inputs.items() if p not in ignored})


class _Twins:
    """Finds a command of the same batch that differs only in ignored inputs."""

    def __init__(self):
        self.tasks = {}  # recipe -> [(name, inputs)]
        self.index = {}  # recipe -> {ignored: {key: name}}

    def add(self, name, recipe, inputs):
        self.tasks.setdefault(recipe, []).append((name, inputs))
        for ignored, table in self.index.setdefault(recipe, {}).items():
            table.setdefault(_key(inputs, ignored), name)

    def find(self, recipe, inputs, ignored):
        tables = self.index.setdefault(recipe, {})
        if ignored not in tables:
            tables[ignored] = table = {}
            for name, other in self.tasks.get(recipe, ()):
                table.setdefault(_key(other, ignored), name)
        return tables[ignored].get(_key(inputs, ignored))
