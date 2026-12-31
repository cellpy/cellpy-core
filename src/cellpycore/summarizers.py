import logging
import types
import warnings
from dataclasses import asdict
from typing import Optional, Sequence, TypeVar, Union

import polars as pl

from cellpycore.cccv import label_cccv_substeps
from cellpycore.cell_core import Data
from cellpycore.config import (
    ResetGranularity,
    Schema,
    StepCols,
    StepDirection,
    StepType,
    TestMode,
    default_schema,
)
from cellpycore.exceptions import NoDataFound
from cellpycore.extractors import LastIRExtractor, SummaryExtractor
from cellpycore.legacy import CellpyLimits
from cellpycore.step_stats import (
    CV_SUB_STEP,
    _ensure_test_id,
    _require_columns,
    _require_step_key_columns,
    partial_step_stats,
    state_bases,
    state_keys,
    sub_step_column,
)

logger = logging.getLogger(__name__)


DataFrame = TypeVar("DataFrame")
Array = TypeVar("Array")


# The summarizer bodies read their column names from an injected ``Schema`` (see
# config.Schema) instead of module-level header globals. Raw / cycle / step group
# keys and summary column aliases are schema-injected and thread-safe; per-step
# stat column stems (``<base>_<stat>``) are a fixed engine contract — see
# ``StepCols`` and ``make_step_table``.


# Standalone default step-detection limits, derived from the CellpyLimits
# mirror so they match legacy cellpy. When cellpy drives the engine it passes
# its own instrument ``raw_limits`` by value, so this default only applies to
# standalone cellpy-core use. Read-only view so no caller can mutate the
# process-wide defaults (thread-safety); make_step_table builds a fresh dict
# per call when no limits are passed.
DEFAULT_RAW_LIMITS = types.MappingProxyType(asdict(CellpyLimits()))

# Number of digits used when rounding the per-step C-rate (matches legacy cellpy).
DIGITS_C_RATE = 5


# Per-step aggregate statistics produced for every raw signal column. The
# arithmetic mean is named ``mean`` natively (the legacy bridge renames it to
# ``avr``). ``delta`` is computed separately (it needs first + last).
_STATS = ("mean", "std", "min", "max", "first", "last")


def _require_frame(frame, name: str) -> None:
    """Raise ``NoDataFound`` when a required input frame is missing."""
    if frame is None:
        raise NoDataFound(
            f"data.{name} is missing; the engine needs a populated ``{name}`` frame"
        )


def _group_keys(frame: "pl.DataFrame", base_keys: list, test_id_col: str) -> list:
    """Prepend ``test_id`` to ``base_keys`` when ``frame`` carries that column.

    Grouping / joining on the composite ``(test_id, …)`` key isolates cycles and
    steps across merged tests. Frames without a ``test_id`` column (e.g. the
    rebuilt native steps inside the legacy summary bridge) fall back to the base
    keys, reproducing the pre-merge single-test behaviour exactly.
    """
    if test_id_col in frame.columns:
        return [test_id_col, *base_keys]
    return list(base_keys)


# The four cumulative raw columns (per direction) that carry a reset-granularity
# convention. Whichever are present get normalized to cycle-cumulative.
_CUMULATIVE_ATTRS = (
    "cumulative_charge_capacity",
    "cumulative_discharge_capacity",
    "cumulative_charge_energy",
    "cumulative_discharge_energy",
)


def normalize_capacity_granularity(
    data: Data,
    schema: Optional[Schema] = None,
    granularity: ResetGranularity = ResetGranularity.CYCLE,
) -> Data:
    """Normalize cumulative raw capacity / energy columns to cycle-cumulative.

    The engine mandates **cycle-cumulative** raw capacity / energy (reset at each
    cycle boundary; see ``docs/specifications/harmonized-raw.md``).
    Cyclers that instead deliver **step-cumulative** (reset per step) or
    **test-cumulative** (never reset) raw can be normalized here before
    aggregation. The transform is granularity-agnostic: for each present column,
    the per-row increment within the *source* reset group is reconstructed and
    re-accumulated over ``(test_id, cycle_num)``, which is provably an identity
    for a ``CYCLE`` input.

    Args:
        data (Data): The data object (its ``raw`` frame is rewritten in place).
        schema: The column-header schema to use. Defaults to the native
            cellpy-core schema when not provided.
        granularity (ResetGranularity): The reset granularity of the source raw.
            ``ResetGranularity.CYCLE`` (the default and mandated convention)
            returns ``data`` untouched.

    Returns:
        Data: The data object with the cumulative columns normalized to
        cycle-cumulative (the same object; ``raw`` matches the input frame's
        type — polars in, polars out; pandas in, pandas out).
    """
    if granularity == ResetGranularity.CYCLE:
        return data

    if schema is None:
        schema = default_schema()
    nhdr = schema.raw

    raw = data.raw
    # The engine is polars-native; accept a pandas frame for convenience and
    # return the same type the caller supplied.
    was_pandas = not isinstance(raw, pl.DataFrame)
    if was_pandas:
        raw = pl.from_pandas(raw)

    raw = _ensure_test_id(raw, nhdr.test_id)
    raw = raw.sort(nhdr.datapoint_num)

    if granularity == ResetGranularity.STEP:
        source_keys = [nhdr.test_id, nhdr.cycle_num, nhdr.step_num]
    else:  # ResetGranularity.TEST
        source_keys = [nhdr.test_id]
    cycle_keys = [nhdr.test_id, nhdr.cycle_num]

    raw = _reaccumulate_cumulative(
        raw, _present_cumulative_cols(raw, nhdr), source_keys, cycle_keys
    )

    data.raw = raw.to_pandas() if was_pandas else raw
    return data


def _present_cumulative_cols(raw: "pl.DataFrame", nhdr) -> list:
    """Return the cumulative capacity / energy columns present in ``raw``."""
    return [
        getattr(nhdr, attr)
        for attr in _CUMULATIVE_ATTRS
        if getattr(nhdr, attr) in raw.columns
    ]


def _reaccumulate_cumulative(
    raw: "pl.DataFrame", cols: list, source_keys: list, target_keys: list
) -> "pl.DataFrame":
    """Re-accumulate cumulative columns from ``source_keys`` groups to ``target_keys``.

    For each column, the per-row increment within the *source* reset group is
    reconstructed (the first row of a group keeps its own value) and then
    re-accumulated over the *target* group. ``raw`` must already be sorted by
    datapoint. Shared by :func:`normalize_capacity_granularity` (step/test ->
    cycle) and :func:`renumber_cycles` (old cycle -> new cycle).
    """
    if not cols:
        return raw
    # Two passes (polars disallows a window expr nested inside another
    # window's aggregation).
    increments = []
    for col in cols:
        diff = pl.col(col) - pl.col(col).shift(1).over(source_keys)
        increments.append(
            pl.when(diff.is_null()).then(pl.col(col)).otherwise(diff).alias(col)
        )
    raw = raw.with_columns(increments)
    return raw.with_columns(
        [pl.col(col).cum_sum().over(target_keys).alias(col) for col in cols]
    )


# Step types counted as charge / discharge when deciding where a cycle opens
# (see ``renumber_cycles``). Everything else (rest, ir, ocvrlx_*, "") is
# neutral and attaches to the current cycle.
_CHARGE_STEP_TYPES = (
    StepType.CHARGE,
    StepType.CV_CHARGE,
    StepType.TAPER_CHARGE,
    StepType.CHARGE_CV,
)
_DISCHARGE_STEP_TYPES = (
    StepType.DISCHARGE,
    StepType.CV_DISCHARGE,
    StepType.TAPER_DISCHARGE,
    StepType.DISCHARGE_CV,
)


