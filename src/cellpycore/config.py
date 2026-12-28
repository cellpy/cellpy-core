# Definitions of headers and other constants

"""
This module contains definitions of headers and other constants.

Planned features:
- It should also contain a custom dict-like object that can be used to store
the settings. It should allow for both "dot notation" and "bracket notation" to access the keys.
- It should work well with both Polars and Pandas.
- It should be extendable in case we want to add new features in the future.

"""

from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import polars as pl


class TestMode(StrEnum):
    """Test mode of an electrochemical experiment (cycling configuration).

    Describes whether a cell test is run in the ordinary configuration
    (``NORMAL``) or in the inverted "anode mode" configuration (``INVERTED``).
    This determines the charge/discharge sign conventions the summary / step
    engine must apply when it processes the data.

    The enum is deliberately binary: for sign-convention purposes only "anode
    half-cell vs everything else" matters. cellpy's legacy ``cycle_mode`` string
    carries a wider vocabulary (``"anode"``, ``"cathode"``,
    ``"full_cell"``/``"fullcell"``, ``"standard"``); all non-anode values
    collapse to ``NORMAL`` here. If a finer distinction is ever needed, add new
    members rather than reintroducing free-form strings.

    This is the typed replacement for cellpy's loose ``cycle_mode`` string
    parameter (``cellpy.parameters.prms.Reader.cycle_mode``); it is defined for
    that future use and not yet wired up in this package. When cellpy is
    migrated onto cellpy-core it should pass a ``TestMode`` here instead of a
    bare string, so the mode is validated and the sign conventions are derived
    from it.

    Attributes:
        NORMAL (``"normal"``): The ordinary case (full cells, cathode
            half-cells). The first step uses the standard (non-inverted)
            charge/discharge convention. This is the baseline / default mode.
        INVERTED (``"inverted"``): Anode half-cell ("anode mode"). The electrode
            under test is the anode, cycled against lithium, so the convention
            is inverted relative to ``NORMAL`` (the first step is typically a
            lithiation). This is the case cellpy historically selected with
            ``cycle_mode="anode"``.

    Note:
        Name and members intentionally mirror batbase's metadata enum
        ``ElectroChemicalExperiment.TestMode`` (repo ``ife-bat/batbase``,
        ``src/runs/models.py``). batbase is the metadata/persistence layer; this
        enum is the processing-layer counterpart. They describe the same
        physical reality and must be kept in sync via this mapping::

            TestMode (here)   batbase (stored code)   cellpy cycle_mode
            INVERTED          INVERTED ("i")          "anode"
            NORMAL            NORMAL   ("n")          "full_cell" / "standard" / "cathode"

        Two traps to remember:

        - Storage values differ by layer on purpose: this StrEnum uses the
          self-describing values ``"normal"`` / ``"inverted"``, while batbase
          persists the short codes ``"n"`` / ``"i"`` (its ``TextChoices`` member
          names still read ``NORMAL`` / ``INVERTED``). Translate explicitly at
          the boundary; never compare raw stored values across the two layers.
        - Default-polarity trap: batbase defaults to ``NORMAL``, but cellpy
          historically defaulted ``cycle_mode="anode"`` (i.e. ``INVERTED``).
          When bridging metadata into the engine, map the mode explicitly and
          do not rely on either side's implicit default. The core
          ``legacy.MockMetaTestDependent`` placeholder defaults to ``None``
          (``NORMAL``); only an explicit ``"anode"`` selects ``INVERTED``.
    """

    NORMAL = "normal"
    INVERTED = "inverted"


class ResetGranularity(StrEnum):
    """Reset granularity of a cumulative raw capacity / energy column.

    Describes where a cycler's cumulative capacity / energy counter resets to
    zero. The harmonized raw format mandates ``CYCLE`` (see
    ``docs/specifications/harmonized-raw.md`` §Capacity convention);
    :func:`cellpycore.summarizers.normalize_capacity_granularity` uses this enum
    to normalize ``STEP`` / ``TEST`` cumulative raw from other cyclers to the
    mandated ``CYCLE`` convention before aggregation.

    Attributes:
        CYCLE (``"cycle"``): Counter resets at each cycle boundary (accumulates
            across a cycle's steps for its direction). The mandated harmonized
            convention and the default; normalizing a ``CYCLE`` input is a no-op.
        STEP (``"step"``): Counter resets at each step boundary (accumulates only
            within a step).
        TEST (``"test"``): Counter never resets (accumulates across the whole
            test for its direction).
    """

    CYCLE = "cycle"
    STEP = "step"
    TEST = "test"


class StepDirection(StrEnum):
    """Current direction of a charge / discharge step.

    Used by :func:`cellpycore.summarizers.renumber_cycles` to say which
    direction *opens* a cycle when a cycler's cycle counter has to be repaired
    (e.g. a full cell whose test starts with a lone discharge). Deliberately
    separate from :class:`TestMode`: ``TestMode`` is about sign / coulombic-
    efficiency polarity, this enum is about the ordering of half-cycles within
    a cycle.

    Attributes:
        CHARGE (``"charge"``): Charge steps (``charge``, ``cv_charge``,
            ``taper_charge``, ``charge_cv``). The usual opening direction for
            full cells and cathode half-cells (``TestMode.NORMAL``).
        DISCHARGE (``"discharge"``): Discharge steps (``discharge``,
            ``cv_discharge``, ``taper_discharge``, ``discharge_cv``). The usual
            opening direction for anode half-cells (``TestMode.INVERTED``).
    """

    CHARGE = "charge"
    DISCHARGE = "discharge"


