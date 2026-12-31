import json
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import praxic
from praxic.workflow import engine

COUNT = """\
import sys
total = sum(int(x) for x in open(sys.argv[1]).read().split())
open(sys.argv[2], "w").write(str(total))
"""


class StudyCase(unittest.TestCase):
    """A study in a temporary directory, with small programs to run."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.study = praxic.open_study(self.root, create=True)
        self.addCleanup(self.study.close)

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return name

    def state(self, name):
        return self.study.show(name)["state"]

    def roots(self, name):
        return {a["name"] for a in self.study.trace(name)["assumptions"]}

    def solver(self, threads=(4, 8)):
        """A solver whose output says how many threads it used, and a plot of it."""
        s = self.study
        self.write("solver.py", (
            "import sys\n"
            "_, matrix, threads, solution, timing = sys.argv\n"
            "open(solution, 'w').write(open(matrix).read().strip() + ' by ' + threads)\n"
            "open(timing, 'w').write(threads)\n"
        ))
        self.write("matrix.txt", "A")
        s.file("solver.py")
        s.file("matrix", "matrix.txt")
        s.template(
            "solve", "python3 {code:path} {matrix:path} {threads:value} {solution} {timing}",
            outputs=["solution", "timing"],
        )
        for n in threads:
            self.solve(n)

    def solve(self, n):
        self.study.use(
            "solve", name=f"solve{n}",
            inputs={"code": "solver.py", "matrix": "matrix", "threads": n},
            outputs={"solution": f"solution{n}", "timing": f"timing{n}"},
        )

    def upper(self, source="solution8", target="plot"):
        self.study.template("upper", ["sh", "-c", "tr a-z A-Z < {x:path} > {y}"], outputs=["y"])
        self.study.use("upper", inputs={"x": source}, outputs={"y": target}, name=f"make-{target}")

    def threads_claim(self, **options):
        self.study.claim("no-threads", "Threads do not matter")
        return self.study.ignore(**{
            "input": "threads", "because": "no-threads", "template": "solve", "outputs": ["solution"],
            "given": {"code": "solver.py"}, **options})


CAPACITY = dict(kind=1, cores=1, nodes=1, gpus=0, memory=2048, minutes=60, partition=None)


def stranded(study, *targets, host=None, jobs=None, fresh=False, **options):
    """A pool that nobody works on yet. Its launcher died, or runs on ``host``.

    With ``jobs`` it is a Slurm pool with these IDs instead.
    """
    identity = engine._identity()
    identity["start_ticks"] -= 1
    study.records.require_current()
    plan = study._plan(*targets, fresh=fresh)
    with mock.patch.object(engine, "_identity", return_value={**identity, "host": host or identity["host"]}):
        if jobs is None:
            return study._batch(plan, **options)
        with study.batches.starting():
            batch = study._new_pool(plan, study._tasks(plan), None, capacities=[CAPACITY] * len(jobs), **options)
    study.batches.state.update(batch.name, jobs=[j for j in jobs if j])
    return batch


def own(study, batch, owner=None):
    """Give a local pool another launcher. Without one, its launcher died."""
    owner = owner or {**engine._identity(), "start_ticks": 0}
    path = batch / "manifest.json"
    engine.save(path, {**json.loads(path.read_bytes()), "owner": owner})
    study.batches.state.update(batch.name, owner=owner)


def downgrade(study, version):
    """As an earlier Praxic left it, in one database file."""
    study.records.refresh()
    home = study.home
    path = home / "study.db"
    path.write_bytes(study.records.db.serialize())
    old = sqlite3.connect(path)
    for table in ("attempt", "retention", "disposal"):
        old.execute(f"DROP TABLE {table}")
    old.execute("DROP TABLE claim")
    old.execute("DROP TABLE study")
    old.execute("ALTER TABLE pool DROP COLUMN cluster")
    old.execute("ALTER TABLE batch DROP COLUMN attempt")
    pools = ("failure", "reservation", "batch", "pool") if version < 11 else ()
    tags = ("tagged", "tag") if version < 12 else ()
    imports = ("imported",) if version < 13 else ()
    if version < 15:
        for table, column in (("data", "followed"), ("operation", "chosen"), ("pool", "follower")):
            old.execute(f"ALTER TABLE {table} DROP COLUMN {column}")
    if 11 <= version < 14:
        old.execute("ALTER TABLE pool DROP COLUMN machine")
    for table in (*imports, *tags, *pools):
        old.execute(f"DROP TABLE {table}")
    old.execute(f"PRAGMA user_version = {version}")
    old.commit()
    old.close()
    shutil.rmtree(home / "changes")
    shutil.rmtree(home / "copies", ignore_errors=True)
    study.records._open()
    study.records._finished = False
