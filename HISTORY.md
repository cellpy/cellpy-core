# Changelog

All notable changes to this project will be documented in this file.

## [Unreleased]

## [0.2.10] - 2027-01-02

- `make_step_table(cccv_split=...)` splits steps that are constant current followed
  by constant voltage into two rows with the same step number: sub-step 1
  (`charge` / `discharge`) and sub-step 2 (`cv_charge` / `cv_discharge`). `False`
  (default) changes nothing, `True` looks at all steps, a list only at those step
  numbers. `cccv.label_cccv_substeps` does the same for raw rows, for callers that
  read in chunks. The new `summarizers.cv_share_to_summary` fills `cv_share`, the
  percentage of the charge capacity from constant voltage. (jepegit/cellpy#312, #163)
- The columns in `RawCols`, `StepCols` and `CycleCols` carry their unit kind and
  dtype: `schema.raw.potential.kind` is `"voltage"` and `.dtype` is `Float64`. They
  are still strings, so code that uses them as column names is unaffected. The kind
  names an attribute of `CellpyUnits`, since the unit itself differs between cells.
  New in `cellpycore.config`: `Column` and `UnitKind`. (jepegit/cellpy#1420, #164)
- Discharges at constant voltage get the step type `cv_discharge`. They used to be
  `discharge`, because only a current that falls in value (not in size) counted as
  a taper; a discharge current that grows is no longer `cv_discharge`. A step where the current changes sign is no longer a constant-voltage
  step, so a `cv_charge` with a reading of the opposite sign is now `charge`.
  Step labels and discharge curves can change for cells with such steps.
  Contributed by GitHub user 3150214587. (#167, #168)

## [0.2.9] - 2026-12-16

- Build the step table chunk by chunk: `partial_step_stats` reduces a chunk of
  raw rows to a small per-step state, `merge_step_stats` combines the states of
  consecutive chunks and `finish_step_stats` turns the result into the step
  table (all three re-exported top-level; state layout in
  `cellpycore.step_stats`). A caller that reads a large file in chunks no longer
  has to hold a whole cycle of raw rows to aggregate steps whose numbers recur
  through the cycle. The result equals `make_step_table` on the whole raw frame:
  keys, min, max, first, last, deltas and step types exactly, mean and std
  within floating-point rounding. `make_step_table` now runs the same code
  (`finish(partial(raw))`) and returns the same table as before.
  (jepegit/cellpy#1314)

## [0.2.8] - 2026-12-14

- `equivalent_full_cycles` (summary and raw) and `normalized_cycle_index` keep
  counting across `test_id` in row order, so they work as a life axis on a cell
  with many tests. `test_cumulated_*` columns, coulombic efficiency and the loss
  columns still restart at each test. A single-test cell gives the same numbers
  as before. Stored `.cellpy` summaries are not rewritten. (jepegit/cellpy#1296, #159)

## [0.2.7] - 2026-12-03

- `CellMeta.uuid`: optional cell-level id (join key for external metadata sources),
  core-only in the legacy mapping so `apply_test_meta_to_legacy` skips it. (#151)
- `summarizers.renumber_cycles` (re-exported top-level, with the new
  `config.StepDirection` enum): opt-in post-processing that renumbers `cycle_num`
  so every cycle opens with a chosen direction (e.g. discharge-first full cells),
  re-accumulates the cycle-cumulative raw capacity/energy columns, rebuilds the
  step table and drops a stale summary. The re-accumulation helper is shared with
  `normalize_capacity_granularity` (no behaviour change there).
  (jepegit/cellpy#359, #153)

## [0.2.6] - 2026-09-08

- `update_core_data` treats an empty `new_raw` as a no-op (skips the derived refresh
  instead of re-joining `*_c_rate` / `ir_*` columns as `*_right` duplicates);
  `c_rates_to_summary` and `ir_to_summary` are now idempotent. (#147)
- `update_data` gap-append that continues the trailing `(cycle, step)` now
  rebuilds that step from `datapoint_num_first` instead of splitting it into
  two partial rows (summary C-rate matches a full load). (#148)

## [0.2.5] - 2026-09-08

- Harden `cycle_mode` unwrapping in `OldCellpyCellCore` / `_cycle_mode_to_test_mode`. (#142)

## [0.2.4] - 2026-07-23

- Add Equivalent Full Cycles (EFC) utilities (#138). `summarizers.throughput_to_raw`
  integrates `|current|` over test time (trapezoidal, windowed per `test_id`) to add
  `test_cumulated_capacity_throughput` and `equivalent_full_cycles` to the raw frame —
  for continuous / BMS / field data without cycle boundaries. `summarizers.efc_to_summary`
  adds the same two columns to the per-cycle summary from the cumulated charge+discharge
  capacities. Both use `EFC = throughput / (2 x nominal capacity)`. Missing current values
  and negative time deltas contribute zero and are logged as warnings.
- EFC is emitted unconditionally by `add_scaled_summary_columns` (native + legacy bridge),
  so it reaches default-schema cellpy users; the legacy bridge renames the summary columns
  to `cumulated_capacity_throughput` / `equivalent_full_cycles`.
- New spec columns in `docs/specifications/cycle-table.md` (with the
  `EFC = normalized_cycle_index x (1 + CE) / 2` relationship noted) and the raw
  derived-columns table in `harmonized-raw.md`.
- `units.calculate_throughput_conversion_factor(current_unit, time_unit)` computes the
  current·time → charge factor (e.g. A·s → mAh) the pint way, mirroring
  `calculate_current_conversion_factor`.
## [0.2.3] - 2026-07-19

- Bridge legacy raw ``charge_energy`` / ``discharge_energy`` to
  ``cumulative_charge_energy`` / ``cumulative_discharge_energy`` via
  ``RAW_PAIRS`` and ``LEGACY_ATTR_TO_SCHEMA``, matching the capacity
  cycle-cumulative convention. (#139)

## [0.2.2] - 2026-07-17

- Legacy bridge carries ``test_id`` through step and summary frames (identity
  mapping) so campaign-merged multi-test objects keep per-test summary
  windowing without a consumer re-stamp. ``_add_legacy_summary_cruft`` cumsums
  are windowed per ``test_id`` when present. ``merge_data`` / ``update_data``
  raise ``TypeError`` on legacy ``Headers*`` schemas (require native
  ``config.Schema``). Golden step/summary snapshots regenerated. (#136)

## [0.2.1] - 2026-07-15

- Fix `OldCellpyCellCore.make_core_summary` to pass `test_mode` into
  `make_summary`, so the legacy bridge honors `cycle_mode="anode"` like the native
  path. Without it the bridge always ran NORMAL, silently giving anode half-cells
  the wrong-direction `coulombic_efficiency` / `coulombic_difference`. This is the
  end-to-end closure of the Stage-1 §3.1/§3.2 deltas (with #127). (#129)
- Add a regression guard asserting `step_time_delta` is never negative on the
  golden step table, locking in the 1.0.3 step-misclassification fix (obs doc
  §2.1). (#132)
- Harden `_cycle_mode_to_test_mode`: recognize all inverted-convention spellings
  (`"anode"`, `"inverted"`, `"i"`) case- and whitespace-insensitively, accept the
  known normal spellings, and warn (instead of silently falling back to NORMAL)
  on an unrecognized `cycle_mode`. Fixes the silent NORMAL fallback that inverted
  `coulombic_efficiency` and sign-flipped `coulombic_difference` for anode
  half-cells. (#127)

## [0.2.0] - 2026-07-15

- Sync development guide with architecture-plan and current cellpycore layout. (#121)
- Sync stale statuses in integration design docs (STEP-12, #54, header mapping path,
  make_step_table). (#114)
- Unit conversion helpers accept pint quantity strings (e.g. ``"3.579 Ah/g"``),
  per-parameter unit overrides, and bulk ``cellpy_units=`` specs; document
  default input units in the standalone guide. (#112)

## [0.1.5] - 2026-07-07

- Add `RawCols.dtype_map()` (authoritative column -> polars dtype map) and the
  `cast_raw_frame` helper; export `cast_raw_frame` and `validate_raw_frame`
  from the top-level API. (#97)
- Fix `SyntaxWarning` from `return` in `finally` block in `legacy/mock_core.py` on Python 3.14+ import. (#95)
- Add `Cols.ordered_names()` for declaration-order column enumeration on `RawCols`, `StepCols`, and `CycleCols`. (#96)
- Split the per-step C-rate out of `make_step_table` into the separate opt-in
  `add_step_c_rate` function (breaking: the `add_c_rate` / `nom_cap` parameters
  are removed from the core step builder; the legacy bridge keeps them). (#98)
- Rename the absolute nominal-capacity parameter to `nom_cap_abs` across the
  native entry points (`add_step_c_rate`, `make_core_step_table`,
  `equivalent_cycles_to_summary`, `c_rates_to_summary`, `update_data`,
  `update_core_data`); the old `nom_cap` keyword is a deprecated alias that
  emits a `DeprecationWarning`. The legacy bridge keeps `nom_cap`. Docs gain a
  units-by-value glossary (`nom_cap_abs` vs `current_conversion_factor` vs
  `specific_conversion_factors`). (#99)
- Rename `specific_converters` to `specific_conversion_factors` on
  `add_scaled_summary_columns` (and `calculate_specific_conversion_factors` in
  `cellpycore.units`); the old names are deprecated aliases. (#110)
- Add autogenerated API reference from docstrings via mkdocstrings
  (`docs/api/`, mkdocstrings plugin in `zensical.toml`). (#110)
- Add standalone unit-conversion helpers (`calculate_nom_cap_abs_from_specific`,
  `calculate_current_conversion_factor`, `calculate_specific_conversion_factors`)
  and expand the standalone-use unit documentation. (#110)

## [0.1.4] - 2026-07-04

- Migrate documentation to Zensical with Read the Docs hosting
  (`.readthedocs.yaml`, `zensical.toml`, optional `docs` dependency group).
  Restructure the docs tree (`getting-started`, `user-guide/`, `specifications/`,
  `examples/`, `development/`); `changelog.md` and `development/roadmap.md`
  snippet-include root `HISTORY.md` and `ROADMAP.md`. Add executable example
  notebooks with committed markdown and plot outputs under `docs/examples/`. (#90)
- Backfill `HISTORY.md` for the 0.1.3 release and bump to 0.1.4. (#91)

## [0.1.3] - 2026-07-04

- Add in-repo pre-commit hooks (`ruff check --fix`, `ruff format`) via
  `.pre-commit-config.yaml` and document one-time `uv run pre-commit install`
  setup. (#84)
- Add `merge_data` and `update_data` for combining processed `Data` objects and
  incrementally appending new raw rows (with `CellpyCellCore` wrappers and tests).
  (#86)
- Add merge/update end-to-end test coverage for the public merge and incremental
  update pipeline. (#89)
- Move `CellpyError` / `NoDataFound` from `legacy/` to top-level
  `cellpycore.exceptions` (legacy re-export kept); expand the `CellpyCellCore`
  class docstring; add `ROADMAP.md` for planned features and open design
  questions. (#82)
- Reorganise legacy bridge, units, and test mock helpers into dedicated
  subpackages (`legacy/`, `units/`, `testing/`): split implementation into
  focused modules, update importers, and remove the old top-level modules. (#77)
- Add pytest coverage reporting to CI: `pytest-cov` in the dev group,
  `[tool.coverage.run]` config, and `--cov=cellpycore` in the test workflow. (#69)
- Document the per-step `<signal>_<stat>` engine contract (B1) and default unset
  `cycle_mode` to NORMAL via `_cycle_mode_to_test_mode`, so initialized and
  uninitialized `CellpyCellCore` share the same polarity unless `"anode"` is set
  explicitly. (#70)
- Fix units fallback so `get_converter_to_specific` and
  `nominal_capacity_as_absolute` accept explicit values or `CellMeta` instead of
  crashing on bare `Data`; thread optional `cell_meta` through
  `add_scaled_summary_columns`. (#68)
- Move broken `selectors.py` helpers to bridge-only `legacy_selectors.py` with
  `legacy_schema()` default and unit + golden tests. (#67)
- Rename test-data fixture prefix from vendor-specific `arbin` to generic `cycler`
  (files, tests, regen scripts, harmonized `source_type`, and docs). (#72)
- Code-review cleanup and test completion (#66): drop unused dependencies
  (duckdb, duckdb-engine, sqlalchemy, narwhals) and the unconfigured
  uv-dynamic-versioning; fix the falsy-override bug so an explicit `0.0` in
  `override_raw_limits` wins; freeze `DEFAULT_RAW_LIMITS` and build fresh
  limits per call (thread safety); remove the dead `Data.cycle`/`Data.step`
  fields and the dead `find_end_voltage`/`select_columns` params on the native
  `make_core_summary`; declare the public API in `cellpycore/__init__.py`
  (curated exports + `__version__`) with a `py.typed` marker; validate engine
  inputs (`NoDataFound` / missing-column `ValueError`) at `make_step_table` /
  `make_summary`; add ruff lint to CI, native-path e2e tests via the public
  API, and an opt-in pytest-benchmark suite (`uv run pytest -m benchmark`).
- Update the README developer section to uv's project workflow: `uv sync` after
  cloning, `uv add` for new dependencies, `uv run pytest` for tests (#64).
- Use absolute GitHub URLs for README documentation links so they resolve on PyPI.
  (#62)

## [0.1.2] - 2026-07-02

- Add `summarizers.normalize_capacity_granularity` + `config.ResetGranularity`
  (`CYCLE`/`STEP`/`TEST`) to normalize step-cumulative or test-cumulative raw capacity /
  energy columns to the mandated cycle-cumulative convention before aggregation; a
  cycle-cumulative input is an exact no-op so the exercised path stays byte-stable (#42).
- Add `test_id` to `StepCols`/`CycleCols` and key all per-step/per-cycle aggregation,
  cumulation, and joins on the composite `(test_id, cycle_num, step_num, …)` so a
  merged `Data` holding many tests never mixes cycles across tests (default `test_id=0`
  for a single unmerged test; single-test goldens stay byte-identical) (#41).
- Promote `CellpyUnits` into `cellpycore.units` (first-class unit-spec module) with a
  `legacy.py` re-export, plus converter-parity and pint-optional guard tests (STEP-12, #40).
- Add native `ref_potential` (reference-electrode potential) to `RawCols` with the full
  `StepCols` aggregate set, wired through the polars step engine (aggregated when
  present, skipped when absent); legacy `reference_voltage` stays unbridged to preserve
  the legacy step-frame parity (#43).
- Add a PyPI release workflow (`.github/workflows/release.yml`: release publish → ruff +
  pytest → `uv build` → trusted PyPI publish) and fix the ruff F401 failure that blocked
  the `v0.1.0` release CI (#44).
- Remove the superseded pandas selector pair (`selectors.create_selector` /
  `selectors.summary_selector_exluder`) and the never-used `selector` parameter on both
  `make_core_summary` signatures, now that cellpy has migrated off them; the exclude-types
  summary feature they carried is tracked for native reimplementation in #54 (#45).
- Establish and verify the release/PyPI pipeline end-to-end (`release` alias +
  `release.yml` trusted publishing; `cellpycore` 0.1.1 live on PyPI), document the
  procedure and the cellpy re-pin checklist in
  `.issueflows/04-designs-and-guides/release-procedure.md`, and re-pin cellpy from
  `git+…@main` to the PyPI release (jepegit/cellpy#400) (#44).
- Add a validating front door for raw frames: `Data.from_raw_frame(df, validate=True)`
  plus module-level `validate_raw_frame` check a native polars frame against
  `config.RawCols` (required columns, `epoch_time_utc` int64-ns UTC contract, integer
  datapoint/cycle/step numbers) and fail fast with one actionable error;
  `validate=False` skips all checks (#55).
- Add native exclude-types summary support: `summarizers.make_summary(exclude_step_types=[...])`
  subtracts the excluded steps' per-cycle capacity deltas from the cycle-end summary values
  before any derived column (prefix match on step type, e.g. `["cv_"]` for a non-CV summary),
  forwarded by both `make_core_summary` signatures — natively replacing the exclusion feature
  lost with the removed pandas selector pair; parity locked by a pandas-oracle test (#54).
- Document standalone use of cellpy-core: new slim-consumer guide
  (`docs/standalone-use.md`) covering the native `CellpyCellCore` +
  `Data.from_raw_frame` pipeline, the class-free `summarizers` alternative, and the
  caller contract; linked from the README together with a fixed PyPI install note (#56).