class StepType(StrEnum):
    """Canonical step-type labels for the ``step_type`` column of the step table.

    This is the single source of truth for the step-type vocabulary (the
    ``STEP_TYPES`` list below is derived from it). It mirrors old cellpy's
    ``CellpyCell.list_of_step_types`` so cross-repo step-type parity is
    preserved.

    Like the other enums in this module it is a *reference* vocabulary: the step
    table stores plain strings and the engine does not validate against this
    enum, so unknown values are still allowed. Extend by adding members rather
    than introducing free-form strings elsewhere.

    Note:
        Not every member is emitted by the built-in classifier. ``_classify_steps``
        in ``summarizers.py`` currently emits only ``charge``, ``discharge``,
        ``cv_charge``, ``cv_discharge``, ``ocvrlx_up``, ``ocvrlx_down``, ``ir``
        and ``rest``. The remaining members (``taper_charge``,
        ``taper_discharge``, ``charge_cv``, ``discharge_cv``, ``not_known``)
        come from explicit step specifications, overrides, or legacy data.

        Known discrepancy (not reconciled here to preserve golden-test parity):
        the classifier labels uncategorized steps with the empty string ``""``,
        not ``not_known``. Unifying ``""`` and ``NOT_KNOWN`` is a follow-up.

    Attributes:
        CHARGE (``"charge"``): Constant-current (or general) charge step.
        DISCHARGE (``"discharge"``): Constant-current (or general) discharge step.
        CV_CHARGE (``"cv_charge"``): Constant-voltage portion of a charge step.
        CV_DISCHARGE (``"cv_discharge"``): Constant-voltage portion of a discharge step.
        TAPER_CHARGE (``"taper_charge"``): Tapering (CV tail) charge step.
        TAPER_DISCHARGE (``"taper_discharge"``): Tapering (CV tail) discharge step.
        CHARGE_CV (``"charge_cv"``): Charge step that includes a CV phase.
        DISCHARGE_CV (``"discharge_cv"``): Discharge step that includes a CV phase.
        OCVRLX_UP (``"ocvrlx_up"``): Open-circuit voltage relaxation, rising potential.
        OCVRLX_DOWN (``"ocvrlx_down"``): Open-circuit voltage relaxation, falling potential.
        IR (``"ir"``): Internal-resistance (instantaneous) step.
        REST (``"rest"``): Rest / pause step (no current, stable potential).
        NOT_KNOWN (``"not_known"``): Uncategorized step (see Note about ``""``).
    """

    CHARGE = "charge"
    DISCHARGE = "discharge"
    CV_CHARGE = "cv_charge"
    CV_DISCHARGE = "cv_discharge"
    TAPER_CHARGE = "taper_charge"
    TAPER_DISCHARGE = "taper_discharge"
    CHARGE_CV = "charge_cv"
    DISCHARGE_CV = "discharge_cv"
    OCVRLX_UP = "ocvrlx_up"
    OCVRLX_DOWN = "ocvrlx_down"
    IR = "ir"
    REST = "rest"
    NOT_KNOWN = "not_known"


# Canonical list of step-type labels, derived from ``StepType`` so there is a
# single source of truth. Kept as a plain list (and named ``STEP_TYPES``) for
# backwards compatibility with existing importers.
STEP_TYPES = [member.value for member in StepType]


class StepMode(StrEnum):
    """Control mode of a step for the ``step_mode`` column of the raw table.

    Describes how the cycler regulated the step (constant current, constant
    voltage, constant power). Like the other enums here it is a *reference*
    vocabulary: the raw table stores plain strings and unknown values are
    allowed; extend by adding members.

    Not produced by the engine yet (only the mock-data helper sets a value).

    Note:
        Absence / "no specific mode" is represented by a null value in the
        table, not by the literal string ``"None"``. The spec table in
        ``docs/specifications/harmonized-raw.md`` lists ``"None"``
        as a sample value; that is documentation shorthand for "missing" and is
        intentionally not a member here.

    Attributes:
        CC (``"CC"``): Constant current.
        CV (``"CV"``): Constant voltage.
        CP (``"CP"``): Constant power.
    """

    CC = "CC"
    CV = "CV"
    CP = "CP"


class CycleType(StrEnum):
    """Cycle classification for the ``cycle_type`` column of the raw table.

    A *reference* vocabulary (plain strings stored in the table, unknown values
    allowed, extend by adding members). Values keep the capitalization used in
    the spec table in ``docs/specifications/harmonized-raw.md``.

    Not used by the engine yet.

    Note:
        This may migrate into per-test metadata as ``test_type`` rather than
        staying a per-row raw column (see
        ``.issueflows/04-designs-and-guides/test-metadata-and-merging.md``).
        ``GITT`` also appears as a ``test_type`` example, so ``cycle_type`` and
        ``test_type`` may later be unified into one vocabulary.

    Attributes:
        STANDARD (``"Standard"``): Ordinary cycling.
        GITT (``"GITT"``): Galvanostatic Intermittent Titration Technique.
        ICI (``"ICI"``): Intermittent Current Interruption.
        CHARACTERIZATION (``"Characterization"``): Characterization cycle.
    """

    STANDARD = "Standard"
    GITT = "GITT"
    ICI = "ICI"
    CHARACTERIZATION = "Characterization"


class UnitKind(StrEnum):
    """What a column measures, and thereby which unit its values are in.

    A kind and not a fixed unit, because the unit differs between cells: one
    tester gives the current in A and another in mA. The kinds that depend on the
    cell are named after the attributes of
    :class:`~cellpycore.units.spec.CellpyUnits`, so the unit is
    ``getattr(units, column.kind)``.

    Attributes:
        CURRENT, CHARGE, VOLTAGE, TIME, RESISTANCE, POWER, ENERGY, TEMPERATURE,
            PRESSURE: The unit is the attribute of that name in the units of the cell.
        PERCENT (``"percent"``): Always percent.
        C_RATE (``"c_rate"``): Always per hour.
        TIMESTAMP (``"timestamp"``): Always nanoseconds since the Unix epoch, UTC.
        NONE (``"none"``): No unit (numbers, labels, flags and ratios).
    """

    CURRENT = "current"
    CHARGE = "charge"
    VOLTAGE = "voltage"
    TIME = "time"
    RESISTANCE = "resistance"
    POWER = "power"
    ENERGY = "energy"
    TEMPERATURE = "temperature"
    PRESSURE = "pressure"
    PERCENT = "percent"
    C_RATE = "c_rate"
    TIMESTAMP = "timestamp"
    NONE = "none"