def renumber_cycles(
    data: Data,
    schema: Optional[Schema] = None,
    opening: StepDirection = StepDirection.CHARGE,
    **step_table_kwargs,
) -> Data:
    """Renumber cycles so that every cycle opens with the given step direction.

    Repairs a cycler's cycle counter for tests whose half-cycle ordering does
    not match the cell convention — typically a full cell that starts with a
    lone discharge, where the cycler then reports ``discharge-charge-discharge``
    for cycle 1 or ``discharge-charge`` for every cycle. After renumbering,
    each cycle contains at most one run of ``opening`` steps followed by at most
    one run of the other direction; neutral steps (rest, ir, ocv relaxation)
    attach to the cycle they occur in. A leading run of the *closing*
    direction is kept as the first cycle on its own, so coulombic efficiency
    and curve extraction pair the right half-cycles from the second cycle on.

    The raw cumulative capacity / energy columns are re-accumulated to the new
    cycle boundaries (they stay cycle-cumulative, see
    ``docs/specifications/harmonized-raw.md``), the step table is rebuilt with
    :func:`make_step_table` so its per-step cumulative statistics follow, and
    any existing summary is dropped (call :func:`make_summary` again).

    Args:
        data (Data): The data object (needs ``raw`` and a classified ``steps``).
        schema: The column-header schema to use. Defaults to the native
            cellpy-core schema when not provided.
        opening (StepDirection): The direction that starts a cycle.
            ``StepDirection.CHARGE`` (default) for full cells / cathode
            half-cells, ``StepDirection.DISCHARGE`` for anode half-cells.
        **step_table_kwargs: Forwarded to :func:`make_step_table` when the
            step table is rebuilt (e.g. ``override_step_types``,
            ``raw_limits``). Pass the same arguments the original step table
            was built with.

    Returns:
        Data: The same object with ``raw`` and ``steps`` renumbered (frame types
        preserved — pandas in, pandas out) and ``summary`` set to ``None``.
        Returned untouched when the counter already matches the convention.

    Raises:
        NoDataFound: If ``data.raw`` or ``data.steps`` is missing.
        ValueError: If required columns are missing, if the step table carries
            ``ustep`` rows, or if ``(test_id, cycle_num, step_num)`` does not
            identify a single step row.

    Note:
        Cycle numbering restarts from each test's original first cycle number
        (``0``- or ``1``-based input stays that way). A lone leading discharge
        under ``TestMode.NORMAL`` yields ``coulombic_efficiency = inf`` for that
        first cycle (``discharge / 0``); that is the honest value and is left to
        the consumer. Apply this after the raw data is complete — incremental
        appends (:func:`cellpycore.merge.update_data`) key on the cycler's own
        counter.
    """
    if schema is None:
        schema = default_schema()
    nhdr, shdr = schema.raw, schema.step
    opening = StepDirection(opening)
    open_sign = 1 if opening == StepDirection.CHARGE else -1

    _require_frame(data.raw, "raw")
    _require_frame(data.steps, "steps")
    raw = data.raw
    was_pandas = not isinstance(raw, pl.DataFrame)
    if was_pandas:
        raw = pl.from_pandas(raw)
    steps = data.steps
    if not isinstance(steps, pl.DataFrame):
        steps = pl.from_pandas(steps)
    _require_columns(
        raw,
        {
            "datapoint_num": nhdr.datapoint_num,
            "cycle_num": nhdr.cycle_num,
            "step_num": nhdr.step_num,
        },
        "raw",
    )
    _require_columns(
        steps,
        {
            "cycle_num": shdr.cycle_num,
            "step_num": shdr.step_num,
            "step_type": shdr.step_type,
            "datapoint_num_first": shdr.datapoint_num_first,
        },
        "steps",
    )
    if "ustep" in steps.columns:
        raise ValueError(
            "renumber_cycles needs a step table built without usteps "
            "(ustep rows cannot be mapped back onto the raw frame)"
        )

    raw = _ensure_test_id(raw, nhdr.test_id).sort(nhdr.datapoint_num)
    steps = _ensure_test_id(steps, shdr.test_id).sort(
        [shdr.test_id, shdr.datapoint_num_first]
    )
    tid = shdr.test_id

    # Direction per step: +1 charge, -1 discharge, 0 neutral. A new cycle opens
    # where an ``opening`` step follows the last non-neutral step of the other
    # direction. The first step of a test is never a boundary, so a leading run
    # of closing steps becomes a cycle of its own.
    direction = (
        pl.when(pl.col(shdr.step_type).is_in([str(t) for t in _CHARGE_STEP_TYPES]))
        .then(1)
        .when(pl.col(shdr.step_type).is_in([str(t) for t in _DISCHARGE_STEP_TYPES]))
        .then(-1)
        .otherwise(0)
    )
    steps = steps.with_columns(direction.alias("__dir"))
    steps = steps.with_columns(
        pl.when(pl.col("__dir") != 0)
        .then(pl.col("__dir"))
        .otherwise(None)
        .forward_fill()
        .over(tid)
        .alias("__prev")
    )
    steps = steps.with_columns(pl.col("__prev").shift(1).over(tid))
    boundary = (pl.col("__dir") == open_sign) & (pl.col("__prev") == -open_sign)
    steps = steps.with_columns(
        (
            pl.col(shdr.cycle_num).min().over(tid)
            + boundary.cast(pl.Int64).cum_sum().over(tid)
        ).alias("__new_cycle")
    )

    mapping_keys = [tid, shdr.cycle_num, shdr.step_num]
    # The two rows of a split CCCV step go in the same direction, so they map to
    # the same new cycle and collapse into one.
    mapping = steps.select([*mapping_keys, "__new_cycle"]).unique(maintain_order=True)
    if mapping.n_unique(subset=mapping_keys) != mapping.height:
        raise ValueError(
            "renumber_cycles needs (test_id, cycle_num, step_num) to identify a "
            "single step row; the step table has duplicate keys"
        )
    if (mapping["__new_cycle"] == mapping[shdr.cycle_num]).all():
        logger.debug("renumber_cycles: cycle counter already matches; no-op")
        return data

    # Map the new cycle number onto the raw rows. Rows without a step row
    # (e.g. ``skip_steps``) inherit the preceding row's cycle, else keep theirs.
    raw = raw.join(
        mapping,
        left_on=[nhdr.test_id, nhdr.cycle_num, nhdr.step_num],
        right_on=mapping_keys,
        how="left",
    )
    raw = raw.with_columns(
        pl.col("__new_cycle")
        .forward_fill()
        .over(nhdr.test_id)
        .fill_null(pl.col(nhdr.cycle_num))
        .cast(raw.schema[nhdr.cycle_num])
    )
    raw = _reaccumulate_cumulative(
        raw,
        _present_cumulative_cols(raw, nhdr),
        [nhdr.test_id, nhdr.cycle_num],
        [nhdr.test_id, "__new_cycle"],
    )
    raw = raw.with_columns(pl.col("__new_cycle").alias(nhdr.cycle_num)).drop(
        "__new_cycle"
    )

    n_old = mapping[shdr.cycle_num].n_unique()
    n_new = mapping["__new_cycle"].n_unique()
    logger.info(f"renumber_cycles: {n_old} -> {n_new} cycles (opening={opening.value})")

    data.raw = raw.to_pandas() if was_pandas else raw
    if data.summary is not None:
        logger.info("renumber_cycles: dropping stale summary; rerun make_summary")
        data.summary = None
    return make_step_table(data, schema=schema, **step_table_kwargs)


def _delta_expr(base: str) -> pl.Expr:
    """Per-step delta in percent (mirrors legacy cellpy's ``delta``).

    ``100 * last`` when the step starts at zero, else
    ``100 * (last - first) / abs(first)``.
    """
    first = pl.col(f"{base}_first")
    last = pl.col(f"{base}_last")
    return (
        pl.when(first == 0.0)
        .then(100.0 * last)
        .otherwise(100.0 * (last - first) / first.abs())
        .alias(f"{base}_delta")
    )


def _classify_from_specifications(step_specifications, short: bool, nhdr) -> pl.Expr:
    """Build a step-type expression from explicit step specifications."""
    expr = pl.lit("")
    for row in step_specifications.itertuples():
        if short:
            mask = pl.col(nhdr.step_num) == row.step
        else:
            mask = (pl.col(nhdr.step_num) == row.step) & (
                pl.col(nhdr.cycle_num) == row.cycle
            )
        expr = pl.when(mask).then(pl.lit(row.type)).otherwise(expr)
    return expr


def _resolve_raw_limits(raw_limits: Optional[dict], override: Optional[dict]) -> dict:
    """Return the raw limits with the overridden ones replaced.

    An override of ``0`` counts, it does not fall back to the default.
    """
    if raw_limits is None:
        raw_limits = DEFAULT_RAW_LIMITS
    return {**raw_limits, **(override or {})}


