# linear_regression

Federated multiple linear regression (ordinary least squares), replacing the legacy
`linear_regression` algorithm.

Gaussian family, identity link: the federated fit recombines to the **exact** pooled
closed-form solution `beta = (X'X)^-1 X'y` in a single round -- there is no iteration,
no convergence tolerance, and no approximation. Every node computes its local design
matrix's `X'X`, `X'y` and `y'y`; `central()` sums these across qualifying nodes and
solves once.

## Parameters

See `linear_regression/params.py` (`LinearRegressionParams`) for the single source of
truth -- field descriptions there double as this table.

| Parameter | Type | Default | Notes |
|---|---|---|---|
| `predictor_cols` | `list[str]` | required | Numeric covariate columns. No defaults -- unlike the legacy algorithm's hard-coded `["age", ...]`. |
| `outcome_col` | `str` | required | Numeric, continuous outcome column. Must not also appear in `predictor_cols`. |
| `filters` | `dict \| null` | `null` | Equality, `isin`, or a `{gte,gt,lte,lt}` range, applied before fitting. |
| `organizations` | `list[str] \| null` | `null` (all) | Restrict the fan-out to these organization names. |
| `min_organizations` | `int` | `1` | Quorum: fewer qualifying organizations is a clean `QUORUM_NOT_MET` error. |
| `min_rows` | `int \| null` | privacy default (5) | Per-node floor on usable rows; below it, that node's sums are never released. |
| `min_rows_per_parameter` | `int \| null` | privacy default (10) | Minimum usable rows per fitted parameter (including the intercept), replacing the legacy `max_pct_vars_vs_obs` inverted percentage. Enforced per node: below it, that node's sums are withheld. Leave unset for most studies; lower it only for a federation with several small sites, down to the absolute minimum (1). |
| `timeout_s` | `float` | `300` | Per-node wait before that node is marked `TIMEOUT`. |

## Output shape

Follows AGENTS.md §9.3's shared regression result shape:

```json
"result": {
  "coefficients": [
    {"term": "Intercept", "estimate": 12.3, "std_error": 1.1, "statistic": 11.2,
     "p_value": 0.0, "ci_lower": 10.2, "ci_upper": 14.5,
     "exp_estimate": null, "exp_ci_lower": null, "exp_ci_upper": null},
    {"term": "age", "estimate": 0.42, "std_error": 0.08, "statistic": 5.3, "...": "..."}
  ],
  "fit": {
    "method": "ols", "n_observations": 1480, "df_residual": 1477,
    "converged": true, "iterations": 1,
    "log_likelihood": -5231.2, "aic": 10470.4, "deviance": null, "null_deviance": null,
    "overall_test": {"type": "F", "statistic": 44.1, "df": 2, "p_value": 1e-18},
    "model_specific": {"r_squared": 0.18, "adjusted_r_squared": 0.17, "dispersion": null}
  },
  "evaluation": null
}
```

`statistic` is a **t** statistic (classical finite-sample inference, since `sigma^2` is
estimated from the data), not z -- the README says this explicitly because every other
family in this repo's `v6core.inference.coefficient_table` reports z. `exp_*` fields are
always `null` (identity link has no multiplicative interpretation).

## Method

- IRLS for an identity link with constant variance has weight 1 and working response
  `y` itself, so it converges in exactly one round -- `v6core.glm`'s gaussian path *is*
  the normal-equations solve, not an iterative approximation of it (`fit.iterations` is
  always `1`, `fit.converged` is always `true`).
- Rank is checked against the pooled `X'X` before solving (`RANK_DEFICIENT` if short --
  e.g. two perfectly collinear predictors once every organization's data is combined).
  A condition-number warning is added when `X'X` is poorly conditioned even at full rank.
- Refuses to fit (`TOO_FEW_OBSERVATIONS`) if the pooled total leaves zero or negative
  residual degrees of freedom, regardless of how `min_rows_per_parameter` is configured
  -- this floor can never be bypassed, unlike the configurable one above it.

## Privacy (AGENTS.md §8)

- **A node's `X'X`/`X'y`/`y'y` are only released once that node clears both `min_rows`
  and `min_rows_per_parameter`.** Below either floor, the node still reports its real
  row count (used only for `central()`'s participation accounting, never in the output)
  but the sums themselves are zeroed -- fixing the legacy algorithm's gap, where the
  rows-per-parameter guard only ever ran centrally on the *pooled total*, so a single
  tiny-n node's `X'X` (which can encode close to that one patient's exact covariates)
  still entered the sum as long as the combined total across every node cleared the
  threshold. `min_rows_per_parameter` defaults to 10 (a general-purpose value, matching
  the repo-wide privacy default); most studies should leave it there. Lower it only for
  a federation with several small sites you still want contributing to the fit, and
  only down to the absolute minimum (1) -- doing so trades a real (if small) increase
  in how closely a node's released sums could in principle be tied back to few
  patients against including more sites.
- **Every column feeds one shared design matrix**, unlike `descriptive_statistics`'s
  independent per-column statistics -- a missing or non-numeric predictor/outcome
  column therefore fails the **whole node** (`MISSING_COLUMN`/`NON_NUMERIC`), not just
  that column, since there's no meaningful partial fit to salvage.
- **No per-row or per-patient value is ever computed or released.** Only the three
  additive sums, their pooled combination, and the coefficients/diagnostics derived
  from them.

## Testing

- `tests/test_core.py`: federated-equals-pooled (coefficients and standard errors
  against `statsmodels.api.OLS` on the concatenated data, tight tolerance), the
  node-level privacy floors, fault isolation (a missing/non-numeric column fails the
  whole node, an empty-after-filter result is reported cleanly), and the numerical edge
  cases from AGENTS.md §10.4 (`collinear` -> `RANK_DEFICIENT`, too few rows ->
  `TOO_FEW_OBSERVATIONS`).
- `tests/test_entrypoints.py`: the same, through the vantage6 mock network
  (`MockAlgorithmClient`) -- participation, quorum, the provenance guard.
- `make smoke IMAGE=linear_regression` runs `examples/studies/linear_regression.yaml`
  against the dev network (`healthy` and `faulty` scenarios).