class Column(str):
    """A column name that also knows its unit kind and dtype.

    It is a plain ``str`` in every other respect, so it can be used directly as a
    column name in polars and pandas. Strings made from it (``f"{column}_mean"``)
    are ordinary strings.

    Attributes:
        kind (UnitKind): What the column measures.
        dtype_name (str): Name of the polars dtype, e.g. ``"Float64"``.

    Example:
        >>> potential = RawCols().potential
        >>> potential == "potential", str(potential.kind)
        (True, 'voltage')
    """

    kind: UnitKind
    dtype_name: str

    def __new__(cls, name: str, dtype_name: str, kind: UnitKind = UnitKind.NONE):
        column = super().__new__(cls, name)
        column.dtype_name = dtype_name
        column.kind = kind
        return column

    def __getnewargs__(self) -> tuple:
        """Arguments used to rebuild the column when it is copied or unpickled."""
        return str(self), self.dtype_name, self.kind

    @property
    def dtype(self) -> "pl.DataType":
        """The polars dtype (polars is only imported when this is used)."""
        import polars as pl

        return getattr(pl, self.dtype_name)


@dataclass
class BaseCols:
    """Shared base for all column-header objects.

    Provides the ``__version__`` field and bracket-notation access
    (``cols["name"]``) on top of attribute access (``cols.name``), so concrete
    header classes can be used interchangeably with both styles.
    """

    __version__: str = "0.1.0"

    def __init_subclass__(cls, **kwargs):
        """Let a column renamed with a plain ``str`` keep its unit kind and dtype."""
        super().__init_subclass__(**kwargs)
        for attr, name in list(vars(cls).items()):
            inherited = getattr(super(cls, cls), attr, None)
            if isinstance(inherited, Column) and type(name) is str:
                setattr(cls, attr, Column(name, inherited.dtype_name, inherited.kind))

    def __getitem__(self, key: str) -> str:
        """Allow for bracket notation"""
        return getattr(self, key)


class FlexibleCols(BaseCols):
    """Opt-in base that allows per-attribute name modification.

    Behaves like ``BaseCols`` but routes every attribute access through
    ``__getattribute__``, so subclasses can transform header names on the fly
    (e.g. add a prefix/suffix). This flexibility costs some performance, so use
    it only when dynamic header names are actually needed.
    """

    def __getattribute__(self, key: str) -> str:
        """Modification of the attribute can be done here.

        When implemented in the actual column classes (e.g. CycleCols), you have to add
        a comment in this docstring to show the version of the implementation.

        version 0.1.0:
        - uses the default getattr method, implemented only for showing future us
          where to put code.

        Example: adding a suffix to the attribute name.

            >> original_item = super().__getattribute__(key)
            >> # Since __getattribute__ is used for all attributes (not only the ones we defined in the class)
            >> # we need to check the type of the attribute before we can modify it.
            >> if isinstance(original_item, str):
            >>     modified_item = original_item + "_modified"
            >> else:
            >>     modified_item = original_item
            >> return modified_item

        """

        return super().__getattribute__(key)


class Cols(BaseCols):
    """Standard base for the concrete column-header classes.

    ``CycleCols``, ``StepCols`` and ``RawCols`` inherit from this. Add common
    functionality shared across all header classes here (e.g. a ``to_json``
    method). To enable dynamic header names, swap the inheritance to
    ``FlexibleCols`` (which incurs some performance loss).
    """

    @classmethod
    def ordered_names(cls) -> list[str]:
        """Return native column name strings in class declaration order.

        Iterates ``cls.__annotations__`` (declaration order) and resolves each
        attribute on a fresh instance so ``FlexibleCols`` subclasses can
        transform names via ``__getattribute__``. Attributes whose names start
        with ``_`` are omitted.

        Returns:
            list[str]: Column name strings in spec/declaration order.

        Note:
            Prefer this over ``vars(RawCols)`` (picks up non-column class
            entries) or ``dataclasses.fields(RawCols)`` (only sees inherited
            ``BaseCols`` fields such as ``__version__``, not subclass columns).
        """
        cols = cls()
        return [
            getattr(cols, name)
            for name in cls.__annotations__
            if not name.startswith("_")
        ]


@dataclass(frozen=True)
class Schema:
    """Bundle of the column-header objects for one cell.

    Holds the raw, cycle (summary) and step header definitions so the summary /
    step engine can read its column names from an injected object instead of
    module-level globals. This is what makes the engine schema-agnostic and
    thread-safe: each cell carries its own schema.

    Each native column also carries its dtype and its unit *kind* (see
    :class:`Column` and :class:`UnitKind`), so that consumers can label axes and
    exports without a separate table of column units. The schema holds no actual
    units, on purpose: they differ between cells, while the schema is the same.
    The engine does not read the kinds. It handles units by value, and multiplies
    by precomputed conversion factors supplied by the caller.
    """

    raw: BaseCols
    cycle: BaseCols
    step: BaseCols


