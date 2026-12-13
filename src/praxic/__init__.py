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
    "citations": ("cite_result", "check_citation"),
    "figures": ("export_figure", "check_figure", "plot_results"),
    "catalog": ("add_module", "list_modules", "lock_modules", "restore_modules", "verify_modules"),
    "catalog_exchange": ("pack_catalog", "inspect_catalog_pack", "unpack_catalog"),
    "approvals": ("preview_approval", "prepare_approval", "check_approval"),
    "conformance": ("run_suite", "validate_suite"),
    "authoring": ("WorkflowDraft",),
    "module_draft": ("ModuleDraft",),
    "module_source": ("ModuleSource",),
    "config_compare": ("compare_settings",),
    "starters": ("create_project",),
    "starter_library": ("add_starter", "list_starters", "show_starter", "verify_starter"),
    "workflow": ("Workflow", "WorkflowError", "load_workflow", "validate_workflow", "plan_workflow", "run_workflow"),
    "workspace": ("scan_workspace",),
    "config": ("Settings", "config_path", "load_config", "new_config", "read_config",
               "resolve_config", "save_config", "validate_config"),
    "project": ("pack_project", "project_inventory", "inspect_project", "restore_project"),
    "doctor": ("diagnose",),
    "exchange": ("export_exchange", "import_exchange", "verify_exchange"),
    "impact": ("snapshot_workflow", "compare_workflow"),
    "launch": ("plan_script", "run_script"),
    "modules": (
        "Module", "ModuleError", "check_connection", "check_module_env", "compatible", "port_mismatch", "init_module", "inspect_module",
        "install_module", "load_module", "pack_module", "run_module", "validate_module",
    ),
    "presets": ("load_preset", "preset_catalog", "preset_protocol"),
    "queue_draft": ("QueueDraft",),
    "queue_resources": ("pool_status",),
    "queue": ("plan_queue", "queue_status", "request_queue_control", "run_queue"),
    "resident_graph": ("ResidentGraph", "ResidentRun"),
    "resident_stream": ("ResidentStream",),
    "resident": (
        "Handle", "ResidentBudgetError", "ResidentError", "ResidentSession", "StaleHandleError", "WrongDeviceError",
    ),
    "slurm": ("render_slurm",),
    "study_exchange": ("inspect_study_pack", "pack_study", "restore_study", "study_inventory"),
    "study_merge": ("merge_studies", "preview_study_merge"),
    "study": ("add_study_entry", "create_study", "inspect_study", "study_status"),
    "visual_review": ("write_review_html",),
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
