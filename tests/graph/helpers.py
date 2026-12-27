import io
from contextlib import redirect_stderr, redirect_stdout

from praxic.cli import main
from tests.helpers import StudyCase

CODE = {"code": "solver.py"}


class MapCase(StudyCase):
    def setUp(self):
        super().setUp()
        self.solver()
        self.study.claim("other", "Another reason")

    def depends(self, name, port="threads", output="solution"):
        return self.study.map(name)["map"][output][port]["depends"]

    def edit_solver(self):
        self.write("solver.py", (self.root / "solver.py").read_text() + "# edited\n")

    def edit_template(self):
        self.study.template(
            "solve", "python3 -B {code:path} {matrix:path} {threads:value} {solution} {timing}",
            outputs=["solution", "timing"])

    def count(self, study=None, of=""):
        return sum(r["owner"].startswith(of) for r in (study or self.study).records.rules.values())

    def cli(self, *argv, code=0):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(main(["--root", str(self.root), *argv]), code, err.getvalue())
        return out.getvalue() + err.getvalue()

    def judged(self, claim="no-threads", evidence="solution4"):
        self.study.run(evidence)
        return self.study.judge(claim, "Threads do not matter", evidence=[evidence], who="Ada",
                                reasoning="I looked")
