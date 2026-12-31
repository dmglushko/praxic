"""Run the test suite in parallel using only the Python standard library.

Usage:
    python3 -m tests                    # all tests, in parallel
    python3 -m tests tests/graph        # one folder, file, or dotted test name
    python3 -m tests -j 4 -k lease      # limit workers or filter by substring
    python3 -m tests --durations 10     # show the slowest tests
"""

import argparse
import fcntl
import io
import multiprocessing
import os
import sys
import time
import unittest
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor, as_completed
from concurrent.futures.process import BrokenProcessPool
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TESTS = Path(__file__).resolve().parent
SLOTS = 12  # Units that may run at once on this machine, over all suites and checkouts.
SLOT_FILE = Path(f"/tmp/praxic-tests-{os.getuid()}.lock")
_told = multiprocessing.get_context("fork").Event()


@contextmanager
def _slot():
    """Hold one byte of a shared file. Linux frees it if this process dies, and forks do not inherit it."""
    with open(SLOT_FILE, "ab") as file:
        while not any(_try_lock(file, number) for number in range(SLOTS)):
            if not _told.is_set():
                _told.set()
                print(f"Waiting for other test suites (at most {SLOTS} tests at once on this machine).",
                      file=sys.stderr, flush=True)
            time.sleep(0.05)
        yield


def _try_lock(file, number):
    try:
        fcntl.lockf(file, fcntl.LOCK_EX | fcntl.LOCK_NB, 1, number)
        return True
    except BlockingIOError:
        return False


class _Outcome(unittest.TestResult):
    """Collect picklable results from one worker unit."""

    def __init__(self):
        super().__init__()
        self.failures = []
        self.errors = []
        self.skipped = []
        self.expectedFailures = []
        self.unexpectedSuccesses = []
        self.subtests = 0
        self.durations = []
        self._started = {}

    def startTest(self, test):
        super().startTest(test)
        self._started[test.id()] = time.monotonic()

    def stopTest(self, test):
        super().stopTest(test)
        started = self._started.pop(test.id(), None)
        if started is not None:
            self.durations.append((time.monotonic() - started, test.id()))

    def addError(self, test, err):
        self.errors.append((self.getDescription(test), self._exc_info_to_string(err, test)))

    def addFailure(self, test, err):
        self.failures.append((self.getDescription(test), self._exc_info_to_string(err, test)))

    def addSkip(self, test, reason):
        self.skipped.append((self.getDescription(test), reason))

    def addExpectedFailure(self, test, err):
        self.expectedFailures.append((self.getDescription(test), self._exc_info_to_string(err, test)))

    def addUnexpectedSuccess(self, test):
        self.unexpectedSuccesses.append(self.getDescription(test))

    def addSubTest(self, test, subtest, err):
        if err is None:
            self.subtests += 1
        elif issubclass(err[0], test.failureException):
            self.failures.append((self.getDescription(subtest), self._exc_info_to_string(err, test)))
        else:
            self.errors.append((self.getDescription(subtest), self._exc_info_to_string(err, test)))

    @staticmethod
    def getDescription(test):
        return str(test)


