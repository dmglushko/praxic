from pathlib import Path
import sys

from setuptools import setup

if not Path("PKG-INFO").is_file():  # source checkout
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from _component import prepare

    prepare("praxic_cache", (
        "cache", "hashing", "stages", "executor", "benchmark", "_local", "_launch_control", "_format", "_cli_parser",
        "_evidence", "config", "config_cli", "config_compare", "cache_cli", "resident",
        "conformance", "conformance_cli",
        "exchange", "exchange_cli", "modules", "module_cli", "module_draft", "module_source", "catalog", "catalog_cli", "catalog_exchange", "resources", "memory", "topology",
    ))

setup()
