"""Recheck captured P1/P2 screened-slab measurements without invoking any worker.

The default trusts the native JSON summaries. Deep mode also checks the saved
arrays against a particular discrete model. Neither authenticates the producer
or bounds the error of the continuous problem. See docs/poisson-check.md.
"""

import argparse
import math
import sys
from contextlib import contextmanager
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction
from itertools import combinations, permutations
from tempfile import TemporaryFile

from . import json_codec
from .records import require, typed
from .store import Error, Store, canonical, parse

_NORMS = ("l2", "h1", "energy")
_EDGES = tuple(combinations(range(4), 2))
_EPS, _LENGTH, _SCREEN = 3.9, 4.0, 1.5
_RTOL = 1e-12
_MALFORMED = (
    ArithmeticError,
    AttributeError,
    LookupError,
    OSError,
    RuntimeError,
    TypeError,
    ValueError,
)
# Only this producer's single material is supported. Never invoke a YAML loader.
_MATERIAL = b"""---
name: oxide
dielectric:
    epsilon_r: 3.9
    screening_length: 1.5 nm
"""
_REFERENCE = {
    "case": {
        "name": "planar_layers",
        "params": {
            "height": 2.0,
            "width": 2.0,
            "screened": True,
            "left": {"type": "dirichlet", "value": 0.0},
            "right": {"type": "dirichlet", "value": 1.0},
            "layers": [
                {"name": "oxide", "thickness": _LENGTH, "eps_r": _EPS, "screening_length": _SCREEN}
            ],
        },
    }
}
_INFO = {
    "case": "CaseInputs",
    "mesh": "MeshImport",
    "stats": "MeshQuality",
    "problem": "Assembly",
    "solver": "Solver",
    "solution": "SolutionBuild",
    "diff": "ErrorEvaluation",
}
_H5 = {
    "mesh": "MeshProperties",
    "stats": "MeshQuality",
    "problem": "AssembledProblem",
    "solver": "SolverResult",
    "solution": "Solution",
    "diff": "ErrorFields",
}


def _native(data):
    """Native sidecars contain doubles, which the store's record parser forbids."""

    def unique(pairs):
        obj = dict(pairs)
        require(len(obj) == len(pairs), "Duplicate native JSON key")
        return obj

    def real(text):
        value = float(text)
        # A nonzero JSON number must not turn into a reported zero by underflow.
        require(
            math.isfinite(value) and (value != 0 or Decimal(text).is_zero()), "Invalid JSON double"
        )
        return value

    result = json_codec.loads(
        data.decode("utf-8"), object_pairs_hook=unique, parse_float=real, parse_constant=real
    )
    require(isinstance(result, dict), "Expected a native JSON object")
    return result


def _number(row, key):
    value = row[key]
    require(
        type(value) in (int, float) and math.isfinite(value) and value >= 0,
        f"Invalid nonnegative number for {key}",
    )
    return float(value)


def _count(row, key, expected):
    require(type(row[key]) is int and row[key] == expected, f"Inconsistent {key}")


