"""Short text for people and agents. ``--json`` prints everything instead."""

import csv
import json
import shlex
import time
from collections import Counter

from . import sweep
from .graph import NOT_RUN, text_of

_LONG = 100
_FEW = 20


def _short(value, limit=_LONG):
    text = " ".join(text_of(value).split())
    return text if len(text) <= limit else text[: limit - 3] + "..."


def _many(items, count, noun):
    return f"{count} {noun}{'' if count == 1 else 's'}" + (":" if items else "")


def _tags(item):
    return f"  [{', '.join(item['tags'])}]" if item.get("tags") else ""


def data_line(item):
    """One assumption: what it is, and its note."""
    if "path" in item:
        line = item["name"] + ("" if item["path"] == item["name"] else f" ({item['path']})")
    elif item["contents"] is None:
        line = f"{item['name']} (its contents were deleted)"
    elif item["kind"] == "claim":
        line = f"{item['name']}: \"{_short(item['contents'])}\""
    else:
        line = f"{item['name']} = {_short(item['contents'])}"
    if item.get("about"):
        line += f"  # {_short(item['about'])}"
    return line + ("  WITHDRAWN" if item.get("withdrawn") else "") + _tags(item)


def reason_line(reason):
    if "withdrawn" in reason:
        return _short(reason["withdrawn"])
    if "missing" in reason:
        return f"no file at {reason['missing']}. If it moved: praxic file NAME PATH"
    if "lost" in reason:
        return "its stored contents were deleted. Declare it again"
    if "not_followed" in reason:
        return reason["not_followed"]
    if "no_longer_chosen_by" in reason:
        return f"{reason['no_longer_chosen_by']} does not choose it any more"
    if "rests_on" in reason:
        if reason["which_is"] == NOT_RUN:
            return f"no collected result for {reason['rests_on']}"
        if reason["which_is"] == "failed":
            return f"{reason['rests_on']} failed"
        return f"rests on {reason['rests_on']}, which is {reason['which_is']}"
    if "unclear" in reason:
        return (f"an old record does not say which words of {reason['unclear']} were its text "
                "and which its Lean statement. Look at both again")
    if "used" in reason:
        then, now = ("nothing" if v is None else _short(v, 300) for v in (reason["used"], reason["now"]))
        return f"{reason['changed']} was {then}, now {now}"
    return f"{reason['changed']} changed" + (f": {reason['now']}" if "now" in reason else "")


def _activity(name, pending):
    activity = f"{name} {pending['state']} in batch {pending['batch']}"
    if pending["state"] in ("finished", "failed", "blocked"):
        activity += ", awaiting collection"
    if "waiting" in pending:
        activity += f". {pending['waiting']}"
    return activity


def notes(r):
    """How a condition or a hiding tag shaped the answer. It belongs to every answer that has any of it."""
    if r.get("selected") == 0:
        yield "Everything that matches is hidden by a tag." if r.get("hidden") else "Nothing matches the condition."
    yield from _hidden(r)


def _hidden(r, advice="Add --include-hidden to have them too."):
    if not (hidden := r.get("hidden")):
        return
    if count := hidden["left_out"]:
        tags = ", ".join(f"{tag} {n}" for tag, n in hidden["tags"].items())
        states = ", ".join(f"{n} {state}" for state, n in sorted(hidden["states"].items()))
        yield (f"Hidden: {count} {'item' if count == 1 else 'items'} left out by tag ({tags}). "
               f"State: {states}. {advice}")
    for key, label in (("needed", "Left out, although it has a problem and visible results rest on it"),
                       ("included", "Included although a tag hides it")):
        if found := hidden.get(key):
            names = [f"{name} ({', '.join(one['tags'])}; {one['state']})" for name, one in list(found.items())[:_FEW]]
            more = f" and {len(found) - _FEW} more" if len(found) > _FEW else ""
            yield f"{label}: {', '.join(names)}{more}"


def _problems(problems):
    for name, entry in problems.items():
        state = entry["state"]
        if pending := entry.get("pending"):
            activity = _activity(pending["operation"], pending)
            state = activity if state == NOT_RUN else f"{state}. {activity}"
        elif state == NOT_RUN:
            state = "no collected result"
        why = "; ".join(map(reason_line, entry["reasons"][:4]))
        more = len(entry["reasons"]) - 4
        yield f"  {name}: {state}" + (f". {why}" if why else "") + (
            f"; and {more} more" if more > 0 else "")


