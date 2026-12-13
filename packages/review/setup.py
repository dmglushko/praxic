from pathlib import Path
import sys

from setuptools import setup

if not Path("PKG-INFO").is_file():  # source checkout
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from _component import prepare

    prepare("praxic_review", (
        "review", "_review_protocol", "review_cli", "comparison", "inspection", "measurements",
        "_format", "_evidence", "verification", "hashing", "agent_server",
        "reproduction", "tables", "uncertainty",
    ))

setup()
