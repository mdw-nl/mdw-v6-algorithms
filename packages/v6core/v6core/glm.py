"""Gaussian-family GLM sufficient statistics, aggregation and fit (AGENTS.md §3.2).

Only the gaussian family (identity link, constant variance) is implemented so far.
Its IRLS weight is 1 and its working response is y itself, so a single round already
produces the exact pooled OLS solution -- there is nothing to iterate, unlike
binomial/Poisson's genuine reweighting. Those families, and the iteration driver they
need (`v6core.iteration`), are added once an algorithm that actually iterates exists to
prove the scaffold against (`poisson_regression`, then `logistic_regression`) rather
than being designed in the abstract now -- see HANDOFF.md.
"""

import numpy as np

from v6core.inference import InferenceError, check_rank, safe_inverse, safe_solve


def build_design_matrix(predictor_values: np.ndarray) -> np.ndarray:
    """Prepend an intercept column of ones to an `(n, p)` array of predictor values."""
    return np.column_stack([np.ones(len(predictor_values)), predictor_values])


def local_gaussian_sums(X: np.ndarray, y: np.ndarray) -> dict:
    """One node's contribution to the pooled normal equations: X'X, X'y, y'y and n.

    Assumes `X`/`y` are already numeric with no missing values -- column presence,
    numeric coercion and the privacy row floors are the caller's job (they differ per
    algorithm; this function only knows about the gaussian sufficient statistics).
    """
    n_params = X.shape[1]
    if len(y) == 0:
        return {"n": 0, "xtx": np.zeros((n_params, n_params)).tolist(), "xty": [0.0] * n_params, "yty": 0.0}
    return {
        "n": len(y),
        "xtx": (X.T @ X).tolist(),
        "xty": (X.T @ y).tolist(),
        "yty": float(np.dot(y, y)),
    }


def sum_gaussian_sums(local_results: list[dict], n_params: int) -> tuple[np.ndarray, np.ndarray, float, int]:
    """Sum qualifying nodes' sufficient statistics into the pooled `(XtX, Xty, yty, n)`."""
    xtx_sum = np.zeros((n_params, n_params), dtype=float)
    xty_sum = np.zeros(n_params, dtype=float)
    yty_sum = 0.0
    n_total = 0
    for r in local_results:
        xtx_sum += np.array(r["xtx"], dtype=float)
        xty_sum += np.array(r["xty"], dtype=float)
        yty_sum += float(r["yty"])
        n_total += int(r["n"])
    return xtx_sum, xty_sum, yty_sum, n_total


def fit_gaussian(
    xtx_sum: np.ndarray, xty_sum: np.ndarray, yty_sum: float, n_params: int, n_total: int
) -> dict:
    """Solve the pooled normal equations and return `beta` plus every diagnostic a
    gaussian consumer needs.

    Raises `InferenceError` (`TOO_FEW_OBSERVATIONS`, `RANK_DEFICIENT` or
    `SINGULAR_MATRIX`) instead of ever returning coefficients computed on an
    ill-defined fit -- `central()` turns that into the matching `CentralError`
    (AGENTS.md §7.4: "returns an error envelope for every expected failure and never
    raises").

    The residual-degrees-of-freedom check is unconditional, independent of whatever
    `min_rows_per_parameter` the request configured: even a loosened-to-the-minimum
    per-parameter floor must never leave zero or negative degrees of freedom to
    estimate the residual variance (sigma^2 = RSS / df_residual) from.
    """
    df_residual = n_total - n_params
    if df_residual <= 0:
        raise InferenceError(
            "TOO_FEW_OBSERVATIONS",
            f"Not enough data to fit: {n_total} usable row(s) across qualifying organizations, "
            f"but {n_params} parameter(s) (including the intercept) leave no residual degrees of "
            "freedom to estimate the residual variance from.",
        )

    check_rank(xtx_sum, n_params)
    beta = safe_solve(xtx_sum, xty_sum)

    # Residual sum of squares via the standard OLS identity RSS = y'y - beta'X'y --
    # avoids ever centralizing raw rows or residuals, only the three additive sums
    # every node already reported.
    rss = max(float(yty_sum - beta @ xty_sum), 0.0)
    # The intercept column is all 1s, so (X'y)[0] == sum(y) already -- no separate
    # y_sum needs to be reported by any node.
    y_sum = float(xty_sum[0])
    tss = max(float(yty_sum - (y_sum**2) / n_total), 0.0)

    sigma2 = rss / df_residual
    covariance = sigma2 * safe_inverse(xtx_sum)
    se = np.sqrt(np.clip(np.diag(covariance), a_min=0.0, a_max=None))

    return {
        "beta": beta,
        "se": se,
        "df_residual": df_residual,
        "rss": rss,
        "tss": tss,
        "cond_number": float(np.linalg.cond(xtx_sum)),
    }
