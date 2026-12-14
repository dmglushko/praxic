"""One paired comparison on a file workflow, with an explicit logical boundary."""

from ._evidence import is_number


def _require(condition, message):
    if not condition:
        raise ValueError(f"Comparison: {message}")


def _refs(node):
    for binding in node.get("inputs", {}).values():
        yield from binding if isinstance(binding, list) else [binding]


def _walk(nodes, roots, scope):
    """Stop at the chosen boundary. Every charged stage must reach the result."""
    pending, visited, inputs = list(roots), set(), set()
    while pending:
        ref = pending.pop()
        name = ref.partition(".")[0]
        if name not in scope:
            inputs.add(ref)
        elif name not in visited:
            visited.add(name)
            pending.extend(_refs(nodes[name]))
    return visited, inputs


def boundary(nodes, names, result):
    _require(isinstance(names, list) and names and all(isinstance(n, str) and n in nodes for n in names)
             and len(set(names)) == len(names), "choose distinct stages in this workflow.")
    _require(isinstance(result, str) and result.count(".") == 1, "choose a result port.")
    included, inputs = _walk(nodes, [result], set(names))
    _require(included == set(names), f"every selected stage must contribute to {result}. "
             f"Check {', '.join(sorted(set(names) - included))}.")
    return inputs


def validate_pair(w, pair):
    """Reject drift even if the workflow is edited outside Studio."""
    _require(isinstance(pair, dict) and set(pair) == {
        "operation", "inputs", "paths", "port", "metric", "relation", "threshold"
    }, "expected an operation, inputs, paths, checker port, metric, relation and threshold.")
    for key in ("operation", "port", "metric"):
        value = pair[key]
        _require(isinstance(value, str) and value.strip() and value.isprintable(), f"choose {key}.")
    _require(is_number(pair["threshold"]) and pair["relation"] in ("<=", ">="),
             "choose a direction and a finite acceptance threshold.")
    refs, paths = pair["inputs"], pair["paths"]
    _require(isinstance(refs, list) and refs and all(isinstance(r, str) for r in refs)
             and len(set(refs)) == len(refs), "choose shared inputs.")
    _require(isinstance(paths, list) and len(paths) == 2, "choose two paths.")
    occupied, outputs, checks = set(), [], []
    for path in paths:
        _require(isinstance(path, dict) and set(path) == {"stages", "result", "check", "score"},
                 "each path needs stages, result, check and score.")
        result, check, score = path["result"], path["check"], path["score"]
        inputs = boundary(w.nodes, path["stages"], result)
        _require(inputs == set(refs), f"{result} needs the same logical inputs ({', '.join(refs)}). "
                 "Include any conversions inside the selection.")
        name, port = result.split(".")
        _require(port in w.modules[name].outputs, f"unknown output {result}.")
        outputs.append(w.modules[name].outputs[port])
        _require(isinstance(check, str) and check in w.nodes and isinstance(score, str)
                 and w.metrics.get(score) == f"{check}.{pair['metric']}", "keep both reported checker metrics.")
        stage = w.nodes[check]
        _require(stage.get("inputs", {}).get(pair["port"]) == result,
                 f"{check}.{pair['port']} must receive {result}.")
        _require(check not in path["stages"] and not occupied.intersection([check, *path["stages"]]),
                 "use separate paths and separate checker stages. Move shared work before the boundary.")
        occupied.update([check, *path["stages"]])
        checks.append((w.modules[check].root, stage.get("settings", {}),
                       {k: v for k, v in stage["inputs"].items() if k != pair["port"]}))
    _require(outputs[0].type == outputs[1].type and outputs[0].contract == outputs[1].contract,
             "outputs must have the same type and scientific contract. Add an explicit conversion stage.")
    _require(checks[0] == checks[1], "the checker implementation, settings and reference bindings must match.")
    _require(not any(isinstance(v, dict) for v in checks[0][1].values()), "use fixed checker settings.")
    _require(all(w.modules[n].root != checks[0][0] for p in paths for n in p["stages"]),
             "choose a checker independent of both implementations.")
    upstream, _ = _walk(w.nodes, [*refs, *_refs({"inputs": checks[0][2]})], w.nodes)
    _require(not upstream.intersection(occupied), "shared data and references must be independent of both paths.")
