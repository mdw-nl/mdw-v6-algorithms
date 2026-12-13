"""Pure Poisson-GLM math for `poisson_regression` (AGENTS.md §3.1): no vantage6 imports.

Poisson family, log link: the federated fit needs genuine IRLS iteration -- the
per-round weights and working response depend on the *current* beta -- driven by
`v6core.iteration.run_iteration`. `local_row_stats` runs once, before any IRLS round,
to learn each node's usable row count and the beta-independent sums needed for the
closed-form null-model deviance (`v6core.glm.local_poisson_fixed_sums`).
`local_glm_round` runs once per IRLS round, given the current pooled beta.
"""

import numpy as np
import pandas as pd

from v6core import glm, inference, spec
from v6core.envelope import AlgorithmError
from v6core.iteration import IterationResult, RoundOutcome
from v6core.participation import min_rows_per_parameter_floor

DISPERSION_WARNING_THRESHOLD = 1.5


def _clean_data(
    df: pd.DataFrame,
    predictor_cols: list[str],
    outcome_col: str,
    exposure_col: str | None,
    filters: dict | None,
) -> pd.DataFrame:
    """Apply filters, require every needed column, coerce to numeric, drop unusable
    rows, and validate `outcome_col` is a non-negative, (effectively) integer count and
    `exposure_col` (if given) is strictly positive.

    Shared by phase 1 (`local_row_stats`) and every IRLS round (`local_glm_round`) so
    the usable row set is identical across all of them (AGENTS.md §3.3: "the same row
    set is used in every phase of a run").
    """
    working = spec.apply_filters(df, filters)
    if working.empty:
        raise AlgorithmError("EMPTY_AFTER_FILTER", "node", "No rows remain after applying 'filters'")

    columns = [*predictor_cols, outcome_col]
    if exposure_col is not None:
        columns = [*columns, exposure_col]
    missing = [c for c in columns if c not in working.columns]
    if missing:
        raise AlgorithmError(
            "MISSING_COLUMN",
            "node",
            f"Column(s) {missing} not found in dataset; available columns: {list(working.columns)}",
        )
    try:
        numeric_df = working[columns].apply(pd.to_numeric, errors="raise")
    except (ValueError, TypeError) as exc:
        raise AlgorithmError(
            "NON_NUMERIC", "node", f"Column(s) {columns} must all be numeric ({exc})"
        ) from exc

    clean = numeric_df.dropna()
    y = clean[outcome_col]
    if (y < 0).any():
        raise AlgorithmError(
            "INVALID_VALUE",
            f"column:{outcome_col}",
            f"'{outcome_col}' contains negative value(s); Poisson regression requires a "
            "non-negative count outcome",
        )
    if not np.allclose(y, np.round(y)):
        raise AlgorithmError(
            "INVALID_VALUE",
            f"column:{outcome_col}",
            f"'{outcome_col}' contains non-integer value(s); Poisson regression models count "
            "data, which must be whole numbers",
        )
    if exposure_col is not None and (clean[exposure_col] <= 0).any():
        raise AlgorithmError(
            "INVALID_VALUE",
            f"column:{exposure_col}",
            f"'{exposure_col}' contains non-positive value(s); exposure must be strictly positive",
        )
    return clean


def local_row_stats(
    df: pd.DataFrame,
    predictor_cols: list[str],
    outcome_col: str,
    exposure_col: str | None,
    filters: dict | None,
    min_rows: int,
    min_rows_per_parameter: int,
) -> dict:
    """Phase 1: this node's usable row count plus the fixed sums needed for the
    closed-form null-model deviance.

    Below `min_rows` or the per-parameter floor (AGENTS.md §8.1), the real row count
    is still reported -- used only for `central()`'s participation accounting, never
    in the output -- but the sums themselves are zeroed, same as `linear_regression`.
    """
    clean = _clean_data(df, predictor_cols, outcome_col, exposure_col, filters)
    n = len(clean)
    n_params = len(predictor_cols) + 1
    floor = min_rows_per_parameter_floor(n_params, min_rows_per_parameter)

    if n == 0 or n < min_rows or n < floor:
        return {
            "n": n,
            "y_sum": 0.0,
            "y_log_y_sum": 0.0,
            "log_factorial_sum": 0.0,
            "exposure_sum": 0.0,
            "y_log_exposure_sum": 0.0,
        }

    y = clean[outcome_col].to_numpy(dtype=float)
    exposure = clean[exposure_col].to_numpy(dtype=float) if exposure_col is not None else None
    return glm.local_poisson_fixed_sums(y, exposure)