def _classify_steps(
    bases: set,
    step_specifications,
    short: bool,
    override_step_types: Optional[dict],
    override_raw_limits: Optional[dict],
    raw_limits: dict,
    nhdr,
) -> pl.Expr:
    """Return a polars expression classifying each step into a step type.

    Mirrors legacy cellpy's threshold logic; later rules win (so e.g. ``ir``
    overrides ``rest``). Returns ``""`` for steps that match no rule.
    """
    if step_specifications is not None:
        return _classify_from_specifications(step_specifications, short, nhdr)

    # Need the current/potential/capacity aggregates to classify; if the raw
    # frame lacks them, leave every step uncategorized.
    required = {"current", "potential", "charge_capacity", "discharge_capacity"}
    if not required <= bases:
        return pl.lit("")

    limits = _resolve_raw_limits(raw_limits, override_raw_limits)
    current_hard = limits["current_hard"]
    stable_current_soft = limits["stable_current_soft"]
    stable_voltage_hard = limits["stable_voltage_hard"]
    stable_charge_hard = limits["stable_charge_hard"]

    cur_mean = pl.col("current_mean")
    cur_min = pl.col("current_min")
    cur_max = pl.col("current_max")
    cur_delta = pl.col("current_delta")
    v_delta = pl.col("potential_delta")
    ch_delta = pl.col("charge_capacity_delta")
    dch_delta = pl.col("discharge_capacity_delta")

    m_no_cur = (cur_max.abs() + cur_min.abs()) < current_hard / 2
    m_v_down = v_delta < -stable_voltage_hard
    m_v_up = v_delta > stable_voltage_hard
    m_v_stable = v_delta.abs() < stable_voltage_hard
    # current_delta is signed. A taper approaches zero from either side
    # without reversing polarity anywhere in the step.
    m_cur_down = ((cur_min >= 0) & (cur_delta < -stable_current_soft)) | (
        (cur_max <= 0) & (cur_delta > stable_current_soft)
    )
    m_cur_neg = cur_mean < -current_hard
    m_cur_pos = cur_mean > current_hard
    m_ch_changed = ch_delta.abs() > stable_charge_hard
    m_dch_changed = dch_delta.abs() > stable_charge_hard
    m_no_change = (v_delta == 0) & (cur_delta == 0) & (ch_delta == 0) & (dch_delta == 0)

    # Order matters: later rules override earlier ones (matches legacy cellpy).
    rules = [
        (m_no_cur & m_v_stable, "rest"),
        (m_no_cur & m_v_up, "ocvrlx_up"),
        (m_no_cur & m_v_down, "ocvrlx_down"),
        (m_dch_changed & m_cur_neg, "discharge"),
        (m_ch_changed & m_cur_pos, "charge"),
        (m_v_stable & m_cur_neg & m_cur_down, "cv_discharge"),
        (m_v_stable & m_cur_pos & m_cur_down, "cv_charge"),
        (m_no_change, "ir"),
    ]
    expr = pl.lit("")
    for mask, label in rules:
        expr = pl.when(mask).then(pl.lit(label)).otherwise(expr)

    if override_step_types:
        for step_no, stype in override_step_types.items():
            expr = (
                pl.when(pl.col(nhdr.step_num) == step_no)
                .then(pl.lit(stype))
                .otherwise(expr)
            )
    return expr


def _mark_cv_sub_steps(step_type: str, sub_step: str) -> pl.Expr:
    """Return the step type, as ``cv_*`` for the CV part of a split CCCV step.

    The split has already established that these rows are at constant voltage.
    The classifier can miss that when the potential is close to zero, and an
    override or a step specification names the step as a whole.
    """
    kind, current = pl.col(step_type), pl.col("current_mean")
    is_cv = pl.col(sub_step) == CV_SUB_STEP
    return (
        pl.when(is_cv & kind.is_in([*map(str, _CHARGE_STEP_TYPES), ""]) & (current > 0))
        .then(pl.lit(str(StepType.CV_CHARGE)))
        .when(
            is_cv & kind.is_in([*map(str, _DISCHARGE_STEP_TYPES), ""]) & (current < 0)
        )
        .then(pl.lit(str(StepType.CV_DISCHARGE)))
        .otherwise(kind)
        .alias(step_type)
    )


def make_step_table(
    data: Data,
    schema: Optional[Schema] = None,
    step_specifications=None,
    short=False,
    override_step_types=None,
    override_raw_limits=None,
    usteps=False,
    skip_steps=None,
    sort_rows=True,
    from_data_point=None,
    raw_limits: Optional[dict] = None,
    cccv_split: Union[bool, Sequence[int]] = False,
) -> Union[Data, DataFrame]:
    """Create a table (v.5) that contains summary information for each step.

    This function creates a table containing information about the
    different steps for each cycle and, based on that, decides what type of
    step it is (e.g. charge) for each cycle.

    The format of the steps is:

    - index: cycleno - stepno - sub-step-no - ustep
    - Time info: average, stdev, max, min, start, end, delta
    - Logging info: average, stdev, max, min, start, end, delta
    - Current info: average, stdev, max, min, start, end, delta
    - Voltage info: average,  stdev, max, min, start, end, delta
    - Type: (from pre-defined list) - SubType
    - Info: not used.

    Args:
        data (core.Data): The data object.
        schema: The column-header schema to use. Defaults to the native
            cellpy-core schema when not provided.
        step_specifications (pandas.DataFrame): step specifications
        short (bool): step specifications in short format
        override_step_types (dict): override the provided step types, for example set all
            steps with step number 5 to "charge" by providing {5: "charge"}.
        override_raw_limits (dict): override the instrument limits (resolution), for example set
            'current_hard' to 0.1 by providing {'current_hard': 0.1}.
        usteps (bool): investigate all steps including same steps within
            one cycle (this is useful for e.g. GITT).
        skip_steps (list of integers): list of step numbers that should not
            be processed (future feature - not used yet).
        sort_rows (bool): sort the rows after processing.
        from_data_point (int): first data point to use.
        raw_limits (dict): the raw limits (resolution) for the instrument.
            Defaults to a fresh copy of ``DEFAULT_RAW_LIMITS``.
        cccv_split (bool or list of integers): split steps that are constant
            current followed by constant voltage into two rows with the same
            step number: sub-step 1 (``charge`` / ``discharge``) and sub-step 2
            (``cv_charge`` / ``cv_discharge``). ``True`` looks at all steps, a
            list only at those step numbers. Steps without a CV part keep their
            single row. See :func:`cellpycore.cccv.label_cccv_substeps`.

    Note:
        Per-step statistic columns are emitted as ``<base>_<stat>`` (fixed engine
        contract). Only group keys and ``step_type`` honour injected ``StepCols``
        renames. See ``config.StepCols`` for the full contract.

    Note:
        The per-step C-rate (``c_rate`` / legacy ``rate_avr``) is *not* part of
        the base step table; append it with :func:`add_step_c_rate` when needed
        (e.g. before :func:`c_rates_to_summary`).

    Returns:
        core.Data: The data object with the step table added if from_data_point is None,
          otherwise the step table is returned as a DataFrame.

    Raises:
        NoDataFound: If ``data.raw`` is missing.
        ValueError: If the raw frame lacks required columns (datapoint,
            cycle or step numbers).
    """
    if schema is None:
        schema = default_schema()
    nhdr = schema.raw

    _require_frame(data.raw, "raw")
    raw = data.raw
    # The engine is polars-native; accept a pandas frame for convenience.
    if not isinstance(raw, pl.DataFrame):
        raw = pl.from_pandas(raw)
    _require_step_key_columns(raw, nhdr)

    if from_data_point is not None:
        raw = raw.filter(pl.col(nhdr.datapoint_num) >= from_data_point)

    # One code path for whole-table and chunked use: aggregate the raw rows
    # into the mergeable per-step state, then finish that into the step table.
    if skip_steps is not None:
        logger.debug(f"omitting steps {skip_steps}")
    if cccv_split is not False:
        raw = label_cccv_substeps(
            raw,
            schema=schema,
            step_numbers=None if cccv_split is True else cccv_split,
            raw_limits=_resolve_raw_limits(raw_limits, override_raw_limits),
        )
    state = partial_step_stats(raw, schema=schema, usteps=usteps, skip_steps=skip_steps)
    steps = finish_step_stats(
        state,
        schema=schema,
        step_specifications=step_specifications,
        short=short,
        override_step_types=override_step_types,
        override_raw_limits=override_raw_limits,
        sort_rows=sort_rows,
        raw_limits=raw_limits,
    )

    if from_data_point is not None:
        return steps
    data.steps = steps
    return data