def _warnings(r):
    for warning in r.get("warnings", []):
        yield f"Warning: {warning}"


def _failure(failure):
    missing = "log unavailable" if failure.get("log_unavailable") else "no command log"
    logs = ", ".join(failure["logs"]) or f"{missing} in batch {failure['batch']}"
    return f"last collected attempt failed ({_short(failure['error'])}). {logs}"


def _blocked(attempt):
    detail = f" (latest failure in batch {attempt['cause_batch']})" if "cause_batch" in attempt else ""
    return f"blocked by {attempt['blocked_by']} in batch {attempt['batch']}{detail}"


def check(r, *, limit=None):
    total = sum(r["counts"].values())
    counts = ", ".join(f"{n} {state if state != NOT_RUN else 'without a collected result'}"
                       for state, n in sorted(r["counts"].items()))
    yield "All results are up to date." if r["current"] else "Not everything is up to date."
    yield f"Checked {total} data {'name' if total == 1 else 'names'} ({counts})." if total else "The study is empty."
    yield from _problems(r["problems"])
    yield from _attempts(r, limit)


def _attempts(r, limit=None):
    yield from _warnings(r)
    shown = {p["pending"]["operation"] for p in r.get("problems", {}).values() if "pending" in p}
    pending, failed = r.get("pending", {}), r.get("failures", {})
    # Show each log once, even for an operation with several outputs.
    for name in list(failed)[:limit]:
        failure = failed[name]
        activity = _activity(name, pending[name]) if name in pending and name not in shown else name
        yield f"  {activity} ({', '.join(failure['results'])}): {_failure(failure)}"
    if limit is not None and len(failed) > limit:
        yield f"  {len(failed) - limit} more failed attempts. Use praxic check for details."
    blocked = r.get("blocked", {})
    for name in list(blocked)[:limit]:
        yield f"  {name} {_blocked(blocked[name])}"
    if limit is not None and len(blocked) > limit:
        yield f"  {len(blocked) - limit} more blocked operations. Use praxic check for details."
    remaining = [name for name in pending if name not in shown and name not in failed]
    if limit is None or len(remaining) <= limit:
        for name in remaining:
            yield f"  {_activity(name, pending[name])}"


def _workers(info):
    if issue := info.get("unknown"):
        yield f"  {issue}"
    for row in info.get("workers", []):
        yield (f"  Kind {row['kind']} ({row['partition'] or 'default'}), job {row['job'] or '?'} "
               f"{row['state']}, {row['nodes']} nodes, {row['cores']} cores, "
               f"{row['memory']} MiB, {row['gpus']} GPUs per node, {row['minutes']} minutes")
    for why, count in Counter(info.get("waiting", {}).values()).items():
        yield f"  {count} operations. {why}"


def status(r):
    yield f"{r['study']}: " + ", ".join(f"{n} {k}" for k, n in r["size"].items())
    if "part" in r:
        yield from _part(r["part"])
        yield "  Use praxic verify to see what it lacks"
    yield from _warnings(r)
    for batch, reason in r["unreadable"].items():
        yield f"Batch {batch} is unreadable: {reason}"
    for pool, info in r["pools"].items():
        state = "cancelled" if info["cancelled"] else "closed" if info["closed"] else "open"
        yield f"Pool {pool} ({state}, idle wait {info['idle_seconds']} s): " + ", ".join(info["batches"])
        yield from _workers(info)
    for batch, states in r["operations"].items():
        counts = Counter(states.values())
        summary = ", ".join(f"{n} {state}" for state, n in sorted(counts.items()))
        failed = [name for name, state in states.items() if state == "failed"]
        yield f"Batch {batch}: {summary}" + (f". Failed: {', '.join(failed)}" if failed else "")
    if len(r["check"]["problems"]) > _FEW:
        yield from check({**r["check"], "problems": {}}, limit=_FEW)
        yield "Use praxic check for details."
    else:
        yield from check(r["check"], limit=_FEW)
    yield from _hidden(r["check"])
    if r["unsupported_claims"]:
        yield "Claims that nothing supports yet:"
        yield from (f"  {data_line(c)}" for c in r["unsupported_claims"])
    if r["next"]:
        yield "Next:"
        yield from (f"  {line}" for line in r["next"])


