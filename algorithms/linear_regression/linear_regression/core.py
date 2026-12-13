"""Pure OLS math for `linear_regression` (AGENTS.md §3.1): no vantage6 imports.

Gaussian family, identity link: the federated fit is the exact closed-form
normal-equations solve `beta = (X'X)^-1 X'y`, not an iterative approximation (see
`v6core.glm`'s module docstring for why gaussian needs no iteration). `local_sums`
runs on one node's `pandas.DataFrame`; `aggregate_fit` sums the qualifying nodes'
sufficient statistics and solves once, centrally.
"""

import numpy as np
import pandas as pd

from v6core import glm, inference, spec
from v6core.envelope import AlgorithmError
from v6core.participation import min_rows_per_parameter_floor


def local_sums(
    df: pd.DataFrame,
    predictor_cols: list[str],
    outcome_col: str,
    filters: dict | None,
    min_rows: int,
    min_rows_per_parameter: int,
) -> dict:
    """One node's contribution to the pooled normal equations.

    A missing column, or a column that doesn't coerce to numeric, fails the whole node
    (`AlgorithmError`) -- unlike `descriptive_statistics`'s independent per-column
    statistics, every column here feeds the same design matrix, so there's no
    meaningful partial result to salvage from one bad column.

    Below `min_rows` or the per-parameter floor (AGENTS.md §8.1: "only release [sums]
    when the node passes min_rows and rows/events-per-parameter floors"), the real row
    count is still reported -- used only for `central()`'s participation accounting,
    never copied into the user-facing result -- but `xtx`/`xty`/`yty` are zeroed so
    nothing computed on too few rows ever leaves the node.
    """
    working = spec.apply_filters(df, filters)
    if working.empty:
        raise AlgorithmError("EMPTY_AFTER_FILTER", "node", "No rows remain after applying 'filters'")

    columns = [*predictor_cols, outcome_col]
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
    n = len(clean)
    n_params = len(predictor_cols) + 1
    floor = min_rows_per_parameter_floor(n_params, min_rows_per_parameter)

    if n == 0 or n < min_rows or n < floor:
        return {"n": n, "xtx": np.zeros((n_params, n_params)).tolist(), "xty": [0.0] * n_params, "yty": 0.0}

    X = glm.build_design_matrix(clean[predictor_cols].to_numpy(dtype=float))
    y = clean[outcome_col].to_numpy(dtype=float)
    return glm.local_gaussian_sums(X, y)


def aggregate_fit(local_results: list[dict], predictor_cols: list[str]) -> dict:
    """Combine qualifying nodes' sufficient statistics into the final §9.3 result shape.

    Raises `v6core.inference.InferenceError` (`TOO_FEW_OBSERVATIONS`,
    `RANK_DEFICIENT`, `SINGULAR_MATRIX`) instead of returning a result -- `central()`
    turns that into the matching `CentralError`.
    """
    n_params = len(predictor_cols) + 1
    term_names = ["Intercept", *predictor_cols]

    xtx_sum, xty_sum, yty_sum, n_total = glm.sum_gaussian_sums(local_results, n_params)
    fit = glm.fit_gaussian(xtx_sum, xty_sum, yty_sum, n_params, n_total)

    n_predictors = n_params - 1
    r_squared = float(1.0 - fit["rss"] / fit["tss"]) if fit["tss"] > 0 else None
    adjusted_r_squared = (
        float(1.0 - (1.0 - r_squared) * (n_total - 1) / fit["df_residual"])
        if r_squared is not None and fit["df_residual"] > 0
        else None
    )
    overall_test = inference.overall_f_test(fit["rss"], fit["tss"], n_predictors, fit["df_residual"])

    if fit["rss"] > 0:
        log_likelihood = -0.5 * n_total * (np.log(2 * np.pi) + np.log(fit["rss"] / n_total) + 1)
        aic = float(-2.0 * log_likelihood + 2.0 * (n_params + 1))
    else:
        log_likelihood = None
        aic = None

    warnings = []
    cond_warning = inference.condition_number_warning(xtx_sum)
    if cond_warning:
        warnings.append(cond_warning)

    coefficients = inference.coefficient_table(
        fit["beta"], fit["se"], term_names, df_residual=fit["df_residual"], exp_fields=False
    )

    return {
        "coefficients": coefficients,
        "fit": {
            "method": "ols",
            "n_observations": n_total,
            "df_residual": fit["df_residual"],
            "converged": True,
            "iterations": 1,
            "log_likelihood": log_likelihood,
            "aic": aic,
            "deviance": None,
            "null_deviance": None,
            "overall_test": overall_test,
            "model_specific": {
                "r_squared": r_squared,
                "adjusted_r_squared": adjusted_r_squared,
                "dispersion": None,
            },
        },
        "evaluation": None,
        "warnings": warnings,
    }
