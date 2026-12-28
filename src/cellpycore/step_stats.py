"""Mergeable per-step statistics: build the step table chunk by chunk.

``make_step_table`` groups the raw rows by ``(test_id, cycle_num, step_num,
sub-step)``. In cycler loops the same step numbers come back again and again
through a cycle, so one step row can span millions of raw rows, and a caller
that reads the raw data in chunks would have to keep a whole cycle in memory
just to aggregate it.

This module removes that need. The per-step aggregation is split in three:

1. :func:`partial_step_stats` reduces one raw chunk to a small *state* frame
   (one row per step group).
2. :func:`merge_step_stats` combines the states of two consecutive chunks.
3. ``summarizers.finish_step_stats`` turns a state into the step table.

``make_step_table`` itself is ``finish(partial(raw))``, so the chunked route
and the whole-table route share one implementation.

The state frame
---------------

One row per step group, sorted by the group keys, with these columns:

- the group keys, under their **raw** schema names: ``test_id``, ``cycle_num``,
  ``step_num``, ``<step_num>__sub`` (and ``ustep`` when built with
  ``usteps=True``);
- ``n_rows``: the number of raw rows in the group;
- for every raw signal (see ``_SIGNAL_BASES``), ``<base>_<stat>`` with the
  stats in ``STATE_STATS``: ``count`` (non-null values), ``mean``, ``var``
  (sample variance, ``ddof=1``), ``min``, ``max``, ``first`` and ``last``.

The state holds the sample variance (and not the sum of squared deviations it
is merged through) so that a group that is never merged keeps exactly the
value polars computed; the step table's ``std`` is its square root.
"""

from typing import Optional, Sequence

import polars as pl

from cellpycore.config import Schema, default_schema

# Mapping of native raw signal columns -> native step-table base name. The
# cumulative (per-cycle) capacities/energies become the step-table capacity
# aggregates; per-step capacity is the in-step ``delta``.
_SIGNAL_BASES = (
    ("datapoint_num", "datapoint_num"),
    ("test_time", "test_time"),
    ("step_time", "step_time"),
    ("current", "current"),
    ("potential", "potential"),
    ("cumulative_charge_capacity", "charge_capacity"),
    ("cumulative_discharge_capacity", "discharge_capacity"),
    ("internal_resistance", "internal_resistance"),
    ("ref_potential", "ref_potential"),
)

# Per-signal statistics carried in the state frame (as ``<base>_<stat>``).
STATE_STATS = ("count", "mean", "var", "min", "max", "first", "last")

# State column holding the number of raw rows of each step group.
ROW_COUNT = "n_rows"

# State column numbering the unique (contiguous) steps when ``usteps=True``.
USTEP = "ustep"

# Values of the sub-step key. Every step is sub-step 1, except the constant-voltage
# part of a combined CCCV step that has been split (see ``cellpycore.cccv``).
CC_SUB_STEP = 1
CV_SUB_STEP = 2

# Suffix given to the later state's columns while two states are joined.
_LATER = "__later"


def _require_columns(frame: "pl.DataFrame", required: dict, frame_name: str) -> None:
    """Raise ``ValueError`` naming every required column missing from ``frame``.

    Args:
        frame: The (polars) frame to check.
        required: Mapping of schema attribute name -> resolved column name.
        frame_name: Label used in the error message (e.g. ``"raw"``).
    """
    missing = [
        f"'{col}' (schema attribute ``{attr}``)"
        for attr, col in required.items()
        if col not in frame.columns
    ]
    if missing:
        raise ValueError(
            f"data.{frame_name} is missing required column(s): " + ", ".join(missing)
        )


def _ensure_test_id(frame: "pl.DataFrame", test_id_col: str) -> "pl.DataFrame":
    """Return ``frame`` with a ``test_id`` column, defaulting to ``0`` when absent.

    A single unmerged test has no explicit ``test_id``; materializing a constant
    ``0`` keeps the step/cycle tables carrying the key (and the composite group
    keys well-defined) while being behaviour-preserving.
    """
    if test_id_col in frame.columns:
        return frame
    return frame.with_columns(pl.lit(0, dtype=pl.Int64).alias(test_id_col))


def _require_step_key_columns(raw: "pl.DataFrame", nhdr) -> None:
    """Raise ``ValueError`` when ``raw`` lacks a column the step grouping needs."""
    _require_columns(
        raw,
        {
            "datapoint_num": nhdr.datapoint_num,
            "cycle_num": nhdr.cycle_num,
            "step_num": nhdr.step_num,
        },
        "raw",
    )