class CycleCols(Cols):
    """Column-header definitions for the per-cycle summary table.

    Each attribute maps a logical quantity to the column name used in the
    per-cycle summary produced by the summary engine (capacities, efficiencies,
    durations, per-direction current/potential/power statistics, etc.).
    """

    # Compact per-test key (mirrors ``RawCols.test_id``); the leading component of
    # the composite ``(test_id, cycle_num, …)`` group key so merged objects
    # holding many tests never mix cycles across tests. Defaults to ``0`` for a
    # single unmerged test.
    test_id: Column = Column("test_id", "Int64")
    cycle_num: Column = Column("cycle_num", "Int64")
    mask: Column = Column("mask", "Boolean")
    datapoint_num_first: Column = Column("datapoint_num_first", "Int64")
    datapoint_num_last: Column = Column("datapoint_num_last", "Int64")
    # Absolute timestamps: int64 nanoseconds since the Unix epoch, UTC (see
    # cellpycore.timestamps for ns <-> seconds / datetime conversion helpers).
    first_epoch_time_utc: Column = Column(
        "first_epoch_time_utc", "Int64", UnitKind.TIMESTAMP
    )
    last_epoch_time_utc: Column = Column(
        "last_epoch_time_utc", "Int64", UnitKind.TIMESTAMP
    )
    first_test_time: Column = Column("first_test_time", "Float64", UnitKind.TIME)
    last_test_time: Column = Column("last_test_time", "Float64", UnitKind.TIME)
    cycle_duration: Column = Column("cycle_duration", "Float64", UnitKind.TIME)
    charge_duration: Column = Column("charge_duration", "Float64", UnitKind.TIME)
    discharge_duration: Column = Column("discharge_duration", "Float64", UnitKind.TIME)
    rest_duration: Column = Column("rest_duration", "Float64", UnitKind.TIME)
    charge_capacity: Column = Column("charge_capacity", "Float64", UnitKind.CHARGE)
    discharge_capacity: Column = Column(
        "discharge_capacity", "Float64", UnitKind.CHARGE
    )
    charge_capacity_loss: Column = Column(
        "charge_capacity_loss", "Float64", UnitKind.CHARGE
    )
    discharge_capacity_loss: Column = Column(
        "discharge_capacity_loss", "Float64", UnitKind.CHARGE
    )
    coulombic_difference: Column = Column(
        "coulombic_difference", "Float64", UnitKind.CHARGE
    )
    coulombic_efficiency: Column = Column(
        "coulombic_efficiency", "Float64", UnitKind.PERCENT
    )
    test_cumulated_charge_capacity: Column = Column(
        "test_cumulated_charge_capacity", "Float64", UnitKind.CHARGE
    )
    test_cumulated_discharge_capacity: Column = Column(
        "test_cumulated_discharge_capacity", "Float64", UnitKind.CHARGE
    )
    test_cumulated_coulombic_difference: Column = Column(
        "test_cumulated_coulombic_difference", "Float64", UnitKind.CHARGE
    )
    test_cumulated_charge_capacity_loss: Column = Column(
        "test_cumulated_charge_capacity_loss", "Float64", UnitKind.CHARGE
    )
    test_cumulated_discharge_capacity_loss: Column = Column(
        "test_cumulated_discharge_capacity_loss", "Float64", UnitKind.CHARGE
    )
    test_net_capacity: Column = Column("test_net_capacity", "Float64", UnitKind.CHARGE)
    charge_energy: Column = Column("charge_energy", "Float64", UnitKind.ENERGY)
    discharge_energy: Column = Column("discharge_energy", "Float64", UnitKind.ENERGY)
    cycle_net_energy: Column = Column("cycle_net_energy", "Float64", UnitKind.ENERGY)
    energy_efficiency: Column = Column("energy_efficiency", "Float64", UnitKind.PERCENT)
    test_cumulated_charge_energy: Column = Column(
        "test_cumulated_charge_energy", "Float64", UnitKind.ENERGY
    )
    test_cumulated_discharge_energy: Column = Column(
        "test_cumulated_discharge_energy", "Float64", UnitKind.ENERGY
    )
    test_net_energy: Column = Column("test_net_energy", "Float64", UnitKind.ENERGY)
    current_charge_mean: Column = Column(
        "current_charge_mean", "Float64", UnitKind.CURRENT
    )
    current_charge_mean_tw: Column = Column(
        "current_charge_mean_tw", "Float64", UnitKind.CURRENT
    )
    current_charge_mean_cw: Column = Column(
        "current_charge_mean_cw", "Float64", UnitKind.CURRENT
    )
    current_charge_max: Column = Column(
        "current_charge_max", "Float64", UnitKind.CURRENT
    )
    current_charge_min: Column = Column(
        "current_charge_min", "Float64", UnitKind.CURRENT
    )
    current_discharge_mean: Column = Column(
        "current_discharge_mean", "Float64", UnitKind.CURRENT
    )
    current_discharge_mean_tw: Column = Column(
        "current_discharge_mean_tw", "Float64", UnitKind.CURRENT
    )
    current_discharge_mean_cw: Column = Column(
        "current_discharge_mean_cw", "Float64", UnitKind.CURRENT
    )
    current_discharge_max: Column = Column(
        "current_discharge_max", "Float64", UnitKind.CURRENT
    )
    current_discharge_min: Column = Column(
        "current_discharge_min", "Float64", UnitKind.CURRENT
    )
    potential_charge_mean: Column = Column(
        "potential_charge_mean", "Float64", UnitKind.VOLTAGE
    )
    potential_charge_mean_tw: Column = Column(
        "potential_charge_mean_tw", "Float64", UnitKind.VOLTAGE
    )
    potential_charge_mean_cw: Column = Column(
        "potential_charge_mean_cw", "Float64", UnitKind.VOLTAGE
    )
    potential_charge_max: Column = Column(
        "potential_charge_max", "Float64", UnitKind.VOLTAGE
    )
    potential_charge_min: Column = Column(
        "potential_charge_min", "Float64", UnitKind.VOLTAGE
    )
    potential_discharge_mean: Column = Column(
        "potential_discharge_mean", "Float64", UnitKind.VOLTAGE
    )
    potential_discharge_mean_tw: Column = Column(
        "potential_discharge_mean_tw", "Float64", UnitKind.VOLTAGE
    )
    potential_discharge_mean_cw: Column = Column(
        "potential_discharge_mean_cw", "Float64", UnitKind.VOLTAGE
    )
    potential_discharge_max: Column = Column(
        "potential_discharge_max", "Float64", UnitKind.VOLTAGE
    )
    potential_discharge_min: Column = Column(
        "potential_discharge_min", "Float64", UnitKind.VOLTAGE
    )
    potential_start_charge: Column = Column(
        "potential_start_charge", "Float64", UnitKind.VOLTAGE
    )
    potential_end_charge: Column = Column(
        "potential_end_charge", "Float64", UnitKind.VOLTAGE
    )
    potential_start_discharge: Column = Column(
        "potential_start_discharge", "Float64", UnitKind.VOLTAGE
    )
    potential_end_discharge: Column = Column(
        "potential_end_discharge", "Float64", UnitKind.VOLTAGE
    )
    voltage_efficiency: Column = Column(
        "voltage_efficiency", "Float64", UnitKind.PERCENT
    )
    power_charge_mean: Column = Column("power_charge_mean", "Float64", UnitKind.POWER)
    power_charge_mean_tw: Column = Column(
        "power_charge_mean_tw", "Float64", UnitKind.POWER
    )
    power_charge_mean_cw: Column = Column(
        "power_charge_mean_cw", "Float64", UnitKind.POWER
    )
    power_charge_max: Column = Column("power_charge_max", "Float64", UnitKind.POWER)
    power_charge_min: Column = Column("power_charge_min", "Float64", UnitKind.POWER)
    power_discharge_mean: Column = Column(
        "power_discharge_mean", "Float64", UnitKind.POWER
    )
    power_discharge_mean_tw: Column = Column(
        "power_discharge_mean_tw", "Float64", UnitKind.POWER
    )
    power_discharge_mean_cw: Column = Column(
        "power_discharge_mean_cw", "Float64", UnitKind.POWER
    )
    power_discharge_max: Column = Column(
        "power_discharge_max", "Float64", UnitKind.POWER
    )
    power_discharge_min: Column = Column(
        "power_discharge_min", "Float64", UnitKind.POWER
    )
    ir_start_charge: Column = Column("ir_start_charge", "Float64", UnitKind.RESISTANCE)
    ir_end_charge: Column = Column("ir_end_charge", "Float64", UnitKind.RESISTANCE)
    ir_start_discharge: Column = Column(
        "ir_start_discharge", "Float64", UnitKind.RESISTANCE
    )
    ir_end_discharge: Column = Column(
        "ir_end_discharge", "Float64", UnitKind.RESISTANCE
    )
    relaxation_potential_charge: Column = Column(
        "relaxation_potential_charge", "Float64", UnitKind.VOLTAGE
    )
    relaxation_potential_discharge: Column = Column(
        "relaxation_potential_discharge", "Float64", UnitKind.VOLTAGE
    )
    open_circuit_potential_charge: Column = Column(
        "open_circuit_potential_charge", "Float64", UnitKind.VOLTAGE
    )
    open_circuit_potential_discharge: Column = Column(
        "open_circuit_potential_discharge", "Float64", UnitKind.VOLTAGE
    )
    cv_share: Column = Column("cv_share", "Float64", UnitKind.PERCENT)
    cv_charge_capacity: Column = Column(
        "cv_charge_capacity", "Float64", UnitKind.CHARGE
    )
    cv_charge_energy: Column = Column("cv_charge_energy", "Float64", UnitKind.ENERGY)
    cv_charge_time: Column = Column("cv_charge_time", "Float64", UnitKind.TIME)
    cc_charge_capacity: Column = Column(
        "cc_charge_capacity", "Float64", UnitKind.CHARGE
    )
    cc_charge_energy: Column = Column("cc_charge_energy", "Float64", UnitKind.ENERGY)
    cc_charge_time: Column = Column("cc_charge_time", "Float64", UnitKind.TIME)
    # Per-cycle cell-temperature statistics, aggregated from the raw
    # ``aux_temperature_cell`` signal. Declared here (like the per-direction
    # current/potential/power stats above) ahead of engine support; the summary
    # engine does not populate them yet. ``_mean`` / ``_last`` map to the legacy
    # ``temperature_mean`` / ``temperature_last`` summary columns.
    temperature_cell_mean: Column = Column(
        "temperature_cell_mean", "Float64", UnitKind.TEMPERATURE
    )
    temperature_cell_max: Column = Column(
        "temperature_cell_max", "Float64", UnitKind.TEMPERATURE
    )
    temperature_cell_min: Column = Column(
        "temperature_cell_min", "Float64", UnitKind.TEMPERATURE
    )
    temperature_cell_last: Column = Column(
        "temperature_cell_last", "Float64", UnitKind.TEMPERATURE
    )
    # Derived/scaled columns produced by the standalone native summary path
    # (``add_scaled_summary_columns`` + the C-rate / IR helpers). These were
    # previously legacy-only "bridge extras" (see step-table-polars-migration.md,
    # Phase 3b); issue #21 brings them onto the native schema so the native path
    # is self-sufficient. ``ir_charge`` / ``ir_discharge`` are the behaviour-
    # preserving single-value IR targets (the four ``ir_start/end_*`` columns
    # above remain reserved for the richer future IR model).
    normalized_cycle_index: Column = Column("normalized_cycle_index", "Float64")
    # Throughput-based ageing metrics (issue #138). ``throughput_to_raw`` reuses
    # these same names for the columns it adds to the raw frame.
    test_cumulated_capacity_throughput: Column = Column(
        "test_cumulated_capacity_throughput", "Float64", UnitKind.CHARGE
    )
    equivalent_full_cycles: Column = Column("equivalent_full_cycles", "Float64")
    charge_c_rate: Column = Column("charge_c_rate", "Float64", UnitKind.C_RATE)
    discharge_c_rate: Column = Column("discharge_c_rate", "Float64", UnitKind.C_RATE)
    ir_charge: Column = Column("ir_charge", "Float64", UnitKind.RESISTANCE)
    ir_discharge: Column = Column("ir_discharge", "Float64", UnitKind.RESISTANCE)

    @property
    def specific_columns(self) -> list:
        """Summary columns that get specific (per mass / area / volume) variants.

        Returns the capacity-like columns that ``generate_specific_summary_columns``
        scales into ``{col}_gravimetric`` / ``{col}_areal`` / ``{col}_absolute``
        variants. Mirrors the legacy ``HeadersSummary.specific_columns`` list using
        the native column names (the native schema has no ``shifted_*`` columns, so
        those legacy entries are dropped).
        """
        return [
            self.discharge_capacity,
            self.charge_capacity,
            self.test_cumulated_charge_capacity,
            self.test_cumulated_discharge_capacity,
            self.coulombic_difference,
            self.test_cumulated_coulombic_difference,
            self.discharge_capacity_loss,
            self.charge_capacity_loss,
            self.test_cumulated_discharge_capacity_loss,
            self.test_cumulated_charge_capacity_loss,
        ]