def _finished_stat_expr(base: str, stat: str) -> pl.Expr:
    """Return the step-table column ``<base>_<stat>`` from the state columns.

    Every statistic is carried in the state as is, except ``std``: the state
    holds the (mergeable) sample variance, whose square root is the standard
    deviation polars' ``std()`` gives (``ddof=1``, null for fewer than two
    values).
    """
    if stat == "std":
        return pl.col(f"{base}_var").sqrt().alias(f"{base}_std")
    return pl.col(f"{base}_{stat}")


def finish_step_stats(
    state: "pl.DataFrame",
    *,
    schema: Optional[Schema] = None,
    step_specifications=None,
    short=False,
    override_step_types=None,
    override_raw_limits=None,
    sort_rows=True,
    raw_limits: Optional[dict] = None,
) -> "pl.DataFrame":
    """Turn a mergeable per-step state into the step table.

    This is the second half of :func:`make_step_table`: it takes the state
    made by :func:`~cellpycore.step_stats.partial_step_stats` (possibly folded
    over many raw chunks with :func:`~cellpycore.step_stats.merge_step_stats`)
    and adds what a step table needs on top of the aggregates: ``std``, the
    ``delta`` columns, the step classification and the step-schema key names.
    The state is not modified, so it can be merged further and finished again.

    States of disjoint sets of step groups (e.g. different cycles) may be
    finished separately and the resulting tables concatenated.

    Args:
        state: The state frame (see :mod:`cellpycore.step_stats`).
        schema: The column-header schema the state was built with. Defaults to
            the native cellpy-core schema when not provided.
        step_specifications (pandas.DataFrame): step specifications
        short (bool): step specifications in short format
        override_step_types (dict): override the provided step types, for
            example set all steps with step number 5 to "charge" by providing
            {5: "charge"}.
        override_raw_limits (dict): override the instrument limits
            (resolution), for example set 'current_hard' to 0.1 by providing
            {'current_hard': 0.1}.
        sort_rows (bool): sort the rows by the start time of the steps.
        raw_limits (dict): the raw limits (resolution) for the instrument.
            Defaults to a fresh copy of ``DEFAULT_RAW_LIMITS``.

    Returns:
        The step table, identical in columns, dtypes and row order to what
        :func:`make_step_table` returns for the same raw rows. The per-step
        C-rate is not included; append it with :func:`add_step_c_rate` (on a
        ``Data`` object) when needed.
    """
    if schema is None:
        schema = default_schema()
    if raw_limits is None:
        raw_limits = asdict(CellpyLimits())
    nhdr = schema.raw
    shdr = schema.step

    keys = state_keys(state, nhdr)
    bases = state_bases(state)
    stat_exprs = [_finished_stat_expr(base, stat) for base in bases for stat in _STATS]
    # Mirror pandas groupby key ordering (ascending) for stable row positions.
    steps = state.sort(keys).select(keys + stat_exprs)
    steps = steps.with_columns([_delta_expr(base) for base in bases])

    step_type = _classify_steps(
        set(bases),
        step_specifications,
        short,
        override_step_types,
        override_raw_limits,
        raw_limits,
        nhdr,
    )
    steps = steps.with_columns(
        step_type.alias(shdr.step_type),
        pl.lit(None, dtype=pl.Utf8).alias(shdr.sub_step_type),
        pl.lit("").alias("info"),
    )
    if "current" in bases:
        steps = steps.with_columns(
            _mark_cv_sub_steps(shdr.step_type, sub_step_column(nhdr))
        )

    n_uncategorized = steps.filter(pl.col(shdr.step_type) == "").height
    if n_uncategorized:
        logger.warning(
            f"found {n_uncategorized}:{steps.height} non-categorized steps "
            "(please, check your raw-limits)"
        )

    # Rename group-key columns to the (native) step schema names.
    rename_keys = {
        nhdr.cycle_num: shdr.cycle_num,
        nhdr.step_num: shdr.step_num,
        sub_step_column(nhdr): shdr.sub_step_num,
    }
    if nhdr.test_id != shdr.test_id:
        rename_keys[nhdr.test_id] = shdr.test_id
    steps = steps.rename(rename_keys)

    if sort_rows and "test_time_first" in steps.columns:
        logger.debug("sorting the step rows")
        steps = steps.sort("test_time_first")
    return steps


def _resolve_nom_cap_abs(nom_cap_abs: float, nom_cap: Optional[float]) -> float:
    """Resolve the deprecated ``nom_cap`` keyword alias (issue #99).

    When the caller passes the old ``nom_cap`` keyword, emit a
    ``DeprecationWarning`` and honour it; otherwise return ``nom_cap_abs``.
    """
    if nom_cap is not None:
        warnings.warn(
            "`nom_cap` is deprecated; use `nom_cap_abs` instead",
            DeprecationWarning,
            stacklevel=3,
        )
        return nom_cap
    return nom_cap_abs


def _resolve_specific_conversion_factors(
    specific_conversion_factors: Optional[dict],
    specific_converters: Optional[dict],
) -> Optional[dict]:
    """Resolve the deprecated ``specific_converters`` keyword alias.

    When the caller passes the old ``specific_converters`` keyword, emit a
    ``DeprecationWarning`` and honour it; otherwise return
    ``specific_conversion_factors``.
    """
    if specific_converters is not None:
        warnings.warn(
            "`specific_converters` is deprecated; use `specific_conversion_factors` instead",
            DeprecationWarning,
            stacklevel=3,
        )
        return specific_converters
    return specific_conversion_factors


def _step_c_rate_expr(shdr: StepCols, nom_cap_abs: float) -> "pl.Expr":
    """Expression for the per-step C-rate (legacy ``rate_avr``).

    ``c_rate = abs(round(current_mean / nom_cap_abs, DIGITS_C_RATE))``; the
    absolute nominal capacity is supplied by the caller (by value).
    """
    return (
        (pl.col("current_mean") / nom_cap_abs)
        .round(DIGITS_C_RATE)
        .abs()
        .alias(shdr.c_rate)
    )


def add_step_c_rate(
    data: Data,
    schema: Optional[Schema] = None,
    nom_cap_abs: float = 1.0,
    *,
    nom_cap: Optional[float] = None,
) -> Data:
    """Append the per-step C-rate (``c_rate`` / legacy ``rate_avr``) to the steps.

    Separate opt-in step after :func:`make_step_table` (mirroring the
    post-summary helpers such as :func:`c_rates_to_summary`): computes
    ``abs(round(current_mean / nom_cap_abs, DIGITS_C_RATE))`` for each step row
    and adds it as the ``c_rate`` column of ``data.steps``.

    Args:
        data (core.Data): The data object (needs ``steps`` with a
            ``current_mean`` column).
        schema: The column-header schema to use. Defaults to the native
            cellpy-core schema when not provided.
        nom_cap_abs (float): The absolute nominal capacity (same unit as the
            raw capacity columns, e.g. Ah) used to compute the C-rate.
            Supplied by the caller (by value) so this function needs no unit
            handling. Defaults to 1.0.
        nom_cap (float): Deprecated alias for ``nom_cap_abs``.

    Returns:
        core.Data: The data object with the ``c_rate`` column added to the steps.

    Raises:
        NoDataFound: If ``data.steps`` is missing.
        ValueError: If the step table lacks the ``current_mean`` column.
    """
    nom_cap_abs = _resolve_nom_cap_abs(nom_cap_abs, nom_cap)
    if schema is None:
        schema = default_schema()
    shdr = schema.step

    _require_frame(data.steps, "steps")
    steps = data.steps
    # The engine is polars-native; accept a pandas frame for convenience.
    if not isinstance(steps, pl.DataFrame):
        steps = pl.from_pandas(steps)
    if "current_mean" not in steps.columns:
        raise ValueError("steps missing required column(s): current_mean")

    data.steps = steps.with_columns(_step_c_rate_expr(shdr, nom_cap_abs))
    return data