def trace(r, *, levels=None):
    if "results" in r:
        for result in r["results"]:
            yield from trace(result, levels=levels)
        return
    scope = ""
    if levels is not None:
        scope = f" (checked up to {levels} level{'s' if levels != 1 else ''})"
    yield f"{r['data']} is {r['state']}{scope}" + (
        ": nothing supports it yet." if r["state"] == "assumed" else ".")
    yield from _warnings(r)
    if pending := r.get("pending"):
        yield _activity(pending["operation"], pending)
    if failure := r.get("last_failure"):
        yield _failure(failure)
    if blocked := r.get("last_blocked"):
        yield _blocked(blocked)
    prefix = "So far the trace reaches " if r.get("stopped_at") else "It rests on "
    many = _many((), len(r["assumptions"]), "assumption")
    if count := r.get("assumptions_left_out"):
        many += f" shown here and {count} left out"
    yield prefix + many + (":" if r["assumptions"] else "")
    yield from (f"  {data_line(a)}" for a in r["assumptions"])
    if r.get("stopped_at"):
        yield f"Not followed further: {', '.join(r['stopped_at'])}"
    if r["steps"]:
        yield "Steps, newest first:"
    for name, step in r["steps"].items():
        if step["kind"] == "value":
            yield f"  {name} = {_short(step['contents'])}"
        else:
            rests_on = [*step["rests_on"], *([f"{step['left_out']} hidden"] if "left_out" in step else [])]
            yield f"  {name} <- {step['operation']}: {', '.join(rests_on)}"
        if further := step.get("through_hidden"):
            yield f"      through what is hidden: {', '.join(further)}"
        if "chosen_by" in step:
            yield f"      chosen by {step['chosen_by']}"
        for skip in step.get("skipped", ()):
            yield f"      {skip['because']} stands in for {skip['input']}"
        for item in step.get("does_not_count", ()):
            yield f"      {item['claim']} does not count for {item['input']}: {item['why']}"
    if r["environment_not_declared"]:
        yield "Recorded, but not declared as inputs:"
        for where, names in r["environment_not_declared"].items():
            yield f"  {where}: {', '.join(names)}"
    yield from _hidden(r, "Leave out --exclude-hidden to see them.")


def affects(r):
    if "results" in r:
        for result in r["results"]:
            yield from affects(result)
        return
    if not (r["may_change"] or r["loses_support"]):
        yield f"Nothing rests on {r['data']}."
    if r["may_change"]:
        yield f"If {r['data']} changes, these may change: {', '.join(r['may_change'])}"
    if r["loses_support"]:
        yield f"These lose support, but not their value: {', '.join(r['loses_support'])}"
    for item in r["ignored_by"]:
        yield f"{item['data']} ignores it, because of {item['because']}"


def said(r):
    """What ``ignore`` or ``depend`` did, or would do."""
    does = "matters to" if r["depends"] else "does not matter to"
    yield (f"{'Would say' if r.get('preview') else 'Said'} for {r['of']}: {r['input']} {does} "
           + ", ".join(r["outputs"]) + (f", because of {r['claim']}" if "claim" in r else ""))
    reached, others = r["counts_for"], list(r["not_for"].items())
    more = f" and {len(reached) - _FEW} more" if len(reached) > _FEW else ""
    yield f"This reaches {', '.join(reached[:_FEW])}{more}" if reached else "This reaches no result now."
    yield from (f"  but not {name}: {why}" for name, why in others[:_FEW])
    if len(others) > _FEW:
        yield f"  and not {len(others) - _FEW} more. See --json"


