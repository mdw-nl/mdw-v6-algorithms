# logistic_regression

Federated logistic regression (logit link), binomial family, fit by one of two methods
selected by `l1_penalty` (AGENTS.md §3.4) -- the user never picks the method directly;
`fit.method` always reports which one ran:

- **`l1_penalty == 0` (default): IRLS.** Like `poisson_regression`, the per-round
  weights and working response depend on the *current* coefficient estimate, so this
  needs genuine iteration: each round, every node computes its local weighted
  design-matrix sums (`X'WX`, `X'Wz`); `central()` sums these across qualifying nodes
  and solves, repeating until the largest coefficient change drops below `tolerance`
  or `max_iterations` is reached. Reuses `v6core.iteration.run_iteration` unchanged --
  only the per-round math (`v6core.glm`'s binomial family) differs from Poisson's.
  Reports the usual standard errors/p-values/CIs.
- **`l1_penalty > 0`: ADMM.** Replaces the legacy `admm_logistic_regression`. An
  L1-penalized fit can't be solved by a single pooled weighted-least-squares step the
  way IRLS can, so this instead runs Boyd's consensus optimization: each round, every
  node solves its own local penalized fit tied to a shared global `z` by a quadratic
  consensus term (`v6core.glm.binomial_admm_x_update`, BFGS); `central()` then
  soft-thresholds the pooled average into a new `z` (`v6core.iteration.admm_z_update`)
  and updates each node's dual variable, repeating until Boyd's primal/dual residual
  criterion is met (`admm_abs_tol`/`admm_rel_tol`) or `admm_max_iterations` is reached
  -- tens-to-hundreds of rounds, not IRLS's ~5-10. Covariates are standardized
  internally (`v6core.standardize`, mean/std pooled federated-ly and recomputed over
  the live organization set every round) so the penalty is scale-invariant, then the
  fitted coefficients are back-transformed to the original scale before being
  reported. Because classical standard errors aren't valid for a penalized fit,
  `std_error`/`p_value`/`ci_lower`/`ci_upper` and `fit.aic`/`fit.overall_test` are
  `null`; `estimate`/`exp_estimate`/`fit.deviance`/`fit.null_deviance`/
  `fit.log_likelihood` (plain function evaluations, not inferential statistics) are
  still reported.

## Parameters

See `logistic_regression/params.py` (`LogisticRegressionParams`) for the single source
of truth -- field descriptions there double as this table.

| Parameter | Type | Default | Notes |
|---|---|---|---|
| `predictor_cols` | `list[str]` | required | Numeric covariate columns. |
| `outcome_col` | `str` | required | Binary (0/1) outcome column, or a column `outcome_representation` derives to 0/1. Must not also appear in `predictor_cols`. |
| `outcome_representation` | `dict \| null` | `null` (already 0/1) | How to derive a 0/1 outcome: `{"mode": "presence"}`, `{"mode": "equals", "positive_value": ...}`, or `{"mode": "isin", "positive_values": [...]}`. Any mode accepts `"invert": true`. |
| `filters` | `dict \| null` | `null` | Equality, `isin`, or a `{gte,gt,lte,lt}` range, applied before fitting. |
| `organizations` | `list[str] \| null` | `null` (all) | Restrict the fan-out to these organization names. |
| `min_organizations` | `int` | `1` | Quorum: fewer qualifying organizations (at the start, or after a mid-iteration `restart_without` drop) is a clean `QUORUM_NOT_MET` error. |
| `min_rows` | `int \| null` | privacy default (5) | Per-node floor on usable rows; below it, that node's sums are never released. |
| `min_events` | `int \| null` | privacy default (10) | Per-node floor on usable events (`outcome_col == 1`); below it, that node's sums are never released. |
| `min_events_per_parameter` | `int \| null` | privacy default (10) | Minimum usable events per fitted parameter (including the intercept), checked per node -- the classic events-per-variable (EPV) rule for a binary outcome, and the binding guard for this algorithm (not `min_rows_per_parameter`: rows can be plentiful while events are scarce). Leave unset for most studies; lower it only for a federation with several small sites, down to the absolute minimum (1). |
| `l1_penalty` | `float` | `0.0` | L1 penalty strength. `0` fits by IRLS; above `0` fits by ADMM instead -- see the method description above for what that changes in the output. Same scale as the legacy `lambda_`: applied to `(-2/n) * deviance + l1_penalty * sum(abs(coefficient))` over every non-intercept coefficient. |
| `admm_rho` | `float` | `3.0` | ADMM consensus penalty strength (only used when `l1_penalty > 0`). Leave unset for the recommended default; raising it tightens consensus agreement across organizations at the cost of slower per-round progress. |
| `admm_relaxation` | `float` | `1.4` | ADMM over-relaxation parameter (only used when `l1_penalty > 0`), typically in `[1.0, 1.8]`. Leave unset for the recommended default. |
| `admm_max_iterations` | `int` | `1000` | Maximum ADMM rounds (only used when `l1_penalty > 0`). ADMM needs tens-to-hundreds of rounds, unlike IRLS's `max_iterations` -- each round costs a vantage6 task cycle on every node, so this is deliberately a much larger budget. |
| `admm_abs_tol` | `float` | `1e-6` | ADMM absolute convergence tolerance (only used when `l1_penalty > 0`), part of Boyd's primal/dual residual stopping criterion -- unrelated to `tolerance` (IRLS's single coefficient-change threshold). |
| `admm_rel_tol` | `float` | `1e-4` | ADMM relative convergence tolerance (only used when `l1_penalty > 0`); see `admm_abs_tol`. |
| `max_iterations` | `int` | `25` | Maximum IRLS iterations (only used when `l1_penalty == 0`). |
| `tolerance` | `float` | `1e-8` | IRLS convergence tolerance on the largest coefficient change (only used when `l1_penalty == 0`). |
| `on_node_failure` | `str` | `"abort"` | What happens if a qualifying organization fails mid-iteration: `"abort"` stops and reports (the estimand would otherwise silently change); `"restart_without"` drops it and restarts from scratch without it. |
| `timeout_s` | `float` | `300` | Per-node wait before that node is marked `TIMEOUT`. |