def _read(store, report, degree, branch=""):
    """Resolve actual producers, comparing input bytes even on cache hits."""
    run = typed(store, report["id"], "manager_run")
    prefix = f"p{degree}_"
    names = {
        "case": "case_inputs",
        "gmsh": "gmsh",
        "mesh": "import_mesh",
        "stats": "mesh_stats",
        "problem": prefix + "assemble_native",
        "solver": prefix + "solve_native",
        "solution": prefix + "build_solution",
        "diff": prefix + "diff_solution",
        "assess": prefix + "assess",
    }
    inputs, outputs, argv, info = {}, {}, {}, {}

    def argument(stage, flag):
        args = argv[stage]
        require(
            args.count(flag) == 1 and not any(a.startswith(flag + "=") for a in args),
            f"Missing or ambiguous {flag} at {stage}",
        )
        return args[args.index(flag) + 1]

    def source(stage, flag):
        return inputs[stage][argument(stage, flag)]

    for stage, name in names.items():
        if stage != "case":
            name = branch + name
        node = report["nodes"][name]
        require(node["id"] == run["nodes"][name], f"Wrong run for {name}")
        request = typed(store, node["producer"], "request")
        execution = typed(store, node["execution"], "execution")
        require(
            execution["request"] == request["id"]
            and execution["status"] == "succeeded"
            and type(execution["exit_code"]) is int
            and execution["exit_code"] == 0
            and execution["signal"] is None
            and execution["error"] is None,
            f"Unsuccessful producer at {name}",
        )
        argv[stage] = request["argv"]
        require(
            isinstance(argv[stage], list) and all(isinstance(s, str) for s in argv[stage]),
            f"Malformed command at {name}",
        )
        inputs[stage] = {item["path"]: item["blob"] for item in request["inputs"]}
        require(len(inputs[stage]) == len(request["inputs"]), f"Duplicate input at {name}")
        outputs[stage] = {}
        for path, key in node["outputs"].items():
            artifact = typed(store, key, "artifact")
            require(
                artifact["execution"] == execution["id"]
                and artifact["source"] == path
                and artifact["blob"] == execution["outputs"][path],
                f"Wrong {path} producer at {name}",
            )
            outputs[stage][path] = artifact["blob"]
        if stage in _INFO:
            row = _native(store.blob(outputs[stage]["info.json"]))
            require(
                argument(stage, "--info-out") == "info.json"
                and row["type"] == _INFO[stage] + "Result::Info"
                and row["warnings"] == [],
                f"Unexpected summary or warnings at {name}",
            )
            info[stage] = row
        if stage in _H5:
            require(argument(stage, "--out") == "out.h5", f"Wrong output at {name}")

    for stage, flag, upstream, path in (
        ("mesh", "--mesh", "gmsh", "out.msh"),
        ("mesh", "--material", "case", "materials.yaml"),
        ("stats", "--mesh", "mesh", "out.h5"),
        ("problem", "--mesh", "mesh", "out.h5"),
        ("solver", "--in", "problem", "out.h5"),
        ("solution", "--problem", "problem", "out.h5"),
        ("solution", "--solver-result", "solver", "out.h5"),
        ("diff", "--mesh", "mesh", "out.h5"),
        ("diff", "--solution", "solution", "out.h5"),
    ):
        require(source(stage, flag) == outputs[upstream][path], f"Mismatched {stage} {flag}")
    require(
        inputs["assess"]
        == {
            "solution.h5": outputs["solution"]["out.h5"],
            "solver_result.h5": outputs["solver"]["out.h5"],
            "diff.h5": outputs["diff"]["out.h5"],
            "diff.info.json": outputs["diff"]["info.json"],
            "stats.info.json": outputs["stats"]["info.json"],
        },
        "Assessment inputs do not match the producing stages",
    )
    case = source("case", "--config")
    mesh_args = argv["mesh"]
    require(
        not any(arg == "--charges" or arg.startswith("--charges=") for arg in mesh_args),
        "Unexpected explicit charges for the screened slab",
    )
    wrappers = [i for i, arg in enumerate(mesh_args) if arg.endswith("/import_measured.py")]
    if wrappers:
        require(
            len(wrappers) == 1
            and inputs["mesh"][mesh_args[wrappers[0] + 2]] == outputs["case"]["charges.cha"],
            "The mesh importer received a different charges file",
        )
    size = float(argument("gmsh", "h_max"))
    require(
        math.isfinite(size) and size > 0 and argument("gmsh", "-setnumber") == "h_max",
        "Invalid Gmsh size",
    )
    require(
        source("diff", "--config") == case
        and json_codec.dumps(_native(store.blob(case)), sort_keys=True)
        == json_codec.dumps(_REFERENCE, sort_keys=True)
        and argument("mesh", "--screening") == "on"
        and argument("case", "--geo-out") == "geometry.geo"
        and argument("case", "--materials-out") == "materials.yaml"
        and argument("case", "--charges-out") == "charges.cha"
        and store.blob(outputs["case"]["materials.yaml"]) == _MATERIAL
        and store.blob(outputs["case"]["charges.cha"]) == b""
        and list(inputs["gmsh"].values()) == [outputs["case"]["geometry.geo"]]
        and next(iter(inputs["gmsh"])) in argv["gmsh"]
        and argument("gmsh", "-format") == "msh22"
        and argument("gmsh", "-order") == "1"
        and argument("gmsh", "-o") == "out.msh",
        "Expected the screened oxide slab and its exact reference",
        "unsupported_model",
    )
    _count(info["case"], "materials", 1)
    _count(info["case"], "charges", 0)
    require(
        info["case"]["case"] == "planar_layers"
        and _number(info["case"], "default_exclusion_radius") == 0
        and _number(info["case"], "boundary_error_bound") == 0,
        "Unexpected case or exclusion settings",
    )
    assembly = parse(store.blob(source("problem", "--config")))
    require(
        canonical(assembly) == canonical({"degree": degree, "threads": 1}),
        f"Expected the P{degree} assembly configuration",
    )
    solver = _native(store.blob(source("solver", "--config")))
    _count(solver, "maxiter", 2000)
    require(
        solver.keys() == {"method", "rtol", "maxiter"}
        and solver["method"] == "direct"
        and _number(solver, "rtol") == _RTOL,
        "Expected the direct solver configuration",
    )
    _count(info["solver"], "iterations", 1)
    require(_number(info["solver"], "residual") <= _RTOL, "Reported residual exceeds tolerance")
    meta = parse(store.blob(outputs["solver"]["solver-meta.json"]))
    _count(meta, "threads", 1)
    _count(meta, "ranks", 1)

    limit = argument("assess", "--limit-ppm")
    require(limit.isascii() and limit.isdecimal(), "Invalid assessment limit")
    metrics = parse(store.blob(outputs["assess"]["metrics.json"]))
    gmsh = store.blob(outputs["gmsh"]["out.msh"])
    blobs = {k: outputs[k]["out.h5"] for k in _H5}
    return info, metrics, int(limit), gmsh, blobs, blobs["mesh"]