def sub_step_column(nhdr) -> str:
    """Name of the state's sub-step key column.

    ``1`` for every step, and ``2`` for the constant-voltage part of a combined
    CCCV step labelled by ``cccv.label_cccv_substeps``.
    """
    return nhdr.step_num + "__sub"


def state_keys(state: "pl.DataFrame", nhdr) -> list:
    """Return the group-key columns of a state frame, in sort order.

    The ``ustep`` key is part of the keys exactly when the state carries it,
    i.e. when it was built with ``usteps=True``.
    """
    keys = [nhdr.test_id, nhdr.cycle_num, nhdr.step_num, sub_step_column(nhdr)]
    if USTEP in state.columns:
        keys.append(USTEP)
    return keys


def state_bases(state: "pl.DataFrame") -> list:
    """Return the signal base names a state frame carries, in engine order."""
    return [base for _, base in _SIGNAL_BASES if f"{base}_mean" in state.columns]


def _present_signals(raw: "pl.DataFrame", nhdr) -> list:
    """Return ``(raw column, step-table base)`` for each signal ``raw`` carries.

    Null-dtype columns are skipped (all-null placeholders, e.g. an unpopulated
    ``ref_potential`` in a harmonized frame): aggregating them crashes polars
    and their statistics would be meaningless anyway.
    """
    signals = []
    for raw_attr, base in _SIGNAL_BASES:
        col = getattr(nhdr, raw_attr)
        if col in raw.columns and raw.schema[col] != pl.Null:
            signals.append((col, base))
    return signals


def _number_unique_steps(raw: "pl.DataFrame", nhdr) -> "pl.DataFrame":
    """Add the ``ustep`` column: a counter that grows when ``step_num`` changes.

    It starts at ``1`` on the first row, so every run of rows with one step
    number gets its own value (useful for e.g. GITT, where a step number is
    revisited within a cycle).
    """
    step_changed = pl.col(nhdr.step_num).diff().fill_null(1) != 0
    return raw.with_columns(step_changed.cast(pl.Int64).cum_sum().alias(USTEP))


def _signal_state_exprs(col: str, base: str) -> list:
    """Aggregations that make up the mergeable state of one signal.

    ``count`` is the number of non-null values: polars' ``mean`` / ``var``
    ignore nulls, so merging them needs that count and not the row count.
    ``first`` / ``last`` are the values of the first / last row, null or not.
    """
    signal = pl.col(col)
    return [
        signal.count().cast(pl.Int64).alias(f"{base}_count"),
        signal.mean().alias(f"{base}_mean"),
        signal.var().alias(f"{base}_var"),
        signal.min().alias(f"{base}_min"),
        signal.max().alias(f"{base}_max"),
        signal.first().alias(f"{base}_first"),
        signal.last().alias(f"{base}_last"),
    ]


def partial_step_stats(
    raw: "pl.DataFrame",
    *,
    schema: Optional[Schema] = None,
    usteps: bool = False,
    skip_steps: Optional[Sequence[int]] = None,
) -> "pl.DataFrame":
    """Reduce a chunk of raw rows to its mergeable per-step state.

    The result has one row per step group and no raw rows, so its size depends
    on the number of steps only. Combine the states of consecutive chunks with
    :func:`merge_step_stats` and turn the result into a step table with
    ``finish_step_stats``; that table equals ``make_step_table`` on the
    concatenated raw rows (mean / std within floating-point rounding, the rest
    exactly).

    The chunk is sorted by ``datapoint_num`` first, like ``make_step_table``
    does, so the rows of a chunk may come in any order. Rows of a later chunk
    must have higher datapoint numbers than rows of an earlier one.

    Give every chunk the same columns and dtypes (cast them first, e.g. with
    ``cast_raw_frame``): the per-step ``min`` / ``max`` / ``first`` / ``last``
    keep the raw dtype.

    Combined CCCV steps are not split here, since a chunk can hold just a piece
    of a step. To split them, label complete steps with
    ``cccv.label_cccv_substeps`` first; those labels are used when present.

    Args:
        raw: Raw rows in the schema's raw column names (a ``polars.DataFrame``).
        schema: The column-header schema to use. Defaults to the native
            cellpy-core schema when not provided.
        usteps: Also split on contiguous runs of a step number (the ``ustep``
            key), as in ``make_step_table(usteps=True)``. Use the same value
            for every chunk.
        skip_steps: Step numbers to leave out, as in ``make_step_table``. Use
            the same value for every chunk.

    Returns:
        The state frame described in the module docstring.

    Raises:
        ValueError: If the raw frame lacks required columns (datapoint,
            cycle or step numbers).
    """
    if schema is None:
        schema = default_schema()
    nhdr = schema.raw
    _require_step_key_columns(raw, nhdr)

    # Ensure a per-test key so the step table always carries ``test_id`` and the
    # group key is composite (``0`` for a single unmerged test).
    raw = _ensure_test_id(raw, nhdr.test_id)
    # Sort by datapoint so per-step first / last are well-defined.
    raw = raw.sort(nhdr.datapoint_num)
    if sub_step_column(nhdr) not in raw.columns:
        raw = raw.with_columns(pl.lit(CC_SUB_STEP).alias(sub_step_column(nhdr)))
    if skip_steps is not None:
        raw = raw.filter(~pl.col(nhdr.step_num).is_in(skip_steps))
    if usteps:
        raw = _number_unique_steps(raw, nhdr)

    agg_exprs = [pl.len().cast(pl.Int64).alias(ROW_COUNT)]
    for col, base in _present_signals(raw, nhdr):
        agg_exprs.extend(_signal_state_exprs(col, base))

    keys = state_keys(raw, nhdr)
    # Ascending key order mirrors the pandas groupby ordering the step table
    # has always had, and gives every state the same, predictable row order.
    return raw.group_by(keys).agg(agg_exprs).sort(keys)