def _add_end_potentials(summary: "pl.DataFrame", steps: "pl.DataFrame", schema: Schema):
    """Join per-cycle end-of-charge / end-of-discharge potentials onto ``summary``.

    Mirrors legacy ``end_voltage_to_summary``: the last charge/discharge step in
    each cycle (ordered by ``test_time_first``) contributes its ``potential_last``.
    The CV part of a split CCCV step is the end of that step, so it counts too.
    """
    shdr, chdr = schema.step, schema.cycle
    steps_sorted = steps.sort(shdr.test_time_first)

    group_keys = _group_keys(steps, [shdr.cycle_num], shdr.test_id)
    # Join on the per-test key too, but only when the summary also carries it
    # (aligned with the step frame; see ``use_tid`` in ``make_summary``).
    join_on = (
        [chdr.test_id, chdr.cycle_num]
        if shdr.test_id in steps.columns and chdr.test_id in summary.columns
        else [chdr.cycle_num]
    )

    if shdr.sub_step_num in steps.columns:
        is_split_cv = pl.col(shdr.sub_step_num) == CV_SUB_STEP
    else:
        is_split_cv = pl.lit(False)

    def _end(prefix: str, out_name: str) -> "pl.DataFrame":
        step_type = pl.col(shdr.step_type)
        return (
            steps_sorted.filter(
                step_type.str.starts_with(prefix)
                | (is_split_cv & (step_type == f"cv_{prefix}"))
            )
            .group_by(group_keys, maintain_order=True)
            .agg(pl.col(shdr.potential_last).last().alias(out_name))
        )

    discharge_end = _end("discharge", chdr.potential_end_discharge)
    charge_end = _end("charge", chdr.potential_end_charge)
    summary = summary.join(discharge_end, on=join_on, how="left")
    summary = summary.join(charge_end, on=join_on, how="left")
    return summary


def _subtract_excluded_step_deltas(
    summary: "pl.DataFrame",
    steps: "pl.DataFrame",
    schema: Schema,
    exclude_step_types: Sequence[str],
    use_tid: bool,
) -> "pl.DataFrame":
    """Subtract excluded steps' per-cycle capacity deltas from the summary.

    Ports the exclusion math of the removed pandas ``summary_selector_exluder``
    (issue #54): capacities are cycle-cumulative, so removing steps from the
    summary is not row selection — instead each excluded step's contribution
    (``last - first``, summed per cycle) is subtracted from the cycle-end
    charge / discharge capacities, producing a summary "as if" those steps
    never happened. Steps are excluded when their ``step_type`` starts with any
    of the given prefixes (e.g. ``"cv_"`` matches ``cv_charge`` and
    ``cv_discharge``). Cycles without any excluded step get a zero correction.

    Only the capacity columns are corrected: the legacy implementation also
    adjusted the selected raw rows' current / voltage, but those values feed
    nothing that survives in the native summary (end potentials come from the
    step table).
    """
    shdr, chdr = schema.step, schema.cycle

    mask = pl.any_horizontal(
        [pl.col(shdr.step_type).str.starts_with(p) for p in exclude_step_types]
    )
    group_keys = _group_keys(steps, [shdr.cycle_num], shdr.test_id)
    corrections = (
        steps.filter(mask)
        .group_by(group_keys, maintain_order=True)
        .agg(
            (pl.col(shdr.charge_capacity_last) - pl.col(shdr.charge_capacity_first))
            .sum()
            .alias("__excl_charge"),
            (
                pl.col(shdr.discharge_capacity_last)
                - pl.col(shdr.discharge_capacity_first)
            )
            .sum()
            .alias("__excl_discharge"),
        )
    )

    left_on = [chdr.test_id, chdr.cycle_num] if use_tid else [chdr.cycle_num]
    right_on = [shdr.test_id, shdr.cycle_num] if use_tid else [shdr.cycle_num]
    summary = summary.join(corrections, left_on=left_on, right_on=right_on, how="left")
    summary = summary.with_columns(
        (pl.col(chdr.charge_capacity) - pl.col("__excl_charge").fill_null(0.0)).alias(
            chdr.charge_capacity
        ),
        (
            pl.col(chdr.discharge_capacity) - pl.col("__excl_discharge").fill_null(0.0)
        ).alias(chdr.discharge_capacity),
    )
    return summary.drop(["__excl_charge", "__excl_discharge"])


def make_summary(
    data: Data,
    schema: Optional[Schema] = None,
    final_data_points: Optional[Sequence] = None,
    test_mode: TestMode = TestMode.NORMAL,
    exclude_step_types: Optional[Sequence[str]] = None,
) -> Data:
    """Polars-native per-cycle summary (the clean native ``CycleCols`` subset).

    One row per cycle, built from the cycle-end raw values plus the step table.
    Capacities are cycle-cumulative per direction, so the cycle-end raw value is
    the per-cycle total.

    Args:
        data (Data): The data object (needs ``raw`` and ``steps``).
        schema: The column-header schema to use. Defaults to the native
            cellpy-core schema when not provided.
        final_data_points: Optional explicit cycle-end datapoints (one per cycle);
            computed from the step table when not given.
        test_mode (TestMode): Cell convention. ``TestMode.NORMAL`` (full-/cathode
            cell, charge first) uses ``CE = 100*discharge/charge`` and
            ``coulombic_difference = charge - discharge``. ``TestMode.INVERTED``
            (anode half-cell, discharge first) flips the reference electrode so
            ``CE = 100*charge/discharge`` and ``coulombic_difference =
            discharge - charge`` (mirrors legacy ``cycle_mode == "anode"``).
        exclude_step_types: Optional step-type prefixes to exclude from the
            summary (e.g. ``["cv_"]`` for a non-CV summary). The excluded
            steps' per-cycle capacity deltas are subtracted from the cycle-end
            values before any derived column is computed (see
            ``_subtract_excluded_step_deltas``). ``None`` (the default) leaves
            the summary untouched.

    Returns:
        Data: The data object with the per-cycle ``summary`` added.

    Raises:
        NoDataFound: If ``data.raw`` or ``data.steps`` is missing.
        ValueError: If the raw or step frame lacks required columns.

    Note:
        The legacy-only summary columns (cumulated CE, shifted capacities, RIC)
        are deliberately **not** produced here; the legacy bridge
        (``OldCellpyCellCore``) adds those for cellpy compatibility.
    """
    if schema is None:
        schema = default_schema()
    nhdr, shdr, chdr = schema.raw, schema.step, schema.cycle

    _require_frame(data.raw, "raw")
    _require_frame(data.steps, "steps")
    raw = data.raw
    if not isinstance(raw, pl.DataFrame):
        raw = pl.from_pandas(raw)
    steps = data.steps
    if not isinstance(steps, pl.DataFrame):
        steps = pl.from_pandas(steps)
    _require_columns(
        raw,
        {
            "datapoint_num": nhdr.datapoint_num,
            "cycle_num": nhdr.cycle_num,
            "test_time": nhdr.test_time,
            "cumulative_charge_capacity": nhdr.cumulative_charge_capacity,
            "cumulative_discharge_capacity": nhdr.cumulative_discharge_capacity,
        },
        "raw",
    )
    _require_columns(
        steps,
        {
            "cycle_num": shdr.cycle_num,
            "datapoint_num_last": shdr.datapoint_num_last,
        },
        "steps",
    )

    raw = _ensure_test_id(raw, nhdr.test_id)

    # Use the per-test key only when both the raw and the step frames carry it, so
    # cumulations/joins stay isolated per test. When the step frame lacks it (e.g.
    # the rebuilt native steps in the legacy summary bridge), fall back to
    # cycle-only behaviour, byte-identical to the single-test path.
    use_tid = nhdr.test_id in raw.columns and shdr.test_id in steps.columns

    # cycle-end datapoint per cycle = the last step's last datapoint
    if final_data_points is None:
        finals = (
            steps.sort(shdr.datapoint_num_last)
            .group_by(
                _group_keys(steps, [shdr.cycle_num], shdr.test_id),
                maintain_order=True,
            )
            .agg(pl.col(shdr.datapoint_num_last).last().alias("__fp"))
        )
        final_data_points = finals["__fp"].to_list()

    sort_keys = [nhdr.test_id, nhdr.cycle_num] if use_tid else [nhdr.cycle_num]
    selected = raw.filter(
        pl.col(nhdr.datapoint_num).is_in(list(final_data_points))
    ).sort(sort_keys)

    select_exprs = [
        pl.col(nhdr.cycle_num).alias(chdr.cycle_num),
        pl.col(nhdr.datapoint_num).alias(chdr.datapoint_num_last),
        pl.col(nhdr.test_time).alias(chdr.last_test_time),
        pl.col(nhdr.cumulative_charge_capacity).alias(chdr.charge_capacity),
        pl.col(nhdr.cumulative_discharge_capacity).alias(chdr.discharge_capacity),
    ]
    if use_tid:
        select_exprs.insert(0, pl.col(nhdr.test_id).alias(chdr.test_id))
    summary = selected.select(select_exprs)

    # Correct the cycle-end capacities before deriving CE / losses / cumulated
    # columns, so every downstream column reflects the exclusion (the removed
    # pandas implementation corrected the selected raw rows at the same stage).
    if exclude_step_types:
        summary = _subtract_excluded_step_deltas(
            summary, steps, schema, exclude_step_types, use_tid
        )

    # Per-test cumulations / shifts: window over ``test_id`` so a merged object
    # never carries capacity/CE from one test into the next.
    def _per_test(expr: pl.Expr) -> pl.Expr:
        return expr.over(chdr.test_id) if use_tid else expr

    cc = pl.col(chdr.charge_capacity)
    dc = pl.col(chdr.discharge_capacity)
    # Coulombic efficiency / difference are referenced to the *first* step of the
    # cycle: charge for NORMAL (cathode/full), discharge for INVERTED (anode).
    # Capacity-loss columns are per-direction and mode-independent.
    if test_mode == TestMode.INVERTED:
        coulombic_efficiency = (100.0 * cc / dc).alias(chdr.coulombic_efficiency)
        coulombic_difference = (dc - cc).alias(chdr.coulombic_difference)
    else:
        coulombic_efficiency = (100.0 * dc / cc).alias(chdr.coulombic_efficiency)
        coulombic_difference = (cc - dc).alias(chdr.coulombic_difference)
    summary = summary.with_columns(
        coulombic_efficiency,
        coulombic_difference,
        (_per_test(cc.shift(1)) - cc).alias(chdr.charge_capacity_loss),
        (_per_test(dc.shift(1)) - dc).alias(chdr.discharge_capacity_loss),
    )
    summary = summary.with_columns(
        _per_test(cc.cum_sum()).alias(chdr.test_cumulated_charge_capacity),
        _per_test(dc.cum_sum()).alias(chdr.test_cumulated_discharge_capacity),
        _per_test(pl.col(chdr.coulombic_difference).cum_sum()).alias(
            chdr.test_cumulated_coulombic_difference
        ),
        _per_test(pl.col(chdr.charge_capacity_loss).cum_sum()).alias(
            chdr.test_cumulated_charge_capacity_loss
        ),
        _per_test(pl.col(chdr.discharge_capacity_loss).cum_sum()).alias(
            chdr.test_cumulated_discharge_capacity_loss
        ),
    )

    summary = _add_end_potentials(summary, steps, schema)
    data.summary = summary
    return data


