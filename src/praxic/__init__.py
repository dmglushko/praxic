"""Public API. Import execution and analysis modules only when requested."""

from importlib import import_module

from .explain import explain as explain

_EXPORTS = {
    "_local": ("CacheMissError",),
    "benchmark": (
        "Measurement",
        "measure",
        "summarize_numbers",
    ),
    "bundle": (
        "BundleSummary",
        "RunArtifactStatus",
        "bundle_saved_run",
        "saved_run_status",
    ),
    "cache": (
        "Artifact",
        "Cache",
        "CacheLease",
        "CacheMode",
        "CacheStats",
        "DryRunPlaceholderError",
        "InvalidCacheError",
        "LockMode",
        "normalize_cache_mode",
        "normalize_lock_mode",
    ),
    "comparison": ("compare_runs",),
    "driver": (
        "Compare",
        "RunContext",
        "PendingArtifact",
        "compare",
        "run_experiment",
    ),
    "executor": (
        "ExecutionRequest",
        "ExecutionResult",
        "Executor",
        "LocalExecutor",
        "collect_host_environment",
        "detect_cpu_model",
    ),
    "experiment_cli": ("experiment_main",),
    "hashing": (
        "blake3_bytes",
        "blake3_file",
        "blake3_json",
        "blake3_version",
    ),
    "inspection": ("inspect_run",),
    "measurements": ("audit_measurements",),
    "python_stages": (
        "PythonStage",
        "load_value",
        "python_stage",
    ),
    "records": (
        "RecordError",
        "UnresolvedRecord",
        "Unserializable",
        "register_record",
    ),
    "report": (
        "info_scalars",
        "ExperimentReport",
        "StageTrace",
        "BranchResult",
    ),
    "resources": (
        "merge_resources",
        "normalize_resources",
        "parse_resources",
    ),
    "results": (
        "SOURCE_BRANCH",
        "SavedRun",
        "evaluate",
        "load_run",
    ),
    "replay": ("check_replay", "pack_replay", "run_replay"),
    "reproduction": ("compare_reproduction",),
    "tables": ("check_table", "export_table"),
    "uncertainty": ("paired_uncertainty",),
    "review": (
        "review_methods",
        "review_protocol",
    ),
    "stages": (
        "Stage",
        "StageCall",
        "resolve_binary",
        "shared_library_deps",
    ),
    "verification": ("verify",),
}
_MODULE = {name: module for module, names in _EXPORTS.items() for name in names}
__all__ = sorted([*_MODULE, "explain"])


def __getattr__(name: str):
    module = _MODULE.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(f".{module}", __name__), name)
    globals()[name] = value
    return value


def __dir__():
    return sorted(set(globals()).union(__all__))
