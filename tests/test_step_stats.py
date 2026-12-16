"""Mergeable per-step statistics (jepegit/cellpy#1314).

Folding raw chunks with ``partial_step_stats`` / ``merge_step_stats`` and
finishing with ``finish_step_stats`` must give the step table that
``make_step_table`` builds from the whole raw frame: keys, counts, min, max,
first, last, deltas and step types exactly; mean and std within rounding.
"""

from functools import reduce
from pathlib import Path

import numpy as np
import polars as pl
import pytest
from polars.testing import assert_frame_equal

from cellpycore import (
    Data,
    finish_step_stats,
    make_step_table,
    merge_step_stats,
    partial_step_stats,
)
from cellpycore.step_stats import ROW_COUNT, state_bases

HARMONIZED_RAW = Path(__file__).parent / "data" / "cycler_cc_harmonized_raw.parquet"

# Tolerances for the two columns merged through floating-point moments.
# Measured deviations: mean within 5e-15 (relative); std within 1e-12 (relative)
# or, for a (near) constant signal, within 1e-15 of the signal's magnitude,
# since a std of exactly 0.0 can come back as ~1e-16 * |signal|.
MEAN_RTOL = 1e-12
STD_RTOL = 1e-10
STD_ATOL_PER_UNIT_SIGNAL = 1e-12


def _interleaved_raw(n_cycles=4, loops=6, rows_per_run=37, seed=0) -> pl.DataFrame:
    """Raw frame where step numbers recur within each cycle (A, B, A, B, ...).

    Each cycle loops ``loops`` times over a charge step (1) and a discharge
    step (2), then rests (3). ``potential`` has scattered nulls and
    ``internal_resistance`` is null except on a few rows, so some step groups
    hold only nulls for it.
    """
    rng = np.random.default_rng(seed)
    one_cycle = np.concatenate(
        [np.tile(np.repeat([1, 2], rows_per_run), loops), np.repeat(3, rows_per_run)]
    )
    step = np.tile(one_cycle, n_cycles)
    cycle = np.repeat(np.arange(1, n_cycles + 1), one_cycle.size)
    n = step.size

    current = np.select([step == 1, step == 2], [1.0, -1.0], 0.0)
    current = current + rng.normal(0, 1e-3, n) * (step != 3)
    test_time = np.cumsum(rng.uniform(0.5, 1.5, n))
    potential = 3.5 + 0.2 * current + rng.normal(0, 0.01, n)
    resistance = np.where(rng.random(n) < 0.02, rng.uniform(10, 20, n), np.nan)

    frame = pl.DataFrame(
        {
            "datapoint_num": np.arange(1, n + 1),
            "cycle_num": cycle,
            "step_num": step,
            "test_time": test_time,
            "step_time": test_time % 50.0,
            "current": current,
            "potential": potential,
            "internal_resistance": resistance,
        }
    )
    charge = pl.col("current").clip(lower_bound=0.0).cum_sum().over("cycle_num")
    discharge = (-pl.col("current")).clip(lower_bound=0.0).cum_sum().over("cycle_num")
    scattered = pl.int_range(pl.len()) % 11 == 3
    return frame.with_columns(
        charge.alias("cumulative_charge_capacity"),
        discharge.alias("cumulative_discharge_capacity"),
        pl.col("internal_resistance").fill_nan(None),
        pl.when(scattered).then(None).otherwise(pl.col("potential")).alias("potential"),
    )


def _whole_table(raw: pl.DataFrame, **kwargs) -> pl.DataFrame:
    """Step table from the whole raw frame (the reference result)."""
    return make_step_table(Data.from_raw_frame(raw, validate=False), **kwargs).steps


def _chunks(raw: pl.DataFrame, cuts) -> list:
    """Split ``raw`` at the given row positions."""
    edges = [0, *sorted(cuts), raw.height]
    return [raw.slice(lo, hi - lo) for lo, hi in zip(edges, edges[1:])]


def _fold(chunks, **kwargs) -> pl.DataFrame:
    """Per-chunk partial states merged in raw order."""
    return reduce(merge_step_stats, (partial_step_stats(c, **kwargs) for c in chunks))


def _signal_magnitude(steps: pl.DataFrame, base: str) -> float:
    """Largest absolute value the signal ``base`` takes (0.0 when all null)."""
    extremes = steps.select(
        pl.col(f"{base}_min").abs().max(), pl.col(f"{base}_max").abs().max()
    ).row(0)
    known = [float(v) for v in extremes if v is not None and v == v]
    return max(known, default=0.0)


