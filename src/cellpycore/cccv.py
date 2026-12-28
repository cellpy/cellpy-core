"""Find the constant-voltage (CV) part of combined CCCV steps.

Some testers report a constant-current step that ends in a constant-voltage hold
as one step. :func:`label_cccv_substeps` finds where the current starts to fall
at constant voltage, and marks the rows from there on as sub-step ``2``. The
tester's step number is kept. ``make_step_table(cccv_split=...)`` uses this to
give such a step two rows in the step table.
"""

from dataclasses import asdict
from typing import Optional, Sequence

import numpy as np
import polars as pl

from cellpycore.config import Schema, default_schema
from cellpycore.legacy import CellpyLimits
from cellpycore.step_stats import (
    CC_SUB_STEP,
    CV_SUB_STEP,
    _ensure_test_id,
    _require_columns,
    _require_step_key_columns,
    sub_step_column,
)

# How far from the voltage limit (in volts) a row can be and still count as
# being at constant voltage. Absolute, since the limit can be close to 0 V.
VOLTAGE_TOLERANCE = 0.01

# Share of the rows in the CV part that must be within the tolerance.
MIN_SHARE_AT_LIMIT = 0.9

# Fewest rows accepted in each of the two parts.
MIN_ROWS = 3

# Number of rows used for the median that gives the voltage limit, the current
# just before the limit is reached, and the current at the end of the step.
_WINDOW = 5

# A current this many median absolute deviations below the constant current is
# falling (about three standard deviations for normally distributed noise).
_NOISE_FACTOR = 4.5


def _find_cv_start(
    potential: np.ndarray,
    current: np.ndarray,
    current_drop: float,
    current_zero: float,
) -> Optional[int]:
    """Return the index of the first CV row of one step, or ``None``.

    Charge and discharge are treated alike: a discharge is mirrored, so that the
    potential rises towards the limit and the current is positive.

    Args:
        potential: Potential of the rows of the step (no missing values).
        current: Current of the same rows.
        current_drop: How much the current must fall (in percent of the
            constant current) to count as falling.
        current_zero: Currents up to this value count as no current.
    """
    if len(current) < 2 * MIN_ROWS:
        return None
    direction = np.sign(np.median(current))
    potential = direction * potential
    current = direction * current

    limit = np.median(potential[-_WINDOW:])
    reaches_limit = int(np.argmax(potential >= limit - VOLTAGE_TOLERANCE))
    if reaches_limit < MIN_ROWS:
        return None  # at the limit from the start: no CC part

    # Taken right before the limit is reached, so that a current that falls all
    # the way (constant power) does not look like a CV part.
    before_limit = current[max(0, reaches_limit - _WINDOW) : reaches_limit]
    constant_current = np.median(before_limit)
    if constant_current <= current_zero:
        return None
    threshold = constant_current * (1 - current_drop / 100)

    # The split that puts most rows on the right side of the threshold: high
    # current before it, low current after it. Single outliers do not move it.
    score = np.cumsum(np.where(current >= threshold, 1, -1))
    start = int(np.argmax(score)) + 1

    potential_cv, current_cv = potential[start:], current[start:]
    if min(start, len(current_cv)) < MIN_ROWS:
        return None
    at_limit = np.abs(potential_cv - limit) <= VOLTAGE_TOLERANCE
    is_cv = (
        at_limit.mean() >= MIN_SHARE_AT_LIMIT
        and np.median(current_cv) > current_zero
        and np.median(current_cv[-_WINDOW:]) < threshold
    )
    if not is_cv:
        return None

    # The threshold is safe but late: the first CV rows are above it. Step back to
    # where the current leaves the noise of the constant-current rows.
    noise = np.median(np.abs(before_limit - constant_current))
    lowest_constant = constant_current - _NOISE_FACTOR * noise
    while start > reaches_limit and current[start - 1] < lowest_constant:
        start -= 1
    return start


def label_cccv_substeps(
    raw: "pl.DataFrame",
    *,
    schema: Optional[Schema] = None,
    step_numbers: Optional[Sequence[int]] = None,
    raw_limits: Optional[dict] = None,
) -> "pl.DataFrame":
    """Mark the CV part of combined CCCV steps in the raw rows.

    Adds the sub-step column that ``partial_step_stats`` groups on: ``2`` for the
    rows in the CV part of a combined step, ``1`` for all other rows. Every
    contiguous run of a step number is examined on its own. Rows with a missing
    potential or current are ignored in the search.

    The whole step is needed to find the CV part. A caller that reads the raw
    data in chunks must therefore label complete steps, and can then aggregate
    the labelled rows in chunks of any size.

    Args:
        raw: Raw rows in the schema's raw column names (a ``polars.DataFrame``).
        schema: The column-header schema to use. Defaults to the native
            cellpy-core schema when not provided.
        step_numbers: Only look at these step numbers (default: all steps).
        raw_limits: The raw limits (resolution) for the instrument.
            ``stable_current_soft`` is how much the current must fall (percent)
            and ``current_hard`` is what counts as no current. Defaults to
            ``CellpyLimits``.

    Returns:
        The raw frame sorted by ``datapoint_num``, with the sub-step column added.

    Raises:
        ValueError: If a required column is missing.
    """
    if schema is None:
        schema = default_schema()
    if raw_limits is None:
        raw_limits = asdict(CellpyLimits())
    nhdr = schema.raw
    _require_step_key_columns(raw, nhdr)
    _require_columns(raw, {"potential": nhdr.potential, "current": nhdr.current}, "raw")

    raw = _ensure_test_id(raw, nhdr.test_id).sort(nhdr.datapoint_num)
    sub_step = np.full(raw.height, CC_SUB_STEP, dtype=np.int32)

    potential = raw[nhdr.potential].cast(pl.Float64).to_numpy()
    current = raw[nhdr.current].cast(pl.Float64).to_numpy()
    is_valid = np.isfinite(potential) & np.isfinite(current)

    run_keys = [nhdr.test_id, nhdr.cycle_num, nhdr.step_num]
    runs = (
        raw.select(run_keys)
        .with_row_index("__start")
        .with_columns(pl.struct(run_keys).rle_id().alias("__run"))
        .group_by("__run", maintain_order=True)
        .agg(pl.col("__start").first(), pl.len(), pl.col(nhdr.step_num).first())
    )
    if step_numbers is not None:
        runs = runs.filter(pl.col(nhdr.step_num).is_in(list(step_numbers)))

    for start, length in runs.select("__start", "len").iter_rows():
        rows = start + np.flatnonzero(is_valid[start : start + length])
        cv_start = _find_cv_start(
            potential[rows],
            current[rows],
            current_drop=raw_limits["stable_current_soft"],
            current_zero=raw_limits["current_hard"],
        )
        if cv_start is not None:
            sub_step[rows[cv_start] : start + length] = CV_SUB_STEP

    return raw.with_columns(pl.Series(sub_step_column(nhdr), sub_step))
