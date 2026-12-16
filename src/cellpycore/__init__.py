"""cellpy-core: the core summarization engine for battery-cycling raw data.

The public, stable surface is the curated set of names re-exported here:
the cell classes (``CellpyCellCore``, its legacy bridge ``OldCellpyCellCore``),
the ``Data`` container, the engine entry points (``make_step_table``,
``add_step_c_rate``, ``make_summary``, ``renumber_cycles``), the chunk-wise
step-table builders (``partial_step_stats``, ``merge_step_stats``,
``finish_step_stats``), the column-header
schema types, and the package exceptions. Everything else (``units``, ``timestamps``, ``legacy``, ``metadata``,
``testing`` ...) remains importable as submodules but is not part of the
guaranteed top-level API.
"""

from importlib.metadata import PackageNotFoundError, version

from cellpycore.cell_core import (
    CellpyCellCore,
    Data,
    OldCellpyCellCore,
    cast_raw_frame,
    validate_raw_frame,
)
from cellpycore.config import (
    CycleCols,
    RawCols,
    Schema,
    StepCols,
    StepDirection,
    default_schema,
)
from cellpycore.exceptions import CellpyError, NoDataFound
from cellpycore.merge import merge_data, update_data
from cellpycore.step_stats import merge_step_stats, partial_step_stats
from cellpycore.summarizers import (
    add_step_c_rate,
    finish_step_stats,
    make_step_table,
    make_summary,
    renumber_cycles,
)

try:
    __version__ = version("cellpycore")
except PackageNotFoundError:  # not installed (e.g. running from a source tree)
    __version__ = "0.0.0"

__all__ = [
    "CellpyCellCore",
    "CellpyError",
    "CycleCols",
    "Data",
    "NoDataFound",
    "OldCellpyCellCore",
    "RawCols",
    "Schema",
    "StepCols",
    "StepDirection",
    "__version__",
    "add_step_c_rate",
    "cast_raw_frame",
    "default_schema",
    "finish_step_stats",
    "make_step_table",
    "make_summary",
    "merge_data",
    "merge_step_stats",
    "partial_step_stats",
    "renumber_cycles",
    "update_data",
    "validate_raw_frame",
]