def generate_specific_summary_columns(
    data: Data,
    mode: str,
    specific_columns: Sequence,
    specific_converter: float,
) -> Data:
    """Generate specific (per mass / area / volume) summary columns.

    Polars-native: for each source column ``col`` present in the summary, add a
    ``{col}_{mode}`` column equal to ``specific_converter * col``.

    The unit conversion is handled by value: the caller computes the conversion
    factor (e.g. via the consumer's own pint-based machinery) and passes it in,
    so this function does no unit handling itself.

    Args:
        data (Data): The data object.
        mode (str): The mode of the data (``"gravimetric"``, ``"areal"`` or
            ``"absolute"``).
        specific_columns (Sequence): The columns to generate specific summary
            columns for. Columns missing from the summary are skipped.
        specific_converter (float): The precomputed conversion factor to multiply
            the absolute columns by to obtain the specific (per mode) values.

    Returns:
        Data: The data object with the specific summary columns added to the summary.
    """
    # The engine is polars-native; accept a pandas frame for convenience.
    summary = data.summary
    if not isinstance(summary, pl.DataFrame):
        summary = pl.from_pandas(summary)
    exprs = [
        (specific_converter * pl.col(col)).alias(f"{col}_{mode}")
        for col in specific_columns
        if col in summary.columns
    ]
    data.summary = summary.with_columns(exprs)
    return data


def _calculate_nominal_capacity_from_cycles(
    summary: DataFrame,
    schema: Schema,
    normalization_cycles: Union[Sequence, int],
    step_txt: str,
) -> float:
    """Calculate nominal capacity from specified normalization cycles.

    Polars-native: averages ``step_txt`` over the rows whose cycle number is in
    ``normalization_cycles``.

    Args:
        summary: The summary ``polars.DataFrame`` containing cycle data.
        schema: The column-header schema to use.
        normalization_cycles: The cycles to use for normalization (``int`` or sequence).
        step_txt: The header string for the capacity column to average.

    Returns:
        float: The calculated nominal capacity (``1.0`` if no reference cycle matches).
    """
    logger.info(
        f"Using these cycles for finding the nominal capacity: {normalization_cycles}"
    )
    if not isinstance(normalization_cycles, (list, tuple)):
        normalization_cycles = [normalization_cycles]

    cap_ref = summary.filter(
        pl.col(schema.cycle.cycle_num).is_in(list(normalization_cycles))
    )[step_txt]
    if cap_ref.len() > 0:
        nom_cap = cap_ref.mean()
    else:
        logger.info("Empty reference cycle(s)")
        nom_cap = 1.0  # Default fallback value

    return nom_cap


def equivalent_cycles_to_summary(
    data: Data,
    schema: Optional[Schema] = None,
    nom_cap_abs: float = 1.0,
    normalization_cycles: Union[Sequence, int, None] = None,
    step_txt: Optional[str] = None,
    *,
    nom_cap: Optional[float] = None,
) -> Data:
    """Add the ``normalized_cycle_index`` (equivalent cycles) column to the summary.

    Polars-native:
    ``normalized_cycle_index = cum_sum(charge_capacity) / nom_cap_abs``, in
    summary row order. It keeps counting across ``test_id`` so it works as a
    life axis on a cell with many tests (jepegit/cellpy#1296). The per-test
    ``test_cumulated_charge_capacity`` still restarts at each test; for a
    single test the two give the same value.

    Args:
        data (Data): The data object.
        schema: The column-header schema to use. Defaults to the native
            cellpy-core schema when not provided.
        nom_cap_abs (float): The absolute nominal capacity (default: 1.0).
        normalization_cycles (Union[Sequence, int, None]): The cycles for
            normalization; when given, ``nom_cap_abs`` is derived from them.
        step_txt (str): The summary capacity column used to derive
            ``nom_cap_abs`` from ``normalization_cycles`` (defaults to the
            native cycle charge-capacity column).
        nom_cap (float): Deprecated alias for ``nom_cap_abs``.

    Returns:
        Data: The data object with ``normalized_cycle_index`` added to the summary.
    """
    nom_cap_abs = _resolve_nom_cap_abs(nom_cap_abs, nom_cap)
    if schema is None:
        schema = default_schema()
    headers_summary = schema.cycle

    if step_txt is None:
        step_txt = headers_summary.charge_capacity

    # The engine is polars-native; accept a pandas frame for convenience.
    summary = data.summary
    if not isinstance(summary, pl.DataFrame):
        summary = pl.from_pandas(summary)

    if normalization_cycles is not None:
        nom_cap_abs = _calculate_nominal_capacity_from_cycles(
            summary, schema, normalization_cycles, step_txt
        )

    data.summary = summary.with_columns(
        (pl.col(headers_summary.charge_capacity).cum_sum() / nom_cap_abs).alias(
            headers_summary.normalized_cycle_index
        )
    )
    return data