class StepCols(Cols):
    """Column-header definitions for the per-step summary table.

    Each attribute maps a logical quantity to the column name used in the
    per-step summary (per-step statistics such as mean/std/min/max/first/last/
    delta for time, current, potential, capacity, energy, power and internal
    resistance, plus the per-step C-rate estimate).

    Note:
        Attributes name the **native output columns** for the default contract.
        The step engine builds aggregates as ``<base>_<stat>`` where ``<base>``
        comes from the raw signal stems in ``step_stats._SIGNAL_BASES``
        (``current``, ``potential``, ``charge_capacity``, …) and ``<stat>`` is
        one of ``mean``, ``std``, ``min``, ``max``, ``first``, ``last``, or
        ``delta``. Custom ``StepCols.current_mean`` (etc.) does **not** retarget
        aggregation or step-type classification today; only group keys,
        ``step_type``, and ``c_rate`` honour injected renames. The legacy bridge
        renames via ``legacy.mapping.native_to_legacy_step()`` after the engine
        runs.
    """

    # Compact per-test key (mirrors ``RawCols.test_id``); the leading component of
    # the composite ``(test_id, cycle_num, step_num, …)`` group key so merged
    # objects holding many tests never mix cycles/steps across tests. Defaults to
    # ``0`` for a single unmerged test.
    test_id: Column = Column("test_id", "Int64")
    cycle_num: Column = Column("cycle_num", "Int64")
    step_num: Column = Column("step_num", "Int64")
    sub_step_num: Column = Column("sub_step_num", "Int32")
    # ``step_type`` values draw from the ``StepType`` vocabulary.
    step_type: Column = Column("step_type", "Utf8")
    # ``sub_step_type`` is currently reserved and left unpopulated (the step
    # engine writes null). When used it is expected to draw from the same
    # ``StepType`` vocabulary; its exact semantics are still TBD.
    sub_step_type: Column = Column("sub_step_type", "Utf8")
    mask: Column = Column("mask", "Boolean")
    datapoint_num_first: Column = Column("datapoint_num_first", "Int64")
    datapoint_num_last: Column = Column("datapoint_num_last", "Int64")
    test_time_first: Column = Column("test_time_first", "Float64", UnitKind.TIME)
    test_time_last: Column = Column("test_time_last", "Float64", UnitKind.TIME)
    step_time_mean: Column = Column("step_time_mean", "Float64", UnitKind.TIME)
    step_time_std: Column = Column("step_time_std", "Float64", UnitKind.TIME)
    step_time_min: Column = Column("step_time_min", "Float64", UnitKind.TIME)
    step_time_max: Column = Column("step_time_max", "Float64", UnitKind.TIME)
    step_time_first: Column = Column("step_time_first", "Float64", UnitKind.TIME)
    step_time_last: Column = Column("step_time_last", "Float64", UnitKind.TIME)
    step_time_delta: Column = Column("step_time_delta", "Float64", UnitKind.PERCENT)
    current_mean: Column = Column("current_mean", "Float64", UnitKind.CURRENT)
    current_std: Column = Column("current_std", "Float64", UnitKind.CURRENT)
    current_min: Column = Column("current_min", "Float64", UnitKind.CURRENT)
    current_max: Column = Column("current_max", "Float64", UnitKind.CURRENT)
    current_first: Column = Column("current_first", "Float64", UnitKind.CURRENT)
    current_last: Column = Column("current_last", "Float64", UnitKind.CURRENT)
    current_delta: Column = Column("current_delta", "Float64", UnitKind.PERCENT)
    potential_mean: Column = Column("potential_mean", "Float64", UnitKind.VOLTAGE)
    potential_std: Column = Column("potential_std", "Float64", UnitKind.VOLTAGE)
    potential_min: Column = Column("potential_min", "Float64", UnitKind.VOLTAGE)
    potential_max: Column = Column("potential_max", "Float64", UnitKind.VOLTAGE)
    potential_first: Column = Column("potential_first", "Float64", UnitKind.VOLTAGE)
    potential_last: Column = Column("potential_last", "Float64", UnitKind.VOLTAGE)
    potential_delta: Column = Column("potential_delta", "Float64", UnitKind.PERCENT)
    charge_capacity_mean: Column = Column(
        "charge_capacity_mean", "Float64", UnitKind.CHARGE
    )
    charge_capacity_std: Column = Column(
        "charge_capacity_std", "Float64", UnitKind.CHARGE
    )
    charge_capacity_min: Column = Column(
        "charge_capacity_min", "Float64", UnitKind.CHARGE
    )
    charge_capacity_max: Column = Column(
        "charge_capacity_max", "Float64", UnitKind.CHARGE
    )
    charge_capacity_first: Column = Column(
        "charge_capacity_first", "Float64", UnitKind.CHARGE
    )
    charge_capacity_last: Column = Column(
        "charge_capacity_last", "Float64", UnitKind.CHARGE
    )
    charge_capacity_delta: Column = Column(
        "charge_capacity_delta", "Float64", UnitKind.PERCENT
    )
    discharge_capacity_mean: Column = Column(
        "discharge_capacity_mean", "Float64", UnitKind.CHARGE
    )
    discharge_capacity_std: Column = Column(
        "discharge_capacity_std", "Float64", UnitKind.CHARGE
    )
    discharge_capacity_min: Column = Column(
        "discharge_capacity_min", "Float64", UnitKind.CHARGE
    )
    discharge_capacity_max: Column = Column(
        "discharge_capacity_max", "Float64", UnitKind.CHARGE
    )
    discharge_capacity_first: Column = Column(
        "discharge_capacity_first", "Float64", UnitKind.CHARGE
    )
    discharge_capacity_last: Column = Column(
        "discharge_capacity_last", "Float64", UnitKind.CHARGE
    )
    discharge_capacity_delta: Column = Column(
        "discharge_capacity_delta", "Float64", UnitKind.PERCENT
    )
    power_mean: Column = Column("power_mean", "Float64", UnitKind.POWER)
    power_std: Column = Column("power_std", "Float64", UnitKind.POWER)
    power_min: Column = Column("power_min", "Float64", UnitKind.POWER)
    power_max: Column = Column("power_max", "Float64", UnitKind.POWER)
    power_first: Column = Column("power_first", "Float64", UnitKind.POWER)
    power_last: Column = Column("power_last", "Float64", UnitKind.POWER)
    power_delta: Column = Column("power_delta", "Float64", UnitKind.PERCENT)
    charge_energy_mean: Column = Column(
        "charge_energy_mean", "Float64", UnitKind.ENERGY
    )
    charge_energy_std: Column = Column("charge_energy_std", "Float64", UnitKind.ENERGY)
    charge_energy_min: Column = Column("charge_energy_min", "Float64", UnitKind.ENERGY)
    charge_energy_max: Column = Column("charge_energy_max", "Float64", UnitKind.ENERGY)
    charge_energy_first: Column = Column(
        "charge_energy_first", "Float64", UnitKind.ENERGY
    )
    charge_energy_last: Column = Column(
        "charge_energy_last", "Float64", UnitKind.ENERGY
    )
    charge_energy_delta: Column = Column(
        "charge_energy_delta", "Float64", UnitKind.PERCENT
    )
    discharge_energy_mean: Column = Column(
        "discharge_energy_mean", "Float64", UnitKind.ENERGY
    )
    discharge_energy_std: Column = Column(
        "discharge_energy_std", "Float64", UnitKind.ENERGY
    )
    discharge_energy_min: Column = Column(
        "discharge_energy_min", "Float64", UnitKind.ENERGY
    )
    discharge_energy_max: Column = Column(
        "discharge_energy_max", "Float64", UnitKind.ENERGY
    )
    discharge_energy_first: Column = Column(
        "discharge_energy_first", "Float64", UnitKind.ENERGY
    )
    discharge_energy_last: Column = Column(
        "discharge_energy_last", "Float64", UnitKind.ENERGY
    )
    discharge_energy_delta: Column = Column(
        "discharge_energy_delta", "Float64", UnitKind.PERCENT
    )
    internal_resistance_mean: Column = Column(
        "internal_resistance_mean", "Float64", UnitKind.RESISTANCE
    )
    internal_resistance_std: Column = Column(
        "internal_resistance_std", "Float64", UnitKind.RESISTANCE
    )
    internal_resistance_min: Column = Column(
        "internal_resistance_min", "Float64", UnitKind.RESISTANCE
    )
    internal_resistance_max: Column = Column(
        "internal_resistance_max", "Float64", UnitKind.RESISTANCE
    )
    internal_resistance_first: Column = Column(
        "internal_resistance_first", "Float64", UnitKind.RESISTANCE
    )
    internal_resistance_last: Column = Column(
        "internal_resistance_last", "Float64", UnitKind.RESISTANCE
    )
    internal_resistance_delta: Column = Column(
        "internal_resistance_delta", "Float64", UnitKind.PERCENT
    )
    ref_potential_mean: Column = Column(
        "ref_potential_mean", "Float64", UnitKind.VOLTAGE
    )
    ref_potential_std: Column = Column("ref_potential_std", "Float64", UnitKind.VOLTAGE)
    ref_potential_min: Column = Column("ref_potential_min", "Float64", UnitKind.VOLTAGE)
    ref_potential_max: Column = Column("ref_potential_max", "Float64", UnitKind.VOLTAGE)
    ref_potential_first: Column = Column(
        "ref_potential_first", "Float64", UnitKind.VOLTAGE
    )
    ref_potential_last: Column = Column(
        "ref_potential_last", "Float64", UnitKind.VOLTAGE
    )
    ref_potential_delta: Column = Column(
        "ref_potential_delta", "Float64", UnitKind.PERCENT
    )
    # Per-step C-rate estimate (legacy ``rate_avr``).
    c_rate: Column = Column("c_rate", "Float64", UnitKind.C_RATE)


