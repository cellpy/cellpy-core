"""Tests for column headers that carry unit kind and dtype (issue #164)."""

import copy
import pickle
import re
from pathlib import Path

import polars as pl
import pytest

from cellpycore import (
    Data,
    add_step_c_rate,
    default_schema,
    make_step_table,
    make_summary,
)
from cellpycore.config import (
    Column,
    CycleCols,
    FlexibleCols,
    RawCols,
    StepCols,
    UnitKind,
)
from cellpycore.summarizers import (
    c_rates_to_summary,
    equivalent_cycles_to_summary,
    ir_to_summary,
)
from cellpycore.testing.mock_data import create_raw_data
from cellpycore.units.spec import CellpyUnits

SPECIFICATIONS = Path(__file__).parents[1] / "docs" / "specifications"

# How the specification tables write the units, by kind. The specific unit in
# them is an example; it differs between cells.
KIND_OF_SPEC_UNIT = {
    "-": UnitKind.NONE,
    "%": UnitKind.PERCENT,
    "percentage": UnitKind.PERCENT,
    "nanosecond": UnitKind.TIMESTAMP,
    "nanoseconds": UnitKind.TIMESTAMP,
    "second": UnitKind.TIME,
    "seconds": UnitKind.TIME,
    "ampere": UnitKind.CURRENT,
    "volt": UnitKind.VOLTAGE,
    "ah": UnitKind.CHARGE,
    "ampere-hour": UnitKind.CHARGE,
    "milliampere-hours": UnitKind.CHARGE,
    "wh": UnitKind.ENERGY,
    "watt-hour": UnitKind.ENERGY,
    "w": UnitKind.POWER,
    "watt": UnitKind.POWER,
    "ohm": UnitKind.RESISTANCE,
    "degrees celcius": UnitKind.TEMPERATURE,
    "degree celsius": UnitKind.TEMPERATURE,
    "mbar": UnitKind.PRESSURE,
    "1/h": UnitKind.C_RATE,
    "c-rate": UnitKind.C_RATE,
}
DTYPES_OF_SPEC_TYPE = {
    "int": {pl.Int64, pl.Int32},
    "int64": {pl.Int64},
    "float": {pl.Float64},
    "boolean": {pl.Boolean},
    "str": {pl.Utf8},
}


def _specified(spec_file):
    """``{column: (data type, unit)}`` from the tables of a specification."""
    text = (SPECIFICATIONS / spec_file).read_text(encoding="utf-8")
    rows = re.findall(r"^\| *(\w+) *\| *([^|]+?) *\| *([^|]+?) *\|", text, re.M)
    specified = {}
    for name, data_type, unit in rows:
        without_parenthesis = [
            re.sub(r" *\(.*\)", "", cell).lower() for cell in (data_type, unit)
        ]
        # the first table with a name is the column table
        specified.setdefault(name, tuple(without_parenthesis))
    return specified


@pytest.mark.parametrize(
    ("cols", "spec_file"),
    [
        (RawCols(), "harmonized-raw.md"),
        (StepCols(), "step-table.md"),
        (CycleCols(), "cycle-table.md"),
    ],
    ids=["raw", "step", "cycle"],
)
def test_every_column_agrees_with_the_specification(cols, spec_file):
    specified = _specified(spec_file)
    for name in cols.ordered_names():
        data_type, unit = specified[name]
        assert name.kind == KIND_OF_SPEC_UNIT[unit], name
        assert name.dtype in DTYPES_OF_SPEC_TYPE[data_type], name


def test_columns_are_still_strings():
    potential = default_schema().raw.potential
    assert isinstance(potential, str)
    assert potential == "potential"
    assert hash(potential) == hash("potential")
    assert f"{potential}_mean" == "potential_mean"
    frame = pl.DataFrame({potential: [3.7]})
    assert frame.columns == ["potential"]
    assert frame.select(pl.col(potential).alias(potential))[potential].item() == 3.7
    assert frame.to_pandas()[potential].item() == 3.7


def test_kind_names_a_unit_of_the_cell():
    """The kind is looked up in the units of the cell, so they are not fixed."""
    current = StepCols().current_mean
    assert current.kind == "current"
    assert getattr(CellpyUnits(current="mA"), current.kind) == "mA"


def test_kinds_without_a_unit_of_the_cell():
    fixed = {UnitKind.NONE, UnitKind.PERCENT, UnitKind.C_RATE, UnitKind.TIMESTAMP}
    looked_up = {kind for kind in UnitKind if hasattr(CellpyUnits(), kind)}
    assert looked_up == set(UnitKind) - fixed


def test_renamed_column_keeps_kind_and_dtype():
    class _Renamed(RawCols):
        potential: str = "voltage"

    assert _Renamed().potential == "voltage"
    assert _Renamed().potential.kind == UnitKind.VOLTAGE
    assert _Renamed().dtype_map()["voltage"] == pl.Float64


def test_dtype_map_follows_names_changed_on_the_fly():
    class _Suffixed(FlexibleCols, RawCols):
        def __getattribute__(self, key):
            value = super().__getattribute__(key)
            return f"{value}_x" if isinstance(value, Column) else value

    assert _Suffixed().dtype_map()["mask_x"] == pl.Boolean


def test_new_column_can_be_a_plain_string():
    class _Extended(RawCols):
        aux_potential_anode: str = "aux_potential_anode"

    assert _Extended().aux_potential_anode == "aux_potential_anode"
    assert "aux_potential_anode" not in _Extended().dtype_map()


@pytest.mark.parametrize(
    "duplicate", [copy.copy, copy.deepcopy, lambda c: pickle.loads(pickle.dumps(c))]
)
def test_copies_keep_kind_and_dtype(duplicate):
    column = duplicate(RawCols().current)
    assert (column, column.kind, column.dtype) == (
        "current",
        UnitKind.CURRENT,
        pl.Float64,
    )


def test_engine_output_has_the_declared_dtypes():
    data = Data()
    data.raw = create_raw_data()
    make_step_table(data)
    add_step_c_rate(data)
    make_summary(data)
    ir_to_summary(data)
    c_rates_to_summary(data)
    equivalent_cycles_to_summary(data)
    for frame, cols in ((data.steps, StepCols), (data.summary, CycleCols)):
        declared = {name: name.dtype for name in cols.ordered_names()}
        produced = {n: t for n, t in frame.schema.items() if n in declared}
        assert len(produced) > 15
        assert produced == {name: declared[name] for name in produced}
