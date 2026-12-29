# Splitting combined CCCV steps

Issue: [#163](https://github.com/cellpy/cellpy-core/issues/163), core part of
[jepegit/cellpy#312](https://github.com/jepegit/cellpy/issues/312)

## Context

Some testers report constant current followed by constant voltage as one step.
The step table then has one row for both, and the CV share cannot be read from it.

## Decision

- `make_step_table(cccv_split=False | True | [step numbers])`. Off by default, so
  existing step tables do not change.
- `cccv.label_cccv_substeps(raw)` writes the sub-step column (`1`, or `2` in the CV
  part) before the aggregation, which already groups on it. The tester's step
  number is kept. Each contiguous run of a step number is examined on its own.
- Sub-step 2 is typed `cv_charge` / `cv_discharge` from the split itself, not by
  the classifier. The classifier's voltage limit is relative and fails close to
  0 V (anode half-cells). An override of the step to any charge or discharge type also
  gives `cv_*` for sub-step 2, so a type never matches two rows of one step
  (curve extraction rejects duplicate step numbers).
- `cv_share_to_summary` is an opt-in helper like `c_rates_to_summary` and
  `ir_to_summary`, so `make_summary` output does not change.

## How the border is found

A discharge is mirrored first, so the potential always rises towards the limit.

1. The limit is the median potential of the last rows. The step must start below it.
2. The constant current is the median of the rows just before the limit is reached.
   Taking it there, and not over the whole step, keeps constant-power steps out.
3. The CV part must hold the limit (10 mV, 90 % of the rows) while the current
   falls by more than `stable_current_soft`, the limit the classifier uses for the
   same thing.
4. The border is the split that puts most rows on the right side of that
   threshold, so single outliers do not move it. It is then stepped back to where
   the current leaves the noise of the constant-current rows.

Checked on files in cellpy's test data: in `maccor_001.txt` the tester has separate
CC and CV steps; after merging their step numbers, all 4 borders came back on the
exact row. The combined step in the Neware `.ndax` file was split. Nothing was
split in the other files that loaded (PEC, Neware csv, Arbin, Biologic, Maccor).

## Chunked reading

`partial_step_stats` does **not** split. The CV part can only be recognised with
the whole step at hand: a chunk that holds just the CV part looks like a plain CV
step. Labels that are already in the raw rows are used, so a chunked caller that
wants the split labels complete steps with `label_cccv_substeps` first. The
labelled rows can then be cut anywhere, since the sub-step is a merge key.

## Consequences elsewhere

- `update_data` rebuilds from the CC part when new rows continue the CV part.
  Pass the same `cccv_split` as for the original step table.
- `make_summary` takes the end potentials at the end of the CV part, so splitting
  does not move them. A combined step that the classifier typed `cv_charge` as a
  whole (a nearly full cell) had no end-of-charge potential; with the split it has
  one, because its CC part is now a `charge` row.
- `renumber_cycles` accepts the two rows of a split step.

## Known limits

- The capacity of a step is `last - first`, so the increment between the last CC
  row and the first CV row is in neither. `cv_share` is therefore slightly low
  when rows are far apart, as for testers with separate CV steps.
- A step number that comes back within a cycle has one row per sub-step, which
  also spans the steps in between. Use `usteps=True` for such cycles.
- `cv_share` is for charge only, as the cycle-table specification says.
