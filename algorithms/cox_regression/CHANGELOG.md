# Changelog

All notable changes to `cox_regression` are documented here. Versioning is
per-image semver (AGENTS.md §11): a breaking change to params or output shape is a
major bump.

## 0.1.1 - 2026-12-23

Bumps `v6core` to 0.1.1. Two bugs found before this image's first
real-collaboration run (HANDOFF.md fixes 1 and 2).

### Fixed
- **Phases 1-3 now agree on the same usable row set** (`core._clean_cox_data`,
  mirroring `logistic_regression._clean_data`). Previously, phase 1
  (`get_local_event_times`) cleaned only `[time_col, event_col]`, phase 2
  (`compute_local_summed_z`) only `[event_col, *predictor_cols]`, and phase 3
  (`compute_local_iteration_round`) only `[time_col, *predictor_cols]` -- the
  same split the legacy `coxph` used. A row missing a covariate could count
  toward phase 1's row/event totals while silently vanishing from phase 2/3's
  sums. With 30% of one covariate missing, standard errors came out ~16% too
  small and coefficients were off, with status staying `"ok"` and no warning.
  One consequence: the `min_rows`/`min_events`/`min_events_per_parameter` floors
  now count complete rows, so a node can fail a floor it used to pass, and a
  missing/non-numeric predictor now fails a node in phase 1 instead of phase 2.
  See the README's "Method" section and AGENTS.md §14 for detail.
- The `NON_NUMERIC` error raised when `time_col` or a predictor fails numeric
  coercion no longer quotes the offending cell -- readable by the requesting
  researcher in the subtask result.
- An unexpected node-side exception is now logged (server-side) with only the
  exception type, function name and file/line -- not the full exception text and
  traceback, which a node forwards to the vantage6 server unless
  `share_algorithm_logs: false` is set.

**Results change:** yes, but only for data with missing values in `time_col`,
`event_col` or a predictor column. Unaffected otherwise.

**Don't use 0.1.0** -- with missing covariate values, standard errors are too
small and coefficients are biased, with no warning. It can also leak a raw cell
value through the `NON_NUMERIC` error message.

## 0.1.0 - 2026-12-13

Initial release, porting the legacy `coxph` onto `v6core` -- the last item on
AGENTS.md §14's legacy-porting list. Per §14's explicit instruction for this one
algorithm, "port the method itself unchanged": the Newton-Raphson/standardization/
back-transform/risk-set-guard/Wald-test math matches the legacy exactly, verified
against `lifelines.CoxPHFitter` on synthetic data. Only the plumbing moved.

### Added
- Federated Cox proportional hazards regression over `time_col`/`event_col`
  (with `event_representation`) and `predictor_cols`, no intercept.
- `min_events_per_parameter`, enforced per node -- replaces the legacy
  `max_pct_vars_vs_obs`, a pooled-total-only check (AGENTS.md §9.1's rename,
  §14's "move the floors to the node" fix).
- `v6core.inference.overall_wald_test`: the Wald overall test Cox's fit.overall_test
  needs (`beta @ information @ beta ~ chi2`), ported from the legacy exactly --
  `overall_lr_test`/`overall_f_test` don't apply (no null-model deviance to
  compare against).
- `v6core.survival.apply_cox_risk_set_guard`: the risk-set jump guard over exact
  unique event times (hold-and-repeat, no fold-forward needed, unlike
  `kaplan_meier`'s binned-grid guard).

### Fixed (vs. the legacy algorithm, AGENTS.md §14)
- The events-per-node floor now counts actual events (`event_col == 1`), not
  non-null outcome rows -- the legacy check (`notnull(outcome_col).sum() <=
  minimum_events`) would pass a node with plenty of censored rows but almost no
  events.
- The events-per-covariate overfitting guard (legacy `max_pct_vars_vs_obs`) moved
  from a pooled-total-only check after phase 1 to a per-node floor
  (`min_events_per_parameter`), so a node below it never releases its event-time
  table at all, instead of contributing to a pooled total that's checked only
  after the fact.
- Uses the standard envelope, parameter names and privacy threshold model
  (AGENTS.md §7.1, §9.1, §8.4) instead of raising `ValueError`/returning ad hoc
  `{"error": ...}`, and the structured `v6core.inference.coefficient_table`/
  `overall_wald_test` shapes instead of a JSON string embedded in JSON
  (`results.to_json()`).
- A bare `client.wait_for_results()` is replaced by `v6core.orchestration.fan_out`'s
  explicit `timeout_s` deadline, and `on_node_failure="restart_without"` properly
  repools `freq`/`mean`/`std`/`z_sum_std` over the surviving organizations on a
  mid-iteration drop (these feed every Newton-Raphson round, not just the final
  diagnostics -- a stale pooled total here would be wrong for every subsequent
  round, the same bug class HANDOFF.md flags for `poisson_regression`'s fixed sums).
- The provenance guard's private `client._access_token` decoding is replaced by
  `v6core.provenance.ensure_spawned_by_central` (already generalized there before
  this port).

### Not included
- `time_resolution` (binning the event times, per AGENTS.md §8.1's optional
  mention) -- exact times are the legacy default and behavior either way; the
  binning option itself is deferred, not implemented now.