def map_(r):
    """The map as a table, and below it the reasons."""
    yield (f"Map of {r['operation']}" + (f", from the template {r['template']}" if "template" in r else "")
           if "operation" in r else f"Map of the template {r['template']}")
    ports = list(dict.fromkeys(p for row in r["map"].values() for p in row))
    rows = [["", *ports]] + [
        [output, *({True: "depends", False: "no", None: ""}[row.get(p, {}).get("depends")] for p in ports)]
        for output, row in r["map"].items()]
    wide = [max(map(len, column)) for column in zip(*rows)]
    yield from ("  " + "  ".join(cell.ljust(w) for cell, w in zip(row, wide)).rstrip() for row in rows)
    for output, row in r["map"].items():
        for port, cell in row.items():
            for reason in cell.get("because", ()):
                given = ", ".join(f"{p} is {name}" for p, name in reason.get("given", {}).items())
                yield (f"{output}, {port}: {'trusted' if cell['depends'] else 'no'}, because of "
                       + reason["claim"] + (f", as long as {given}" if given else "")
                       + (" (said for this operation)" if cell.get("said_by") == "operation" else ""))
            if cell.get("said_by") == "operation" and "because" not in cell:
                yield f"{output}, {port}: depends (said for this operation)"
            for item in cell.get("does_not_count", ()):
                yield f"{output}, {port}: {item['claim']} does not count, {item['why']}"


def assumptions(r):
    yield from map(data_line, r)


def _work_files(r):
    for name, files in r.get("work_files", {}).items():
        yield f"  Work files for {name}: " + ", ".join(f"{p}={f}" for p, f in files.items())


def _elsewhere(r):
    for name, batch in r.get("elsewhere", {}).items():
        yield f"Not done here: {name}, which batch {batch} already has" + (
            ". It will use the new results" if name in r.get("feeds", ()) else "")


def _undone(waits):
    """What another batch was expected to supply and did not."""
    return {name: wait for name, wait in waits.items() if wait["state"] != "supplied"}


def _choices(r):
    for name, choice in r.get("chosen", {}).items():
        yield f"{name} chose " + (", ".join(choice["steps"]) or "to stop") + "".join(
            f". {label}: {', '.join(choice[key])}" for key, label in
            (("changed", "Declared differently than before"), ("dropped", "No longer chosen")) if key in choice)
    for name, why in r.get("not_followed", {}).items():
        yield f"FAILED {name}: {why}"
    if r.get("not_chosen"):
        yield (f"Cannot bring up to date: {', '.join(r['not_chosen'])}. A decision chose this step, or one that "
               "it needs, and does not any more. Declare the step yourself with praxic use if you still want it")


def run(r):
    yield from _warnings(r)
    for batch, names in r.get("earlier_interruptions", {}).items():
        yield f"Interrupted in an earlier batch {batch}: {', '.join(names)}"
    if r["ran"]:
        yield f"Ran {', '.join(r['ran'])}" + (
            f" ({r['seconds']} s, at most {r['at_once']} at once)" if len(r["ran"]) > 1 and "seconds" in r else "")
    if r["reused"]:
        yield f"Reused results for {', '.join(r['reused'])}"
    yield from _choices(r)
    if "not_restored" in r:
        yield f"Still up to date, but the deleted contents could not be made again: {', '.join(r['not_restored'])}"
    for name, failure in r["failed"].items():
        yield f"FAILED {name}: {failure['error']}"
        for key, value in failure.items():
            if key != "error" and value:
                yield f"  {key}: {value if isinstance(value, str) else text_of(value)}"
    yield from _work_files(r)
    if r["blocked"]:
        yield f"Not run, because something above failed: {', '.join(r['blocked'])}"
    for name, wait in _undone(r.get("awaits", {})).items():
        yield "  " + (wait.get("error") or (
            f"{name} did not arrive from batch {wait['batch']}" if "batch" in wait else f"{name} has a result now"))
    yield from _elsewhere(r)
    if r["unfinished"]:
        yield f"Unfinished: {', '.join(r['unfinished'])}"
    if "stopped" in r:
        yield r["stopped"]
    for name, paths in r.get("logs", {}).items():
        yield f"  {name}: " + (", ".join(paths) if paths else "No command log was created")
    yield from _additions(r)
    if len(r.get("archives", ())) > 1:
        yield f"Logs and reports of {len(r['archives'])} rounds in {r['archives'][0]} to {r['archives'][-1]}"
    elif "archive" in r:
        yield f"Logs and report in {r['archive']}"
    if not r["succeeded"]:
        if r["current"] and "not_restored" not in r:
            yield "The earlier results are still there and up to date."
    elif r["current"]:
        yield "Up to date." if r["ran"] or r["reused"] else "Nothing to do. Up to date."
    elif not (r["ran"] or r["reused"] or r["problems"]):
        yield "Nothing to do for what is not hidden. Some hidden results are not up to date."
    else:
        yield "Everything that can run is done. This is not up to date:"
    yield from _problems(r["problems"])


