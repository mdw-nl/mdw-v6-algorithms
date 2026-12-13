"""Federated mean/std covariate standardization, with coefficient back-transform
(AGENTS.md §3.2).

Needed when a fit's penalty or its optimizer requires covariates on a comparable
scale: `logistic_regression`'s ADMM path (an L1 penalty must be scale-invariant and
the per-node BFGS solve needs well-conditioned inputs), and `cox_regression`
(`exp(X @ beta)` risks overflow as beta grows during Newton-Raphson, and a badly
conditioned Hessian otherwise results from covariates on very different raw scales)
-- both ported from how their legacy algorithms already standardized. Pure
IRLS fits with no such numerical pressure (gaussian, Poisson, the unpenalized
logistic path) stay unstandardized and rely on
`v6core.inference.condition_number_warning` instead.

A covariate with ~zero variance keeps `scale=1` (unstandardized) rather than dividing
by near-zero -- the same floor the legacy `coxph` used
(`scale = sqrt(variance).where(s > 1e-8, 1.0)`), carried over here since this module
generalizes that pattern rather than inventing a new one.

`unstandardize_coefficients` assumes an intercept at index 0 (every `v6core.glm`
consumer's convention). `cox_regression` has no intercept -- back-transforming its
beta is the one-line `beta_std / std` with no intercept-adjustment term, so it
doesn't go through this function; see `cox_regression/core.py`.
"""

import numpy as np

SCALE_FLOOR = 1e-8


def local_sums(X: np.ndarray) -> dict:
    """One node's contribution to the pooled per-covariate mean/variance: column
    sums, sums of squares, and row count."""
    n = X.shape[0]
    if n == 0:
        n_cols = X.shape[1]
        return {"sum": [0.0] * n_cols, "sum_sq": [0.0] * n_cols, "n": 0}
    return {"sum": X.sum(axis=0).tolist(), "sum_sq": (X**2).sum(axis=0).tolist(), "n": n}


def combine_sums(local_results: list[dict]) -> tuple[np.ndarray, np.ndarray]:
    """Sum qualifying nodes' sums into the pooled per-covariate `(mean, std)`.

    A covariate with no data at all, or ~zero variance, keeps `mean=0`/`scale=1` (i.e.
    unstandardized) rather than producing a NaN or a division by near-zero.
    """
    n_total = sum(r["n"] for r in local_results)
    if n_total == 0:
        n_cols = len(local_results[0]["sum"]) if local_results else 0
        return np.zeros(n_cols), np.ones(n_cols)

    sum_total = np.sum([np.array(r["sum"], dtype=float) for r in local_results], axis=0)
    sum_sq_total = np.sum([np.array(r["sum_sq"], dtype=float) for r in local_results], axis=0)
    mean = sum_total / n_total
    variance = np.clip(sum_sq_total / n_total - mean**2, a_min=0.0, a_max=None)
    std = np.sqrt(variance)
    std = np.where(std > SCALE_FLOOR, std, 1.0)
    return mean, std


def standardize(X: np.ndarray, mean: np.ndarray, std: np.ndarray) -> np.ndarray:
    """`(X - mean) / std`, column-wise."""
    return (X - mean) / std


def unstandardize_coefficients(beta_std: np.ndarray, mean: np.ndarray, std: np.ndarray) -> np.ndarray:
    """Back-transform coefficients fit on `standardize(X, mean, std)` to the original
    (raw) covariate scale.

    `beta_std[0]` is the intercept, `beta_std[1:]` the per-covariate slopes (the same
    `["Intercept", *predictor_cols]` convention every other `v6core.glm` consumer
    uses). If `eta = beta_std[0] + beta_std[1:] @ (x - mean) / std`, then expanding
    gives `eta = (beta_std[0] - beta_std[1:] @ (mean / std)) + (beta_std[1:] / std) @
    x` -- so `beta_raw[1:] = beta_std[1:] / std` (same per-covariate formula the
    legacy `coxph` uses, which has no intercept to adjust) and `beta_raw[0] =
    beta_std[0] - beta_raw[1:] @ mean`.
    """
    beta_raw = np.empty_like(beta_std)
    beta_raw[1:] = beta_std[1:] / std
    beta_raw[0] = beta_std[0] - np.dot(beta_raw[1:], mean)
    return beta_raw
