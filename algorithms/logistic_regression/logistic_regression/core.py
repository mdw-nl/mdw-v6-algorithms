"""Pure binomial-GLM math for `logistic_regression` (AGENTS.md §3.1): no vantage6 imports.

Binomial family, logit link: the federated fit needs genuine IRLS iteration -- the
per-round weights and working response depend on the *current* beta -- driven by
`v6core.iteration.run_iteration`, exactly like `poisson_regression`. `local_row_stats`
runs once, before any IRLS round, to learn each node's usable row/event count and the
beta-independent sums needed for the closed-form null-model deviance
(`v6core.glm.local_binomial_fixed_sums`). `local_glm_round` runs once per IRLS round,
given the current pooled beta.

Increment 1 only (AGENTS.md §3.4): `l1_penalty == 0`. The ADMM path (`l1_penalty > 0`)
is a separate, later increment -- see `params.py`'s docstring.
"""

import numpy as np
import pandas as pd

from v6core import glm, inference, spec
from v6core.coerce import derive_binary_outcome
from v6core.envelope import AlgorithmError
from v6core.iteration import IterationResult, RoundOutcome
from v6core.participation import min_events_per_parameter_floor

DISPERSION_WARNING_THRESHOLD = 1.5

# A low floor, not a discriminator: there is no summary statistic that cleanly tells
# apart (quasi-)separation from a legitimately very strong (but finite, correctly
# estimated) predictor -- both saturate fitted probabilities near 0/1, just at
# different rates, and real packages (R's glm among them) accept the same ambiguity
# rather than pretend to resolve it. This floor only screens out the handful of tail
# rows an otherwise unremarkable large-N fit will always have; it is not meant to (and
# cannot) filter out every legitimately strong predictor -- see `build_result`'s
# warning text, which is phrased as "check for this", not "this is wrong".
SEPARATION_WARNING_MIN_FRACTION = 0.01


def _clean_data(
    df: pd.DataFrame,
    predictor_cols: list[str],
    outcome_col: str,
    outcome_representation: dict | None,
    filters: dict | None,
) -> pd.DataFrame:
    """Apply filters, require every needed column, coerce predictors to numeric, derive
    `outcome_col` to 0/1 (via `outcome_representation` if given), and drop unusable rows.

    Shared by phase 1 (`local_row_stats`) and every IRLS round (`local_glm_round`) so
    the usable row set is identical across all of them (AGENTS.md §3.3: "the same row
    set is used in every phase of a run").
    """
    working = spec.apply_filters(df, filters)
    if working.empty:
        raise AlgorithmError("EMPTY_AFTER_FILTER", "node", "No rows remain after applying 'filters'")

    missing = [c for c in [*predictor_cols, outcome_col] if c not in working.columns]
    if missing:
        raise AlgorithmError(
            "MISSING_COLUMN",
            "node",
            f"Column(s) {missing} not found in dataset; available columns: {list(working.columns)}",
        )
    try:
        predictors = working[predictor_cols].apply(pd.to_numeric, errors="raise")
    except (ValueError, TypeError) as exc:
        raise AlgorithmError(
            "NON_NUMERIC", "node", f"Column(s) {predictor_cols} must all be numeric ({exc})"
        ) from exc

    outcome = derive_binary_outcome(working[outcome_col], outcome_representation, outcome_col)
    clean = pd.concat([predictors, outcome.rename(outcome_col)], axis=1).dropna()
    return clean


def local_row_stats(
    df: pd.DataFrame,
    predictor_cols: list[str],
    outcome_col: str,
    outcome_representation: dict | None,
    filters: dict | None,
    min_rows: int,
    min_events: int,
    min_events_per_parameter: int,
) -> dict:
    """Phase 1: this node's usable row/event count plus the fixed sums needed for the
    closed-form null-model deviance.

    `n`/`n_events` are always truthful -- `central()` needs them for participation
    accounting (floor labeling) regardless of whether this node qualifies. `fixed_sums`
    (the beta-independent sums the pooled null-model deviance is built from) is the one
    that's zeroed below `min_rows`, `min_events` or the events-per-parameter floor
    (AGENTS.md §8.1), same as `linear_regression`/`poisson_regression`. Keeping these
    separate (rather than one flat dict like Poisson's, which only has one
    floor-relevant count) matters here because logistic regression has two: a node can
    clear `min_rows` while still having too few events to release anything derived from
    them.
    """
    clean = _clean_data(df, predictor_cols, outcome_col, outcome_representation, filters)
    n = len(clean)
    n_events = int(clean[outcome_col].sum())
    n_params = len(predictor_cols) + 1
    events_floor = min_events_per_parameter_floor(n_params, min_events_per_parameter)

    if n == 0 or n < min_rows or n_events < min_events or n_events < events_floor:
        return {"n": n, "n_events": n_events, "fixed_sums": {"n": 0, "y_sum": 0.0}}

    y = clean[outcome_col].to_numpy(dtype=float)
    return {"n": n, "n_events": n_events, "fixed_sums": glm.local_binomial_fixed_sums(y)}


