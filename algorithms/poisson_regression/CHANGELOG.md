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