def _assert_steps_match(actual: pl.DataFrame, expected: pl.DataFrame) -> None:
    """Exact on everything but mean / std; those within the tolerances above."""
    assert actual.columns == expected.columns
    means = [c for c in expected.columns if c.endswith("_mean")]
    stds = [c for c in expected.columns if c.endswith("_std")]
    exact = means + stds
    assert_frame_equal(actual.drop(exact), expected.drop(exact), check_exact=True)
    assert_frame_equal(
        actual.select(means),
        expected.select(means),
        check_exact=False,
        rtol=MEAN_RTOL,
        atol=0.0,
    )
    for std in stds:
        magnitude = _signal_magnitude(expected, std.removesuffix("_std"))
        assert_frame_equal(
            actual.select(std),
            expected.select(std),
            check_exact=False,
            rtol=STD_RTOL,
            atol=STD_ATOL_PER_UNIT_SIGNAL * magnitude,
        )


@pytest.fixture(scope="module")
def raw() -> pl.DataFrame:
    return _interleaved_raw()


def test_single_chunk_is_exactly_make_step_table(raw):
    steps = finish_step_stats(partial_step_stats(raw))
    assert_frame_equal(steps, _whole_table(raw), check_exact=True)


@pytest.mark.parametrize(
    "cuts",
    [
        [1],  # a one-row first chunk
        [50],  # mid-step
        [37, 74, 111],  # exactly on step boundaries
        [481, 962],  # exactly on cycle boundaries
        [10, 11, 12, 700, 1900],  # one-row chunks and uneven sizes
    ],
)
def test_chunked_fold_matches_whole_table(raw, cuts):
    steps = finish_step_stats(_fold(_chunks(raw, cuts)))
    _assert_steps_match(steps, _whole_table(raw))


@pytest.mark.parametrize("seed", range(5))
def test_random_splits_match_whole_table(raw, seed):
    rng = np.random.default_rng(seed)
    cuts = rng.choice(np.arange(1, raw.height), size=40, replace=False).tolist()
    steps = finish_step_stats(_fold(_chunks(raw, cuts)))
    _assert_steps_match(steps, _whole_table(raw))


def test_merge_is_associative(raw):
    a, b, c = (partial_step_stats(chunk) for chunk in _chunks(raw, [333, 1200]))
    left = merge_step_stats(merge_step_stats(a, b), c)
    right = merge_step_stats(a, merge_step_stats(b, c))

    moments = [c for c in left.columns if c.endswith(("_mean", "_var"))]
    assert_frame_equal(left.drop(moments), right.drop(moments), check_exact=True)
    assert_frame_equal(
        left.select(moments),
        right.select(moments),
        check_exact=False,
        rtol=STD_RTOL,
        atol=1e-18,  # a zero variance may come back as ~(1e-16 * |signal|)**2
    )
    _assert_steps_match(finish_step_stats(left), finish_step_stats(right))


def test_state_has_one_row_per_step_group_and_exact_counts(raw):
    state = _fold(_chunks(raw, [100, 900, 901]))
    groups = raw.group_by("cycle_num", "step_num").agg(
        pl.len().alias("rows"), pl.col("potential").count().alias("potentials")
    )
    assert state.height == groups.height
    joined = state.join(groups, on=["cycle_num", "step_num"])
    assert (joined[ROW_COUNT] == joined["rows"]).all()
    assert (joined["potential_count"] == joined["potentials"]).all()


def test_groups_in_one_chunk_only_stay_exact(raw):
    """A cut on a cycle boundary merges no group, so nothing is recomputed."""
    steps = finish_step_stats(_fold(_chunks(raw, [481, 962, 1443])))
    assert_frame_equal(steps, _whole_table(raw), check_exact=True)


def test_all_null_and_single_value_groups(raw):
    """std is null below two values; an all-null group has null statistics."""
    steps = finish_step_stats(_fold(_chunks(raw, [5, 600, 1300])))
    expected = _whole_table(raw)
    assert expected["internal_resistance_mean"].null_count() > 0
    assert (
        expected["internal_resistance_std"].null_count()
        > expected["internal_resistance_mean"].null_count()
    )
    _assert_steps_match(steps, expected)