def throughput_to_raw(
    data: Data,
    schema: Optional[Schema] = None,
    nom_cap_abs: float = 1.0,
    conversion_factor: float = 1.0,
    *,
    nom_cap: Optional[float] = None,
) -> Data:
    """Add cumulative capacity throughput and equivalent full cycles to the raw frame.

    Polars-native. Integrates the absolute current over test time
    (trapezoidal ``sum(|current| * dt)``, cumulated per test) and derives the
    equivalent full cycles (EFC) from it (issue #138):

    - ``test_cumulated_capacity_throughput = cum_sum(mean(|I|) * dt * conversion_factor)``,
      restarting at each ``test_id``
    - ``equivalent_full_cycles = cum_sum(mean(|I|) * dt * conversion_factor) / (2 * nom_cap_abs)``
      over the whole frame in row order, so it keeps counting across
      ``test_id`` (jepegit/cellpy#1296)

    Works on continuous time-series data (e.g. BMS / field datasets) without
    any step table, summary, or cycle boundaries. Negative time deltas (file
    seams, timer resets) and missing current values contribute zero; both are
    logged as warnings rather than passing silently.

    Args:
        data (Data): The data object (only ``data.raw`` is used).
        schema: The column-header schema to use. Defaults to the native
            cellpy-core schema when not provided.
        nom_cap_abs (float): The absolute nominal capacity, in the unit that
            ``conversion_factor`` converts the throughput into (default: 1.0).
        conversion_factor (float): Precomputed factor converting
            ``current_unit * time_unit`` to the capacity unit of ``nom_cap_abs``
            (by value; default 1.0 = no conversion, e.g. ``1000 / 3600`` for
            A·s -> mAh).
        nom_cap (float): Deprecated alias for ``nom_cap_abs``.

    Returns:
        Data: The data object with the two columns added to ``data.raw``.
    """
    nom_cap_abs = _resolve_nom_cap_abs(nom_cap_abs, nom_cap)
    if schema is None:
        schema = default_schema()
    hdr_raw = schema.raw
    hdr_out = schema.cycle

    # The engine is polars-native; accept a pandas frame for convenience.
    raw = data.raw
    was_pandas = not isinstance(raw, pl.DataFrame)
    if was_pandas:
        raw = pl.from_pandas(raw)

    # Window per test when the frame carries a test_id (merged objects); a
    # plain single-test / BMS time-series frame without one is fine too.
    per_test = hdr_raw.test_id in raw.columns

    def _over(expr: pl.Expr) -> pl.Expr:
        return expr.over(hdr_raw.test_id) if per_test else expr

    current_abs = pl.col(hdr_raw.current).abs()
    diff_t = _over(pl.col(hdr_raw.test_time).diff())

    # Both failure modes are silent otherwise: a gap in the current trace would
    # contribute zero, and an unsorted / reset time column would be swallowed by
    # the clip below. Count them once and say so.
    n_missing, n_backwards = raw.select(
        current_abs.is_null().sum().alias("missing"),
        (diff_t < 0.0).sum().alias("backwards"),
    ).row(0)
    if n_missing:
        logger.warning(
            f"{n_missing} missing current value(s) counted as zero current in the "
            "throughput integral"
        )
    if n_backwards:
        logger.warning(
            f"{n_backwards} negative time delta(s) contributed zero throughput "
            "(unsorted rows, file seam, or timer reset?)"
        )

    prev_current = _over(current_abs.shift(1))
    dt = diff_t.fill_null(0.0).clip(lower_bound=0.0)

    # Trapezoidal. A right-hand rule (|I_i| * dt) charges the whole preceding
    # rest to the first sample of a pulse, which matters on the irregularly
    # sampled field / BMS data this is meant for.
    mean_current = (current_abs.fill_null(0.0) + prev_current.fill_null(0.0)) / 2.0
    increment = mean_current * dt * conversion_factor
    throughput_col = hdr_out.test_cumulated_capacity_throughput
    raw = (
        raw.with_columns(increment.alias(throughput_col))
        .with_columns(
            (pl.col(throughput_col).cum_sum() / (2.0 * nom_cap_abs)).alias(
                hdr_out.equivalent_full_cycles
            )
        )
        .with_columns(_over(pl.col(throughput_col).cum_sum()).alias(throughput_col))
    )

    data.raw = raw.to_pandas() if was_pandas else raw
    return data


def efc_to_summary(
    data: Data,
    schema: Optional[Schema] = None,
    nom_cap_abs: float = 1.0,
    normalization_cycles: Union[Sequence, int, None] = None,
    step_txt: Optional[str] = None,
    *,
    nom_cap: Optional[float] = None,
) -> Data:
    """Add capacity throughput and equivalent full cycles (EFC) to the summary.

    Polars-native (issue #138):

    - ``test_cumulated_capacity_throughput = test_cumulated_charge_capacity +
      test_cumulated_discharge_capacity`` (restarts at each ``test_id``)
    - ``equivalent_full_cycles = (cum_sum(charge_capacity) +
      cum_sum(discharge_capacity)) / (2 * nom_cap_abs)`` in summary row order,
      so it keeps counting across ``test_id`` (jepegit/cellpy#1296). For a
      single test this equals the per-test throughput over ``2 * nom_cap_abs``.

    The throughput is capacity-based (same unit as the summary capacities, so
    ``nom_cap_abs`` must be in that unit); for raw current-integration on
    time-series data without cycles, see ``throughput_to_raw``.

    Args:
        data (Data): The data object.
        schema: The column-header schema to use. Defaults to the native
            cellpy-core schema when not provided.
        nom_cap_abs (float): The absolute nominal capacity (default: 1.0).
        normalization_cycles (Union[Sequence, int, None]): The cycles for
            normalization; when given, ``nom_cap_abs`` is derived from them.
        step_txt (str): The summary capacity column used to derive
            ``nom_cap_abs`` from ``normalization_cycles`` (defaults to the
            native cycle charge-capacity column).
        nom_cap (float): Deprecated alias for ``nom_cap_abs``.

    Returns:
        Data: The data object with the two columns added to the summary.
    """
    nom_cap_abs = _resolve_nom_cap_abs(nom_cap_abs, nom_cap)
    if schema is None:
        schema = default_schema()
    headers_summary = schema.cycle

    if step_txt is None:
        step_txt = headers_summary.charge_capacity

    # The engine is polars-native; accept a pandas frame for convenience.
    summary = data.summary
    if not isinstance(summary, pl.DataFrame):
        summary = pl.from_pandas(summary)

    if normalization_cycles is not None:
        nom_cap_abs = _calculate_nominal_capacity_from_cycles(
            summary, schema, normalization_cycles, step_txt
        )

    data.summary = summary.with_columns(
        (
            pl.col(headers_summary.test_cumulated_charge_capacity)
            + pl.col(headers_summary.test_cumulated_discharge_capacity)
        ).alias(headers_summary.test_cumulated_capacity_throughput)
    ).with_columns(
        (
            (
                pl.col(headers_summary.charge_capacity).cum_sum()
                + pl.col(headers_summary.discharge_capacity).cum_sum()
            )
            / (2.0 * nom_cap_abs)
        ).alias(headers_summary.equivalent_full_cycles)
    )
    return data


