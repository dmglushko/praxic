"""Check saved Poisson solve times with the optional, local ReFrame CLI."""

import argparse
import hashlib
import math
import subprocess
import sys
import tempfile
from importlib import metadata
from pathlib import Path

from .. import json_codec

# ReFrame discovers a test in its own Python file. Keep this source fixed and
# pass only numbers and digests as data, never sample text or paths as code.
_CHECK = r"""
import json
from pathlib import Path

import reframe as rfm
import reframe.utility.sanity as sn

policy = json.loads(Path(__file__).with_name("policy.json").read_text())
metrics = [f"solve_{i + 1}" for i in range(policy["repetitions"])]


@rfm.simple_test
class PoissonSolve(rfm.RunOnlyRegressionTest):
    valid_systems = ["generic:default"]
    valid_prog_environs = ["builtin"]
    executable = "/bin/cat"
    executable_opts = ["seconds.txt"]
    strict_check = True
    require_reference = True
    saved_target = variable(str, value=policy["target"], loggable=True)
    input_sha256 = variable(str, value=policy["input_sha256"], loggable=True)
    reference = {
        "$index": ("saved_target",),
        **{key: {metric: (ref, None, tol, "s") for metric in metrics}
           for key, (ref, tol) in policy["references"].items()}
    }

    @sanity_function
    def saved_samples(self):
        self.seconds = sn.evaluate(sn.extractall(r"^(\S+)$", self.stdout, 1, float))
        return sn.assert_eq(len(self.seconds), len(metrics))

    @run_before("performance")
    def timings(self):
        for i, metric in enumerate(metrics):
            value = sn.getitem(self.seconds, i)
            self.perf_variables[metric] = sn.make_performance_function(value, "s")
"""