_HDF5_SIGNATURE = b"\x89HDF\r\n\x1a\n"


class _Prefix:
    """Keep only the signature while copy_blob checks the entire digest."""

    def __init__(self):
        self.data = b""

    def write(self, chunk):
        self.data += chunk[: len(_HDF5_SIGNATURE) - len(self.data)]
        return len(chunk)


def _signatures(store, blobs):
    for name, key in blobs.items():
        prefix = _Prefix()
        store.copy_blob(key, prefix)
        require(prefix.data == _HDF5_SIGNATURE, f"Invalid HDF5 signature at {name}")


@contextmanager
def _verified_hdf5(h5py, store, name, key):
    """Expose one private, digest-checked file at a time to the native reader."""
    with TemporaryFile() as staged:
        size = store.copy_blob(key, staged)
        staged.seek(0)
        require(
            staged.read(len(_HDF5_SIGNATURE)) == _HDF5_SIGNATURE,
            f"Invalid HDF5 signature at {name}",
        )
        staged.seek(0)
        with h5py.File(staged, "r") as root:
            yield root, size


@dataclass
class _Grid:
    nodes: list
    tets: list
    faces: list
    labels: list
    dofs: list
    size: int
    fixed: dict


def _grid(data, degree):
    """Read the trial's linear, ASCII MSH 2.2 subset before trusting any reported counts."""
    lines = data.decode("ascii").splitlines()
    require(lines[:3] == ["$MeshFormat", "2.2 0 8", "$EndMeshFormat"], "Expected ASCII MSH 2.2")
    first = lines.index("$Nodes")
    require(
        lines[3:5] == ["$PhysicalNames", "4"]
        and set(lines[5:9]) == {'2 2 "0V"', '2 3 "1V"', '2 4 "D0"', '3 1 "oxide"'}
        and lines[9:first] == ["$EndPhysicalNames"],
        "Unexpected slab boundary or material names",
    )
    end = lines.index("$EndNodes")
    require(
        end == first + 2 + int(lines[first + 1])
        and lines[end + 1] == "$Elements"
        and lines[-1] == "$EndElements"
        and len(lines) == end + 4 + int(lines[end + 2]),
        "Inconsistent Gmsh counts",
    )
    nodes, tets, faces, labels = [], [], [], []
    for index, line in enumerate(lines[first + 2 : end], 1):
        key, x, y, z = line.split()
        point = float(x), float(y), float(z)
        require(
            int(key) == index and all(0 <= v <= b for v, b in zip(point, (_LENGTH, 2, 2))),
            "Invalid slab vertex",
        )
        nodes.append(point)
    for index, line in enumerate(lines[end + 3 : -1], 1):
        key, kind, ntags, label, _, *vertices = map(int, line.split())
        cell = tuple(i - 1 for i in vertices)
        require(
            key == index
            and ntags == 2
            and len(set(cell)) == len(cell)
            and all(0 <= i < len(nodes) for i in cell),
            "Invalid Gmsh connectivity",
        )
        if kind == 4 and label == 1 and len(cell) == 4:
            tets.append(cell)
        else:
            require(kind == 2 and label in (2, 3, 4) and len(cell) == 3, "Unexpected Gmsh element")
            faces.append(cell)
            labels.append(label - 2)
    require(
        tets and set(labels) == {0, 1, 2} and len({i for t in tets for i in t}) == len(nodes),
        "Incomplete slab mesh",
    )
    # P2 numbers one midpoint per unique edge, in lexicographic endpoint order.
    edges = {}
    dofs = tets
    if degree == 2:
        pairs = {pair for t in tets for pair in combinations(sorted(t), 2)}
        edges = {pair: j for j, pair in enumerate(sorted(pairs), len(nodes))}
        dofs = [t + tuple(edges[tuple(sorted((t[i], t[j])))] for i, j in _EDGES) for t in tets]
    fixed = {i: x / _LENGTH for i, (x, _, _) in enumerate(nodes) if x in (0, _LENGTH)}
    for (i, j), k in edges.items():
        if i in fixed and j in fixed and fixed[i] == fixed[j]:
            fixed[k] = fixed[i]
    return _Grid(nodes, tets, faces, labels, dofs, len(nodes) + len(edges), fixed)