def local_glm_round(
    df: pd.DataFrame,
    predictor_cols: list[str],
    outcome_col: str,
    exposure_col: str | None,
    beta: list[float],
    filters: dict | None,
) -> dict:
    """One IRLS round's weighted sums, given the current pooled `beta`.

    Participation was already decided in phase 1 (AGENTS.md §7.3: "later rounds only
    go to the organizations that qualified") -- this always computes real sums, since
    only organizations that already cleared both floors ever receive this call.
    """
    clean = _clean_data(df, predictor_cols, outcome_col, exposure_col, filters)
    X = glm.build_design_matrix(clean[predictor_cols].to_numpy(dtype=float))
    y = clean[outcome_col].to_numpy(dtype=float)
    exposure = clean[exposure_col].to_numpy(dtype=float) if exposure_col is not None else None
    return glm.local_poisson_sums(X, y, beta, exposure)


def aggregate_round(beta_old: np.ndarray, round_results: list[dict], n_params: int) -> RoundOutcome:
    """Build one IRLS round's `RoundOutcome` from the qualifying nodes' per-round sums.

    Raises `v6core.inference.InferenceError` (`RANK_DEFICIENT`/`SINGULAR_MATRIX`) if
    the round's pooled `X'WX` can't be solved -- propagates through
    `v6core.iteration.run_iteration` uncaught, same as any other fit-level failure.
    """
    xtwx_sum, xtwz_sum, deviance_sum, pearson_ssq_sum, n_total = glm.sum_poisson_sums(round_results, n_params)
    beta_new, delta = glm.fit_poisson_round(xtwx_sum, xtwz_sum, beta_old)
    return RoundOutcome(
        state=beta_new,
        delta=delta,
        diagnostics={
            "xtwx": xtwx_sum,
            "deviance": deviance_sum,
            "pearson_ssq": pearson_ssq_sum,
            "n_total": n_total,
        },
    )


def build_result(
    iteration_result: IterationResult, fixed_sums_total: dict, predictor_cols: list[str]
) -> dict:
    """Combine the converged (or non-converged) IRLS state into the final §9.3 result shape.

    Raises `v6core.inference.InferenceError(TOO_FEW_OBSERVATIONS)` if the pooled total
    leaves zero or negative residual degrees of freedom -- unconditional, independent
    of whatever `min_rows_per_parameter` the request configured, same hard floor
    `linear_regression` enforces.
    """
    n_params = len(predictor_cols) + 1
    term_names = ["Intercept", *predictor_cols]

    beta = iteration_result.state
    xtwx_final = iteration_result.diagnostics["xtwx"]
    deviance_final = iteration_result.diagnostics["deviance"]
    pearson_ssq_final = iteration_result.diagnostics["pearson_ssq"]
    n_total = iteration_result.diagnostics["n_total"]

    df_residual = n_total - n_params
    if df_residual <= 0:
        raise inference.InferenceError(
            "TOO_FEW_OBSERVATIONS",
            f"Not enough data to fit: {n_total} usable row(s) across qualifying organizations, "
            f"but {n_params} parameter(s) (including the intercept) leave no residual degrees of "
            "freedom.",
        )

    covariance = glm.poisson_covariance(xtwx_final)
    se = np.sqrt(np.clip(np.diag(covariance), a_min=0.0, a_max=None))

    _, deviance_null, saturated_loglik = glm.poisson_null_model(fixed_sums_total)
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
            "data is overdispersed relative to the Poisson assumption (Var(y) == mean(y)). "
            "Standard errors reported here are likely too small; consider a quasi-Poisson or "
            "negative-binomial model."
        )

    coefficients = inference.coefficient_table(beta, se, term_names, df_residual=None, exp_fields=True)

    return {
        "coefficients": coefficients,
        "fit": {
            "method": "irls",
            "n_observations": n_total,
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
