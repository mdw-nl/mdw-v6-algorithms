# Changelog

All notable changes to `poisson_regression` are documented here. Versioning is
per-image semver (AGENTS.md §11): a breaking change to params or output shape is a
major bump.

## 0.1.0 - 2026-12-13

Initial release, porting the legacy `poisson_regression` onto `v6core` (the second
image on the shared GLM scaffold, and the first to exercise genuine IRLS iteration
through the new `v6core.iteration`).

### Added
- Federated Poisson regression (IRLS) over arbitrary numeric `predictor_cols`/
  `outcome_col`, with an optional `exposure_col` offset for rate modeling, and
  `filters`.
- `on_node_failure` (`"abort"` | `"restart_without"`): what happens if a qualifying
  organization fails partway through the IRLS loop, instead of the legacy's implicit
  behavior (a bare `wait_for_results()` that would simply hang).
- `min_rows_per_parameter`, enforced per node (see "Fixed" below).

### Fixed (vs. the legacy algorithm, AGENTS.md §14)
- `X'WX`/`X'Wz` (per round) and the phase-1 fixed sums now have a node-level
  rows-per-parameter floor, instead of only ever being checked centrally on the pooled
  total (AGENTS.md §8.1), matching `linear_regression`'s fix.
- No hard-coded column defaults (the legacy `["age", "clinical.T.Stage", ...]` /
  `"Clinical.N.Stage"`).
- Uses the standard envelope, parameter names and privacy threshold model (AGENTS.md
  §7.1, §9.1, §8.4) instead of raising `ValueError`/returning ad hoc `{"error": ...}`,
  and the structured `v6core.inference.coefficient_table`/`overall_lr_test` shapes
  instead of a JSON string embedded in JSON.
- A bare `client.wait_for_results()`/unbounded per-round wait is replaced by
  `v6core.iteration.run_iteration`'s explicit `timeout_s` deadline and
  `on_node_failure` policy -- an organization with no node running (or one that drops
  out mid-fit) no longer hangs the whole run.
- Duplicate-column, outcome-in-predictors and exposure-column validation moved into the
  params model (reported through the standard `INVALID_PARAM` path, all problems at
  once).

### Not included
- The binomial family and the ADMM path (`l1_penalty > 0`) -- `logistic_regression`'s
  subject, next up.

## 0.1.1 - 2026-12-13

### Fixed
- `on_node_failure="restart_without"`: when an organization was dropped mid-iteration,
  `central()` recomputed participation but not `fixed_sums_total` -- the null-model
  deviance (and everything derived from it: the LR test, AIC) was still being computed
  over the pre-drop row set while the fitted deviance reflected only the survivors.
  `fixed_sums_total` is now recomputed over `iteration_result.organizations` whenever a
  drop occurs.

## 0.1.2 - 2026-12-23

Bumps `v6core` to 0.1.1 to pick up two patient-privacy fixes found before this
image's first real-collaboration run (HANDOFF.md fix 1).

### Fixed
- The `NON_NUMERIC` error raised when a column fails numeric coercion no longer
  includes pandas' own exception text, which quotes the offending cell (e.g. a
  name or a date) and was readable by the requesting researcher in the subtask
  result.
- An unexpected node-side exception is now logged (server-side) with only the
  exception type, function name and file/line -- not the full exception text and
  traceback, which a node forwards to the vantage6 server unless
  `share_algorithm_logs: false` is set.

**Results change:** no.

**Don't use 0.1.1 or earlier** -- a numeric column containing non-numeric data can
leak that cell's raw value through the `NON_NUMERIC` error message, and an
unexpected error writes its full text to the node's log.
