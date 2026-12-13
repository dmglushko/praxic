"""Tiny synthetic stage program used by the Praxic regression tests.

The tests copy this file next to the test cache as an executable script (one copy per stage
name, so editing one stage's program never touches another stage). It is standard library only.

Output: the input chain (each `--in` file's text followed by ">") and then `--payload` if given,
else `--tag`. So two calls with different tags but the same payload write identical bytes.

Info (`--info-out`): `time`, `tag`, `depth` (number of links in the chain) and `status`
("done" once `depth >= --done-at`, else "running"), which an adaptive loop can read.

Every run appends one JSON line to `$PRAXIC_TEST_STAGE_LOG` (when set) at its start
(`<log>.start`) and at its end (`<log>`), with the stage name, tag, pid and times.

Behavior switches:
  --sleep S          sleep S seconds before writing the output
  --fail true        exit 1 after writing a partial output
  --skip-out true    exit 0 without writing the output
  --mutate-in true   append to the first input file while running (input drift)
  --rendezvous DIR --peers N
                     announce `DIR/<tag>` and wait (up to 20 s) until N peers announced, then
                     write "together" to the info; a sequential run can't satisfy it
"""

import argparse
import json
import os
import pathlib
import sys
import time

NAME = pathlib.Path(sys.argv[0]).name.removesuffix("_bin")

p = argparse.ArgumentParser()
p.add_argument("--tag", required=True)
p.add_argument("--payload", default=None)
p.add_argument("--sleep", type=float, default=0.0)
p.add_argument("--fail", default="false")
p.add_argument("--skip-out", dest="skip_out", default="false")
p.add_argument("--mutate-in", dest="mutate_in", default="false")
p.add_argument("--done-at", dest="done_at", type=int, default=0)
p.add_argument("--rendezvous", default=None)
p.add_argument("--peers", type=int, default=0)
p.add_argument("--in", dest="inp", action="append", default=[])
p.add_argument("--out", required=True)
p.add_argument("--info-out", dest="info_out", default=None)
a = p.parse_args()

log = os.environ.get("PRAXIC_TEST_STAGE_LOG")
start = time.time()


def record(path: str, **extra: object) -> None:
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"stage": NAME, "tag": a.tag, "pid": os.getpid(), **extra}) + "\n")


if log:
    record(log + ".start", start=start)

together = None
if a.rendezvous:
    rdv = pathlib.Path(a.rendezvous)
    rdv.mkdir(parents=True, exist_ok=True)
    (rdv / a.tag).write_text("here")
    deadline = time.monotonic() + 20.0
    while len(list(rdv.iterdir())) < a.peers and time.monotonic() < deadline:
        time.sleep(0.01)
    together = len(list(rdv.iterdir())) >= a.peers

if a.mutate_in == "true" and a.inp:
    with open(a.inp[0], "a", encoding="utf-8") as fh:
        fh.write("drift\n")

time.sleep(a.sleep)

chain = "".join(pathlib.Path(x).read_text(encoding="utf-8") + ">" for x in a.inp)
text = chain + (a.payload if a.payload is not None else a.tag)

if a.fail == "true":
    pathlib.Path(a.out).write_text(text[: max(1, len(text) // 2)], encoding="utf-8")
    sys.exit("failing on purpose")
if a.skip_out != "true":
    pathlib.Path(a.out).write_text(text, encoding="utf-8")

depth = text.count(">") + 1
if a.info_out:
    info = {
        "time": round(time.time() - start, 6),
        "tag": a.tag,
        "depth": depth,
        "status": "done" if a.done_at and depth >= a.done_at else "running",
    }
    if together is not None:
        info["together"] = together
    pathlib.Path(a.info_out).write_text(json.dumps(info), encoding="utf-8")

if log:
    record(log, start=start, end=time.time())
