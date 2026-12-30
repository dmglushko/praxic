"""current-means-current and trace-both-ways, after many random changes.

A small model computes what every result would be if everything ran again, and
what it rests on. After each change Praxic has to agree with it.
"""

import hashlib
import random
import unittest

from praxic import Error
from tests.helpers import StudyCase

SCRIPT = (
    'printf %s "SALT|$(cat {a:path})|$(cat {b:path})" | md5sum | cut -c1-32 | tr -d "\\n" > {p}; '
    'printf %s "$(cat {p})|$(cat {n:path})" | md5sum | cut -c1-32 | tr -d "\\n" > {q}'
)


def md5(text):
    return hashlib.md5(text.encode()).hexdigest()


class Histories(StudyCase):
    """Output ``p`` uses the inputs a and b. Output ``q`` also uses n."""

    def start(self, seed):
        self.random = random.Random(seed)
        self.files, self.salts, self.steps, self.claimed, self.dropped = {}, {}, {}, {}, set()
        self.history = [f"seed {seed}"]
        for n in range(3):
            self.edit_file(f"f{n}")
        for template in "TU":
            self.edit_template(template, "0")
        for n in range(6):
            self.wire(n)
        for template in "TU":
            self.study.claim(f"claim{template}", "p does not use n")
            self.study.ignore("n", because=f"claim{template}", given={}, template=template, outputs=["p"])
            self.claimed[template] = True

    # Changes

    def edit_file(self, name=None):
        name = name or self.random.choice(list(self.files))
        self.files[name] = str(self.random.randrange(3))
        self.study.file(self.write(name, self.files[name]))

    def edit_template(self, name=None, salt=None):
        name, salt = name or self.random.choice("TU"), salt or self.random.choice("001")
        self.salts[name] = salt
        self.study.template(name, ["sh", "-c", SCRIPT.replace("SALT", name + salt)], outputs=["p", "q"])

    def wire(self, n=None):
        n = self.random.randrange(6) if n is None else n
        name = f"o{n}"
        pool = [*self.files, *(f"o{m}.{port}" for m in range(n) for port in "pq")]
        template = self.steps[name][0] if name in self.steps else self.random.choice("TU")
        a, b, c = self.random.choices(pool, k=3)
        self.steps[name] = template, a, b, c
        self.study.use(template, name=name, inputs={"a": a, "b": b, "n": c},
                       outputs={port: f"{name}.{port}" for port in "pq"})

    def switch_claim(self):
        name = self.random.choice("TU")
        self.claimed[name] = not self.claimed[name]
        if self.claimed[name]:
            self.study.restore(f"claim{name}")
        else:
            self.study.withdraw(f"claim{name}", "Not sure")

    def run_all(self):
        report = self.study.run()
        self.assertTrue(report["current"], self.history)
        self.dropped.difference_update(report["ran"])
        for op in report["ran"]:
            self.dropped.discard(f"{op}.p")
            self.dropped.discard(f"{op}.q")
        self.assertEqual(self.study.run()["ran"], [], self.history)

    def run_one(self):
        name = self.random.choice(self.results())
        report = self.study.run(name)
        self.assertTrue(report["current"], self.history)
        for op in report["ran"]:
            self.dropped.discard(f"{op}.p")
            self.dropped.discard(f"{op}.q")
        if name not in self.dropped:
            self.assertEqual(self.study.read(name).decode(), self.value(name), self.history)

    def delete(self):
        name = self.random.choice(self.results())
        try:
            self.study.drop(name)
        except Error:
            pass  # not run yet, or another result has equal contents
        else:
            self.dropped.add(name)

    def clean(self):
        self.study.clean()

    # The model

    def results(self):
        return [f"{name}.{port}" for name in self.steps for port in "pq"]

    def value(self, data):
        if data in self.files:
            return self.files[data]
        name, port = data.split(".")
        template, a, b, n = self.steps[name]
        p = md5(f"{template}{self.salts[template]}|{self.value(a)}|{self.value(b)}")
        return p if port == "p" else md5(f"{p}|{self.value(n)}")

    def basis(self, data):
        if data in self.files:
            return {data}
        name, port = data.split(".")
        template, a, b, n = self.steps[name]
        excused = port == "p" and self.claimed[template] and self.salts[template] == "0"
        return self.basis(a) | self.basis(b) | ({f"claim{template}"} if excused else self.basis(n))

    def compare(self):
        problems = self.study.check()["problems"]
        for name in self.results():
            if name not in problems:
                if name in self.dropped:
                    try:
                        found = self.study.read(name).decode()
                    except Error:
                        found = None
                else:
                    found = self.study.read(name).decode()
                if found is not None:
                    self.assertEqual(found, self.value(name), (name, self.history))
            self.assertEqual(self.roots(name), self.basis(name), (name, self.history))
        for source in self.files:
            self.assertCountEqual(self.study.affects(source)["may_change"],
                                  [r for r in self.results() if source in self.basis(r)],
                                  (source, self.history))
        for template in "TU":
            claim = f"claim{template}"
            self.assertCountEqual(self.study.affects(claim)["loses_support"],
                                  [r for r in self.results() if claim in self.basis(r)],
                                  (claim, self.history))

    def follow(self, seed):
        self.start(seed)
        self.compare()
        changes = [self.edit_file, self.edit_file, self.edit_template, self.wire, self.switch_claim,
                   self.run_all, self.run_all, self.run_one, self.delete, self.clean]
        for _ in range(15):
            change = self.random.choice(changes)
            self.history.append(change.__name__)
            change()
            self.compare()


for number in range(8):
    setattr(Histories, f"test_history_{number}", lambda self, seed=number: self.follow(seed))


if __name__ == "__main__":
    unittest.main()