def _nonzeros(grid):
    # Each free local basis function couples to all free ones on its tetrahedron.
    neighbours = [set() for _ in range(grid.size)]
    for cell in grid.dofs:
        active = [i for i in cell if i not in grid.fixed]
        for i in active:
            neighbours[i].update(active)
    return sum(map(len, neighbours))


def _neighbours(grid):
    """Reconstruct adjacency from shared faces, including the exterior sentinel."""
    outside = 2**32 - 1
    neighbours = [[outside] * 4 for _ in grid.tets]
    owners = {}
    for idx, tet in enumerate(grid.tets):
        for side in range(4):
            face = tuple(sorted(tet[:side] + tet[side + 1 :]))
            if face not in owners:
                owners[face] = (idx, side)
                continue
            other, slot = owners[face]
            require(neighbours[other][slot] == outside, "More than two tetrahedra on a face")
            neighbours[other][slot] = idx
            neighbours[idx][side] = other
    exterior = {face for face, (i, j) in owners.items() if neighbours[i][j] == outside}
    require(
        len(grid.faces) == len(exterior)
        and {tuple(sorted(face)) for face in grid.faces} == exterior,
        "Inconsistent exterior faces",
    )
    return neighbours


def _measurements(info, metrics, grid, degree, limit):
    from .poisson import ceil_ppb

    stats, diff = info["stats"], info["diff"]
    _count(stats, "n_nodes", len(grid.nodes))
    _count(stats, "n_elements", len(grid.tets))
    _count(info["solution"], "n_nodes", grid.size)
    _count(info["problem"], "n_dirichlet", len(grid.fixed))
    free = grid.size - len(grid.fixed)
    require(free > 0, "Empty linear system")
    _count(info["problem"], "nnz", _nonzeros(grid))
    require(diff["error_target"] == "exact", "Expected exact reference normalization")
    for key in ("excluded_elements", "metal_elements", "skipped_points"):
        _count(diff, key, 0)
    for key in ("exclusion_radius", "metal_potential_error"):
        require(_number(diff, key) == 0, f"Unexpected {key}")
    volume = _number(stats, "volume_total")
    require(
        math.isclose(volume, 16, rel_tol=_RTOL)
        and math.isclose(_number(diff, "measured_volume"), volume, rel_tol=_RTOL),
        "Expected the full slab volume",
    )
    ratios = {}
    for norm in _NORMS:
        numerator = _number(diff, norm + "_error")
        denominator = _number(diff, norm + "_exact")
        require(denominator > 0, f"Nonpositive reference for {norm}")
        ratio = numerator / denominator
        require(math.isfinite(ratio), f"Invalid ratio for {norm}")
        ratios[norm + "_rel"] = repr(ratio)

    # These identities hold at each quadrature point, even when quadrature
    # does not integrate sinh exactly. H1 denotes the gradient seminorm.
    for suffix in ("error", "exact"):
        energy = math.sqrt(_EPS) * math.hypot(diff["h1_" + suffix], diff["l2_" + suffix] / _SCREEN)
        require(
            math.isclose(diff["energy_" + suffix], energy, rel_tol=_RTOL),
            f"Inconsistent energy_{suffix} normalization",
        )
    offset = math.sqrt(volume) / (_SCREEN * math.sinh(_LENGTH / _SCREEN))
    require(
        math.isclose(
            diff["h1_exact"], math.hypot(diff["l2_exact"] / _SCREEN, offset), rel_tol=_RTOL
        ),
        "Inconsistent screened-slab reference norms",
    )
    _number(diff, "max_error")
    for norm in _NORMS:
        # A global RMS cannot exceed the largest local RMS. A zero total
        # requires every local contribution on this fully measured mesh to vanish.
        local = [_number(diff, f"{norm}_local_{q}_error") for q in ("p50", "p95", "max")]
        rms = diff[norm + "_error"] / math.sqrt(volume)
        require(
            local[0] <= local[1] <= local[2]
            and rms <= local[2] * (1 + _RTOL)
            and (rms == 0) == (local[2] == 0),
            f"Inconsistent {norm} local errors",
        )
    ceiling = ceil_ppb(ratios["l2_rel"])
    passed = ceiling <= limit * 1000
    require(
        passed == (float(ratios["l2_rel"]) <= limit / 1_000_000),
        "Decimal and binary64 threshold decisions disagree",
        "threshold_rounding",
    )
    expected = {
        "degree": degree,
        "n_nodes": len(grid.nodes),
        "n_elements": len(grid.tets),
        **ratios,
        "limit_ppm": limit,
        "passes": int(passed),
    }
    require(isinstance(metrics, dict) and metrics.keys() == expected.keys(), "Wrong metric fields")
    for key, value in expected.items():
        require(
            type(metrics[key]) is type(value) and metrics[key] == value,
            f"Reported {key} differs from P{degree} evidence (expected {value})",
            "metric_mismatch",
        )
    return {**expected, "l2_rel_ceil_ppb": ceiling, "n_dofs": grid.size, "n_free": free}


