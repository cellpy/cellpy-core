"""Tests for splitting combined CCCV steps into two sub-steps (issue #163)."""

import numpy as np
import polars as pl
import pytest

from cellpycore import CellpyCellCore, Data, OldCellpyCellCore, update_data
from cellpycore.cccv import label_cccv_substeps
from cellpycore.config import default_schema
from cellpycore.legacy import mapping
from cellpycore.step_stats import merge_step_stats, partial_step_stats
from cellpycore.summarizers import (
    cv_share_to_summary,
    finish_step_stats,
    make_step_table,
    make_summary,
    renumber_cycles,
)

SCHEMA = default_schema()
RAW, STEP, CYCLE = SCHEMA.raw, SCHEMA.step, SCHEMA.cycle

N_CC = 40
N_CV = 30
CHARGE_STEP = 2
DISCHARGE_STEP = 4


def _cc_cv(v_start, v_limit, current, n_cc=N_CC, n_cv=N_CV):
    """Potential and current of a constant-current part followed by a CV part."""
    potential = np.concatenate(
        [np.linspace(v_start, v_limit, n_cc, endpoint=False), np.full(n_cv, v_limit)]
    )
    decay = np.exp(-np.arange(1, n_cv + 1) / 8.0)
    return potential, np.concatenate([np.full(n_cc, current), current * decay])


def _raw(steps, n_cycles=1):
    """Raw frame from ``[(step_num, potential, current), ...]``, one row per minute.

    Capacities are cumulative per cycle and direction, as the engine requires.
    """
    frames = []
    for cycle in range(1, n_cycles + 1):
        step_num = np.concatenate([np.full(len(v), n) for n, v, _ in steps])
        potential = np.concatenate([v for _, v, _ in steps])
        current = np.concatenate([i for _, _, i in steps])
        frames.append(
            pl.DataFrame(
                {
                    RAW.cycle_num: np.full(len(step_num), cycle),
                    RAW.step_num: step_num,
                    RAW.potential: potential,
                    RAW.current: current,
                    RAW.cumulative_charge_capacity: np.cumsum(current.clip(min=0)) / 60,
                    RAW.cumulative_discharge_capacity: np.cumsum((-current).clip(min=0))
                    / 60,
                }
            )
        )
    return (
        pl.concat(frames)
        .with_row_index(RAW.datapoint_num, offset=1)
        .with_columns(
            pl.col(RAW.datapoint_num).cast(pl.Int64),
            (pl.col(RAW.datapoint_num) * 60.0).alias(RAW.test_time),
        )
    )


def _rest(step_num, potential, n=5):
    return step_num, np.linspace(potential, potential - 0.001, n), np.zeros(n)


def _cccv_test(n_cycles=1):
    """Rest, CCCV charge, rest, CCCV discharge."""
    return _raw(
        [
            _rest(1, 3.0),
            (CHARGE_STEP, *_cc_cv(3.0, 4.2, 1.0)),
            _rest(3, 4.15),
            (DISCHARGE_STEP, *_cc_cv(4.1, 2.5, -1.0)),
        ],
        n_cycles=n_cycles,
    )


def _data(raw):
    data = Data()
    data.raw = raw
    return data


def _steps(raw, **kwargs):
    return make_step_table(_data(raw), **kwargs).steps


def _rows(steps, step_num):
    """``(sub-step, type, first datapoint, last datapoint)`` for one step number."""
    return (
        steps.filter(pl.col(STEP.step_num) == step_num)
        .sort(STEP.cycle_num, STEP.sub_step_num)
        .select(
            STEP.sub_step_num,
            STEP.step_type,
            STEP.datapoint_num_first,
            STEP.datapoint_num_last,
        )
        .rows()
    )


def _n_cv_rows(potential, current, **kwargs):
    """Number of rows labelled as the CV part of a single step."""
    labelled = label_cccv_substeps(_raw([(1, potential, current)]), **kwargs)
    return int((labelled["step_num__sub"] == 2).sum())


# --- the step table -----------------------------------------------------------


def test_default_does_not_split():
    steps = _steps(_cccv_test())
    assert steps[STEP.sub_step_num].to_list() == [1, 1, 1, 1]
    assert steps.equals(_steps(_cccv_test(), cccv_split=False))


def test_charge_and_discharge_are_split_and_keep_the_step_number():
    steps = _steps(_cccv_test(), cccv_split=True)
    assert _rows(steps, CHARGE_STEP) == [
        (1, "charge", 6, 45),
        (2, "cv_charge", 46, 75),
    ]
    assert _rows(steps, DISCHARGE_STEP) == [
        (1, "discharge", 81, 120),
        (2, "cv_discharge", 121, 150),
    ]
    assert _rows(steps, 1) == [(1, "rest", 1, 5)]


