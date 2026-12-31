"""One logical graph of data and operations for computational research."""

from .store import Conflict, Error
from .study import Study, Text, irrelevant, open_study

__all__ = ["Conflict", "Error", "Study", "Text", "irrelevant", "open_study"]
__version__ = "0.2.0"
