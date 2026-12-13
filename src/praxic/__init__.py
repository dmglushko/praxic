"""Cacheable computation stages, adaptive experiments and saved results."""

from .bundle import BundleSummary, RunArtifactStatus, bundle_saved_run, saved_run_status
from .cache import (
    Artifact,
    Cache,
    CacheLease,
    CacheMode,
    CacheStats,
    DryRunPlaceholderError,
    InvalidCacheError,
    LockMode,
    normalize_cache_mode,
    normalize_lock_mode,
)
from .driver import (
    BranchResult,
    CacheMissError,
    Compare,
    ExperimentReport,
    RunContext,
    StageTrace,
    PendingArtifact,
    compare,
    run_experiment,
)
from .executor import (
    ExecutionRequest,
    ExecutionResult,
    Executor,
    LocalExecutor,
    collect_host_environment,
    detect_cpu_model,
)
from .experiment_cli import experiment_main
from .resources import merge_resources, normalize_resources, parse_resources
from .records import RecordError, UnresolvedRecord, Unserializable, register_record
from .report import info_scalars
from .python_stages import PythonStage, load_value, python_stage
from .results import SOURCE_BRANCH, SavedRun, evaluate, load_run
from .hashing import blake3_bytes, blake3_file, blake3_json, blake3_version
from .benchmark import Measurement, measure, summarize_numbers
from .comparison import compare_runs
from .explain import explain
from .review import review_methods
from .verification import verify
from .stages import Stage, StageCall, resolve_binary, shared_library_deps

__all__ = [
    "Artifact",
    "blake3_bytes",
    "blake3_file",
    "blake3_json",
    "blake3_version",
    "BranchResult",
    "bundle_saved_run",
    "BundleSummary",
    "Cache",
    "CacheLease",
    "CacheMissError",
    "CacheMode",
    "CacheStats",
    "collect_host_environment",
    "Compare",
    "compare",
    "compare_runs",
    "review_methods",
    "explain",
    "detect_cpu_model",
    "DryRunPlaceholderError",
    "InvalidCacheError",
    "evaluate",
    "ExecutionRequest",
    "ExecutionResult",
    "Executor",
    "experiment_main",
    "ExperimentReport",
    "info_scalars",
    "load_run",
    "load_value",
    "LocalExecutor",
    "LockMode",
    "measure",
    "Measurement",
    "merge_resources",
    "normalize_cache_mode",
    "normalize_lock_mode",
    "normalize_resources",
    "parse_resources",
    "PendingArtifact",
    "python_stage",
    "PythonStage",
    "RecordError",
    "register_record",
    "resolve_binary",
    "run_experiment",
    "RunArtifactStatus",
    "RunContext",
    "saved_run_status",
    "SavedRun",
    "shared_library_deps",
    "SOURCE_BRANCH",
    "Stage",
    "StageCall",
    "StageTrace",
    "summarize_numbers",
    "UnresolvedRecord",
    "Unserializable",
    "verify",
]
