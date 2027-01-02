"""Current magnitude in unsplit CV steps (issue #167)."""

import numpy as np
import polars as pl
import pytest

from cellpycore import Data, curves, make_step_table
from cellpycore.config import default_schema

RAW, STEP = default_schema().raw, default_schema().step


def _single_step(current):
    """One sample per minute at constant potential, with capacity in Ah."""
    current = np.asarray(current, dtype=float)
    n = len(current)
    data = Data()
    data.raw = pl.DataFrame(
        {
            RAW.datapoint_num: np.arange(1, n + 1),
            RAW.test_time: np.arange(1, n + 1) * 60.0,
            RAW.cycle_num: [1] * n,
            RAW.step_num: [1] * n,
            RAW.potential: [3.6] * n,
            RAW.current: current,
            RAW.cumulative_charge_capacity: np.cumsum(current.clip(min=0)) / 60,
            RAW.cumulative_discharge_capacity: np.cumsum((-current).clip(min=0)) / 60,
        }
    )
    return make_step_table(data)


@pytest.mark.parametrize(
    "current, expected",
    [
        ([2, 1, 0.2], "cv_charge"),
        ([-2, -1, -0.2], "cv_discharge"),
        ([-2, -1, 0], "cv_discharge"),
        ([0, -1, -1], "discharge"),
        ([-2, 0.1, -0.2], "discharge"),
        ([2, -0.1, 0.2], "charge"),
        ([-100, -98, -96], "discharge"),  # exactly the 4% limit
    ],
)
def test_cv_requires_falling_magnitude_without_a_polarity_reversal(current, expected):
    steps = _single_step(current).steps
    assert steps[STEP.step_type].item() == expected


def test_low_first_discharge_sample_keeps_discharge_curve():
    """A smaller first reading must not hide a discharge from the curve API."""
    data = _single_step([-19e-6, -30e-6, -30e-6])
    curve = curves.get_discharge_curve(data, cycle=1)
    assert curve["capacity"].to_list() == pytest.approx(
        data.raw[RAW.cumulative_discharge_capacity].to_list()
    )