def add(report):
    if report["state"] == "current":
        yield f"Already current. Nothing was queued in pool {report['pool']}."
        yield from _warnings(report)
    else:
        yield from plain(report)


def _additions(report):
    parts = report.get("additions", {})
    if not parts:
        return
    summary = ", ".join(f"{n} {state}" for state, n in sorted(report["pool_counts"].items()))
    unit = "batch" if len(parts) == 1 else "batches"
    yield f"Pool {report['pool']} has {len(parts)} added {unit}. Across the pool, {summary}."
    for name, part in parts.items():
        if part["failed"] or part["blocked"] or "stopped" in part:
            yield from collect({name: part})
        elif "waiting" in part:
            yield from _workers(part)


def collect(reports):
    for batch, report in reports.items():
        if "logs" in report:
            logs = report["logs"]
            missing = sum(not paths for paths in logs.values())
            if missing > _FEW:
                report = {**report, "logs": {n: paths for n, paths in logs.items() if paths},
                          "operations without command logs": missing}
            else:
                report = {**report, "logs": {n: paths or "No command log was created" for n, paths in logs.items()}}
        summary = {k: v for k, v in report.items()
                   if k not in ("additions", "batches", "workers", "waiting", "pool_counts")}
        if "awaits" in summary:
            summary["awaits"] = _undone(summary["awaits"])
        if summary.get("pool") == batch:
            summary.pop("pool")
        if report.get("workers"):
            summary.pop("job_ids", None)
            listed = {row["job"]: row["state"] for row in report["workers"]}
            if all(listed.get(job) == state for job, state in summary.get("jobs", {}).items()):
                summary.pop("jobs", None)
        if len(report.get("operations", {})) > _FEW:
            summary.pop("ran", None)
            if report.get("running"):
                summary.pop("unfinished", None)
            summary["operations"] = dict(Counter(report["operations"].values()))
        yield from plain({batch: summary})
        yield from _workers(report)
        yield from _additions(report)


def plan(r):
    if r.get("pending") or r.get("unknown_pools"):
        todo = ", ".join(r["run"]) or "no additional work"
        yield f"Plan based on collected results: {todo}"
        for pool, detail in r.get("unknown_pools", {}).items():
            yield f"Pool {pool} status unknown. {detail}"
        yield "Inputs may have changed since submission. Plan again after collection."
    else:
        yield f"Would run {', '.join(r['run'])}" if r["run"] else "Nothing to run."
    yield from _attempts(r)
    yield from _work_files(r)
    yield from _choices(r)
    if r.get("undecided"):
        yield f"Waits for a decision: {', '.join(r['undecided'])}"
    if r["reused"]:
        yield f"Reuses {', '.join(r['reused'])}"


def submit(r):
    if not r.get("dry_run"):
        yield from plain(r)
        return
    yield f"Dry run. {r['basis']}"
    yield from plan(r)
    for name, batch in r.get("awaits", {}).items():
        yield f"Would wait for {name} from batch {batch}"
    yield from _elsewhere(r)
    if r["requests"]:
        yield "<POOL> stands for the ID assigned at submission."
    for job in r["requests"]:
        size = job["allocation"]
        memory = f"{size['memory']} MiB" if size["memory"] is not None else "site memory option"
        yield (f"{size['nodes']} {'node' if size['nodes'] == 1 else 'nodes'} for {size['minutes']} minutes. "
               f"Per node, {size['cores']} cores, {memory}, {size['gpus']} GPUs.")
        command = job.get("sbatch") or job["command"]
        yield json.dumps(command, ensure_ascii=False, indent=2) if isinstance(command, dict) else shlex.join(command)