def _continue_ustep_numbering(
    earlier: "pl.DataFrame", later: "pl.DataFrame", nhdr
) -> "pl.DataFrame":
    """Shift ``later``'s ``ustep`` numbers so they continue after ``earlier``'s.

    Each chunk numbers its unique steps from ``1``. All rows sharing a ``ustep``
    value have the same step number, so the step number of ``earlier``'s last
    row and of ``later``'s first row can be read from the states. When they
    are equal, the run of rows continues across the chunk boundary and
    ``later``'s first ``ustep`` must take the number of ``earlier``'s last
    one; otherwise the numbering just carries on.
    """
    last_ustep = earlier[USTEP].max()
    first_ustep = later[USTEP].min()
    last_step = earlier.filter(pl.col(USTEP) == last_ustep)[nhdr.step_num][0]
    first_step = later.filter(pl.col(USTEP) == first_ustep)[nhdr.step_num][0]

    offset = last_ustep - first_ustep
    if first_step != last_step:
        offset += 1
    return later.with_columns(pl.col(USTEP) + offset)


def _add_absent_signals(state: "pl.DataFrame", other: "pl.DataFrame") -> "pl.DataFrame":
    """Give ``state`` empty statistics for signals only ``other`` carries.

    A signal that is all-null in one chunk (Null dtype) is left out of that
    chunk's state. In the whole table those rows are plain nulls, which is the
    same as a count of zero and null statistics.
    """
    absent = [base for base in state_bases(other) if base not in state_bases(state)]
    fills = []
    for base in absent:
        fills.append(pl.lit(0, dtype=pl.Int64).alias(f"{base}_count"))
        for stat in STATE_STATS[1:]:
            name = f"{base}_{stat}"
            fills.append(pl.lit(None, dtype=other.schema[name]).alias(name))
    return state.with_columns(fills)


def _ignore_nan(expr: "pl.Expr", dtype) -> "pl.Expr":
    """Turn NaN into null for float columns (other dtypes have no NaN)."""
    return expr.fill_nan(None) if dtype.is_float() else expr


def _merged_extreme(horizontal, name: str, dtype) -> "pl.Expr":
    """Merge the two states' ``min`` (or ``max``) column ``name``.

    Polars' ``min`` / ``max`` aggregations skip nulls and NaN, and give NaN
    only when a group has nothing but NaN. So the extreme is taken over the
    real numbers first, falling back to whatever the two sides hold.

    Args:
        horizontal: ``pl.min_horizontal`` or ``pl.max_horizontal``.
        name: The state column to merge.
        dtype: Its dtype.
    """
    ours, theirs = pl.col(name), pl.col(name + _LATER)
    of_numbers = horizontal(_ignore_nan(ours, dtype), _ignore_nan(theirs, dtype))
    return pl.coalesce(of_numbers, ours, theirs).alias(name)