def c_rates_to_summary(
    data: Data,
    schema: Optional[Schema] = None,
    nom_cap_abs: float = 1.0,
    normalization_cycles: Union[Sequence, int, None] = None,
    step_txt: Optional[str] = None,
    current_conversion_factor: float = 1.0,
    *,
    nom_cap: Optional[float] = None,
) -> Data:
    """Add per-cycle charge / discharge C-rates to the summary.

    Polars-native: takes the first charge (resp. discharge) step's per-step
    C-rate (``c_rate``) in each cycle, scales it by ``current_conversion_factor /
    nom_cap_abs``, and joins it onto the summary as ``charge_c_rate`` /
    ``discharge_c_rate``.

    The current-unit conversion is handled by value: the caller computes the
    factor that converts the raw current unit to the desired output current unit
    and passes it in (default 1.0, i.e. no conversion), so this function does no
    unit handling itself.

    Idempotent: C-rate columns already present in the summary are replaced.

    Args:
        data (core.Data): The data object (needs ``summary`` and ``steps``).
        schema: The column-header schema to use. Defaults to the native
            cellpy-core schema when not provided.
        nom_cap_abs (float): The absolute nominal capacity (default: 1.0).
        normalization_cycles (Union[Sequence, int, None]): The cycles for
            normalization; when given, ``nom_cap_abs`` is derived from them.
        step_txt (str): The summary capacity column used to derive
            ``nom_cap_abs`` from ``normalization_cycles`` (defaults to the
            native cycle charge-capacity column).
        current_conversion_factor (float): The precomputed factor to convert the
            raw current unit to the output current unit (default: 1.0).
        nom_cap (float): Deprecated alias for ``nom_cap_abs``.

    Returns:
        core.Data: The data object with the C-rates added to the summary.
    """
    nom_cap_abs = _resolve_nom_cap_abs(nom_cap_abs, nom_cap)
    if schema is None:
        schema = default_schema()
    headers_summary = schema.cycle
    headers_steps = schema.step

    logger.debug("Extracting C-rates")

    if step_txt is None:
        step_txt = headers_summary.charge_capacity

    # The engine is polars-native; accept pandas frames for convenience.
    summary = data.summary
    if not isinstance(summary, pl.DataFrame):
        summary = pl.from_pandas(summary)
    steps = data.steps
    if not isinstance(steps, pl.DataFrame):
        steps = pl.from_pandas(steps)

    if normalization_cycles is not None:
        nom_cap_abs = _calculate_nominal_capacity_from_cycles(
            summary, schema, normalization_cycles, step_txt
        )

    group_keys = _group_keys(steps, [headers_steps.cycle_num], headers_steps.test_id)
    use_tid = (
        headers_steps.test_id in steps.columns
        and headers_summary.test_id in summary.columns
    )
    left_on = (
        [headers_summary.test_id, headers_summary.cycle_num]
        if use_tid
        else [headers_summary.cycle_num]
    )
    right_on = (
        [headers_steps.test_id, headers_steps.cycle_num]
        if use_tid
        else [headers_steps.cycle_num]
    )

    def _first_rate(step_type: str, out_name: str) -> "pl.DataFrame":
        # First step of the given type per (test, cycle) (mirrors legacy
        # drop_duplicates keep="first" on the step-table row order).
        return (
            steps.filter(pl.col(headers_steps.step_type) == step_type)
            .group_by(group_keys, maintain_order=True)
            .agg(pl.col(headers_steps.c_rate).first().alias(out_name))
            .with_columns(
                (pl.col(out_name) / nom_cap_abs * current_conversion_factor).alias(
                    out_name
                )
            )
        )

    charge = _first_rate("charge", headers_summary.charge_c_rate)
    discharge = _first_rate("discharge", headers_summary.discharge_c_rate)

    # Idempotent: replace existing C-rate columns instead of joining ``*_right``.
    summary = _drop_existing(
        summary, headers_summary.charge_c_rate, headers_summary.discharge_c_rate
    )
    summary = summary.join(charge, left_on=left_on, right_on=right_on, how="left")
    summary = summary.join(discharge, left_on=left_on, right_on=right_on, how="left")
    data.summary = summary
    return data


def ir_to_summary(
    data: Data,
    schema: Optional[Schema] = None,
    ir_extractor: Optional["SummaryExtractor"] = None,
) -> Data:
    """Add per-cycle internal-resistance columns (``ir_charge`` / ``ir_discharge``).

    The per-cycle IR values are produced by a pluggable
    :class:`~cellpycore.extractors.SummaryExtractor`. The default
    :class:`~cellpycore.extractors.LastIRExtractor` reads the internal resistance
    of the last datapoint of each cycle's last charge / discharge step (issue
    #23, fixing the legacy off-by-one attribution). Cycles for which the extractor
    yields no value (for example a cycle with no charge step) get ``NaN``.

    Idempotent: IR columns already present in the summary are replaced.

    Args:
        data (Data): The data object (needs ``summary``, ``raw`` and ``steps``).
        schema: The column-header schema to use. Defaults to the native
            cellpy-core schema when not provided.
        ir_extractor: The extractor that derives the per-cycle IR columns.
            Defaults to :class:`~cellpycore.extractors.LastIRExtractor`.

    Returns:
        Data: The data object with ``ir_charge`` / ``ir_discharge`` added.
    """
    if schema is None:
        schema = default_schema()
    if ir_extractor is None:
        ir_extractor = LastIRExtractor()
    headers_summary = schema.cycle

    # The engine is polars-native; accept pandas frames for convenience.
    summary = data.summary
    if not isinstance(summary, pl.DataFrame):
        summary = pl.from_pandas(summary)
    raw = data.raw
    if not isinstance(raw, pl.DataFrame):
        raw = pl.from_pandas(raw)
    steps = data.steps
    if not isinstance(steps, pl.DataFrame):
        steps = pl.from_pandas(steps)

    logger.debug("finding ir")

    per_cycle = ir_extractor(raw=raw, steps=steps, summary=summary, schema=schema)

    join_on = (
        [headers_summary.test_id, headers_summary.cycle_num]
        if headers_summary.test_id in per_cycle.columns
        and headers_summary.test_id in summary.columns
        else headers_summary.cycle_num
    )
    # Idempotent: replace existing IR columns instead of joining ``*_right``.
    summary = _drop_existing(
        summary, headers_summary.ir_charge, headers_summary.ir_discharge
    )
    summary = summary.join(per_cycle, on=join_on, how="left")
    # Missing IR (e.g. a cycle without a charge/discharge step) stays NaN rather
    # than the legacy 0.0, so "no measurement" is distinguishable from a real 0.
    summary = summary.with_columns(
        pl.col(headers_summary.ir_charge).fill_null(float("nan")),
        pl.col(headers_summary.ir_discharge).fill_null(float("nan")),
    )
    data.summary = summary
    return data


def cv_share_to_summary(data: Data, schema: Optional[Schema] = None) -> Data:
    """Add the share of the charge capacity from constant voltage (``cv_share``).

    ``cv_share = 100 * (capacity of the cv_charge steps) / (charge capacity)``
    per cycle, in percent. The capacity of a step is ``last - first``, as when
    steps are excluded in :func:`make_summary`. Both numbers come from the step
    table, so ``exclude_step_types`` does not change the share.

    Testers that report CCCV as a single step need
    ``make_step_table(cccv_split=...)`` first; without it the share is 0.

    Cycles without charge capacity get a missing value. A step number that comes
    back within a cycle has one row in the step table, which also spans the steps
    in between, so the share is only right for such cycles with ``usteps=True``.

    Idempotent: a ``cv_share`` already present in the summary is replaced.

    Args:
        data (Data): The data object (needs ``summary`` and ``steps``).
        schema: The column-header schema to use. Defaults to the native
            cellpy-core schema when not provided.

    Returns:
        Data: The data object with ``cv_share`` added to the summary.

    Raises:
        NoDataFound: If ``data.summary`` or ``data.steps`` is missing.
    """
    if schema is None:
        schema = default_schema()
    shdr, chdr = schema.step, schema.cycle

    _require_frame(data.summary, "summary")
    _require_frame(data.steps, "steps")
    # The engine is polars-native; accept pandas frames for convenience.
    summary, steps = data.summary, data.steps
    if not isinstance(summary, pl.DataFrame):
        summary = pl.from_pandas(summary)
    if not isinstance(steps, pl.DataFrame):
        steps = pl.from_pandas(steps)

    first, last = pl.col(shdr.charge_capacity_first), pl.col(shdr.charge_capacity_last)
    is_cv = pl.col(shdr.step_type) == StepType.CV_CHARGE
    # The raw capacity accumulates over the cycle: its highest value is the total.
    total = last.max()
    share = (
        steps.group_by(_group_keys(steps, [shdr.cycle_num], shdr.test_id))
        .agg(
            pl.when(total > 0)
            .then(100.0 * (last - first).filter(is_cv).sum() / total)
            .alias(chdr.cv_share)
        )
        .rename({shdr.cycle_num: chdr.cycle_num})
    )
    join_on = [chdr.cycle_num]
    if shdr.test_id in steps.columns:
        share = share.rename({shdr.test_id: chdr.test_id})
        if chdr.test_id in summary.columns:
            join_on.insert(0, chdr.test_id)

    data.summary = _drop_existing(summary, chdr.cv_share).join(
        share.select([*join_on, chdr.cv_share]), on=join_on, how="left"
    )
    return data


def _drop_existing(frame: pl.DataFrame, *columns: str) -> pl.DataFrame:
    """Drop ``columns`` that are present in ``frame`` (missing ones are ignored)."""
    present = [c for c in columns if c in frame.columns]
    return frame.drop(present) if present else frame


def _main():
    print("summarizers.py - no main function yet")


if __name__ == "__main__":
    _main()