def _cell(value, *, csv=False):
    if value is None:
        return "" if csv else "-"
    if isinstance(value, str):
        return value if csv else _short(value)
    return sweep.json_text(value)


def listing(r):
    if "rows" in r:
        yield from _warnings(r)
        lines = [r["columns"]]
        for row in r["rows"]:
            lines.append(["no collected result" if k.startswith("state.") and v == NOT_RUN and row.get("pending")
                          else _cell(v) for k, v in row.items()])
        widths = [max(map(len, column)) for column in zip(*lines)]
        for line in lines:
            yield "  ".join(v.ljust(w) for v, w in zip(line, widths)).rstrip()
        return
    for item in r["data"]:
        if pending := item.get("pending"):
            yield f"{item['name']} <- {_activity(item['from'], pending)}" + _tags(item)
        else:
            yield (f"{item['name']} <- {item['from']}" + _tags(item) if "from" in item else data_line(item))
    if any("pending" in item for item in r["data"]):
        r = {**r, "pending": {}}  # Already shown beside the result names.
    yield from _attempts(r)
    for spec in r["templates"]:
        yield f"template {spec['name']}: {_short(' '.join(spec['argv']))}" + (
            "  REMOVED, kept for its operations" if spec.get("deleted") else "")


def csv_table(r, stream):
    writer = csv.writer(stream)
    writer.writerow(r["columns"])
    for row in r["rows"]:
        writer.writerow(_cell(v, csv=True) for v in row.values())


def compare(r):
    if not r["differences"]:
        yield f"{r['a']} and {r['b']} come from the same steps and inputs."
    for d in r["differences"]:
        yield f"  {d['at']}: {d['a']} | {d['b']}"
    yield "Their contents are " + {True: "identical.", False: "different.", None: "not both known."}[
        r["same_content"]]


def verify(r):
    count = r["checked"]
    yield f"Checked {count} distinct stored {'copy' if count == 1 else 'copies'}."
    if r["lacks"]:
        yield "This study lacks something:"
        yield from (f"  {line}" for line in r["lacks"])
    if r["missing_sources"]:
        yield "Missing source files"
        yield from (f"  {name}: {path}" for name, path in r["missing_sources"].items())
        yield "Copy the missing files or update their paths with praxic file NAME PATH"
    if gaps := r.get("missing_changes"):
        yield f"Changes {', '.join(map(str, gaps))} are missing in .praxic/changes, so this is an incomplete copy"
        yield "Copy the missing files before anyone changes this study"
    if not r["intact"]:
        yield "Restore damaged changes from a backup. Only damaged stored copies can be deleted and made again."
    elif r["data_complete"]:
        yield "All stored copies are intact. Source files are present."
    yield from (f"  {d['data']}: {d['copy']}" for d in r["damaged"])
    if r["deleted"]:
        yield f"No bytes kept for {', '.join(r['deleted'])}"
        yield "Bring back a result with: praxic run NAME"
    yield from _gaps(r)


def _few(names):
    return ", ".join(names[:_FEW]) + (f" and {len(names) - _FEW} more" if len(names) > _FEW else "")


def _gaps(r):
    if r["missing_logs"]:
        yield f"No intact log for {_few(r['missing_logs'])}"
    if r["missing_commands"]:
        yield f"The final command was not recorded for {_few(r['missing_commands'])}"
    if r["installed_programs"]:
        yield "Started from the machine and not in the study. What they load or start themselves is not known:"
        yield from (f"  {label}: {_few(names)}" for label, names in r["installed_programs"].items())
    for name, why in r["unchecked_proofs"].items():
        yield f"Proof of {name}: {why}"
    if "part" in r:
        yield from _part(r["part"])


def _part(note):
    what = _few(note["results"]) if "results" in note else "the whole study"
    yield f"Taken from {note['from']} on {note['host']} at {note['taken']}: {what}"
    for name, work in note.get("unfinished", {}).items():
        where = f" on {work['machine']['name']}" if work.get("machine") else ""
        yield f"  {name} was {work['state']} there in batch {work['batch']}{where}. Its result is not here"
        if work.get("waiting"):
            yield f"    {work['waiting']}"
    for pool in note.get("unknown_pools", ()):
        yield f"  Pool {pool} could not be read there. It may hold newer results"
    if damaged := note.get("damaged"):
        yield f"  Left out because the copy there was damaged: {_few(list(damaged.values()))}"
    if "earlier" in note:
        yield "  That study was a part too:"
        yield from (f"  {line}" for line in _part(note["earlier"]))