def _arrays(h5py, np, store, blobs, grid, info, row):
    """Only dereference the hard-linked, unfiltered numeric arrays of the trial schema."""
    n, m, b = len(grid.nodes), len(grid.tets), len(grid.faces)
    f, k = row["n_free"], len(grid.fixed)
    nz = info["problem"]["nnz"]
    # Each shape comes from Gmsh or a count bounded by its connectivity.
    fields = {
        "mesh": {
            "nodes": ("f8", n, 3),
            "elements/node": ("u4", m, 4),
            "elements/material": ("u2", m),
            "neighbours": ("u4", m, 4),
            "boundary_elements/node": ("u4", b, 3),
            "boundary_elements/boundary_condition": ("u2", b),
            "boundary_conditions/type": ("u1", 3),
            "boundary_conditions/value": ("f8", 3),
            "boundary_conditions/alpha": ("f8", 3),
            "boundary_conditions/has_alpha": ("u1", 3),
            "charges/value": ("i4", 0),
            "charges/position": ("f8", 0, 3),
            "tagged_faces/node": ("u4", 0, 3),
            "tagged_faces/tag": ("u1", 0),
            "materials/eps_r": ("f8", 1),
            "materials/screening_length": ("f8", 1),
            "materials/is_metal": ("u1", 1),
            "materials/has_voltage": ("u1", 1),
            "materials/voltage": ("f8", 1),
            "materials/name_bytes": ("u1", 5),
            "materials/name_offsets": ("u8", 2),
        },
        "stats": {key: ("f8", m) for key in ("diameter", "volume", "mean_ratio")},
        "problem": {
            "A/outer_index": ("i4", f + 1),
            "A/inner_index": ("i4", nz),
            "A/values": ("f8", nz),
            "row": ("u4", grid.size),
            "known/node": ("u4", k),
            "known/value": ("f8", k),
            "f": ("f8", f),
        },
        "solver": {"x": ("f8", f)},
        "solution": {"u": ("f8", grid.size)},
        "diff": {
            "node_error": ("f8", n),
            "element_kind": ("u1", m),
            "element_measured_volume": ("f8", m),
            **{
                f"element_{norm}{suffix}_squared": ("f8", m)
                for norm in _NORMS
                for suffix in ("", "_exact")
            },
        },
    }

    def attribute(obj, name, value, dtype="u4"):
        attr = obj.attrs.get_id(name)
        require(
            attr.shape == ()
            and attr.dtype == np.dtype(dtype)
            and (attr.dtype.kind == "S" or not attr.dtype.metadata)
            and obj.attrs[name] == value,
            f"Unexpected HDF5 attribute {obj.name}/{name}",
        )

    arrays = {}
    for name, schema in _H5.items():
        with _verified_hdf5(h5py, store, name, blobs[name]) as (root, size):
            attribute(root, "schema", schema.encode(), f"S{len(schema)}")
            attribute(root, "schema_version", 3 if name == "solution" else 1)
            if name in ("solution", "problem") and (row["degree"] == 2 or "degree" in root.attrs):
                attribute(root, "degree", row["degree"])
            if name == "mesh":
                attribute(root, "screened", 1)
            if name == "solver":
                attribute(root, "converged", 1)
            if name == "diff":
                attribute(root, "exclusion_radius", 0, "f8")

            groups = {"": root}
            for path, (dtype, *shape) in fields[name].items():
                parent, _, key = path.rpartition("/")
                if parent not in groups:
                    require(isinstance(root.get(parent, getlink=True), h5py.HardLink), parent)
                    groups[parent] = root[parent]
                    require(isinstance(groups[parent], h5py.Group), f"Invalid group {parent}")
                group = groups[parent]
                require(isinstance(group.get(key, getlink=True), h5py.HardLink), f"Unsafe {path}")
                ds = group[key]
                require(
                    isinstance(ds, h5py.Dataset)
                    and ds.shape == tuple(shape)
                    and ds.dtype == np.dtype(dtype)
                    and not ds.dtype.metadata
                    and ds.chunks is None
                    and not ds.is_virtual
                    and not ds.external
                    and ds.id.get_create_plist().get_nfilters() == 0
                    and ds.nbytes <= size,
                    f"Invalid HDF5 dataset {name}/{path}",
                )
                values = ds[...]
                require(np.isfinite(values).all(), f"Nonfinite {name}/{path}")
                arrays[path] = values
            # Reject extra sources, including auxiliary analytical solution fields.
            require(
                sum(map(len, groups.values())) == len(fields[name]) + len(groups) - 1,
                f"Unexpected HDF5 contents at {name}",
            )
            if name == "problem":
                attribute(groups["A"], "rows", f, "u8")
                attribute(groups["A"], "cols", f, "u8")
                attribute(groups["A"], "storage_order", b"col_major", "S9")
    return arrays


