from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from setuptools import setup

if not Path("PKG-INFO").is_file():  # source checkout
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from _component import prepare

    prepare("praxic_resident", ("resident", "resident_graph", "resident_stream", "memory"))

# A previous build tree can contain unlisted files or newer timestamps than the sources.
if "bdist_wheel" in sys.argv:
    with TemporaryDirectory() as build:
        setup(options={"build": {"build_base": build}})
else:
    setup()
