"""One logical graph of data and operations for computational research."""

from .graph import Error, Graph
from .study import Study, open_study

__all__ = ["Error", "Graph", "Study", "open_study"]
__version__ = "0.2.0"