def _close(np, actual, expected, label, *, atol=0, rtol=_RTOL):
    require(
        np.allclose(actual, expected, rtol=rtol, atol=atol),
        f"Inconsistent {label}",
        "numerical_mismatch",
    )


def _geometry(np, a, grid, stats):
    for key, expected in {
        "nodes": grid.nodes,
        "elements/node": grid.tets,
        "boundary_elements/node": grid.faces,
        "boundary_elements/boundary_condition": grid.labels,
        "boundary_conditions/type": [0, 0, 1],
        "boundary_conditions/value": [0, 1, 0],
        "materials/eps_r": [_EPS],
        "materials/screening_length": [_SCREEN],
        "materials/name_bytes": list(b"oxide"),
        "materials/name_offsets": [0, 5],
    }.items():
        require(np.array_equal(a[key], expected), f"Inconsistent mesh field {key}")
    for key in (
        "elements/material",
        "materials/is_metal",
        "materials/has_voltage",
        "materials/voltage",
        "boundary_conditions/alpha",
        "boundary_conditions/has_alpha",
        "element_kind",
    ):
        require(not a[key].any(), f"Unexpected nonzero {key}")
    require(np.array_equal(a["neighbours"], _neighbours(grid)), "Inconsistent mesh neighbours")
    for face, label in zip(grid.faces, grid.labels, strict=True):
        planes = [(0, label * _LENGTH)] if label < 2 else [(i, v) for i in (1, 2) for v in (0, 2)]
        require(
            any(all(grid.nodes[j][axis] == value for j in face) for axis, value in planes),
            "Inconsistent boundary condition",
        )

    points = a["nodes"][a["elements/node"]]
    basis = points[:, 1:] - points[:, :1]
    volume = np.linalg.det(basis) / 6
    require((volume > 0).all(), "Nonpositive tetrahedron volume")
    i, j = np.array(_EDGES).T
    lengths = np.linalg.norm(points[:, i] - points[:, j], axis=2)
    diameter = lengths.max(axis=1)
    quality = 12 * (3 * volume) ** (2 / 3) / (lengths**2).sum(axis=1)
    for key, values in (
        ("volume", volume),
        ("element_measured_volume", volume),
        ("diameter", diameter),
        ("mean_ratio", quality),
    ):
        _close(np, a[key], values, key)
    for key, value in {
        "volume_min": volume.min(),
        "volume_max": volume.max(),
        "volume_total": math.fsum(volume),
        "h_min": diameter.min(),
        "h_max": diameter.max(),
        "mean_ratio_min": quality.min(),
        "mean_ratio_p05": np.percentile(quality, 5),
        "mean_ratio_median": np.median(quality),
        "mean_ratio_mean": quality.mean(),
    }.items():
        _close(np, _number(stats, key), value, key)
    gradients = np.linalg.inv(basis).transpose(0, 2, 1)
    gradients = np.concatenate([-gradients.sum(axis=1, keepdims=True), gradients], axis=1)
    return points[:, :, 0], gradients, volume


def _rule(degree):
    """Normalized symmetric tetrahedron rules, fitted to degree 5 and 6 simplex moments."""

    def orbit(a):
        return a, a, a, 1 - 3 * a

    if degree == 1:
        a = 0.04550370412564965
        orbits = (
            (orbit(0.3108859192633006), 0.11268792571801585),
            (orbit(0.09273525031089122), 0.07349304311636196),
            ((a, a, 0.5 - a, 0.5 - a), 0.042546020777081466),
        )
    else:
        a, b = 0.06366100187501753, 0.2696723314583158
        orbits = (
            (orbit(0.3223378901422755), 0.055357181543654724),
            (orbit(0.04067395853461135), 0.010077211055320643),
            (orbit(0.21460287125915203), 0.039922750258167494),
            ((a, a, b, 1 - 2 * a - b), 0.048214285714285716),
        )
    return [(p, w) for seed, w in orbits for p in sorted(set(permutations(seed)))]


def _basis(np, grid, degree):
    """Lagrange values and derivatives with respect to the four barycentric coordinates."""
    points, weights = map(np.array, zip(*_rule(degree)))
    dofs = np.array(grid.dofs)
    phi = points
    grad = np.broadcast_to(np.eye(4), (len(points), 4, 4))
    if degree == 2:
        i, j = np.array(_EDGES).T
        phi = np.column_stack((points * (2 * points - 1), 4 * points[:, i] * points[:, j]))
        grad = np.concatenate(
            (
                (4 * points - 1)[:, :, None] * grad,
                4 * (points[:, i, None] * grad[:, j] + points[:, j, None] * grad[:, i]),
            ),
            axis=1,
        )
    return points, weights, dofs, phi, grad