def imported(r):
    yield f"Imported {r['data']} data under {r['imported']}/."
    if "part" in r:
        yield from _part(r["part"])
    if "replaced" in r:
        for key in ("replaced", "removed"):
            if r[key]:
                yield f"{key.capitalize()}: {', '.join(r[key])}"
        if r["copies_missing_there"]:
            yield f"{r['copies_missing_there']} stored copies are missing there"
        return
    if older := r.get("older"):
        yield (f"This version was taken at {older['taken']}, and the last import brought one from {older['last']}. "
               "What changed in between is as it was before, including withdrawals")
    for key, label in (("kept_from_here", "Changed here, so yours stays"),
                       ("no_longer_withdrawn", "Withdrawn by an earlier import, and not any more"),
                       ("replaced_results", "Results of runs here that theirs replaced"),
                       ("came_back", "Removed here, but there again now. Withdraw what should not count"),
                       ("no_longer_there", "Gone there, but still here"),
                       ("not_in_this_part", "From earlier imports, and not in this part"),
                       ("created_tags", "Tags created by this import"),
                       ("kept_tags", "Tags that differ from theirs now and stay as they are here")):
        if r[key]:
            yield f"{label}: {_few(r[key])}"
    yield from _warnings(r)
    for name, maker in r["released"].items():
        yield f"{maker} no longer makes {name} there"
    for name, tags in r["lost_tags"].items():
        yield f"{name} is gone, and with it your tags {', '.join(tags)}"
    if r["copies_missing_there"]:
        yield f"{r['copies_missing_there']} stored copies are missing there"


def extract(r):
    yield f"Wrote {r['folder']} with {r['data']} data and {r['operations']} operations."
    if r["not_current"]:
        yield "Not up to date, as in this study:"
        yield from (f"  {name}: {state}" for name, state in r["not_current"].items())
    yield from verify(r)


def tag(r):
    if r.get("new"):
        yield f"New tag {r['tag']}."
        if similar := r.get("similar"):
            yield (f"Similar tags: {', '.join(similar)}. If you meant one of these: "
                   f"praxic remove --tag {r['tag']}")
    done = f"Put it on {r['added']} more" if "added" in r else f"Took it off {r['taken_off']}"
    yield f"{done}. {tag_line(r['tag'], r)}"


def tag_line(name, r):
    return (f"{name}: {r['items']} {'item' if r['items'] == 1 else 'items'}"
            + (", hidden by default" if r["hides"] else "") + (f"  # {_short(r['about'])}" if r.get("about") else ""))


def tags(r):
    yield from (tag_line(name, row) for name, row in r.items())
    if not r:
        yield "No tags yet. Add one with praxic tag TAG NAME"


def path(r):
    yield r["path"]


def save(r):
    for key, label in (("differ", "Different from the study"), ("missing", "Not there"),
                       ("not_current", "Not up to date in the study")):
        if r[key]:
            yield f"{label}: {', '.join(r['files'][n] for n in r[key])}"
    if others := r.get("not_stored_results"):
        more = f" and {len(others) - _FEW} more" if len(others) > _FEW else ""
        yield f"Left out, because they are not stored results: {', '.join(others[:_FEW])}{more}"
    if absent := r.get("not_checked"):
        more = f" and {len(absent) - _FEW} more" if len(absent) > _FEW else ""
        yield f"Hidden and without a file of their own here, so not checked: {', '.join(absent[:_FEW])}{more}"
    if r.get("nothing_checked"):
        yield "No file was checked."
        return
    good = len(r["files"]) - len(r["differ"]) - len(r["missing"])
    yield f"{good} of {len(r['files'])} files in {r['folder']} match the study."


