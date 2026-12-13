"""Stage definitions and thin wrappers around command-line programs."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import threading
from collections import OrderedDict
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .cache import Artifact, Cache, CacheLease, CacheMode, _validate_ext, file_signature, normalize_cache_mode
from .hashing import blake3_json

_LDD_LINE_RE = re.compile(r"^\s*(\S+)\s+=>\s+(\S+)\s+\(0x[0-9a-fA-F]+\)\s*$")
_NEEDED_RE = re.compile(r"\(NEEDED\)\s+Shared library:\s+\[([^\]]+)\]")

# OS base libraries (glibc and the dynamic linker) live on each node's local OS image and can
# differ by patch level between login and compute nodes. Skip them by default while
# still tracking module/compiler libraries (HDF5, libstdc++, libgcc_s, libgmsh, ...).
_OS_BASE_LIB_PREFIXES = (
    "libc.so",
    "libm.so",
    "libmvec.so",
    "libpthread.so",
    "librt.so",
    "libdl.so",
    "libresolv.so",
    "libutil.so",
    "libnsl.so",
    "libanl.so",
    "libcrypt.so",
    "ld-linux",
    "linux-vdso.so",
)


def _is_os_base_lib(soname: str) -> bool:
    return any(soname.startswith(prefix) for prefix in _OS_BASE_LIB_PREFIXES)


# `ldd`/`readelf` time limit per attempt. Each scan gets one retry; a scan that still times out
# (or is killed) raises instead of returning `()`, which would silently hash the stage without
# its shared libraries and give it a different code hash on this node than on the others.
_LDD_TIMEOUT_S = 60.0
_LDD_ATTEMPTS = 2
# Output of an `ldd` that ran fine on a file with nothing to track (static binary, script, text).
_LDD_NOTHING_TO_TRACK = ("not a dynamic executable", "statically linked", "not a valid dynamic program")
_DEPS_CACHE_SIZE = 256

_DepsKey = tuple[str, tuple[str, int, int, int, int]]
_Deps = tuple[tuple[str, str], ...]


class _DepsScan:
    """One in-flight scan of a binary that other threads wait for (single flight)."""

    def __init__(self) -> None:
        self.done = threading.Event()
        self.result: _Deps | None = None
        self.error: BaseException | None = None


_deps_lock = threading.Lock()
_deps_cache: OrderedDict[_DepsKey, _Deps] = OrderedDict()  # only genuine results, LRU order
_deps_scans: dict[_DepsKey, _DepsScan] = {}


def _run_scan_tool(argv: list[str], what: str) -> subprocess.CompletedProcess[str]:
    """Run `ldd`/`readelf`, retrying once on a timeout, an OS error (e.g. fork under memory
    pressure) or a kill by a signal. Raises `RuntimeError` when every attempt failed that way."""
    failure = ""
    for _ in range(_LDD_ATTEMPTS):
        try:
            proc = subprocess.run(argv, capture_output=True, text=True, timeout=_LDD_TIMEOUT_S, check=False)
        except subprocess.TimeoutExpired:
            failure = f"timed out after {_LDD_TIMEOUT_S:g} s"
            continue
        except OSError as exc:
            failure = f"could not start: {exc}"
            continue
        if proc.returncode < 0:
            failure = f"was killed by signal {-proc.returncode}"
            continue
        return proc
    raise RuntimeError(
        f"{what} {failure} ({_LDD_ATTEMPTS} attempts); refusing to hash the stage without its shared "
        "libraries, which would give it a different code hash on this node than on the others. "
        "Try again when the node is less busy."
    )


def _scan_shared_library_deps(path: str) -> _Deps:
    ldd = shutil.which("ldd")
    if ldd is None:
        return ()  # Not Linux: nothing to track.
    proc = _run_scan_tool([ldd, path], f"ldd {path}")
    if proc.returncode != 0:
        output = (proc.stdout + proc.stderr).lower()
        if any(marker in output for marker in _LDD_NOTHING_TO_TRACK):
            return ()  # Static binary or interpreted script: nothing to track.
        raise RuntimeError(
            f"ldd {path} failed with exit code {proc.returncode}: {(proc.stderr or proc.stdout).strip()[:500]}"
        )
    resolved: dict[str, str] = {}
    for line in proc.stdout.splitlines():
        m = _LDD_LINE_RE.match(line)
        if m:
            resolved[m.group(1)] = m.group(2)

    needed: list[str] | None = None
    readelf = shutil.which("readelf")
    if readelf is not None:
        dyn = _run_scan_tool([readelf, "-d", path], f"readelf -d {path}")
        if dyn.returncode == 0:
            needed = _NEEDED_RE.findall(dyn.stdout)
    names = needed if needed is not None else sorted(resolved)
    return tuple((name, resolved[name]) for name in sorted(set(names)) if name in resolved)


def _shared_library_deps_for(path: str, signature: tuple[str, int, int, int, int]) -> _Deps:
    """`_scan_shared_library_deps(path)`, memoized per `(path, file signature)`.

    Thread-safe single flight: concurrent callers for the same binary (every branch thread of a
    worker hashing the same stage at startup) wait for one scan instead of each starting `ldd`.
    Only genuine results are memoized; a failed scan raises in the caller and in every thread
    that waited for it, and the next call scans again."""
    key = (path, signature)
    with _deps_lock:
        cached = _deps_cache.get(key)
        if cached is not None:
            _deps_cache.move_to_end(key)
            return cached
        scan = _deps_scans.get(key)
        leader = scan is None
        if scan is None:
            scan = _deps_scans[key] = _DepsScan()
    if not leader:
        scan.done.wait()
        if scan.error is not None:
            raise RuntimeError(f"shared library scan of {path} failed: {scan.error}") from scan.error
        assert scan.result is not None
        return scan.result
    try:
        result = _scan_shared_library_deps(path)
    except BaseException as exc:
        scan.error = exc
        raise
    else:
        scan.result = result
        with _deps_lock:
            _deps_cache[key] = result
            while len(_deps_cache) > _DEPS_CACHE_SIZE:
                _deps_cache.popitem(last=False)
        return result
    finally:
        with _deps_lock:
            _deps_scans.pop(key, None)
        scan.done.set()


def shared_library_deps(path: Path | str, *, include_os_libs: bool = False) -> list[tuple[str, Path]]:
    """Return `(soname, resolved_path)` for the shared libraries an ELF executable links directly.

    Uses `readelf -d` (direct `NEEDED` entries) resolved through `ldd`; falls back to every library
    `ldd` lists if `readelf` is unavailable. Skips OS base libraries (`libc`, `libm`, `ld-linux`,
    `libpthread`, ...) by default so nodes at different OS patch levels share a cache while
    module/compiler libraries (HDF5, `libstdc++`, `libgcc_s`) are still tracked; pass
    `include_os_libs=True` to include them. Returns `[]` for scripts, static binaries, or
    non-Linux hosts without `ldd`. Memoized per file signature, so rebuilding the binary re-scans it;
    concurrent calls share one scan. Raises `RuntimeError` if `ldd` or `readelf` keeps timing out
    (or is killed) instead of returning a partial list.
    """
    p = Path(path).resolve()
    deps = _shared_library_deps_for(str(p), file_signature(p))
    return [(name, Path(lib)) for name, lib in deps if include_os_libs or not _is_os_base_lib(name)]


def resolve_binary(name: str, build_dir: Path | str | None = None) -> Path:
    """Locate a compiled stage binary in `build_dir`, `PRAXIC_BUILD_DIR`, or `./build`."""
    p = Path(name)
    if p.is_file():
        return p.resolve()

    search_dirs: list[Path] = []
    if build_dir is not None:
        search_dirs.append(Path(build_dir))
    env_dir = os.environ.get("PRAXIC_BUILD_DIR")
    if env_dir:
        search_dirs.append(Path(env_dir))

    repo_root = Path.cwd()
    search_dirs.extend([repo_root / "build", repo_root / "build/Release", repo_root / "build/Debug"])

    for directory in search_dirs:
        candidate = directory / name
        if candidate.is_file():
            return candidate.resolve()

    found = shutil.which(name)
    if found:
        return Path(found).resolve()
    searched = ", ".join(str(d) for d in search_dirs)
    raise FileNotFoundError(
        f"Stage binary '{name}' not found. Pass a path or set PRAXIC_BUILD_DIR. "
        f"Searched: {searched}"
    )


@dataclass(frozen=True)
class StageCall:
    """Resolved paths and parameters passed to a Stage's `build_command` callback."""

    executable: Path | None
    inputs: dict[str, Artifact | list[Artifact]]
    outputs: dict[str, Path]
    info_path: Path
    settings: dict[str, Any]
    config_path: Path | None = None