def _system(np, a, grid, volume, gradients, basis, reported):
    _, weights, dofs, phi, grad = basis
    row, known = a["row"].astype(np.int64), a["known/node"]
    u, x, f = a["u"], a["x"], a["f"]
    n = len(x)
    free = row != 2**32 - 1
    require(
        np.array_equal(np.sort(known), sorted(grid.fixed))
        and np.array_equal(np.flatnonzero(~free), np.sort(known))
        and np.array_equal(a["known/value"], [grid.fixed[k] for k in known])
        and np.array_equal(np.sort(row[free]), np.arange(n))
        and np.array_equal(u[known], a["known/value"])
        and np.array_equal(u[free], x[row[free]]),
        "Solution differs from constrained or solved degrees of freedom",
    )
    # Integrate the local bilinear form. No global dense matrix or linear solve.
    mass = phi.T @ (weights[:, None] * phi)
    gram = np.einsum("qia,qjb,q->abij", grad, grad, weights, optimize=True)
    stiffness = np.einsum(
        "tab,abij->tij", gradients @ gradients.transpose(0, 2, 1), gram, optimize=True
    )
    local = _EPS * volume[:, None, None] * (stiffness + mass / _SCREEN**2)
    indices = row[dofs]
    i, j = np.broadcast_arrays(indices[:, :, None], indices[:, None, :])
    active = (i < n) & (j < n)
    keys, inverse = np.unique(j[active] * n + i[active], return_inverse=True)
    values = np.bincount(inverse.ravel(), weights=local[active])
    cols, rows = np.divmod(keys, n)
    offsets = np.r_[0, np.cumsum(np.bincount(cols, minlength=n))]
    require(
        np.array_equal(a["A/outer_index"], offsets) and np.array_equal(a["A/inner_index"], rows),
        "Wrong CSC sparsity or indices",
    )
    _close(np, a["A/values"], values, "assembled matrix", atol=_RTOL)

    # With no volume charge or lateral flux, only eliminated end values load f.
    load = -np.einsum("tij,tj->ti", local, np.where(free, 0, u)[dofs])
    rhs = np.bincount(indices[indices < n], weights=load[indices < n], minlength=n)
    _close(np, f, rhs, "assembled right-hand side", atol=_RTOL)
    product = np.bincount(rows, weights=a["A/values"] * x[cols], minlength=n)
    norm = np.linalg.norm(f)
    require(norm > 0, "Degenerate right-hand side")
    residual = float(np.linalg.norm(product - f) / norm)
    require(
        residual <= _RTOL and abs(residual - reported) <= 1e-14,
        "Relative linear-system residual disagrees with solve",
        "numerical_mismatch",
    )
    return repr(residual)