def _iter_cases(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from _iter_cases(item)
        else:
            yield item


def _load(targets, patterns):
    loader = unittest.TestLoader()
    if patterns:
        loader.testNamePatterns = [p if "*" in p else f"*{p}*" for p in patterns]
    if not targets:
        return loader.discover(str(TESTS), top_level_dir=str(ROOT))
    suite = unittest.TestSuite()
    for target in targets:
        path = Path(target)
        if path.is_dir():
            suite.addTest(loader.discover(str(path), top_level_dir=str(ROOT)))
        elif path.is_file():
            rel = path.resolve().relative_to(ROOT).with_suffix("")
            suite.addTest(loader.loadTestsFromName(".".join(rel.parts)))
        else:
            suite.addTest(loader.loadTestsFromName(target))
    return suite


def _has_class_fixture(cls):
    return (
        cls.setUpClass.__func__ is not unittest.TestCase.setUpClass.__func__
        or cls.tearDownClass.__func__ is not unittest.TestCase.tearDownClass.__func__
    )


def _has_module_fixture(module_name):
    module = sys.modules.get(module_name)
    return module is not None and (hasattr(module, "setUpModule") or hasattr(module, "tearDownModule"))


def _priority(unit_name):
    """Start the slowest groups first so they do not trail at the end."""
    if unit_name.startswith("tests.workflow."):
        return 0
    if unit_name.startswith("tests.scenarios."):
        return 1
    if unit_name.startswith("tests.unit.test_lean."):
        return 2
    return 3


def _plan_units(suite):
    """Split a suite into parallel work units while respecting class and module fixtures."""
    units = []
    by_module = defaultdict(list)
    by_class = defaultdict(list)
    for case in _iter_cases(suite):
        cls = type(case)
        if cls.__module__ == "unittest.loader":
            # Keep loader errors intact so they fail loudly.
            units.append((case.id(), case))
        elif _has_module_fixture(cls.__module__):
            by_module[cls.__module__].append(case.id())
        elif _has_class_fixture(cls):
            by_class[f"{cls.__module__}.{cls.__qualname__}"].append(case.id())
        else:
            units.append((case.id(), [case.id()]))
    for name, ids in by_module.items():
        units.append((name, ids))
    for name, ids in by_class.items():
        units.append((name, ids))
    units.sort(key=lambda item: (_priority(item[0]), item[0]))
    return units


def _run_unit(item):
    name, spec = item
    out, err = io.StringIO(), io.StringIO()
    outcome = _Outcome()
    with _slot(), redirect_stdout(out), redirect_stderr(err):
        if isinstance(spec, list):
            loader = unittest.TestLoader()
            suite = unittest.TestSuite(loader.loadTestsFromName(test_id) for test_id in spec)
        else:
            suite = unittest.TestSuite([spec])
        suite.run(outcome)
    return {
        "unit": name,
        "ran": outcome.testsRun,
        "failures": outcome.failures,
        "errors": outcome.errors,
        "skipped": outcome.skipped,
        "expected_failures": outcome.expectedFailures,
        "unexpected_successes": outcome.unexpectedSuccesses,
        "subtests": outcome.subtests,
        "durations": outcome.durations,
        "stdout": out.getvalue(),
        "stderr": err.getvalue(),
    }


def _default_jobs():
    try:
        cores = len(os.sched_getaffinity(0))
    except AttributeError:
        cores = os.cpu_count() or 1
    return max(1, min(cores, 4))


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python3 -m tests", description="Run Praxic tests in parallel.")
    parser.add_argument("targets", nargs="*", help="Directories, test files, or dotted test names.")
    parser.add_argument("-j", "--jobs", type=int, default=_default_jobs(), help="Parallel worker processes.")
    parser.add_argument("-k", dest="patterns", action="append", help="Only run tests matching this substring.")
    parser.add_argument("-v", "--verbose", action="store_true", help="Print each finished unit.")
    parser.add_argument("-f", "--failfast", action="store_true", help="Stop starting new work after a failure.")
    parser.add_argument("--durations", type=int, default=0, metavar="N", help="Show the N slowest tests.")
    args = parser.parse_args(argv)
    if args.jobs < 1:
        parser.error("--jobs must be at least 1")

    start = time.monotonic()
    suite = _load(args.targets, args.patterns)
    units = _plan_units(suite)
    if not units:
        print("Ran 0 tests in 0.00s", file=sys.stderr)
        return 1

    # Separate loader errors (unpicklable TestCase instances) from normal picklable test ID lists.
    loader_units = [u for u in units if not isinstance(u[1], list)]
    normal_units = [u for u in units if isinstance(u[1], list)]

    results = []
    failed_fast = False
    for unit in loader_units:
        res = _run_unit(unit)
        results.append(res)
        if args.failfast and (res["failures"] or res["errors"] or res["unexpected_successes"]):
            failed_fast = True
            break

    workers = min(args.jobs, len(normal_units))
    if not failed_fast and normal_units:
        if workers <= 1:
            for unit in normal_units:
                res = _run_unit(unit)
                results.append(res)
                if args.verbose:
                    _print_unit(res)
                if args.failfast and (res["failures"] or res["errors"] or res["unexpected_successes"]):
                    break
        else:
            methods = multiprocessing.get_all_start_methods()
            ctx = multiprocessing.get_context("fork" if "fork" in methods else None)
            with ProcessPoolExecutor(max_workers=workers, mp_context=ctx) as pool:
                pending = {pool.submit(_run_unit, unit): unit for unit in normal_units}
                finished = set()
                try:
                    for future in as_completed(pending):
                        res = future.result()
                        finished.add(future)
                        results.append(res)
                        if args.verbose:
                            _print_unit(res)
                        if args.failfast and (
                            res["failures"] or res["errors"] or res["unexpected_successes"]
                        ):
                            for other in pending:
                                other.cancel()
                            break
                except BrokenProcessPool as exc:
                    missing = [unit[0] for fut, unit in pending.items() if fut not in finished]
                    results.append({
                        "unit": "<worker-crash>",
                        "ran": 0,
                        "failures": [],
                        "errors": [(
                            "Worker process terminated unexpectedly",
                            f"{exc}\nUnfinished units: {', '.join(missing)}",
                        )],
                        "skipped": [],
                        "expected_failures": [],
                        "unexpected_successes": [],
                        "subtests": 0,
                        "durations": [],
                        "stdout": "",
                        "stderr": "",
                    })

    elapsed = time.monotonic() - start
    return _report(results, elapsed, workers if normal_units else 1, args.durations)


def _print_unit(res):
    bad = res["failures"] or res["errors"] or res["unexpected_successes"]
    mark = "FAIL" if bad else ("SKIP" if res["skipped"] and len(res["skipped"]) == res["ran"] else "ok")
    total = sum(d for d, _ in res["durations"])
    print(f"{mark:4s}  {total:5.2f}s  {res['unit']}")


def _report(results, elapsed, workers, show_durations):
    ran = sum(r["ran"] for r in results)
    subtests = sum(r["subtests"] for r in results)
    failures = [(r, desc, tb) for r in results for desc, tb in r["failures"]]
    errors = [(r, desc, tb) for r in results for desc, tb in r["errors"]]
    skipped = [item for r in results for item in r["skipped"]]
    expected = [item for r in results for item in r["expected_failures"]]
    unexpected = [(r, desc) for r in results for desc in r["unexpected_successes"]]

    for label, items in (("ERROR", errors), ("FAIL", failures)):
        for res, desc, tb in items:
            print("=" * 70, file=sys.stderr)
            print(f"{label}: {desc}", file=sys.stderr)
            print("-" * 70, file=sys.stderr)
            print(tb.rstrip(), file=sys.stderr)
            if res["stdout"].strip():
                print(f"--- stdout ---\n{res['stdout'].rstrip()}", file=sys.stderr)
            if res["stderr"].strip():
                print(f"--- stderr ---\n{res['stderr'].rstrip()}", file=sys.stderr)
    for _, desc in unexpected:
        print(f"UNEXPECTED SUCCESS: {desc}", file=sys.stderr)

    if show_durations > 0:
        all_durations = sorted(
            (d, tid) for r in results for d, tid in r["durations"]
        )
        print(f"\nSlowest {min(show_durations, len(all_durations))} tests:")
        for sec, tid in reversed(all_durations[-show_durations:]):
            print(f"  {sec:5.2f}s  {tid}")

    parts = []
    if failures:
        parts.append(f"failures={len(failures)}")
    if errors:
        parts.append(f"errors={len(errors)}")
    if unexpected:
        parts.append(f"unexpected successes={len(unexpected)}")
    if skipped:
        parts.append(f"skipped={len(skipped)}")
    if expected:
        parts.append(f"expected failures={len(expected)}")
    if subtests:
        parts.append(f"subtests={subtests}")
    detail = f" ({', '.join(parts)})" if parts else ""
    ok = not (failures or errors or unexpected)
    status = "OK" if ok else "FAILED"
    print(f"{status}{detail}: {ran} tests in {elapsed:.2f}s ({workers} workers)")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
