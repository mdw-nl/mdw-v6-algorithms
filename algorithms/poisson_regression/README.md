# poisson_regression

Federated Poisson regression (log link) via iteratively reweighted least squares
(IRLS), replacing the legacy `poisson_regression` algorithm. Optionally models a
*rate* rather than raw counts via `exposure_col` (e.g. person-years of follow-up).

Unlike `linear_regression`'s one-shot closed-form solve, Poisson's log link means the
per-round weights and working response depend on the *current* coefficient estimate --
each round, every node computes its local weighted design-matrix sums (`X'WX`,
`X'Wz`); `central()` sums these across qualifying nodes and solves, repeating until the
largest coefficient change drops below `tolerance` or `max_iterations` is reached. This
is the first algorithm to exercise `v6core.iteration` (the shared convergence loop).

## Parameters

See `poisson_regression/params.py` (`PoissonRegressionParams`) for the single source of
truth -- field descriptions there double as this table.

| Parameter | Type | Default | Notes |
|---|---|---|---|
| `predictor_cols` | `list[str]` | required | Numeric covariate columns. |
| `outcome_col` | `str` | required | Non-negative, (effectively) integer-valued count column. Must not also appear in `predictor_cols`. |
| `exposure_col` | `str \| null` | `null` (none) | Strictly-positive numeric column used as a `log(exposure)` offset. Turns raw-count prediction into rate prediction. |
| `filters` | `dict \| null` | `null` | Equality, `isin`, or a `{gte,gt,lte,lt}` range, applied before fitting. |
| `organizations` | `list[str] \| null` | `null` (all) | Restrict the fan-out to these organization names. |
| `min_organizations` | `int` | `1` | Quorum: fewer qualifying organizations (at the start, or after a mid-iteration `restart_without` drop) is a clean `QUORUM_NOT_MET` error. |
| `min_rows` | `int \| null` | privacy default (5) | Per-node floor on usable rows; below it, that node's sums are never released. |
| `min_rows_per_parameter` | `int \| null` | privacy default (10) | Minimum usable rows per fitted parameter (including the intercept), checked per node. Leave unset for most studies; lower it only for a federation with several small sites, down to the absolute minimum (1). |
| `max_iterations` | `int` | `25` | Maximum IRLS iterations. |
| `tolerance` | `float` | `1e-8` | IRLS convergence tolerance on the largest coefficient change. |
| `on_node_failure` | `str` | `"abort"` | What happens if a qualifying organization fails mid-iteration: `"abort"` stops and reports (the estimand would otherwise silently change); `"restart_without"` drops it and restarts from scratch without it. |
| `timeout_s` | `float` | `300` | Per-node wait before that node is marked `TIMEOUT`. |

## Output shape

Follows AGENTS.md §9.3's shared regression result shape:

```json
"result": {
  "coefficients": [
    {"term": "Intercept", "estimate": 1.1, "std_error": 0.05, "statistic": 22.0,
     "p_value": 0.0, "ci_lower": 1.0, "ci_upper": 1.2,
     "exp_estimate": 3.0, "exp_ci_lower": 2.7, "exp_ci_upper": 3.3},
    {"term": "age", "estimate": 0.01, "std_error": 0.003, "...": "..."}
  ],
  "fit": {
    "method": "irls", "n_observations": 1480, "df_residual": 1477,
    "converged": true, "iterations": 6,
    "log_likelihood": -3012.5, "aic": 6031.0,
    "deviance": 1450.2, "null_deviance": 1520.8,
    "overall_test": {"type": "LR", "statistic": 70.6, "df": 2, "p_value": 1e-16},
    "model_specific": {"r_squared": null, "dispersion": 1.08}
  },
  "evaluation": null
}
```

`statistic` is a **z** statistic (Poisson's dispersion is fixed at 1, unlike
`linear_regression`'s data-estimated `sigma^2`), and `exp_*` fields are populated
(exponentiated coefficients are incidence rate ratios). `fit.overall_test` is a
likelihood-ratio (`"LR"`) test against the intercept-only model, not an F-test.

## Method

- Phase 1 (`compute_local_row_stats`) runs once, before any IRLS round, to learn each
  node's usable row count (for the `min_rows`/`min_rows_per_parameter` floors) and the
  beta-independent sums the closed-form null-model deviance needs
  (`v6core.glm.poisson_null_model`) -- the Poisson intercept-only MLE is exactly
  `log(mean(rate))`, so no iteration is needed for the null model or the IRLS starting
  value.
- Phase 2 drives the IRLS loop through `v6core.iteration.run_iteration`:
  `max_iterations`/`tolerance` convergence, NaN/Inf detection (`NUMERICAL_FAILURE`),
  and `on_node_failure` for an organization that fails after already qualifying.
  Non-convergence is reported as a warning with `fit.converged: false`, not an error.
- Rank is checked against the pooled `X'WX` every round (`RANK_DEFICIENT` if short).
  A condition-number warning is added when `X'WX` is poorly conditioned even at full
  rank. Refuses to fit (`TOO_FEW_OBSERVATIONS`) if the pooled total leaves zero or
  negative residual degrees of freedom, regardless of `min_rows_per_parameter`.
- `fit.model_specific.dispersion` (Pearson chi-squared over residual degrees of
  freedom) is reported with a warning above 1.5 -- a value well above 1 means the data
  is more variable than Poisson's `Var(y) = mean(y)` assumption allows
  (overdispersion), which makes the reported standard errors too small.

## Privacy (AGENTS.md §8)

- **A node's `X'WX`/`X'Wz` (per round) and fixed sums (phase 1) are only released once
  that node clears both `min_rows` and `min_rows_per_parameter`.** Below either floor,
  the node reports its real row count (used only for `central()`'s participation
  accounting, never in the output) but the sums themselves are zeroed -- same fix as
  `linear_regression`'s over the legacy algorithm's central-only check.
- **Every column feeds one shared design matrix** -- a missing/non-numeric predictor,
  a negative or non-integer `outcome_col` value, or a non-positive `exposure_col`
  value fails the **whole node** (`MISSING_COLUMN`/`NON_NUMERIC`/`INVALID_VALUE`), not
  just that column, since there's no meaningful partial fit to salvage.
- **No per-row or per-patient value is ever computed or released** across any IRLS
  round. Only the per-round weighted sums, their pooled combination, and the
  coefficients/diagnostics derived from them.

## Testing

- `tests/test_core.py`: federated-equals-pooled (coefficients and standard errors
  against `statsmodels.api.GLM(family=Poisson())`, with and without the `exposure_col`
  offset, tight tolerance), the node-level privacy floors, fault isolation (a missing/
  non-numeric/invalid-value column fails the whole node), and the numerical edge cases
  from AGENTS.md §10.4 (`collinear` -> `RANK_DEFICIENT`, too few rows ->
  `TOO_FEW_OBSERVATIONS`). Drives `core.py`'s pure functions directly in a hand-rolled
  IRLS loop (no vantage6 involvement) to keep this a true `core.py`-only test.
- `tests/test_entrypoints.py`: the same plus the real IRLS loop through
  `v6core.iteration`, participation, quorum, non-convergence reporting, and the
  provenance guard -- through the vantage6 mock network (`MockAlgorithmClient`).
- `make smoke IMAGE=poisson_regression` runs `examples/studies/poisson_regression.yaml`
  against the dev network (`healthy` and `faulty` scenarios).
