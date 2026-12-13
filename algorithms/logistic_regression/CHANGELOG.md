# Changelog

All notable changes to `logistic_regression` are documented here. Versioning is
per-image semver (AGENTS.md §11): a breaking change to params or output shape is a
major bump.

## 0.1.0 - 2026-12-13

Initial release: increment 1 of 2 (AGENTS.md §3.4) -- the `l1_penalty == 0` (IRLS)
path only. The ADMM path (`l1_penalty > 0`, replacing the legacy
`admm_logistic_regression`) is a separate, later increment; see "Not included" below.

### Added
- Federated logistic regression (IRLS) over arbitrary numeric `predictor_cols`/
  `outcome_col`, with `outcome_representation` to derive a 0/1 outcome from a raw
  column (`presence`/`equals`/`isin`, with `invert`), and `filters`.
- `min_events`/`min_events_per_parameter`: the events-per-variable (EPV) floor,
  enforced per node (see "Fixed" below) -- the binding privacy guard for a binary
  outcome, replacing `min_rows_per_parameter` for this algorithm.
- `v6core.glm`'s binomial family (logit link): `local_binomial_fixed_sums`/
  `binomial_null_model` (closed-form, since every observation's saturated-model
  log-likelihood is exactly 0), `local_binomial_sums`/`fit_binomial_round`/
  `binomial_covariance` (mirrors Poisson's structure). Reuses
  `v6core.iteration.run_iteration` unchanged.
- `v6core.coerce.derive_binary_outcome`: generalizes the legacy ADMM's
  `_derive_binary` onto this repo's error codes (`INVALID_PARAM`/`NON_NUMERIC`/
  `NON_BINARY`), for `outcome_representation`.
- A defined, non-crashing (quasi-)separation behavior: `eta`/`mu` clipping
  (`v6core.glm.BINOMIAL_ETA_CLIP`/`MU_EPS`) keeps IRLS numerically safe. A separate,
  deliberately looser signal -- rows whose fitted probability lands within 0.1% of 0
  or 1 (`v6core.glm.SEPARATION_MU_THRESHOLD`), above a 1% floor
  (`core.SEPARATION_WARNING_MIN_FRACTION`) -- drives a **heuristic flag, not a
  detector**: there is no summary statistic that cleanly tells quasi-separation apart
  from a legitimately very strong (but finite, correctly estimated) predictor, so the
  warning text says "check for separation", not "this fit is wrong" (confirmed against
  both a true-separation fixture and a strong-but-real predictor that still matches
  `statsmodels` exactly, before settling on the wording).

  Two iterations before landing here, both caught in review rather than shipped
  silently: an eta-clip-based count that only fired ~30 IRLS rounds in (silently
  missing it within the default `max_iterations`=25), then an unconditional
  "coefficients are not reliable" message that false-positived on the strong-but-real
  case above.

### Fixed (vs. the legacy algorithm, AGENTS.md §14)
- `X'WX`/`X'Wz` (per round) and the phase-1 fixed sums now have a node-level
  events-per-parameter floor, instead of only ever being checked centrally (the legacy
  ADMM's `max_pct_vars_vs_obs` was itself central-only and used rows, not events).
- Uses the standard envelope, parameter names and privacy threshold model (AGENTS.md
  §7.1, §9.1, §8.4) instead of returning `{"error": ...}`, and the structured
  `v6core.inference.coefficient_table`/`overall_lr_test` shapes.
- A bare `client.wait_for_results()`/unbounded per-round wait is replaced by
  `v6core.iteration.run_iteration`'s explicit `timeout_s` deadline and
  `on_node_failure` policy.
- When `on_node_failure="restart_without"` drops an organization mid-iteration, the
  pooled fixed sums (`n_events`/null-model deviance/LR test/AIC) are recomputed over
  the surviving organizations -- `poisson_regression` shipped this gap once (caught in
  review, fixed in a follow-up commit) and this algorithm has the fix from the start,
  with the same regression test shape.
- Duplicate-column and outcome-in-predictors validation moved into the params model
  (reported through the standard `INVALID_PARAM` path, all problems at once).

### Not included
- `l1_penalty > 0` (the ADMM path) -- a later increment. Needs `v6core.standardize`
  (covariate standardization with back-transform, for the L1 penalty to be
  scale-invariant) and a second driver function in `v6core.iteration` (ADMM's round
  shape -- per-organization kwargs and state, Boyd's primal/dual convergence
  criterion -- doesn't fit `run_iteration`'s single-shared-state design). With
  `l1_penalty > 0`, `std_error`/`p_value`/CIs will be `null` with a warning (classical
  SEs aren't valid for penalized fits); `aic`/`overall_test` will be `null` too (the
  effective degrees of freedom under L1 are ill-defined), while `estimate`/
  `exp_estimate`/`deviance`/`null_deviance`/`log_likelihood` (plain function
  evaluations, not inferential statistics) will still be reported.
- `v6core.evaluation` (binned AUC/ROC/calibration) for `evaluate: true` -- replaces the
  legacy ADMM's per-patient `collect_predictions`/per-round evaluation tasks. Could
  ship as a fast-follow if it meaningfully delays `kaplan_meier`/`cox_regression`,
  which also need it.