class RawCols(Cols):
    """Column-header definitions for the harmonized raw data table.

    Each attribute maps a logical quantity to the column name used in the
    harmonized raw format that cellpy-core consumes. The authoritative spec is
    ``docs/specifications/harmonized-raw.md``; the column order here
    mirrors that spec table.
    """

    # Follows docs/specifications/harmonized-raw.md (authoritative,
    # 2025-09-17). Column order mirrors the spec table.
    datapoint_num: Column = Column("datapoint_num", "Int64")
    source_datapoint_num: Column = Column("source_datapoint_num", "Int64")
    mask: Column = Column("mask", "Boolean")
    # int64 nanoseconds since the Unix epoch, UTC (canonical absolute-timestamp
    # dtype; see cellpycore.timestamps). ``test_time`` / ``step_time`` below are
    # relative elapsed *seconds* (float), not absolute timestamps.
    epoch_time_utc: Column = Column("epoch_time_utc", "Int64", UnitKind.TIMESTAMP)
    test_time: Column = Column("test_time", "Float64", UnitKind.TIME)
    step_time: Column = Column("step_time", "Float64", UnitKind.TIME)
    source_type: Column = Column("source_type", "Utf8")
    source_uuid: Column = Column("source_uuid", "Utf8")
    test_id: Column = Column("test_id", "Int64")
    step_num: Column = Column("step_num", "Int64")
    source_step_num: Column = Column("source_step_num", "Int64")
    step_type: Column = Column("step_type", "Utf8")
    step_type_detail: Column = Column("step_type_detail", "Utf8")
    step_mode: Column = Column("step_mode", "Utf8")
    cycle_num: Column = Column("cycle_num", "Int64")
    cycle_type: Column = Column("cycle_type", "Utf8")
    potential: Column = Column("potential", "Float64", UnitKind.VOLTAGE)
    current: Column = Column("current", "Float64", UnitKind.CURRENT)
    # Capacity / energy are cumulative per cycle, per direction (reset each cycle).
    # See docs/specifications/harmonized-raw.md ("Capacity convention").
    cumulative_charge_capacity: Column = Column(
        "cumulative_charge_capacity", "Float64", UnitKind.CHARGE
    )
    cumulative_discharge_capacity: Column = Column(
        "cumulative_discharge_capacity", "Float64", UnitKind.CHARGE
    )
    cumulative_charge_energy: Column = Column(
        "cumulative_charge_energy", "Float64", UnitKind.ENERGY
    )
    cumulative_discharge_energy: Column = Column(
        "cumulative_discharge_energy", "Float64", UnitKind.ENERGY
    )
    step_charge_power: Column = Column("step_charge_power", "Float64", UnitKind.POWER)
    step_discharge_power: Column = Column(
        "step_discharge_power", "Float64", UnitKind.POWER
    )
    internal_resistance: Column = Column(
        "internal_resistance", "Float64", UnitKind.RESISTANCE
    )
    # Reference-electrode potential (3-electrode setups); optional value.
    ref_potential: Column = Column("ref_potential", "Float64", UnitKind.VOLTAGE)
    # Auxiliary columns (aux_<quantity>_<name> scheme). Defaults below cover the
    # cell/chamber temperatures and cell pressure named in the spec.
    aux_temperature_cell: Column = Column(
        "aux_temperature_cell", "Float64", UnitKind.TEMPERATURE
    )
    aux_temperature_chamber: Column = Column(
        "aux_temperature_chamber", "Float64", UnitKind.TEMPERATURE
    )
    aux_pressure_cell: Column = Column(
        "aux_pressure_cell", "Float64", UnitKind.PRESSURE
    )

    def dtype_map(self) -> "dict[str, pl.DataType]":
        """Return the authoritative column name -> polars dtype map.

        Single source of truth for the polars dtype of every ``RawCols``
        column, aligned with the spec table in
        ``docs/specifications/harmonized-raw.md`` (ints ``Int64``, floats
        ``Float64``, strings ``Utf8``, ``mask`` ``Boolean``,
        ``epoch_time_utc`` ``Int64`` nanoseconds since the Unix epoch, UTC).
        Built from the dtypes the columns carry (see :class:`Column`).

        Instance method (not classmethod) so renamed schemas — subclass
        overrides or ``FlexibleCols`` transforms — resolve through attribute
        access, mirroring ``Cols.ordered_names``.

        Returns:
            dict[str, pl.DataType]: One entry per ``RawCols`` column
            (required and optional alike), keyed by the resolved column name.

        Example:
            >>> import polars as pl
            >>> RawCols().dtype_map()["epoch_time_utc"] is pl.Int64
            True
        """
        # The name comes from the instance, which may rename it on the fly; the
        # dtype comes from the declaration on the class.
        declared = {
            attr: getattr(type(self), attr)
            for attr in RawCols.__annotations__
            if not attr.startswith("_")
        }
        return {getattr(self, attr): column.dtype for attr, column in declared.items()}


