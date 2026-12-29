# Column headers that carry unit kind and dtype

Issue: [#164](https://github.com/cellpy/cellpy-core/issues/164)

## Context

`Schema` left units out on purpose, because the engine takes conversion factors by
value. cellpy still needs the unit of a column for axis labels and exports, and kept
its own table of column units. Dtypes were listed apart from the names too, in
`RawCols.dtype_map`.

## Decision

- `config.Column` is a `str` with a `kind` and a `dtype`. All columns in `RawCols`,
  `StepCols` and `CycleCols` are declared with it. Code that uses them as names is
  unaffected.
- `UnitKind` says what the column measures, not the unit. The unit differs between
  cells; the schema does not. Kinds that depend on the cell have the names of the
  `CellpyUnits` attributes, so the lookup is `getattr(units, column.kind)`. Percent,
  C-rate, timestamps and "no unit" are the same for all cells.
- A subclass that renames a column with a plain string (`mask: str = "flag"`) keeps
  kind and dtype (`BaseCols.__init_subclass__`).
- The dtype is stored by name, so that `config.py` can still be imported without
  polars.
- A test compares every declaration with the specification tables in
  `docs/specifications`, and another compares the step and summary columns with the
  dtypes the engine produces.

The engine does not read the kinds. Values are still converted by factors passed in.

## Not done

- `CurveCols`, `OcvCurveCols` and the legacy headers are still plain strings.
- Generated columns such as `charge_capacity_gravimetric` are not declared, so they
  have no kind. Their unit is composed from two units.
