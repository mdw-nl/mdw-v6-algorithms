# Changelog

All notable changes to `linear_regression` are documented here. Versioning is
per-image semver (AGENTS.md §11): a breaking change to params or output shape is a
major bump.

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