## Output shape

Follows AGENTS.md §9.3's shared regression result shape:

```json
"result": {
  "coefficients": [
    {"term": "Intercept", "estimate": -1.2, "std_error": 0.08, "statistic": -15.0,
     "p_value": 0.0, "ci_lower": -1.36, "ci_upper": -1.04,
     "exp_estimate": 0.30, "exp_ci_lower": 0.26, "exp_ci_upper": 0.35},
    {"term": "age", "estimate": 0.02, "std_error": 0.003, "...": "..."}
  ],
  "fit": {
    "method": "irls", "n_observations": 1480, "n_events": 592, "df_residual": 1477,
    "converged": true, "iterations": 7,
    "log_likelihood": -812.1, "aic": 1630.2,
    "deviance": 1624.2, "null_deviance": 1690.5,
    "overall_test": {"type": "LR", "statistic": 66.3, "df": 2, "p_value": 1e-15},
    "model_specific": {"r_squared": null, "dispersion": 1.02}
  },
  "evaluation": null
}
```

`statistic` is a **z** statistic (binomial's dispersion is fixed at 1, same as
Poisson), and `exp_*` fields are populated (exponentiated coefficients are odds
ratios). `fit.overall_test` is a likelihood-ratio (`"LR"`) test against the
intercept-only model, not an F-test. `fit.n_events` (Σ `outcome_col` across qualifying
organizations) is logistic/Cox-specific -- see AGENTS.md §9.3.

Under ADMM (`l1_penalty > 0`, `fit.method: "admm"`), every coefficient's
`std_error`/`statistic`/`p_value`/`ci_lower`/`ci_upper`/`exp_ci_lower`/`exp_ci_upper`
are `null`, and so are `fit.aic`/`fit.overall_test` -- classical inference doesn't
apply to a penalized fit. `estimate`/`exp_estimate`/`fit.deviance`/
`fit.null_deviance`/`fit.log_likelihood` are still real function evaluations and are
always populated.

## Method

### IRLS (`l1_penalty == 0`)

- Phase 1 (`compute_local_row_stats`) runs once, before any IRLS round, to learn each
  node's usable row/event count (for the `min_rows`/`min_events`/
  `min_events_per_parameter` floors) and the beta-independent sums the closed-form
  null-model deviance needs (`v6core.glm.binomial_null_model`) -- the intercept-only
  MLE is exactly `logit(mean(y))`, so no iteration is needed for the null model or the
  IRLS starting value. Because every outcome is binary, the saturated model's
  log-likelihood is always exactly 0 -- simpler than Poisson's null-model sums, which
  need `y*log(y)`-style terms to guard against `log(0)`.