def _merged_moments(base: str) -> list:
    """Merge one signal's ``count``, ``mean`` and ``var`` columns.

    Uses the pairwise update of Chan, Golub & LeVeque (1979). With ``n`` values
    of mean ``m`` and sum of squared deviations ``M2 = var * (n - 1)`` per side::

        n   = n_a + n_b
        d   = m_b - m_a
        m   = m_a + d * n_b / n
        M2  = M2_a + M2_b + d**2 * n_a * n_b / n

    A side without values (absent group, or all nulls) leaves the other side's
    numbers untouched, so groups that live in one chunk only stay exact.
    """
    count, mean, var = f"{base}_count", f"{base}_mean", f"{base}_var"
    n_a = pl.col(count).fill_null(0)
    n_b = pl.col(count + _LATER).fill_null(0)
    n = n_a + n_b
    delta = pl.col(mean + _LATER) - pl.col(mean)

    merged_mean = pl.col(mean) + delta * n_b / n
    # A single value has a null variance and no squared deviation.
    m2_a = pl.col(var).fill_null(0.0) * (n_a - 1)
    m2_b = pl.col(var + _LATER).fill_null(0.0) * (n_b - 1)
    merged_var = (m2_a + m2_b + delta**2 * (n_a * n_b / n)) / (n - 1)

    def _pick(ours: str, merged: "pl.Expr") -> "pl.Expr":
        return (
            pl.when(n_b == 0)
            .then(pl.col(ours))
            .when(n_a == 0)
            .then(pl.col(ours + _LATER))
            .otherwise(merged)
            .alias(ours)
        )

    return [n.alias(count), _pick(mean, merged_mean), _pick(var, merged_var)]


def _merged_signal_exprs(base: str, schema: dict) -> list:
    """Expressions merging every state column of one signal after the join."""
    in_earlier = pl.col(ROW_COUNT).is_not_null()
    in_later = pl.col(ROW_COUNT + _LATER).is_not_null()
    low, high = f"{base}_min", f"{base}_max"
    first, last = f"{base}_first", f"{base}_last"
    return [
        *_merged_moments(base),
        _merged_extreme(pl.min_horizontal, low, schema[low]),
        _merged_extreme(pl.max_horizontal, high, schema[high]),
        # The group's first row is the earlier chunk's when it has the group
        # (even if that value is null); likewise the last row is the later's.
        pl.when(in_earlier)
        .then(pl.col(first))
        .otherwise(pl.col(first + _LATER))
        .alias(first),
        pl.when(in_later)
        .then(pl.col(last + _LATER))
        .otherwise(pl.col(last))
        .alias(last),
    ]


def merge_step_stats(
    earlier: "pl.DataFrame",
    later: "pl.DataFrame",
    *,
    schema: Optional[Schema] = None,
) -> "pl.DataFrame":
    """Combine the per-step states of two consecutive stretches of raw rows.

    ``later`` must describe the raw rows that follow ``earlier``'s (higher
    datapoint numbers). Step groups found in both are merged into one row;
    groups found in only one are carried over unchanged. Merging is
    associative (up to floating-point rounding of mean / var), so states can
    be folded one chunk at a time or combined pairwise.

    Row counts, non-null counts, min, max, first and last are exact. Mean and
    variance are merged from the per-chunk moments (see ``_merged_moments``)
    and agree with a whole-table aggregation within floating-point rounding.

    Args:
        earlier: State of the rows that come first (from
            :func:`partial_step_stats` or an earlier merge).
        later: State of the rows that follow.
        schema: The column-header schema the states were built with. Defaults
            to the native cellpy-core schema when not provided.

    Returns:
        The merged state frame, sorted by the group keys.

    Raises:
        ValueError: If only one of the states was built with ``usteps=True``.
    """
    if schema is None:
        schema = default_schema()
    nhdr = schema.raw

    if (USTEP in earlier.columns) != (USTEP in later.columns):
        raise ValueError(
            "cannot merge step states built with different ``usteps`` settings"
        )
    # An empty state has nothing to add (and no ustep numbering to continue).
    if later.is_empty():
        return earlier
    if earlier.is_empty():
        return later

    if USTEP in earlier.columns:
        later = _continue_ustep_numbering(earlier, later, nhdr)
    earlier = _add_absent_signals(earlier, later)
    later = _add_absent_signals(later, earlier)

    keys = state_keys(earlier, nhdr)
    joined = earlier.join(later, on=keys, how="full", coalesce=True, suffix=_LATER)

    merged = [
        pl.sum_horizontal(ROW_COUNT, ROW_COUNT + _LATER).alias(ROW_COUNT),
    ]
    for base in state_bases(earlier):
        merged.extend(_merged_signal_exprs(base, earlier.schema))
    return joined.select(keys + merged).sort(keys)