class CurveCols(Cols):
    """Column-header definitions for extracted capacity-curve tables.

    Output schema of ``cellpycore.curves.get_cap_curve`` (and the single-branch
    charge/discharge curve extractors, which emit the ``potential`` /
    ``capacity`` pair). Authoritative spec:
    ``docs/specifications/curve-table.md`` (issue #118).

    ``cycle_num`` is present when the curve is labeled per cycle
    (``label_cycle_number=True``); ``direction`` (−1 for the cycle's first
    branch, +1 for the last) when ``categorical_column=True``.
    """

    cycle_num: str = "cycle_num"
    potential: str = "potential"
    capacity: str = "capacity"
    direction: str = "direction"


class OcvCurveCols(Cols):
    """Column-header definitions for extracted OCV-relaxation curve tables.

    Output schema of ``cellpycore.curves.get_ocv_curve``. Authoritative spec:
    ``docs/specifications/curve-table.md`` (issue #118).
    """

    cycle_num: str = "cycle_num"
    step_num: str = "step_num"
    step_time: str = "step_time"
    potential: str = "potential"


def default_schema() -> Schema:
    """Return a Schema using the native cellpy-core column definitions.

    Used as a standalone fallback when no schema is injected; the legacy bridge
    (OldCellpyCellCore) always injects its own legacy-named schema.
    """
    return Schema(raw=RawCols(), cycle=CycleCols(), step=StepCols())