def local_glm_round(
    df: pd.DataFrame,
    predictor_cols: list[str],
    outcome_col: str,
    outcome_representation: dict | None,
    beta: list[float],
    filters: dict | None,
) -> dict:
    """One IRLS round's weighted sums, given the current pooled `beta`.

    Participation was already decided in phase 1 (AGENTS.md §7.3: "later rounds only
    go to the organizations that qualified") -- this always computes real sums, since
    only organizations that already cleared every floor ever receive this call.
    """
    clean = _clean_data(df, predictor_cols, outcome_col, outcome_representation, filters)
    X = glm.build_design_matrix(clean[predictor_cols].to_numpy(dtype=float))
    y = clean[outcome_col].to_numpy(dtype=float)
    return glm.local_binomial_sums(X, y, beta)


def aggregate_round(beta_old: np.ndarray, round_results: list[dict], n_params: int) -> RoundOutcome:
    """Build one IRLS round's `RoundOutcome` from the qualifying nodes' per-round sums.

    Raises `v6core.inference.InferenceError` (`RANK_DEFICIENT`/`SINGULAR_MATRIX`) if
    the round's pooled `X'WX` can't be solved -- propagates through
    `v6core.iteration.run_iteration` uncaught, same as any other fit-level failure.
    """
    xtwx_sum, xtwz_sum, deviance_sum, pearson_ssq_sum, n_total, n_extreme_total = glm.sum_binomial_sums(
        round_results, n_params
    )
    beta_new, delta = glm.fit_binomial_round(xtwx_sum, xtwz_sum, beta_old)
    return RoundOutcome(
        state=beta_new,
        delta=delta,
        diagnostics={
            "xtwx": xtwx_sum,
            "deviance": deviance_sum,
            "pearson_ssq": pearson_ssq_sum,
            "n_total": n_total,
            "n_extreme": n_extreme_total,
        },
    )


def build_result(
    iteration_result: IterationResult, fixed_sums_total: dict, predictor_cols: list[str]
) -> dict:
    """Combine the converged (or non-converged) IRLS state into the final §9.3 result shape.

    Raises `v6core.inference.InferenceError(TOO_FEW_OBSERVATIONS)` if the pooled total
    leaves zero or negative residual degrees of freedom -- unconditional, independent
    of whatever `min_events_per_parameter` the request configured, same hard floor
    `linear_regression`/`poisson_regression` enforce.
    """
    n_params = len(predictor_cols) + 1
    term_names = ["Intercept", *predictor_cols]

    beta = iteration_result.state
    xtwx_final = iteration_result.diagnostics["xtwx"]
    deviance_final = iteration_result.diagnostics["deviance"]
    pearson_ssq_final = iteration_result.diagnostics["pearson_ssq"]
    n_total = iteration_result.diagnostics["n_total"]
    n_extreme_total = iteration_result.diagnostics["n_extreme"]

    df_residual = n_total - n_params
    if df_residual <= 0:
        raise inference.InferenceError(
            "TOO_FEW_OBSERVATIONS",
            f"Not enough data to fit: {n_total} usable row(s) across qualifying organizations, "
            f"but {n_params} parameter(s) (including the intercept) leave no residual degrees of "
            "freedom.",
        )

    covariance = glm.binomial_covariance(xtwx_final)
    se = np.sqrt(np.clip(np.diag(covariance), a_min=0.0, a_max=None))

    _, deviance_null, saturated_loglik = glm.binomial_null_model(fixed_sums_total)
    n_predictors = n_params - 1
    overall_test = inference.overall_lr_test(deviance_null, deviance_final, n_predictors)

    loglik_fitted = saturated_loglik - deviance_final / 2.0
    aic = float(-2.0 * loglik_fitted + 2.0 * n_params)
    dispersion_estimate = pearson_ssq_final / df_residual

    warnings = []
    if not iteration_result.converged:
        warnings.append("IRLS did not converge within 'max_iterations'; results may be unreliable.")
    cond_warning = inference.condition_number_warning(xtwx_final)
    if cond_warning:
        warnings.append(cond_warning)
    if dispersion_estimate > DISPERSION_WARNING_THRESHOLD:
        warnings.append(
            f"Estimated dispersion ({dispersion_estimate:.2f}) is well above 1, suggesting the "
            "model doesn't fit the data well (lack of fit) or two or more predictors are highly "
            "correlated. Standard errors reported here are likely too small."
        )
    extreme_fraction = n_extreme_total / n_total
    if extreme_fraction >= SEPARATION_WARNING_MIN_FRACTION:
        warnings.append(
            f"{n_extreme_total} row(s) ({extreme_fraction:.1%}) across qualifying organizations "
            "have a fitted probability within 0.1% of 0 or 1. If a predictor (near-)perfectly "
            "separates the outcome, the reported coefficients may not be a true maximum-likelihood "
            "estimate even though the fit reports 'converged': true -- check for that. This is a "
            "heuristic flag, not a definitive detector: a legitimately strong (but finite) "
            "predictor can also trigger it."
        )

    coefficients = inference.coefficient_table(beta, se, term_names, df_residual=None, exp_fields=True)

    return {
        "coefficients": coefficients,
        "fit": {
            "method": "irls",
            "n_observations": n_total,
            "n_events": int(fixed_sums_total["y_sum"]),
            "df_residual": df_residual,
            "converged": iteration_result.converged,
            "iterations": iteration_result.iterations,
            "log_likelihood": loglik_fitted,
            "aic": aic,
            "deviance": deviance_final,
            "null_deviance": deviance_null,
            "overall_test": overall_test,
            "model_specific": {"r_squared": None, "dispersion": dispersion_estimate},
        },
        "evaluation": None,
        "warnings": warnings,
    }