- Phase 2 drives the IRLS loop through `v6core.iteration.run_iteration`:
  `max_iterations`/`tolerance` convergence, NaN/Inf detection (`NUMERICAL_FAILURE`),
  and `on_node_failure` for an organization that fails after already qualifying.
  Non-convergence is reported as a warning with `fit.converged: false`, not an error.
- Rank is checked against the pooled `X'WX` every round (`RANK_DEFICIENT` if short). A
  condition-number warning is added when `X'WX` is poorly conditioned even at full
  rank. Refuses to fit (`TOO_FEW_OBSERVATIONS`) if the pooled total leaves zero or
  negative residual degrees of freedom, regardless of `min_events_per_parameter`.
- **(Quasi-)separation** (a predictor that perfectly or near-perfectly predicts the
  outcome -- see `datavalgen`'s `separation` profile): `eta`/`mu` are clipped purely
  for numerical safety (`v6core.glm.BINOMIAL_ETA_CLIP`/`MU_EPS`, same mechanism
  Poisson/Cox use), so IRLS never diverges to NaN/Inf. The separation *warning* is a
  separate, deliberately looser signal: `central()` counts rows whose fitted
  probability lands within 0.1% of 0 or 1 (`v6core.glm.SEPARATION_MU_THRESHOLD`), and
  warns once that count passes a small floor
  (`logistic_regression.core.SEPARATION_WARNING_MIN_FRACTION`, 1% -- just enough to
  screen out the handful of tail rows an unremarkable large-`n` fit always has). This
  is keyed off fitted probabilities, not the eta clip, because a separating predictor
  saturates fitted probabilities within a handful of IRLS rounds -- long before beta
  grows large enough to actually reach the eta clip bound (empirically, dozens of
  rounds past the default `max_iterations`).
  **This is a heuristic flag to check for separation, not a detector of it.** There is
  no summary statistic that cleanly tells quasi-separation apart from a legitimately
  very strong (but finite, correctly estimated) predictor -- both saturate fitted
  probabilities near 0/1, just at different rates, and mainstream packages (R's `glm`
  among them) accept the same ambiguity rather than pretend to resolve it. The warning
  text is phrased accordingly ("check for separation", not "this fit is wrong") --
  confirmed, not assumed: a coefficient of 8 on an otherwise unremarkable predictor
  saturates ~85% of rows yet still converges to the exact MLE with a normal, finite
  standard error (`tests/test_core.py::TestStrongPredictorIsNotMisidentifiedAsUnreliable`).
- `fit.model_specific.dispersion` (Pearson chi-squared over residual degrees of
  freedom) is reported with a warning above 1.5 -- a value well above 1 usually means
  lack of fit or strongly correlated predictors, which makes the reported standard
  errors too small.

### ADMM (`l1_penalty > 0`)

- Phase 1 (`compute_local_row_stats`) is unchanged and shared with IRLS -- it also
  collects each node's raw-covariate column sums (`v6core.standardize.local_sums`),
  combined into a pooled mean/std (`v6core.standardize.combine_sums`) used to
  standardize every node's design matrix the same way before fitting.
- Each round (`compute_local_admm_round`), every organization solves
  `argmin_x (-2/n_total) * loglik(x; standardized X, y) + 0.5 * admm_rho * ||x - z +
  u_i||^2` by BFGS (`v6core.glm.binomial_admm_x_update`) -- its own local data pulled
  toward the current global consensus `z`, offset by its own dual variable `u_i`
  (`v6core.iteration.run_admm_iteration`, using `fan_out`'s per-organization kwargs so
  each node gets its own `u_i`/`x_prev_i` every round). `central()` then:
  1. over-relaxes the pooled average of the `x_i`'s by `admm_relaxation`;
  2. updates `z` in closed form (`v6core.iteration.admm_z_update`): the intercept
     (never penalized) is just the relaxed pooled average; every other coefficient is
     soft-thresholded at `l1_penalty / (n_orgs * admm_rho)`;
  3. updates each `u_i` (`v6core.iteration.admm_dual_update`).
  Convergence is Boyd's primal/dual residual criterion (`v6core.iteration.
  admm_residuals`, `admm_abs_tol`/`admm_rel_tol`), not a single coefficient-change
  threshold -- unlike IRLS, ADMM's objective isn't smooth at a zeroed coefficient, so
  there's no "largest coefficient change" to track meaningfully near convergence.
- The standardization mean/std are recomputed every round from whichever
  organizations are still live in `per_org_state` -- if `on_node_failure=
  "restart_without"` drops one mid-fit, the next round's standardization is already
  over the surviving set with no separate recompute step needed.
- Once converged (or `admm_max_iterations` is reached), one more federated pass
  (reusing the IRLS path's `compute_local_glm_round`) evaluates deviance/null
  deviance/log-likelihood at the final, back-transformed (raw-scale) coefficients --
  `build_result` then reports those alongside the null inference fields (see "Output
  shape" above). An organization that fails only this evaluation pass (having already
  contributed to the fit itself) is warned about, not penalized in participation, but
  is excluded from the reported fit statistics.
- Verified against the pooled solution's KKT stationarity conditions rather than an
  external L1 solver (sklearn isn't a dependency here, and its liblinear solver has
  its own intercept-penalization quirks that risk looking like a bug): at the
  converged `z`, the pooled gradient of the unpenalized loss must be exactly 0 for the
  intercept, and for each penalized coefficient, either it's 0 with a subgradient
  under `l1_penalty` in absolute value, or it's nonzero with the gradient exactly
  `-l1_penalty * sign(coefficient)` (`tests/test_entrypoints.py::
  TestAdmmEqualsPooledL1`, checked on a 3-organization shard so single-node
  degeneracies -- `z` just tracking the one local `x`, `u` staying near 0 -- can't mask
  a bug in the cross-organization scaling or mean/std combine).

## Privacy (AGENTS.md §8)

- **A node's `X'WX`/`X'Wz` (per round) and fixed sums (phase 1) are only released once
  that node clears `min_rows`, `min_events` *and* `min_events_per_parameter`.** Below
  any floor, the node reports its real row/event counts (used only for `central()`'s
  participation accounting, never in the output) but the sums themselves are zeroed --
  same pattern as `linear_regression`/`poisson_regression`.
- **Every column feeds one shared design matrix** -- a missing/non-numeric predictor
  or a non-binary `outcome_col` (after `outcome_representation`, if given) fails the
  **whole node** (`MISSING_COLUMN`/`NON_NUMERIC`/`NON_BINARY`/`INVALID_PARAM`), not
  just that column, since there's no meaningful partial fit to salvage.
- **No per-row or per-patient value is ever computed or released** across any IRLS
  round. Only the per-round weighted sums, their pooled combination, and the
  coefficients/diagnostics derived from them -- unlike the legacy ADMM's
  `collect_predictions`, which sent per-patient outcomes and probabilities to the
  server (AGENTS.md §14). Replacing that with `v6core.evaluation`'s binned AUC/ROC/
  calibration is deferred to a later increment, once `evaluate: true` is supported.

## Testing

- `tests/test_core.py`: federated-equals-pooled (coefficients and standard errors
  against `statsmodels.api.GLM(family=Binomial())`, tight tolerance), the
  `outcome_representation` derivation path, the (quasi-)separation behavior above, the
  node-level privacy floors, fault isolation (a missing/non-numeric/non-binary column
  fails the whole node), and the numerical edge cases from AGENTS.md §10.4
  (`collinear` -> `RANK_DEFICIENT`, too few rows -> `TOO_FEW_OBSERVATIONS`). Drives
  `core.py`'s pure functions directly in a hand-rolled IRLS loop (no vantage6
  involvement) to keep this a true `core.py`-only test.
- `tests/test_entrypoints.py`: the same plus the real IRLS loop through
  `v6core.iteration`, participation, quorum, non-convergence reporting, the
  `restart_without` mid-iteration fixed-sums-recompute regression test, and the
  provenance guard -- through the vantage6 mock network (`MockAlgorithmClient`). ADMM
  is tested only here, not in `test_core.py`: its per-round kwargs differ per
  organization and its standardization mean/std recompute from live state each round,
  both only exercised through the real `v6core.iteration.run_admm_iteration` driver.
  Covers the happy path and null inference fields, rescaling invariance (a covariate
  scaled by 1000x must yield the inverse-scaled coefficient after back-transform),
  brackets (`l1_penalty -> 0` recovers the IRLS solution; a large `l1_penalty` zeroes a
  weak predictor), the pooled KKT stationarity check across a 3-organization shard,
  and its own `restart_without` evaluation-pass-recompute regression test.
- `make smoke IMAGE=logistic_regression` runs every study under `examples/studies/`
  whose `algorithm` is `logistic_regression` against the dev network (`healthy` and
  `faulty` scenarios): `logistic_regression.yaml` (plain IRLS) and
  `logistic_regression_admm.yaml` (`l1_penalty > 0`, exercising the ADMM path).
<!-- temp: smoke-affected CI trigger (logistic_regression), will be reverted -->
