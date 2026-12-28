# Cellpy Core StepTable (DRAFT)

Date: 2025-09-08 (reviewed in issue #10)

## Purpose

One row per individual sequential step. Holds per-step aggregates (min, max, mean,
std, first, last, delta) of the raw signals, used to speed up downstream cycle
calculations and to classify steps.

> **Note (issue #10):** the `power_*` aggregate columns below are currently named
> `power_capacity_*` in `src/cellpycore/config.py`. "Power" is not a capacity; the
> intended name is `power_*`. Renaming `config.py` is deferred to a follow-up issue
> (see `.issueflows/04-designs-and-guides/column-headers-review.md`).

## Column Headers

| Column name | Data type | Unit | Sample data | Description |
| --- | --- | --- | --- | --- |
| test_id | int | - | 0 | Per-test key (leading component of the composite `(test_id, cycle_num, step_num, …)` group key); `0` for a single unmerged test |
| cycle_num | int | - | 12 | Cycle number |
| step_num | int | - | 123 | Step number |
| sub_step_num | int | - | 1 | Sub-step number: `1`, or `2` for the constant-voltage part of a combined CCCV step split with `make_step_table(cccv_split=...)` |
| step_type | str(10) | - | "charge", "discharge", "rest", etc. | Step type |
| sub_step_type | str(10) | - | TBD | Sub-step type (semantics TBD) |
| mask | boolean | - | True | Selection flag; default True (row is selected / used) |
| datapoint_num_first | int | - | 123 | First datapoint number in step |
| datapoint_num_last | int | - | 123 | Last datapoint number in step |
| test_time_first | float | second (s) | 14.1231 | Test time at start of step |
| test_time_last | float | second (s) | 15.1231 | Test time at end of step |
| step_time_mean | float | second (s) | 15.1231 | 
| step_time_std | float | second (s) | 15.1231 | 
| step_time_min | float | second (s) | 15.1231 | 
| step_time_max | float | second (s) | 15.1231 | 
| step_time_first | float | second (s) | 15.1231 | 
| step_time_last | float | second (s) | 15.1231 | 
| step_time_delta | float | % | 15.1231 |
| current_mean | float | Ampere (A) | 15.1231 | 
| current_std | float | Ampere (A) | 15.1231 | 
| current_min | float | Ampere (A) | 15.1231 | 
| current_max | float | Ampere (A) | 15.1231 | 
| current_first | float | Ampere (A) | 15.1231 | 
| current_last | float | Ampere (A) | 15.1231 | 
| current_delta | float | % | 15.1231 | 
| potential_mean | float | Volt (V) | 15.1231 | 
| potential_std | float | Volt (V) | 15.1231 | 
| potential_min | float | Volt (V) | 15.1231 | 
| potential_max | float | Volt (V) | 15.1231 | 
| potential_first | float | Volt (V) | 15.1231 | 
| potential_last | float | Volt (V) | 15.1231 | 
| potential_delta | float | % | 15.1231 |
| charge_capacity_mean | float | Ampere-hour (Ah) | 15.1231 | 
| charge_capacity_std | float | Ampere-hour (Ah) | 15.1231 | 
| charge_capacity_min | float | Ampere-hour (Ah) | 15.1231 | 
| charge_capacity_max | float | Ampere-hour (Ah) | 15.1231 | 
| charge_capacity_first | float | Ampere-hour (Ah) | 15.1231 | 
| charge_capacity_last | float | Ampere-hour (Ah) | 15.1231 | 
| charge_capacity_delta | float | % | 15.1231 |
| discharge_capacity_mean | float | Ampere-hour (Ah) | 15.1231 | 
| discharge_capacity_std | float | Ampere-hour (Ah) | 15.1231 | 
| discharge_capacity_min | float | Ampere-hour (Ah) | 15.1231 | 
| discharge_capacity_max | float | Ampere-hour (Ah) | 15.1231 | 
| discharge_capacity_first | float | Ampere-hour (Ah) | 15.1231 | 
| discharge_capacity_last | float | Ampere-hour (Ah) | 15.1231 | 
| discharge_capacity_delta | float | % | 15.1231 |
| power_mean | float | Watt (W) | 15.1231 | 
| power_std | float | Watt (W) | 15.1231 | 
| power_min | float | Watt (W) | 15.1231 | 
| power_max | float | Watt (W) | 15.1231 | 
| power_first | float | Watt (W) | 15.1231 | 
| power_last | float | Watt (W) | 15.1231 | 
| power_delta | float | % | 15.1231 |
| charge_energy_mean | float | Watt-hour (Wh) | 15.1231 | 
| charge_energy_std | float | Watt-hour (Wh) | 15.1231 | 
| charge_energy_min | float | Watt-hour (Wh) | 15.1231 | 
| charge_energy_max | float | Watt-hour (Wh) | 15.1231 | 
| charge_energy_first | float | Watt-hour (Wh) | 15.1231 | 
| charge_energy_last | float | Watt-hour (Wh) | 15.1231 | 
| charge_energy_delta | float | % | 15.1231 |      
| discharge_energy_mean | float | Watt-hour (Wh) | 15.1231 | 
| discharge_energy_std | float | Watt-hour (Wh) | 15.1231 | 
| discharge_energy_min | float | Watt-hour (Wh) | 15.1231 | 
| discharge_energy_max | float | Watt-hour (Wh) | 15.1231 | 
| discharge_energy_first | float | Watt-hour (Wh) | 15.1231 | 
| discharge_energy_last | float | Watt-hour (Wh) | 15.1231 | 
| discharge_energy_delta | float | % | 15.1231 |      
| internal_resistance_mean | float | ohm | 56.4866 | 
| internal_resistance_std | float | ohm | 56.4866 | 
| internal_resistance_min | float | ohm | 56.4866 | 
| internal_resistance_max | float | ohm | 56.4866 | 
| internal_resistance_first | float | ohm | 56.4866 | 
| internal_resistance_last | float | ohm | 56.4866 | 
| internal_resistance_delta | float | % | 56.4866 |
| ref_potential_mean | float | Volt (V) | 3.4500 | Reference-electrode potential aggregates (3-electrode setups); columns present only when raw carries `ref_potential` |
| ref_potential_std | float | Volt (V) | 3.4500 |
| ref_potential_min | float | Volt (V) | 3.4500 |
| ref_potential_max | float | Volt (V) | 3.4500 |
| ref_potential_first | float | Volt (V) | 3.4500 |
| ref_potential_last | float | Volt (V) | 3.4500 |
| ref_potential_delta | float | % | 3.4500 |
| c_rate | float | 1/h (C) | 0.05 | Per-step C-rate estimate (legacy `rate_avr`); not part of the base `make_step_table` output — appended by the separate opt-in `add_step_c_rate(data, nom_cap_abs=...)` (called by `make_core_step_table`) |