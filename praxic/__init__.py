"""One logical graph of data and operations for computational research."""

from .graph import Error, Graph
from .study import Study, irrelevant, open_study

__all__ = ["Error", "Graph", "Study", "irrelevant", "open_study"]
__version__ = "0.2.0"
