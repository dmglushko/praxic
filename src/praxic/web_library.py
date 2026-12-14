"""Review and explicitly compile a single trusted Eigen header into a v1 module."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import tempfile
from pathlib import Path

from .modules import _NAME_RE, _publish, load_module
from .web_modules import _inside, _kill

_TIMEOUT = 60
_HEADERS = (Path("/usr/include/eigen3/Eigen/Dense"), Path("/usr/include/nlohmann/json.hpp"))
_ADAPTER = r'''#include "library.hpp"
#include <Eigen/Dense>
#include <nlohmann/json.hpp>
#include <fstream>
#include <iostream>
#include <type_traits>

using Solver = Eigen::VectorXd(const Eigen::MatrixXd&, const Eigen::VectorXd&);
static_assert(std::is_same_v<decltype(::@function@), Solver>, "Unsupported solver signature");

int main(int argc, char** argv) try {
    using json = nlohmann::json;
    std::string input, output;
    if (argc != 5) throw std::invalid_argument("Expected --system PATH --solution PATH");
    for (int i = 1; i < argc; i += 2) {
        const std::string flag(argv[i]);
        if (flag == "--system") input = argv[i+1];
        if (flag == "--solution") output = argv[i+1];
    }
    if (input.empty() || output.empty()) throw std::invalid_argument("Missing file path");
    std::ifstream stream(input);
    const auto system = json::parse(stream);
    const auto& rows = system.at("A");
    const auto& rhs = system.at("b");
    const auto n = rows.size();
    if (!rows.is_array() || !n || !rhs.is_array() || rhs.size() != n)
        throw std::invalid_argument("Expected a nonempty square A and matching b");
    for (const auto& row : rows)
        if (!row.is_array() || row.size() != n) throw std::invalid_argument("A must be square");
    auto number = [](const json& value) {
        if (!value.is_number()) throw std::invalid_argument("Expected numeric entries");
        return value.get<double>();
    };
    Eigen::MatrixXd A(n, n);
    Eigen::VectorXd b(n);
    for (size_t i = 0; i < n; ++i) {
        b(i) = number(rhs[i]);
        for (size_t j = 0; j < n; ++j) A(i,j) = number(rows[i][j]);
    }
    const auto x = ::@function@(A, b);
    if (x.size() != b.size() || !x.allFinite())
        throw std::runtime_error("Expected one finite solution value per row");
    std::ofstream out;
    out.exceptions(std::ios::failbit | std::ios::badbit);
    out.open(output);
    out << json(std::vector<double>(x.data(), x.data()+n)) << '\n';
    out.close();
} catch (const std::exception& e) {
    std::cerr << e.what() << '\n';
    return 1;
}
'''


def _review(project, body):
    header = _inside(project, body.get("header"), what="C++ header")
    if header.suffix not in {".hpp", ".h", ".hh", ".hxx"} or not header.is_file():
        raise ValueError("Choose a single project header (.hpp, .h, .hh or .hxx)")
    with header.open("rb") as stream:
        raw = stream.read((2 << 20) + 1)
    if len(raw) > 2 << 20 or b"\0" in raw:
        raise ValueError("Choose a UTF-8 header up to 2 MiB")
    source = raw.decode("utf-8")
    function = body.get("function")
    if not isinstance(function, str) or not re.fullmatch(r"[a-zA-Z_]\w*(?:::[a-zA-Z_]\w*)*", function, re.ASCII):
        raise ValueError("Enter a function name such as solve or mylib::solve")
    name = body.get("name")
    if not isinstance(name, str) or not _NAME_RE.fullmatch(name):
        raise ValueError("Use 1–64 lowercase letters, digits, dots, underscores or hyphens. Start with a letter or digit.")
    path = f"modules/{name}"
    target = _inside(project, path, what="module folder")
    if os.path.lexists(target):
        raise ValueError(f"{path} already exists. Choose another module name.")
    compiler = shutil.which("g++")
    if not compiler or not all(p.is_file() for p in _HEADERS):
        raise ValueError("Install g++ with C++17, Eigen 3 and nlohmann/json development headers under /usr/include.")
    command = [os.path.abspath(compiler), "-std=c++17", "-isystem", "/usr/include/eigen3",
               "-MMD", "-MF", "sources.d", "-fmax-errors=3", "adapter.cpp", "-o", "solver"]
    manifest = {
        "praxic_module": 1, "name": name, "version": "1.0.0", "x-operation": "solve",
        "runtime": "executable", "entry": "solver", "code": ["library.hpp", "adapter.cpp"],
        "description": f"Call {function} to solve a dense linear system.",
        "inputs": {"system": {"type": "json", "description": "JSON object with square matrix A and vector b."}},
        "outputs": {"solution": {"type": "json", "ext": ".json", "description": "JSON vector."}},
    }
    review = {"path": path, "name": name, "header": body["header"], "source": source,
              "adapter": _ADAPTER.replace("@function@", function), "manifest": manifest,
              "command": shlex.join(command), "timeout": _TIMEOUT}
    review["sha"] = hashlib.sha256(json.dumps([str(project.root), review]).encode()).hexdigest()
    return review, command, target


def _compile(folder, command):
    proc = subprocess.Popen(command, cwd=folder, start_new_session=True,
                            env={"PATH": os.defpath, "LC_ALL": "C"},
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    try:
        _, errors = proc.communicate(timeout=_TIMEOUT)
    except subprocess.TimeoutExpired:
        _kill(proc)
        proc.communicate()
        raise ValueError(f"Compilation stopped after {_TIMEOUT} seconds") from None
    except BaseException:
        _kill(proc)
        proc.wait()
        raise
    if proc.returncode:
        raise ValueError("Compilation failed. Check the signature and includes.\n" +
                         errors[:3000].decode(errors="replace"))
    deps = folder / "sources.d"
    if deps.read_text().split() != ["solver:", "adapter.cpp", "library.hpp"]:
        raise ValueError("Use one self-contained header without additional source dependencies.")
    deps.unlink()


def request(project, action, body):
    if not isinstance(body, dict):
        raise ValueError("Expected an object")
    if action == "library-review":
        return _review(project, body)[0]
    if action != "library-compile" or body.get("trusted") is not True:
        raise ValueError("Review and explicitly trust this source before compiling")
    if not project.lock.acquire(blocking=False):
        raise ValueError("Another project action is in progress")
    try:
        review, command, target = _review(project, body)
        if body.get("sha") != review["sha"]:
            raise ValueError("The build inputs changed. Review again before compiling.")
        target.parent.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
            folder = Path(tmp)
            (folder / "library.hpp").write_bytes(review["source"].encode())
            (folder / "adapter.cpp").write_text(review["adapter"], encoding="utf-8")
            _compile(folder, command)
            (folder / "module.json").write_text(json.dumps(review["manifest"], indent=2) + "\n")
            load_module(folder)
            if _inside(project, review["path"]) != target:
                raise ValueError("Module folder changed during compilation")
            _publish(folder, target)
        return {"name": review["name"], "path": review["path"]}
    finally:
        project.lock.release()