def test_only_listed_steps_are_split():
    steps = _steps(_cccv_test(n_cycles=2), cccv_split=[DISCHARGE_STEP])
    assert [row[:2] for row in _rows(steps, CHARGE_STEP)] == [(1, "charge")] * 2
    assert [row[:2] for row in _rows(steps, DISCHARGE_STEP)] == [
        (1, "discharge"),
        (2, "cv_discharge"),
    ] * 2


def test_empty_list_splits_nothing():
    assert _steps(_cccv_test(), cccv_split=[]).equals(_steps(_cccv_test()))


def test_split_tables_have_the_same_columns_and_dtypes():
    split, whole = _steps(_cccv_test(), cccv_split=True), _steps(_cccv_test())
    assert split.schema == whole.schema


def test_cv_discharge_close_to_zero_volt():
    """At a few mV the relative voltage limits of the classifier are useless."""
    potential, current = _cc_cv(1.5, 0.005, -1.0)
    potential[N_CC:] += np.tile([0.0005, -0.0005], N_CV // 2)
    steps = _steps(_raw([(1, potential, current)]), cccv_split=True)
    assert [row[:2] for row in _rows(steps, 1)] == [
        (1, "discharge"),
        (2, "cv_discharge"),
    ]


@pytest.mark.parametrize("named", ["charge", "charge_cv", "taper_charge"])
def test_override_of_the_whole_step_still_marks_the_cv_part(named):
    steps = _steps(
        _cccv_test(), cccv_split=True, override_step_types={CHARGE_STEP: named}
    )
    assert [row[1] for row in _rows(steps, CHARGE_STEP)] == [named, "cv_charge"]


def test_repeated_step_number_is_split_in_every_run():
    """With usteps, each visit to the step gets its own CC and CV row."""
    visit = (1, *_cc_cv(3.0, 4.2, 1.0))
    raw = _raw([visit, _rest(2, 4.15), visit])
    steps = _steps(raw, cccv_split=True, usteps=True)
    assert [row[:2] for row in _rows(steps, 1)] == [
        (1, "charge"),
        (1, "charge"),
        (2, "cv_charge"),
        (2, "cv_charge"),
    ]


# --- detection ----------------------------------------------------------------


@pytest.mark.parametrize("seed", range(20))
@pytest.mark.parametrize("sign", [1.0, -1.0])
def test_noise_around_the_voltage_limit(seed, sign):
    rng = np.random.default_rng(seed)
    v_start, v_limit = (3.0, 4.2) if sign > 0 else (4.2, 3.0)
    potential, current = _cc_cv(v_start, v_limit, sign)
    potential = potential + rng.normal(0, 0.002, potential.size)
    current = current * (1 + rng.normal(0, 0.005, current.size))
    assert _n_cv_rows(potential, current) == pytest.approx(N_CV, abs=1)


def test_slowly_falling_current_belongs_to_the_cv_part():
    """The CV part starts where the current starts to fall, not 4 % further down."""
    rng = np.random.default_rng(1)
    potential, _ = _cc_cv(3.0, 4.2, 1.0, n_cv=200)
    current = np.concatenate([np.ones(N_CC), np.exp(-np.arange(1, 201) / 100)])
    current = current + rng.normal(0, 5e-4, current.size)
    assert _n_cv_rows(potential, current) == 200


def test_voltage_overshoot_when_reaching_the_limit():
    potential, current = _cc_cv(3.0, 4.2, 1.0)
    potential[N_CC : N_CC + 2] += 0.03
    assert _n_cv_rows(potential, current) == N_CV


def test_single_current_glitches_do_not_move_the_split():
    potential, current = _cc_cv(3.0, 4.2, 1.0)
    current[[0, 20]] = 0.0
    current[N_CC + 10] = 1.0
    assert _n_cv_rows(potential, current) == N_CV


def test_missing_values_are_ignored():
    potential, current = _cc_cv(3.0, 4.2, 1.0)
    potential[[3, N_CC + 5]] = np.nan
    assert _n_cv_rows(potential, current) == N_CV


def test_step_without_cv_part():
    potential = np.linspace(3.0, 4.2, 60)
    assert _n_cv_rows(potential, np.ones(60)) == 0


def test_flat_voltage_at_constant_current():
    """An LFP-like plateau is constant voltage, but the current does not fall."""
    potential = np.concatenate([np.linspace(3.0, 3.4, 20), np.full(60, 3.4)])
    assert _n_cv_rows(potential, np.ones(80)) == 0


def test_pure_cv_step():
    potential, current = _cc_cv(3.0, 4.2, 1.0)
    assert _n_cv_rows(potential[N_CC:], current[N_CC:]) == 0


def test_constant_power_step():
    """The current falls all the way, but never at constant voltage."""
    potential = np.linspace(3.0, 4.2, 400)
    assert _n_cv_rows(potential, 3.0 / potential) == 0


def test_rest():
    assert _n_cv_rows(np.full(20, 4.1), np.zeros(20)) == 0


def test_rows_are_returned_in_datapoint_order():
    raw = _cccv_test()
    shuffled = raw.sample(fraction=1.0, shuffle=True, seed=1)
    assert label_cccv_substeps(shuffled).equals(label_cccv_substeps(raw))


# --- chunked reading ----------------------------------------------------------


def test_labelled_chunks_give_the_same_table_as_the_whole_frame():
    """Label complete steps first; the chunk border may then be anywhere."""
    labelled = label_cccv_substeps(_cccv_test())
    state = merge_step_stats(
        partial_step_stats(labelled[:60]), partial_step_stats(labelled[60:])
    )
    chunked = finish_step_stats(state)
    whole = _steps(_cccv_test(), cccv_split=True)
    exact = [c for c in whole.columns if not c.endswith(("_mean", "_std"))]
    assert chunked.select(exact).equals(whole.select(exact))


def test_chunks_without_labels_are_not_split():
    state = partial_step_stats(_cccv_test())
    assert state["step_num__sub"].unique().to_list() == [1]


# --- cv_share -----------------------------------------------------------------


def _expected_cv_share():
    _, current = _cc_cv(3.0, 4.2, 1.0)
    capacity = np.cumsum(current)
    return 100 * (capacity[-1] - capacity[N_CC]) / capacity[-1]


def test_cv_share():
    data = make_step_table(_data(_cccv_test(n_cycles=2)), cccv_split=True)
    cv_share_to_summary(make_summary(data))
    assert data.summary[CYCLE.cv_share].to_list() == pytest.approx(
        [_expected_cv_share()] * 2
    )


def test_cv_share_does_not_depend_on_excluded_steps():
    data = make_step_table(_data(_cccv_test()), cccv_split=True)
    make_summary(data, exclude_step_types=["cv_"])
    cv_share_to_summary(data)
    assert data.summary[CYCLE.cv_share].item() == pytest.approx(_expected_cv_share())


def test_cv_share_is_zero_without_cv_and_missing_without_charge():
    charge = (1, np.linspace(3.0, 4.2, 20), np.ones(20))
    discharge = (2, np.linspace(4.2, 3.0, 20), -np.ones(20))
    for steps, expected in (([charge, discharge], 0.0), ([discharge], None)):
        data = make_summary(make_step_table(_data(_raw(steps))))
        assert cv_share_to_summary(data).summary[CYCLE.cv_share].item() == expected


def test_cv_share_can_be_added_twice():
    data = make_summary(make_step_table(_data(_cccv_test()), cccv_split=True))
    once = cv_share_to_summary(data).summary
    assert cv_share_to_summary(data).summary.equals(once)


@pytest.mark.parametrize("named", ["charge", "charge_cv"])
def test_split_does_not_change_the_rest_of_the_summary(named):
    """The end potentials are still taken at the end of the hold."""
    options = {"override_step_types": {CHARGE_STEP: named}}
    whole, split = (
        make_summary(make_step_table(_data(_cccv_test()), cccv_split=on, **options))
        for on in (False, True)
    )
    assert split.summary[CYCLE.potential_end_charge].item() == 4.2
    assert split.summary[CYCLE.potential_end_discharge].item() == 2.5
    assert split.summary.equals(whole.summary)


# --- code that reads or rebuilds the step table ---------------------------------


@pytest.mark.parametrize(
    "n_first", [50, 60, 75, 125], ids=["cv-start", "cv", "step-end", "discharge-cv"]
)
def test_update_data_rebuilds_the_whole_split_step(n_first):
    raw = _cccv_test()
    data = make_summary(make_step_table(_data(raw[:n_first]), cccv_split=True))
    updated = update_data(data, raw[n_first:], cccv_split=True)
    assert updated.steps.equals(_steps(raw, cccv_split=True))


def test_renumber_cycles_accepts_a_split_step_table():
    raw = _cccv_test(n_cycles=2)
    data = make_step_table(_data(raw), cccv_split=True)
    renumbered = renumber_cycles(data, opening="discharge", cccv_split=True)
    # discharge opens the cycle, so the leading charge is a cycle of its own
    assert renumbered.steps[STEP.cycle_num].unique().sort().to_list() == [1, 2, 3]
    assert _rows(renumbered.steps, CHARGE_STEP)[1][1] == "cv_charge"


def test_native_cell_passes_the_option_on():
    data = CellpyCellCore().make_core_step_table(_data(_cccv_test()), cccv_split=True)
    assert [row[0] for row in _rows(data.steps, CHARGE_STEP)] == [1, 2]


def test_legacy_cell_passes_the_option_on():
    core = OldCellpyCellCore()
    raw = _cccv_test().to_pandas().rename(columns=dict(mapping.RAW_PAIRS))
    steps = core.make_core_step_table(_data(raw), cccv_split=True).steps
    charge = steps[steps[core.step_cols.step] == CHARGE_STEP]
    assert charge[core.step_cols.sub_step].to_list() == [1, 2]
    assert charge[core.step_cols.type].to_list() == ["charge", "cv_charge"]
