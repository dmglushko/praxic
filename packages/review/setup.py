from pathlib import Path
import sys

from setuptools import setup

if not Path("PKG-INFO").is_file():  # source checkout
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from _component import prepare

    prepare("praxic_review", (
        "review", "_review_protocol", "review_cli", "comparison", "inspection", "measurements",
        "_format", "_cli_parser", "_files", "_evidence", "verification", "hashing", "agent_server",
        "reproduction", "tables", "uncertainty", "presets", "preset_cli", "study", "study_cli", "study_exchange",
        "visual_review", "_review_html", "citations", "citation_cli", "study_merge", "figures", "figure_cli",
    ))

setup()