def _unique(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError(f"Duplicate JSON key {key!r}")
        obj[key] = value
    return obj


def _finite(text):
    value = float(text)
    if not math.isfinite(value):
        raise ValueError(f"Non-finite number {text}")
    return value


def _parse(raw):
    return json_codec.loads(
        raw.decode("utf-8"),
        object_pairs_hook=_unique,
        parse_float=_finite,
        parse_constant=_finite,
    )


def _key(value):
    # Preserve JSON types (in particular, true != 1) and ignore object key order.
    return json_codec.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _target(conditions):
    # ReFrame also understands regex keys. Only exact, fixed-length keys here.
    return hashlib.sha256(_key(conditions).encode()).hexdigest()


def _number(value):
    if type(value) is int:
        return abs(value) <= 2**53
    return type(value) is float and math.isfinite(value)


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _valid_field(name, value):
    if name == "cpu_model":
        return _text(value)
    if name in ("threads", "degree"):
        return type(value) is int and value > 0
    if name == "affinity":
        return (
            isinstance(value, list)
            and bool(value)
            and all(type(i) is int and i >= 0 for i in value)
            and len(set(value)) == len(value)
        )
    if isinstance(value, str):
        return _text(value)
    return value is not None and value != [] and value != {}


def _limits(row):
    ref, tol = row["reference_seconds"], row["tolerance"]
    if not _number(ref) or ref <= 0 or not _number(tol) or tol < 0:
        raise ValueError("Expected positive reference_seconds and nonnegative tolerance")
    if not math.isfinite(ref * (1.0 + tol)):
        raise ValueError("Non-finite performance threshold")
    return float(ref), float(tol)


def _policy(data):
    required = {"samples", "match", "repetitions"}
    limits = {"reference_seconds", "tolerance"}
    if (
        not isinstance(data, dict)
        or not required <= data.keys()
        or not isinstance(data["samples"], list)
    ):
        raise ValueError("Expected a samples list, match and repetitions")
    fields = data["match"]
    if (
        not isinstance(fields, list)
        or not fields
        or not all(map(_text, fields))
        or len(fields) != len(set(fields))
        or {"id", "fresh", "seconds"} & set(fields)
    ):
        raise ValueError("Expected distinct metadata field names in match")
    if type(data["repetitions"]) is not int or data["repetitions"] < 1:
        raise ValueError("Expected positive integer repetitions")
    if data.keys() == required | limits:
        return set(), {_target({}): _limits(data)}
    if data.keys() != required | {"references"}:
        raise ValueError("Supply reference_seconds and tolerance or a references table")

    rows = data["references"]
    if not isinstance(rows, list) or not rows:
        raise ValueError("Expected a nonempty references table")
    selectors, references = set(), {}
    for row in rows:
        if not isinstance(row, dict) or row.keys() != limits | {"when"}:
            raise ValueError("Each reference needs when, reference_seconds and tolerance")
        when = row["when"]
        if (
            not isinstance(when, dict)
            or not when
            or not when.keys() <= set(fields)
            or not all(_valid_field(k, v) for k, v in when.items())
        ):
            raise ValueError("Reference conditions must specify valid fields from match")
        if selectors and when.keys() != selectors:
            raise ValueError("All references must use the same condition fields")
        selectors = set(when)
        key = _target(when)
        if key in references:
            raise ValueError("Duplicate reference conditions")
        references[key] = _limits(row)
    return selectors, references


def _problems(samples, fields, repetitions):
    reasons, ids, first = [], set(), {}
    if len(samples) != repetitions:
        reasons.append(f"Expected {repetitions} samples, got {len(samples)}")
    for i, sample in enumerate(samples):
        label = f"samples[{i}]"
        if not isinstance(sample, dict):
            reasons.append(f"{label} must be an object")
            continue
        name, seconds = sample.get("id"), sample.get("seconds")
        if not _text(name) or name != name.strip():
            reasons.append(f"{label} needs a nonempty id without surrounding whitespace")
        elif name in ids:
            reasons.append(f"Duplicate sample id {name!r}")
        else:
            ids.add(name)
        if sample.get("fresh") is not True or any(
            sample.get(flag, False) is not False for flag in ("cached", "cache_hit", "reused")
        ):
            reasons.append(f"{label} must be fresh and uncached")
        if not _number(seconds) or seconds <= 0:
            reasons.append(f"{label} needs positive seconds")
        for field in fields:
            value = sample.get(field)
            if not _valid_field(field, value):
                reasons.append(f"{label} has missing or invalid {field}")
                continue
            encoded = _key(value)
            if first.setdefault(field, encoded) != encoded:
                reasons.append(f"{label} has mismatched {field}")
    return reasons


def _run(samples, policy):
    # Use a private path even when the caller's filenames contain whitespace
    # or substitutions understood by ReFrame's configuration parser.
    with tempfile.TemporaryDirectory(dir="/tmp", prefix="praxic-rfm-") as directory:
        root = Path(directory)
        (root / "check.py").write_text(_CHECK, encoding="utf-8")
        (root / "policy.json").write_text(_key(policy), encoding="utf-8")
        (root / "src").mkdir()
        (root / "src/seconds.txt").write_text(
            "".join(f"{sample['seconds']}\n" for sample in samples), encoding="ascii"
        )
        command = [
            sys.executable,
            "-IB",
            str(Path(sys.executable).with_name("reframe")),
            "-C",
            ":<builtin>",
            "--system",
            "generic:default",
            "-c",
            "check.py",
            "--exec-policy=serial",
            "--report-file",
            "report.json",
            "--nocolor",
            "-r",
        ]
        proc = subprocess.run(
            command,
            check=False,
            cwd=root,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=60,
            env={
                "PATH": "/usr/bin:/bin",
                "HOME": directory,
                "TMPDIR": directory,
                "LANG": "C.UTF-8",
            },
        )
        report = root / "report.json"
        if proc.returncode not in (0, 4) or not report.is_file():
            detail = proc.stdout[-2000:].decode(errors="replace").strip()
            raise RuntimeError(f"ReFrame did not complete (exit {proc.returncode}). {detail}")
        return proc.returncode, report.read_bytes()


def _expect(record, **fields):
    for name, value in fields.items():
        if _key(record[name]) != _key(value):
            raise RuntimeError(f"Inconsistent ReFrame report field {name!r}")


def _observations(report, code, samples, policy, version):
    """Require one complete native result, including every requested metric."""
    passed = code == 0
    counts = {
        "num_cases": 1,
        "num_skipped": 0,
        "num_aborted": 0,
        "num_failures": int(not passed),
    }
    try:
        _expect(report, restored_cases=[])
        _expect(report["session_info"], version=version, **counts)
        (run,) = report["runs"]
        _expect(run, **counts)
        (case,) = run["testcases"]
        _expect(
            case,
            name="PoissonSolve",
            job_exitcode=0,
            scheduler="local",
            strict_check=True,
            saved_target=policy["target"],
            input_sha256=policy["input_sha256"],
            result="pass" if passed else "fail",
            fail_phase=None if passed else "performance",
        )
        if not passed:
            _expect(case["fail_info"], exc_type="PerformanceError")
            if not _text(case["fail_reason"]):
                raise RuntimeError("Missing ReFrame performance failure reason")
        ref, tol = policy["references"][policy["target"]]
        metrics = case["perfvalues"]
        if len(metrics) != len(samples):
            raise RuntimeError("ReFrame did not report the expected number of metrics")
        observed = []
        for i, sample in enumerate(samples, 1):
            metric = f"solve_{i}"
            value, actual_ref, low, high, unit, status = metrics[metric]
            if (
                not all(map(_number, [value, actual_ref, high]))
                or [value, actual_ref, low, high, unit] != [sample["seconds"], ref, None, tol, "s"]
                or status not in ("pass", "fail")
            ):
                raise RuntimeError(f"Unexpected ReFrame observation for {metric}")
            observed.append(
                {
                    "id": sample["id"],
                    "metric": metric,
                    "seconds": value,
                    "passed": status == "pass",
                }
            )
        if all(o["passed"] for o in observed) != passed:
            raise RuntimeError("ReFrame metrics disagree with the exit status")
        return observed, [] if passed else [case["fail_reason"]]
    except (KeyError, TypeError, ValueError) as exc:
        raise RuntimeError("Incomplete or inconsistent ReFrame report") from exc


def _prepare(raw, version=None):
    """Derive the target, eligibility, reference and sample requirements from the input."""
    data = _parse(raw)
    selectors, references = _policy(data)
    samples, fields, count = data["samples"], data["match"], data["repetitions"]
    if version is None:
        try:
            version = metadata.version("reframe-hpc")
        except metadata.PackageNotFoundError as exc:
            raise RuntimeError("Install reframe-hpc==4.11.0 in this interpreter") from exc
    reasons = _problems(samples, fields, count)
    matched = {} if reasons else {field: samples[0][field] for field in fields}
    target = {key: matched[key] for key in sorted(selectors)} if matched else {}
    key = _target(target)
    if not reasons and key not in references:
        reasons.append("No reference for the recorded target")
    ref, tol = references.get(key, (None, None))
    result = {
        "instrument": "reframe",
        "version": version,
        "passed": False,
        "status": "ineligible",
        "input_sha256": hashlib.sha256(raw).hexdigest(),
        "reasons": reasons,
        "match": fields,
        "repetitions": count,
        "sample_count": len(samples),
        "matched": matched,
        "target": target,
        "reference_seconds": ref,
        "tolerance": tol,
        "threshold_seconds": None if ref is None else ref * (1 + tol),
        "observed": [],
        "report": None,
        "report_sha256": None,
        "reframe_exit_code": None,
    }
    policy = {
        "target": key,
        "references": references,
        "repetitions": count,
        "input_sha256": result["input_sha256"],
    }
    return result, samples, policy


def _outcome(result, samples, policy, code, report):
    if type(code) is not int or code not in (0, 4):
        raise ValueError("Invalid native exit code")
    observed, reasons = _observations(_parse(report), code, samples, policy, result["version"])
    if any(row["passed"] != (row["seconds"] <= result["threshold_seconds"]) for row in observed):
        raise ValueError("Native decision differs from the declared threshold")
    return result | {
        "passed": code == 0,
        "status": "pass" if code == 0 else "fail",
        "reasons": reasons,
        "observed": observed,
        "report_sha256": hashlib.sha256(report).hexdigest(),
        "reframe_exit_code": code,
    }


def review(raw, output, report):
    """Reconstruct a saved verdict from bytes. Treat its original path as a label only."""
    if not _text(output["version"]):
        raise ValueError("Missing ReFrame version")
    result, samples, policy = _prepare(raw, output["version"])
    if result["reasons"]:
        if report is not None:
            raise ValueError("Ineligible data has a native result")
    else:
        if report is None or not _text(output["report"]):
            raise ValueError("Eligible data is missing a native result")
        result = _outcome(result, samples, policy, output["reframe_exit_code"], report)
        result["report"] = output["report"]
    if _key(result) != _key(output):
        raise ValueError("Saved ReFrame verdict differs from the input and native measurements")
    return result


def evaluate(input_json: Path, report_dir: Path) -> dict:
    """Check a saved request, preserving ReFrame's original report when run."""
    result, samples, policy = _prepare(input_json.read_bytes())
    if result["reasons"]:
        return result
    code, report = _run(samples, policy)
    verdict = _outcome(result, samples, policy, code, report)
    with tempfile.NamedTemporaryFile(
        dir=report_dir.absolute(), prefix="reframe-", suffix=".json", delete=False
    ) as output:
        output.write(report)
    return verdict | {"report": output.name}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input_json", type=Path)
    parser.add_argument("output_json", type=Path)
    args = parser.parse_args()
    out = args.output_json
    try:
        if not out.parent.is_dir() or out.is_dir():
            raise ValueError("Expected an output file in an existing directory")
        if out.exists() and out.samefile(args.input_json):
            raise ValueError("Input and output must be different files")
        result = evaluate(args.input_json, out.parent)
        with tempfile.TemporaryDirectory(dir=out.parent) as directory:
            temp = Path(directory) / "summary.json"
            temp.write_text(json_codec.dumps(result, indent=2, allow_nan=False) + "\n", encoding="utf-8")
            temp.replace(out)
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