def test_nan_values_follow_polars(raw):
    """NaN poisons mean / std but is skipped by min / max, as in polars."""
    with_nan = raw.with_columns(
        pl.when(pl.col("datapoint_num").is_in([20, 500, 501]))
        .then(float("nan"))
        .otherwise(pl.col("current"))
        .alias("current")
    )
    steps = finish_step_stats(_fold(_chunks(with_nan, [30, 480, 510, 1000])))
    _assert_steps_match(steps, _whole_table(with_nan))


def test_usteps_numbering_continues_across_chunks(raw):
    cuts = [50, 74, 500, 1111]  # mid-run, and exactly where the step changes
    steps = finish_step_stats(_fold(_chunks(raw, cuts), usteps=True))
    _assert_steps_match(steps, _whole_table(raw, usteps=True))


def test_skip_steps(raw):
    steps = finish_step_stats(_fold(_chunks(raw, [50, 700]), skip_steps=[3]))
    expected = _whole_table(raw, skip_steps=[3])
    assert 3 not in expected["step_num"]
    _assert_steps_match(steps, expected)


def test_finish_options_match_make_step_table(raw):
    options = {
        "override_step_types": {3: "ir"},
        "override_raw_limits": {"current_hard": 0.5},
        "sort_rows": False,
    }
    steps = finish_step_stats(_fold(_chunks(raw, [50, 700])), **options)
    _assert_steps_match(steps, _whole_table(raw, **options))


def test_several_tests_stay_apart(raw):
    second = raw.with_columns(
        pl.col("datapoint_num") + raw.height, pl.col("test_time") + 1e5
    )
    merged = pl.concat(
        [
            raw.with_columns(pl.lit(0).alias("test_id")),
            second.with_columns(pl.lit(1).alias("test_id")),
        ]
    )
    steps = finish_step_stats(_fold(_chunks(merged, [900, raw.height + 40])))
    _assert_steps_match(steps, _whole_table(merged))


def test_signal_missing_from_one_chunk_counts_as_nulls(raw):
    """A chunk where a signal is all null (Null dtype) merges like nulls."""
    head, tail = _chunks(raw, [700])
    empty_head = head.with_columns(pl.lit(None).alias("internal_resistance"))
    whole = pl.concat(
        [empty_head.with_columns(pl.col("internal_resistance").cast(pl.Float64)), tail]
    )
    state = merge_step_stats(partial_step_stats(empty_head), partial_step_stats(tail))
    assert "internal_resistance" in state_bases(state)
    _assert_steps_match(finish_step_stats(state), _whole_table(whole))

    # ... and the same when the later chunk is the one without the signal.
    empty_tail = tail.with_columns(pl.lit(None).alias("internal_resistance"))
    whole = pl.concat(
        [head, empty_tail.with_columns(pl.col("internal_resistance").cast(pl.Float64))]
    )
    state = merge_step_stats(partial_step_stats(head), partial_step_stats(empty_tail))
    _assert_steps_match(finish_step_stats(state), _whole_table(whole))


def test_empty_state_is_neutral(raw):
    state = partial_step_stats(raw)
    empty = partial_step_stats(raw.head(0))
    assert empty.is_empty()
    assert_frame_equal(merge_step_stats(empty, state), state)
    assert_frame_equal(merge_step_stats(state, empty), state)


def test_merge_does_not_modify_its_inputs(raw):
    head, tail = (partial_step_stats(chunk) for chunk in _chunks(raw, [50]))
    head_before, tail_before = head.clone(), tail.clone()
    merge_step_stats(head, tail)
    assert_frame_equal(head, head_before)
    assert_frame_equal(tail, tail_before)


def test_mixed_usteps_states_are_rejected(raw):
    head, tail = _chunks(raw, [50])
    with pytest.raises(ValueError, match="usteps"):
        merge_step_stats(
            partial_step_stats(head, usteps=True), partial_step_stats(tail)
        )


def test_partial_names_missing_key_columns(raw):
    with pytest.raises(ValueError, match="step_num"):
        partial_step_stats(raw.drop("step_num"))


@pytest.mark.skipif(not HARMONIZED_RAW.exists(), reason="vendored fixture missing")
@pytest.mark.parametrize("chunk_rows", [1, 997, 4096])
def test_real_cycler_data_in_fixed_size_chunks(chunk_rows):
    raw = pl.read_parquet(HARMONIZED_RAW)
    if chunk_rows == 1:  # one row per chunk is slow on the full frame
        raw = raw.head(150)
    chunks = raw.iter_slices(chunk_rows)
    _assert_steps_match(finish_step_stats(_fold(chunks)), _whole_table(raw))