def _exact_ceiling(errors, references):
    """Ceil 10^9 sqrt(N/D) using the exact sums of the stored binary64 squares."""
    n = sum(map(Fraction.from_float, errors.tolist()))
    d = sum(map(Fraction.from_float, references.tolist()))
    require(d > 0, "Missing reference contribution")
    scaled = n * 10**18 / d
    lower = math.isqrt(scaled.numerator // scaled.denominator)
    return lower + int(lower * lower < scaled)


def _contributions(np, a, diff, row, x, gradients, volume, basis):
    points, weights, dofs, phi, grad = basis
    scale = math.sinh(_LENGTH / _SCREEN)
    nodes = a["nodes"][:, 0]
    error = a["u"][: len(nodes)] - np.sinh(nodes / _SCREEN) / scale
    _close(np, a["node_error"], error, "vertex errors", atol=1e-14)
    _close(np, _number(diff, "max_error"), abs(a["node_error"]).max(), "maximum error")

    # The exact potential depends only on x. Compare both values and gradients
    # at each quadrature point before summing within individual tetrahedra.
    arg = (x @ points.T) / _SCREEN
    exact = np.sinh(arg) / scale
    derivative = np.cosh(arg) / (scale * _SCREEN)
    local = a["u"][dofs]
    value_error = local @ phi.T - exact
    grad_error = np.einsum("ti,qij,tjk->tqk", local, grad, gradients, optimize=True)
    grad_error[:, :, 0] -= derivative
    for kind, l2, h1 in (
        ("exact", exact**2, derivative**2),
        ("error", value_error**2, (grad_error**2).sum(axis=2)),
    ):
        for norm, integrand in (
            ("l2", l2),
            ("h1", h1),
            ("energy", _EPS * (h1 + l2 / _SCREEN**2)),
        ):
            key = norm + "_" + kind
            name = "element_" + (key if kind == "exact" else norm) + "_squared"
            values = a[name]
            require((values >= 0).all(), f"Negative {name}")
            _close(np, math.sqrt(math.fsum(values)), diff[key], key)
            expected = (integrand @ weights) * volume
            if kind == "exact":
                _close(np, values, expected, name)
            else:
                floor = 1e-20 * a[f"element_{norm}_exact_squared"]
                _close(np, values, expected, name, rtol=1e-8, atol=floor)
                density = np.sqrt(values / a["element_measured_volume"])
                order = np.argsort(density)
                cumulative = np.cumsum(a["element_measured_volume"][order])
                for label, p in (("p50", 0.5), ("p95", 0.95), ("max", 1.0)):
                    field = f"{norm}_local_{label}_error"
                    idx = np.searchsorted(cumulative, p * cumulative[-1])
                    _close(np, _number(diff, field), density[order[idx]], field)

    ceiling = _exact_ceiling(a["element_l2_squared"], a["element_l2_exact_squared"])
    require(
        ceiling == row["l2_rel_ceil_ppb"] and (ceiling <= row["limit_ppm"] * 1000) == row["passes"],
        "Exact HDF5 contribution ceiling or threshold disagrees with decimal measurement",
        "threshold_rounding",
    )
    return ceiling


def _deep(store, blobs, grid, info, row):
    try:
        import h5py
        import numpy as np
    except ImportError as exc:
        raise Error(
            "missing_dependency", "Deep verification requires trusted h5py and NumPy"
        ) from exc

    with np.errstate(over="raise", invalid="raise", divide="raise"):
        arrays = _arrays(h5py, np, store, blobs, grid, info, row)
        x, gradients, volume = _geometry(np, arrays, grid, info["stats"])
        basis = _basis(np, grid, row["degree"])
        residual = _system(np, arrays, grid, volume, gradients, basis, info["solver"]["residual"])
        ceiling = _contributions(np, arrays, info["diff"], row, x, gradients, volume, basis)
    return {
        "relative_residual": residual,
        "element_l2_rel_ceil_ppb": ceiling,
        "quadrature_points": len(basis[0]),
        "libraries": {
            "h5py": h5py.__version__,
            "numpy": np.__version__,
            "hdf5": h5py.version.hdf5_version,
        },
    }


def check(store, report, degree, *, hdf5=False, branch=""):
    """Check one branch of a dispatch.inspect_run report against a Store or View.

    A consistent failed accuracy gate returns passes=0. Only an inconsistent
    or unavailable measurement raises store.Error. A branch such as "m0_"
    prefixes every node except the shared case definition. The store is never modified.
    """
    require(type(degree) is int and degree in (1, 2), "Select degree 1 or 2")
    require(type(hdf5) is bool, "Expected a Boolean hdf5 flag")
    try:
        info, metrics, limit, gmsh, blobs, mesh = _read(store, report, degree, branch)
        if not hdf5:
            _signatures(store, blobs)
        grid = _grid(gmsh, degree)
        row = _measurements(info, metrics, grid, degree, limit)
        return {
            "rule": "screened-slab/v1",
            "checked": "json+gmsh+hdf5+model" if hdf5 else "json+gmsh",
            "case_id": mesh,
            "manager_run": report["id"],
            **row,
            **(_deep(store, blobs, grid, info, row) if hdf5 else {}),
        }
    except Error:
        raise
    except _MALFORMED as exc:
        raise Error("invalid_evidence", f"Malformed P{degree} evidence: {exc}") from exc


def main(argv=None):
    """Check the supplied saved P2 measurement table and all five producer graphs."""
    from . import dispatch, tables

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default=".", help="Project containing .praxic")
    parser.add_argument("table", help="Pinned poisson-p2-v1 measurement table ID")
    args = parser.parse_args(argv)
    store = Store(args.root)
    try:
        table = typed(store, args.table, "measurement_table")
        require(table.get("projection") == "poisson-p2-v1", "Expected a saved Poisson P2 table")
        rows = tables.read(store, args.table)["metrics"]
        checks = []
        for row in rows:
            run = row["manager_run"]
            try:
                checks.append(check(store, dispatch.inspect_run(store, run), 2, hdf5=True))
            except Error as exc:
                raise Error(exc.code, f"{exc} (run {run})") from exc
        result = {
            "table": args.table,
            "trust": "Saved discrete slab consistency only. No provenance or continuous error bound.",
            "checks": checks,
        }
        print(canonical(result).decode())
    except Error as exc:
        print(f"{exc.code}: {exc}", file=sys.stderr)
        return 1
    except _MALFORMED as exc:
        print(f"Malformed table evidence: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
