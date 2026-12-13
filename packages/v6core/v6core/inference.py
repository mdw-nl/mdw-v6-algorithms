"""Coefficient tables, overall-fit tests, CIs, rank/condition-number checks (AGENTS.md §3.2).

Shared across every regression family (gaussian and Poisson now; binomial/Cox once
their images exist) so `_safe_inverse`/`_build_results_table`-style helpers aren't
re-copied into each image the way they were in eight legacy files. The z-statistic
path and `exp_fields=True` (dormant since `linear_regression` only exercises the
t-statistic/identity-link path) and `overall_lr_test` are proven out by
`poisson_regression`.
"""

import numpy as np
from scipy.stats import chi2, norm
from scipy.stats import f as f_dist
from scipy.stats import t as t_dist

from v6core.envelope import CentralError

CONDITION_NUMBER_WARNING_THRESHOLD = 1e10


class InferenceError(Exception):
    """A pooled fit cannot proceed (AGENTS.md §7.1's central-side codes)."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message

    def to_central_error(self, scope: str = "node") -> CentralError:
        return CentralError(self.code, scope, self.message)


def check_rank(matrix: np.ndarray, n_params: int) -> int:
    """Return `matrix`'s rank; raise `InferenceError(RANK_DEFICIENT)` if it's short.

    `scipy.linalg.solve` only raises for an *exactly* singular matrix, which
    floating-point noise makes vanishingly rare even for predictors that are
    perfectly collinear in theory (it emits a warning and returns a numerically
    unstable answer instead) -- rank is the correct check for "this system has no
    unique solution", not whether `solve()` happened to raise.
    """
    rank = int(np.linalg.matrix_rank(matrix))
    if rank < n_params:
        raise InferenceError(
            "RANK_DEFICIENT",
            f"The pooled design matrix is rank-deficient (rank={rank}, expected {n_params}) -- "
            "likely two or more predictors are perfectly (or near-perfectly) collinear once "
            "every organization's data is combined. Refusing to fit.",
        )
    return rank


def safe_solve(matrix: np.ndarray, vector: np.ndarray) -> np.ndarray:
    """`matrix @ x = vector`, or `InferenceError(SINGULAR_MATRIX)` instead of a raw `LinAlgError`."""
    try:
        return np.linalg.solve(matrix, vector)
    except np.linalg.LinAlgError as exc:
        raise InferenceError(
            "SINGULAR_MATRIX",
            "The pooled design matrix is singular; refusing to fit with an ill-defined solution.",
        ) from exc


def safe_inverse(matrix: np.ndarray) -> np.ndarray:
    """`matrix^-1`, falling back to the Moore-Penrose pseudo-inverse if it's exactly singular."""
    try:
        return np.linalg.inv(matrix)
    except np.linalg.LinAlgError:
        return np.linalg.pinv(matrix)


def condition_number_warning(
    matrix: np.ndarray, *, threshold: float = CONDITION_NUMBER_WARNING_THRESHOLD
) -> str | None:
    """A warning string if `matrix`'s condition number is large (or non-finite), else `None`."""
    cond = float(np.linalg.cond(matrix))
    if not np.isfinite(cond) or cond > threshold:
        return (
            f"Design matrix is poorly conditioned (condition number={cond:.2e}); coefficients and "
            "standard errors may be unreliable. This usually means two or more predictors are "
            "highly correlated (or nearly constant) once every organization's data is combined."
        )
    return None


