# Changelog

All notable changes to `linear_regression` are documented here. Versioning is
per-image semver (AGENTS.md §11): a breaking change to params or output shape is a
major bump.

## 0.1.1 - 2026-12-23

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

**Don't use 0.1.0** -- a numeric column containing non-numeric data can leak that
cell's raw value through the `NON_NUMERIC` error message, and an unexpected error
writes its full text to the node's log.

## 0.1.0 - 2026-12-13

Initial release, porting the legacy `linear_regression` onto `v6core` (the first
algorithm built on the new `v6core.glm`/`v6core.inference` shared GLM scaffold).

### Added
- Federated ordinary least squares over arbitrary numeric `predictor_cols`/
  `outcome_col`, with `filters`.
- `min_rows_per_parameter`, replacing the legacy `max_pct_vars_vs_obs` inverted
  percentage, enforced per node (see "Fixed" below). Defaults to 10; the param
  description gives explicit guidance on when and how far to lower it.

### Fixed (vs. the legacy algorithm, AGENTS.md §14)
- `X'X`/`X'y` now have a node-level rows-per-parameter floor: a node's sums are only
  released once both `min_rows` and `min_rows_per_parameter` are cleared, instead of
  only ever being checked centrally on the pooled total (AGENTS.md §8.1).
- No hard-coded column defaults (the legacy `["age", "clinical.T.Stage", ...]` /
  `"Survival.time"`).
- Uses the standard envelope, parameter names and privacy threshold model (AGENTS.md
  §7.1, §9.1, §8.4) instead of raising `ValueError`/returning ad hoc `{"error": ...}`,
  and the structured `v6core.inference.coefficient_table` shape instead of a JSON
  string embedded in JSON (`results_table.to_json()`).
- Duplicate-column and outcome-in-predictors validation moved into the params model
  (reported through the standard `INVALID_PARAM` path, all problems at once).

### Not included
- `v6core.iteration` (the shared IRLS loop) is intentionally not introduced yet:
  gaussian IRLS collapses to a single solve, so there is nothing here to exercise it.
  Its first consumer is `poisson_regression`.
