# Changelog

All notable changes to `logistic_regression` are documented here. Versioning is
per-image semver (AGENTS.md §11): a breaking change to params or output shape is a
major bump.

## 0.2.1 - 2026-12-23

Bumps `v6core` to 0.1.1 to pick up two patient-privacy fixes found before this
image's first real-collaboration run (HANDOFF.md fix 1).

### Fixed
- The `NON_NUMERIC` error raised when a predictor column fails numeric coercion,
  and the `NON_NUMERIC`/`NON_BINARY` errors raised when deriving the outcome
  column, no longer quote the offending cell or value(s) -- readable by the
  requesting researcher in the subtask result. `NON_BINARY` now reports a
  distinct-value count instead of the values themselves.
- An unexpected node-side exception is now logged (server-side) with only the
  exception type, function name and file/line -- not the full exception text and
  traceback, which a node forwards to the vantage6 server unless
  `share_algorithm_logs: false` is set.

**Results change:** no.

**Don't use 0.2.0 or earlier** -- a non-numeric predictor or outcome column can
leak raw cell values through the error message, and an unexpected error writes
its full text to the node's log.

## 0.2.0 - 2026-12-13

Increment 2 of 2 (AGENTS.md §3.4): adds the ADMM path (`l1_penalty > 0`), absorbing
the legacy `admm_logistic_regression` into this image as promised in 0.1.0's "Not
included".

### Added
- `l1_penalty`/`admm_rho`/`admm_relaxation`/`admm_max_iterations`/`admm_abs_tol`/
  `admm_rel_tol` params. `l1_penalty == 0` (default) is unchanged (IRLS); `l1_penalty
  > 0` routes to ADMM -- the user never picks the method, `fit.method` reports which
  one ran.
- `v6core.standardize`: federated mean/std covariate standardization
  (`local_sums`/`combine_sums`) with coefficient back-transform
  (`unstandardize_coefficients`), needed because ADMM's L1 penalty must be
  scale-invariant, unlike IRLS which only warns on ill-conditioning. Standardization
  sums are recomputed from whichever organizations are still live every round, so a
  mid-fit `restart_without` drop is handled with no special-casing.
- `v6core.iteration`: ADMM's consensus math (`soft_threshold`, `admm_z_update`,
  `admm_dual_update`, `admm_residuals` -- Boyd et al. 2011 §3.3's primal/dual
  stopping criterion) and `run_admm_iteration`, a second driver alongside
  `run_iteration` built on `fan_out`'s existing (previously unused) per-organization
  kwargs support, since every organization needs its own dual variable and previous
  iterate each round -- ADMM's round shape doesn't fit `run_iteration`'s single
  shared-state design.
- `v6core.glm.binomial_admm_x_update`: each organization's local penalized logistic
  fit tied to the global consensus `z` by a quadratic term, solved by BFGS
  (`scipy.optimize.minimize`) on a fully vectorized objective/gradient -- no per-row
  Python loop, unlike the legacy ADMM's local solve (AGENTS.md §12/§14).
- `v6core.inference.coefficient_table`'s `penalized` branch: under ADMM, reports only
  `estimate`/`exp_estimate` and leaves `std_error`/`statistic`/`p_value`/`ci_lower`/
  `ci_upper`/`exp_ci_lower`/`exp_ci_upper` `null` -- classical standard errors aren't
  valid for an L1-penalized fit. `fit.aic`/`fit.overall_test` are `null` for the same
  reason (the effective degrees of freedom under L1 are ill-defined);
  `fit.deviance`/`fit.null_deviance`/`fit.log_likelihood` are still reported (plain
  function evaluations).
- `examples/studies/logistic_regression_admm.yaml`: a second example study with
  `l1_penalty > 0`, so `make smoke IMAGE=logistic_regression` exercises both paths.

### Verification
- `tests/test_entrypoints.py::TestAdmmEqualsPooledL1` checks the converged ADMM fit
  against the pooled objective's KKT stationarity conditions directly (not an
  external L1 solver -- sklearn isn't a dependency here, and its liblinear solver has
  its own intercept-penalization quirks that would be easy to mistake for a
  convergence bug), run across a 3-organization shard rather than a single node: on
  one organization, consensus degenerates (`z` just tracks the one local `x`, `u`
  stays near 0), which would hide a bug in the cross-organization `n_total` scaling or
  mean/std combine.
- Also covers rescaling invariance after back-transform, brackets against the IRLS
  solution (`l1_penalty -> 1e-8`) and a fully-zeroed coefficient (`l1_penalty = 10`),
  and ADMM's own `restart_without` evaluation-pass-recompute regression test (the
  standardization recompute is automatic by construction; the one remaining
  recompute-on-drop risk is the post-convergence evaluation pass's fixed sums, same
  bug class as 0.1.0's IRLS fix).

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