def plain(value, indent=""):
    """Anything without its own format, as indented lines."""
    if isinstance(value, dict):
        for key, item in value.items():
            if item in ({}, [], None, ""):
                continue
            if isinstance(item, dict) or (
                isinstance(item, list) and any(isinstance(i, (dict, list)) for i in item)
            ):
                yield f"{indent}{key}:"
                yield from plain(item, indent + "  ")
            elif isinstance(item, list):
                yield f"{indent}{key}: {', '.join(map(text_of, item))}"
            else:
                yield f"{indent}{key}: {text_of(item)}"
    elif isinstance(value, list):
        for item in value:
            yield from plain(item, indent)
    elif value is not None:
        yield f"{indent}{text_of(value)}"


def show(result):
    yield from _warnings(result)
    result = dict(result)
    result.pop("warnings", None)
    result.pop("last_outcome", None)
    failure = result.pop("last_failure", None)
    blocked = result.pop("last_blocked", None)
    if pending := result.pop("pending", None):
        result["pending"] = _activity(pending["operation"], pending)
    if result.get("state") == NOT_RUN:
        result["state"] = "no collected result"
    if result.get("reasons"):
        result["reasons"] = list(map(reason_line, result["reasons"]))
    if "run" in result:
        run = {"CPU IDs" if key == "cpus" else key: value for key, value in result["run"].items()
               if key != "input_digests"}
        if "argv" in run:
            argv = run.pop("argv")
            run["command"] = shlex.join(argv) if argv else "not recorded"
        result["run"] = run
    if isinstance(result.get("operation"), dict):
        op = result.pop("operation")
        if op.get("template") == result["template"]:
            op = {**op, "template": result["template"]["name"]}
        yield from plain(result)
        yield from show(op)
        return
    yield from plain(result)
    if failure:
        yield _failure(failure)
    if blocked:
        yield _blocked(blocked)


def history(report):
    def when(stamp):
        return time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(stamp)) if stamp else "time unknown"

    yield f"History files use {report['used']} of {report['limit']} bytes, excluding logs and reusable results"
    for run in report["runs"]:
        names = ", ".join(f"{op} ({', '.join(outputs)})" for op, outputs in run["names"].items())
        stamp = when(run["finished"]) if run["finished"] else "log at " + when(run.get("log_modified"))
        yield f"#{run['id']}  {stamp}  {run['state']}  {names}"
        if run["bound"]:
            yield "  Still bound to " + ", ".join(run["bound"])
        if "error" in run:
            yield f"  {run['error']}"
        for port, key in run["inputs"].items():
            yield f"  Input {run['sources'].get(port, port)}  {key}"
        yield f"  Log  {run['log'] or 'unavailable'}"
        for name, file in run["files"].items():
            where = file.get("path", "missing")
            if "dropped" in file:
                where = f"dropped {when(file['dropped'])} ({file['reason']})"
            yield f"  {name}  {file.get('bytes', '?')} bytes  {where}"


FORMATS = {
    "history": history,
    "status": status, "check": check, "trace": trace, "affects": affects, "withdraw": affects,
    "assumptions": assumptions, "run": run, "follow": run, "plan": plan, "list": listing, "compare": compare,
    "verify": verify, "extract": extract, "path": path, "save": save, "ignore": said, "depend": said, "map": map_,
    "inherit": map_, "import": imported, "collect": collect, "add": add, "submit": submit, "show": show,
    "tag": tag, "untag": tag, "tags": tags,
}


def render(command, result, **options):
    shaped = {}
    if command != "tags" and isinstance(result, dict):
        # Without a condition, this entry of a trace is about its steps, so the trace explains it.
        shaped = {key: result[key] for key in ("selected", "hidden") if key in result
                  and not (command == "trace" and "selected" not in result)}
        result = {key: value for key, value in result.items() if key not in shaped}
    # Without anything to report on, "All results are up to date" would mislead.
    # These commands also judge hidden matches, so then they have something to say.
    judged = "hidden" in shaped and command in ("check", "run", "save")
    # A tag can disappear after a decision already ran or was followed by reuse.
    acted = command in ("run", "submit", "add") and any(result.get(k) for k in ("ran", "reused", "chosen"))
    empty = shaped.get("selected") == 0 and not (judged or acted)
    body = _warnings(result) if empty else FORMATS.get(command, plain)(result, **options)
    return "\n".join([*body, *notes(shaped)])