@dataclass(frozen=True)
class _SettingFlags:
    flags: dict[str, str]
    trailing: int

    def pairs(self, settings: Mapping[str, Any]) -> list[tuple[str, str]]:
        args = []
        for name, flag in self.flags.items():
            value = settings.get(name)
            if value is not None:
                args.append((flag, str(value).lower() if isinstance(value, bool) else str(value)))
        return args

    def matches(self, settings: Mapping[str, Any], command: Any) -> bool:
        # Older keys could alias an enum and its underlying string. Read
        # only the settings block so a matching extra/input flag cannot
        # mask different arguments. Neither executable nor paths must match.
        expected = self.pairs(settings)
        if not expected:
            return True
        if not isinstance(command, list):
            return False
        end = len(command) - self.trailing
        start = end - 2 * len(expected)
        if start < 1:
            return False
        block = command[start:end]
        if not all(isinstance(arg, str) for arg in block):
            return False
        actual = list(zip(block[::2], block[1::2]))
        if len(set(self.flags.values())) != len(self.flags) or "" in self.flags.values():
            return actual == expected
        return sorted(actual) == sorted(expected)


@dataclass
class Stage:
    """Describes a cacheable pipeline stage backed by a CLI binary or script."""

    name: str
    build_command: Callable[[StageCall], list[str]]
    executable: Path | None = None
    output_specs: dict[str, str] = field(default_factory=lambda: {"out": ".bin"})
    code_files: list[Path] = field(default_factory=list)
    version: str | None = None
    ignore_binary_hash: bool = False
    default_cache: CacheMode | str | bool = CacheMode.USE
    uses_config_file: bool = False
    track_shared_libs: bool = True
    hash_executable: bool = True
    normalize_settings: bool = False
    _setting_flags: _SettingFlags | None = field(default=None, repr=False, compare=False, kw_only=True)

    def __post_init__(self) -> None:
        self.default_cache = normalize_cache_mode(self.default_cache)
        if not self.output_specs:
            raise ValueError(f"Stage {self.name!r} must declare at least one output")
        for ext in self.output_specs.values():
            _validate_ext(ext)

    resolve_binary = staticmethod(resolve_binary)

    def _lookup(self, cache: Cache, key: str, settings: Mapping[str, Any], *,
                lease: CacheLease | None = None, probe: bool = False) -> dict[str, Artifact] | None:
        hit = (cache.probe(key, expected_outputs=self.output_specs) if probe else
               cache.lookup(key, expected_outputs=self.output_specs, lease=lease))
        if hit and self._setting_flags:
            execution = next(iter(hit.values())).execution
            # A portable exchange deliberately omits the original command.
            if not execution.get("imported") and not self._setting_flags.matches(settings, execution.get("command")):
                return None
        return hit

    @classmethod
    def from_cli(
        cls,
        name: str,
        *,
        binary: Path | str,
        input_flags: Mapping[str, str] = (),  # type: ignore[assignment]
        setting_flags: Mapping[str, str] = (),  # type: ignore[assignment]
        config_flag: str | None = None,
        output_flags: Mapping[str, str] | None = None,
        output_specs: Mapping[str, str] | None = None,
        info_flag: str | None = None,
        extra_args: list[str] | tuple[str, ...] = (),
        build_dir: Path | str | None = None,
        code_files: list[Path] | None = None,
        version: str | None = None,
        ignore_binary_hash: bool = False,
        default_cache: CacheMode | str | bool = CacheMode.USE,
        track_shared_libs: bool = True,
        normalize_settings: bool = False,
    ) -> Stage:
        """Declaratively register a CLI stage without writing a custom `build_command` lambda.

        - `input_flags`: maps input slot name -> CLI flag (list inputs repeat the flag).
          Use an empty flag for a positional input or output path.
        - `setting_flags`: maps flat scalar setting name -> CLI flag (optional).
        - `normalize_settings`: convert integral floats to integers before both keying
          and execution. Only enable this for commands that accept that conversion.
        - `config_flag`: if set (e.g. `"--config"`), writes the entire nested `settings` dict
          to a temporary JSON file and passes `[config_flag, <path>]`, ideal for stages with
          many nested options.
        - `track_shared_libs`: also hash the shared libraries the binary links directly (HDF5,
          libstdc++, ...) into the code hash, so a library upgrade invalidates this stage.
        """
        exe = cls.resolve_binary(str(binary), build_dir=build_dir)
        in_map = dict(input_flags)
        set_map = dict(setting_flags)
        out_specs = dict(output_specs) if output_specs is not None else {"out": ".bin"}
        out_flags = dict(output_flags) if output_flags is not None else {k: f"--{k}" for k in out_specs}
        static_args = list(extra_args)
        flags = _SettingFlags(set_map, sum(1 + bool(flag) for flag in out_flags.values())
                              + (2 if info_flag is not None else 0))

        def build_cmd(call: StageCall) -> list[str]:
            cmd = [str(call.executable), *static_args]
            for in_name, flag in in_map.items():
                val = call.inputs.get(in_name)
                if val is None:
                    continue
                for art in val if isinstance(val, list) else [val]:
                    if flag:
                        cmd.append(flag)
                    cmd.append(str(art.path))

            if config_flag is not None:
                if call.config_path is None:
                    raise RuntimeError(f"Stage '{name}' expects a config_path for {config_flag}")
                cmd.extend([config_flag, str(call.config_path)])

            for pair in flags.pairs(call.settings):
                cmd.extend(pair)

            for out_name, flag in out_flags.items():
                if flag:
                    cmd.append(flag)
                cmd.append(str(call.outputs[out_name]))

            if info_flag is not None:
                cmd.extend([info_flag, str(call.info_path)])
            return cmd

        # Canonical JSON sorts dictionary keys. Positional paths and repeated
        # flags need their original order, while named flags keep existing keys.
        def flag_spec(flags: dict[str, str]) -> dict[str, str] | list[tuple[str, str]]:
            if "" in flags.values() or len(set(flags.values())) < len(flags):
                return list(flags.items())
            return flags

        spec_hash = blake3_json(
            {
                "in": flag_spec(in_map),
                "set": flag_spec(set_map),
                "cfg": config_flag,
                "out": flag_spec(out_flags),
                "info": info_flag,
                "extra": static_args,
            }
        )[:16]
        spec_version = f"{version}:{spec_hash}" if version else spec_hash

        return cls(
            name=name,
            executable=exe,
            output_specs=out_specs,
            code_files=list(code_files) if code_files is not None else [],
            version=spec_version,
            ignore_binary_hash=ignore_binary_hash,
            default_cache=default_cache,
            uses_config_file=config_flag is not None,
            track_shared_libs=track_shared_libs,
            normalize_settings=normalize_settings,
            _setting_flags=flags if set_map else None,
            build_command=build_cmd,
        )

    def tracked_code_files(self) -> list[Path]:
        """Return deduplicated resolved paths of all binaries/scripts hashed for this stage."""
        if self.ignore_binary_hash:
            return []
        files: list[Path] = []
        if self.executable is not None and self.hash_executable:
            files.append(Path(self.executable))
        files.extend(Path(f) for f in self.code_files)
        seen: set[Path] = set()
        unique: list[Path] = []
        for f in files:
            rp = f.resolve()
            if rp not in seen:
                seen.add(rp)
                unique.append(rp)
        return unique

    def tracked_shared_libs(self) -> list[tuple[str, Path]]:
        """Shared libraries linked directly by the stage executable (empty if not tracked)."""
        if self.ignore_binary_hash or not self.track_shared_libs or self.executable is None:
            return []
        return shared_library_deps(self.executable)

    def compute_code_hash(self, cache: Cache) -> str:
        """Hash the stage's binary, its directly linked shared libraries, code_files, and version."""
        return blake3_json(self.code_identity(cache))

    def code_identity(self, cache: Cache) -> dict[str, Any]:
        """Return the version and ordered file and library digests behind the code hash."""
        parts: dict[str, Any] = {}
        if self.version is not None:
            parts["version"] = self.version
        if not self.ignore_binary_hash:
            parts["files"] = [cache.hash_file(f) for f in self.tracked_code_files()]
            libs = self.tracked_shared_libs()
            if libs:
                # Keyed by soname (not install path) so identical libraries in different prefixes match.
                parts["shared_libs"] = [[name, cache.hash_file(lib)] for name, lib in libs]
        return parts