def coefficient_table(
    beta: np.ndarray,
    se: np.ndarray | None,
    term_names: list[str],
    *,
    df_residual: int | None,
    exp_fields: bool = False,
    penalized: bool = False,
) -> list[dict]:
    """The §9.3 `coefficients` list.

    `statistic` is t when `df_residual` is a positive int (a dispersion estimated from
    the data, as gaussian regression does), z otherwise (every family with a fixed
    dispersion of 1). `exp_fields` fills in `exp_estimate`/`exp_ci_lower`/
    `exp_ci_upper` for a log/logit link; they're `None` for an identity link.

    `penalized=True` (an L1-penalized fit, e.g. `logistic_regression`'s ADMM path)
    reports only `estimate`/`exp_estimate` -- `std_error`/`statistic`/`p_value`/
    `ci_lower`/`ci_upper`/`exp_ci_lower`/`exp_ci_upper` are all `None`, because
    classical standard errors aren't valid for a penalized fit (AGENTS.md §3.4). `se`
    is ignored (accepts `None`) in that case.
    """
    with np.errstate(over="ignore"):
        exp_beta = np.exp(beta)

    if penalized:
        rows = []
        for i, term in enumerate(term_names):
            rows.append(
                {
                    "term": term,
                    "estimate": float(beta[i]),
                    "std_error": None,
                    "statistic": None,
                    "p_value": None,
                    "ci_lower": None,
                    "ci_upper": None,
                    "exp_estimate": float(exp_beta[i]) if exp_fields else None,
                    "exp_ci_lower": None,
                    "exp_ci_upper": None,
                }
            )
        return rows

    assert se is not None, "'se' is required unless penalized=True"
    with np.errstate(divide="ignore", invalid="ignore"):
        statistic = np.divide(beta, se, out=np.zeros_like(beta), where=se > 0)

    if df_residual is not None and df_residual > 0:
        p_values = 2.0 * t_dist.sf(np.abs(statistic), df_residual)
        crit = float(t_dist.ppf(0.975, df_residual))
    else:
        p_values = 2.0 * norm.sf(np.abs(statistic))
        crit = float(norm.ppf(0.975))

    ci_lower = beta - crit * se
    ci_upper = beta + crit * se

    # A poorly conditioned fit (e.g. (quasi-)separation) can inflate `se` enough that
    # `exp(ci_upper)` overflows float64 -- `np.inf`, not a crash, and
    # `v6core.serialization.to_jsonsafe` already turns that into `null` downstream, but
    # silence the resulting (expected, harmless) numpy warning rather than let it leak
    # into node logs.
    with np.errstate(over="ignore"):
        exp_ci_lower = np.exp(ci_lower)
        exp_ci_upper = np.exp(ci_upper)

    rows = []
    for i, term in enumerate(term_names):
        rows.append(
            {
                "term": term,
                "estimate": float(beta[i]),
                "std_error": float(se[i]),
                "statistic": float(statistic[i]),
                "p_value": float(p_values[i]),
                "ci_lower": float(ci_lower[i]),
                "ci_upper": float(ci_upper[i]),
                "exp_estimate": float(exp_beta[i]) if exp_fields else None,
                "exp_ci_lower": float(exp_ci_lower[i]) if exp_fields else None,
                "exp_ci_upper": float(exp_ci_upper[i]) if exp_fields else None,
            }
        )
    return rows


def overall_f_test(rss: float, tss: float, n_predictors: int, df_residual: int) -> dict:
    """The §9.3 `fit.overall_test` block for a gaussian fit: an F-test of every
    predictor jointly against the intercept-only model."""
    if n_predictors <= 0 or tss <= 0 or df_residual <= 0:
        return {"type": "F", "statistic": None, "df": n_predictors, "p_value": None}
    statistic = float("inf") if rss == 0 else ((tss - rss) / n_predictors) / (rss / df_residual)
    p_value = float(f_dist.sf(statistic, n_predictors, df_residual))
    return {"type": "F", "statistic": statistic, "df": n_predictors, "p_value": p_value}


def overall_wald_test(beta: np.ndarray, information: np.ndarray, n_predictors: int) -> dict:
    """The §9.3 `fit.overall_test` block for a Cox fit: a Wald test of every
    coefficient jointly against the null hypothesis beta=0, using the (raw-scale)
    information matrix -- `cox_regression`'s overall test, ported unchanged from the
    legacy `coxph` (`wald_statistic = beta @ information @ beta`, chi-squared with
    `n_predictors` degrees of freedom). Unlike `overall_lr_test`/`overall_f_test`,
    there's no null-model refit here -- the Cox partial likelihood has no
    intercept-only model to compare against the way a GLM's deviance does."""
    if n_predictors <= 0:
        return {"type": "Wald", "statistic": None, "df": n_predictors, "p_value": None}
    statistic = float(beta @ information @ beta)
    p_value = float(chi2.sf(statistic, n_predictors))
    return {"type": "Wald", "statistic": statistic, "df": n_predictors, "p_value": p_value}


def overall_lr_test(deviance_null: float, deviance_fitted: float, n_predictors: int) -> dict:
    """The §9.3 `fit.overall_test` block for a GLM fitted by deviance (Poisson now;
    binomial/logistic later): a likelihood-ratio test of the fitted model against the
    intercept-only (null) model, `2 * (loglik_fitted - loglik_null) = deviance_null -
    deviance_fitted`, asymptotically chi-squared with `n_predictors` degrees of
    freedom."""
    if n_predictors <= 0:
        return {"type": "LR", "statistic": None, "df": n_predictors, "p_value": None}
    statistic = max(deviance_null - deviance_fitted, 0.0)
    p_value = float(chi2.sf(statistic, n_predictors))
    return {"type": "LR", "statistic": statistic, "df": n_predictors, "p_value": p_value}