def legacy_schema() -> Schema:
    """Return a Schema using legacy cellpy column definitions.

    For bridge-only helpers (e.g. ``legacy.selectors``) that operate on pandas
    frames in legacy naming. The polars engine uses :func:`default_schema`
    instead.
    """
    from cellpycore.legacy import HeadersNormal, HeadersStepTable, HeadersSummary

    return Schema(
        raw=HeadersNormal(),
        cycle=HeadersSummary(),
        step=HeadersStepTable(),
    )


def cols_check():
    import pandas as pd
    import polars as pl

    print(80 * "-")
    print("CHECKING CycleCols")
    print(f"CycleCols.__version__: {CycleCols.__version__}")
    print(80 * "-")

    test_data = {
        "cycle_num": [1, 2, 3],
        "step_num": [4, 5, 6],
        "charge_capacity": [7, 8, 9],
    }

    cycle_cols = CycleCols()
    df = pl.DataFrame(test_data)
    df_pandas = pd.DataFrame(test_data)

    print("pandas:")
    print(df_pandas)
    print(df_pandas.columns)
    print(df_pandas.dtypes)

    print("polars:")
    print(df)
    print(df.schema)

    print(80 * "-")
    print(cycle_cols)
    print(cycle_cols.cycle_num)
    print(cycle_cols.step_num)
    print(cycle_cols.charge_capacity)
    print(80 * "-")
    print(f"{cycle_cols.cycle_num=}")
    print(f"{cycle_cols.step_num=}")
    print(f"{cycle_cols.charge_capacity=}")
    print(80 * "-")
    print(f"{cycle_cols['cycle_num']=}")
    print(f"{cycle_cols['step_num']=}")
    print(f"{cycle_cols['charge_capacity']=}")
    print(80 * "-")

    print(80 * "=")
    print("using Cols for polars")
    print(80 * "=")
    print(df.select(pl.col(cycle_cols.cycle_num)))
    print(df.select(pl.col(cycle_cols.step_num)))
    print(df.select(pl.col(cycle_cols.charge_capacity)))
    print(80 * "-")
    print(df.select(pl.col(cycle_cols["cycle_num"])))
    print(df.select(pl.col(cycle_cols["step_num"])))
    print(df.select(pl.col(cycle_cols["charge_capacity"])))

    print(80 * "=")
    print("using Cols for pandas")
    print(80 * "=")
    print(df_pandas.loc[:, cycle_cols.cycle_num])
    print(df_pandas.loc[:, cycle_cols.step_num])
    print(df_pandas.loc[:, cycle_cols.charge_capacity])
    print(80 * "-")
    print(df_pandas.loc[:, cycle_cols["cycle_num"]])
    print(df_pandas.loc[:, cycle_cols["step_num"]])
    print(df_pandas.loc[:, cycle_cols["charge_capacity"]])


if __name__ == "__main__":
    cols_check()
