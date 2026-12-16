# Mergeable per-step statistics (chunk-wise step table)

Issue: [jepegit/cellpy#1314](https://github.com/jepegit/cellpy/issues/1314)

## Context

`make_step_table` groups raw rows by `(test_id, cycle_num, step_num, sub)` —
one row per step number in a cycle, not per contiguous run. In cycler loops the
same step numbers recur through a whole cycle, and a cycle can be millions of
rows. cellpy reads large PEC exports in chunks; to rebuild a step it had to
re-read every raw row of the step, so it had to hold a whole cycle in memory.

## Decision

Split the aggregation into three public functions; `make_step_table` is
`finish(partial(raw))`, so there is one implementation.

- `step_stats.partial_step_stats(raw, *, schema, usteps, skip_steps)` → state
  frame, one row per step group.
- `step_stats.merge_step_stats(earlier, later, *, schema)` → merged state.
- `summarizers.finish_step_stats(state, *, schema, <classification options>)`
  → step table. It lives in `summarizers` because it needs the classification
  code; `step_stats` must not import `summarizers` (which imports it).

State columns (raw-schema key names; the finish step renames them):
keys, `n_rows`, and per signal `<base>_{count,mean,var,min,max,first,last}`.

- **`count`** is the non-null count: polars' `mean` / `var` skip nulls.
  `n_rows` tells whether a group is present in a state at all, which decides
  `first` (earlier side wins, even if null) and `last` (later side wins).
- **`var`, not M2.** Mean and variance merge through Chan–Golub–LeVeque
  (`M2 = var * (n - 1)`). The state stores the sample variance as polars
  computed it, and a side with no values passes the other side through
  untouched. So a group that is never merged — every group on the
  `make_step_table` path — is bit-identical to the old output
  (`sqrt(var) == std` exactly in polars), and the golden tests did not move.
- **`min` / `max`** follow polars' aggregation rule: NaN is skipped unless the
  group has nothing else.
- **`usteps`** is mergeable: every chunk numbers its runs from 1; all rows with
  one `ustep` share a step number, so the merge reads the earlier state's last
  and the later state's first step number and shifts the later numbering.
- **Order.** States are sorted by the keys (ascending, the pandas groupby order
  the step table always had); `finish` sorts again so states of disjoint cycles
  can be finished separately.
- **Null-dtype signal in one chunk** (all-null column): the signal is absent
  from that state; the merge treats it as count 0 with null statistics.

## Accuracy

Exact: keys, counts, min, max, first, last, deltas, step types. Mean within
~5e-15 relative. Std within ~1e-12 relative; a std of exactly 0 (constant
signal) can come back as ~1e-16 × |signal|, because per-chunk means of a
constant differ in the last bit. Not clamped: the plain formula was preferred
over a special case.

## Not done

- `update_data` does not take or return the state. It keeps and concatenates
  the full raw frame and rebuilds the summary from it, so a carried state would
  not remove its memory need; a raw-free incremental update is a separate
  design. Callers fold chunks with the three functions directly.
- Chunks must share dtypes; the merge does not reconcile e.g. Int64 vs Float64.

## Alternatives considered

- Keep two paths (old `group_by` in `make_step_table`, new one for chunks):
  rejected, duplicated aggregation logic. Timing of the single path on 10 M
  rows / 800 steps is unchanged (~0.6 s before and after).
- Store `sum` and sum of squares: simpler merge, but loses precision for
  signals with a large offset (test time, datapoint numbers) and would change
  the existing output.
