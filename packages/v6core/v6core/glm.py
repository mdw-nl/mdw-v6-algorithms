"""Gaussian- and Poisson-family GLM sufficient statistics, aggregation and fit
(AGENTS.md §3.2).

Gaussian (identity link, constant variance) needs no iteration: its IRLS weight is 1
and its working response is y itself, so a single round already produces the exact
pooled OLS solution.

Poisson (log link, `Var(y) = mu`) does need genuine iteration -- the per-row weights
and working response depend on the *current* beta -- which is what
`v6core.iteration.run_iteration` drives. The per-round math here (`local_poisson_sums`/
`sum_poisson_sums`/`fit_poisson_round`) mirrors the legacy
`v6-infrastructure-sh/algorithms/poisson_regression/poisson_regression.py`, generalized
onto the shared `v6core.inference` rank/solve helpers.

Binomial (logit link, `Var(y) = mu*(1-mu)`) is `logistic_regression`'s `l1_penalty == 0`
path (IRLS, reusing `v6core.iteration.run_iteration` exactly like Poisson). Every
observation is binary (0/1), so the saturated model's log-likelihood contribution is
always exactly 0 -- `deviance = -2 * loglik` with no `y*log(y/mu)` term to guard against
`log(0)`, unlike Poisson's null-model deviance.

`binomial_admm_x_update` is the `l1_penalty > 0` path's per-organization local solve
(AGENTS.md §3.2/§14's "per-row Python gradient loop" fix: both the objective and its
gradient here are fully vectorised). It's the only family-specific piece of ADMM --
the consensus math around it (the Z-update, dual update, convergence residuals,
`v6core.iteration.run_admm_iteration` itself) is family-agnostic and lives in
`v6core.iteration` instead.
"""

import math

import numpy as np
from scipy.optimize import minimize
from scipy.special import gammaln

from v6core.inference import InferenceError, check_rank, safe_inverse, safe_solve

# exp(eta) overflows for |eta| beyond roughly this -- clipped before exponentiating,
# same guard the legacy Poisson/Cox code used (AGENTS.md §14).
POISSON_ETA_CLIP = 30.0

# Same overflow guard for the logit link's sigmoid. `MU_EPS` additionally keeps `mu`
# strictly inside (0, 1): both the IRLS weight `mu*(1-mu)` (a zero weight would make
# that row's contribution to X'WX/X'Wz undefined) and the deviance's `log(mu)`/
# `log(1-mu)` terms need it, not just the exponentiation.
BINOMIAL_ETA_CLIP = 30.0
MU_EPS = 1e-10

# Separation-warning threshold, deliberately far looser than MU_EPS/the eta clip: a
# row's fitted probability saturating near 0/1 is visible within a handful of IRLS
# rounds (eta beyond ~7), long before beta grows large enough to actually hit
# BINOMIAL_ETA_CLIP (empirically ~30 rounds on `datavalgen`'s `separation` profile --
# well past the default `max_iterations`=25). Tying the separation warning to the eta
# clip instead would silently miss it at the default round budget.
SEPARATION_MU_THRESHOLD = 1e-3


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


def local_poisson_fixed_sums(y: np.ndarray, exposure: np.ndarray | None = None) -> dict:
    """Phase-1, beta-independent sums for the closed-form Poisson null-model deviance
    and saturated log-likelihood (AGENTS.md §14's Poisson porting notes).

    With no `exposure`, it's implicitly 1 for every row (`log(exposure) = 0`), which
    makes `exposure_sum` reduce to `n` and `y_log_exposure_sum` reduce to 0 -- the
    same no-offset reduction `poisson_null_model` relies on below.
    """
    n = len(y)
    if n == 0:
        return {
            "n": 0,
            "y_sum": 0.0,
            "y_log_y_sum": 0.0,
            "log_factorial_sum": 0.0,
            "exposure_sum": 0.0,
            "y_log_exposure_sum": 0.0,
        }
    exposure = np.ones(n) if exposure is None else exposure
    with np.errstate(divide="ignore", invalid="ignore"):
        y_log_y = np.where(y > 0, y * np.log(y), 0.0)
    log_exposure = np.log(exposure)
    return {
        "n": n,
        "y_sum": float(y.sum()),
        "y_log_y_sum": float(y_log_y.sum()),
        "log_factorial_sum": float(gammaln(y + 1).sum()),
        "exposure_sum": float(exposure.sum()),
        "y_log_exposure_sum": float((y * log_exposure).sum()),
    }


def sum_poisson_fixed_sums(local_results: list[dict]) -> dict:
    """Sum qualifying nodes' phase-1 fixed sums into the pooled totals."""
    keys = ("n", "y_sum", "y_log_y_sum", "log_factorial_sum", "exposure_sum", "y_log_exposure_sum")
    return {key: sum(r[key] for r in local_results) for key in keys}


def poisson_null_model(fixed_sums: dict) -> tuple[float, float, float]:
    """The intercept-only (+ fixed offset) Poisson MLE is exactly
    `log(sum(y) / sum(exposure))`, so the null-model deviance and the starting
    log-rate (IRLS's round-0 beta) are both available in closed form -- no iteration
    needed for the null model.

    Returns `(initial_log_rate, deviance_null, saturated_loglik)`.
    """
    y_sum = fixed_sums["y_sum"]
    exposure_sum = fixed_sums["exposure_sum"]
    global_rate = y_sum / exposure_sum if exposure_sum > 0 else 0.0
    safe_rate = max(global_rate, 1e-6)
    deviance_null = 2.0 * (
        fixed_sums["y_log_y_sum"] - fixed_sums["y_log_exposure_sum"] - y_sum * math.log(safe_rate)
    )
    saturated_loglik = fixed_sums["y_log_y_sum"] - y_sum - fixed_sums["log_factorial_sum"]
    return math.log(safe_rate), deviance_null, saturated_loglik


def local_poisson_sums(
    X: np.ndarray, y: np.ndarray, beta: np.ndarray | list[float], exposure: np.ndarray | None = None
) -> dict:
    """One node's one-round IRLS weighted sums for a Poisson GLM (log link), given the
    current global `beta`.

    `beta` is accepted as a plain list as well as an array: the node receives it as a
    kwarg decoded from JSON (a federated call's input crosses the wire), so it's a
    `list[float]` by the time it reaches here, not whatever type `central()` held it
    as.

    With `exposure` set, the model is `log(mu) = log(exposure) + X @ beta` instead of
    `log(mu) = X @ beta` -- `log(exposure)` enters the linear predictor with a fixed
    coefficient of 1 (an offset, not a fitted predictor). Every working-response/weight
    calculation accounts for it, and it's subtracted back out of the working response
    before regressing against `X`: `xtwx`/`xtwz` describe beta's contribution only.
    With no `exposure`, this reduces exactly to the no-offset formulas (`exposure = 1`,
    `log(exposure) = 0`).
    """
    n = len(y)
    n_params = X.shape[1]
    if n == 0:
        return {
            "n": 0,
            "xtwx": np.zeros((n_params, n_params)).tolist(),
            "xtwz": [0.0] * n_params,
            "deviance": 0.0,
            "pearson_ssq": 0.0,
        }

    exposure = np.ones(n) if exposure is None else exposure
    offset = np.log(exposure)

    beta_arr = np.asarray(beta, dtype=float)
    eta = np.clip(offset + X @ beta_arr, -POISSON_ETA_CLIP, POISSON_ETA_CLIP)
    mu = np.exp(eta)
    mu_safe = np.clip(mu, 1e-10, None)

    weight = mu_safe
    working_response = eta + (y - mu_safe) / mu_safe
    # The offset's contribution is fixed, not fitted -- regress only on X.
    adjusted_response = working_response - offset

    xtwx = (X * weight[:, None]).T @ X
    xtwz = (X * weight[:, None]).T @ adjusted_response

    with np.errstate(divide="ignore", invalid="ignore"):
        y_log_ratio = np.where(y > 0, y * np.log(y / mu_safe), 0.0)
    deviance = float(2.0 * np.sum(y_log_ratio - (y - mu_safe)))
    pearson_ssq = float(np.sum((y - mu_safe) ** 2 / mu_safe))

    return {
        "n": n,
        "xtwx": xtwx.tolist(),
        "xtwz": xtwz.tolist(),
        "deviance": deviance,
        "pearson_ssq": pearson_ssq,
    }


def sum_poisson_sums(
    local_results: list[dict], n_params: int
) -> tuple[np.ndarray, np.ndarray, float, float, int]:
    """Sum one IRLS round's per-node weighted sums into the pooled
    `(XtWX, XtWz, deviance, pearson_ssq, n)`."""
    xtwx_sum = np.zeros((n_params, n_params), dtype=float)
    xtwz_sum = np.zeros(n_params, dtype=float)
    deviance_sum = 0.0
    pearson_ssq_sum = 0.0
    n_total = 0
    for r in local_results:
        xtwx_sum += np.array(r["xtwx"], dtype=float)
        xtwz_sum += np.array(r["xtwz"], dtype=float)
        deviance_sum += float(r["deviance"])
        pearson_ssq_sum += float(r["pearson_ssq"])
        n_total += int(r["n"])
    return xtwx_sum, xtwz_sum, deviance_sum, pearson_ssq_sum, n_total


def fit_poisson_round(
    xtwx_sum: np.ndarray, xtwz_sum: np.ndarray, beta_old: np.ndarray
) -> tuple[np.ndarray, float]:
    """One IRLS round's pooled solve: `beta_new = (X'WX)^-1 X'Wz`.

    Raises `InferenceError` (`RANK_DEFICIENT` or `SINGULAR_MATRIX`) -- same as
    gaussian, never returns a beta computed on an ill-defined pooled design matrix.
    Returns `(beta_new, delta)`, `delta = max(|beta_new - beta_old|)` -- the
    convergence metric `v6core.iteration.run_iteration` checks against `tolerance`.
    """
    n_params = len(beta_old)
    check_rank(xtwx_sum, n_params)
    beta_new = safe_solve(xtwx_sum, xtwz_sum)
    delta = float(np.max(np.abs(beta_new - beta_old)))
    return beta_new, delta


def poisson_covariance(xtwx_final: np.ndarray) -> np.ndarray:
    """The coefficient covariance matrix after convergence: `(X'WX)^-1`, with no
    dispersion scaling (Poisson's dispersion is fixed at 1, unlike gaussian's
    data-estimated `sigma^2`)."""
    return safe_inverse(xtwx_final)


def local_binomial_fixed_sums(y: np.ndarray) -> dict:
    """Phase-1, beta-independent sums for the closed-form binomial null-model deviance.

    Unlike Poisson's fixed sums, this is just `n` and `sum(y)`: the intercept-only MLE
    is `mu0 = mean(y)`, and because every `y` is 0/1, the null deviance only needs the
    event count, not `y*log(y)`-style terms.
    """
    return {"n": len(y), "y_sum": float(y.sum())}


def sum_binomial_fixed_sums(local_results: list[dict]) -> dict:
    """Sum qualifying nodes' phase-1 fixed sums into the pooled totals."""
    return {key: sum(r[key] for r in local_results) for key in ("n", "y_sum")}


def binomial_null_model(fixed_sums: dict) -> tuple[float, float, float]:
    """The intercept-only binomial MLE is exactly `mean(y)`, so the null-model deviance
    and the starting logit (IRLS's round-0 beta) are both available in closed form -- no
    iteration needed for the null model.

    Returns `(initial_logit, deviance_null, saturated_loglik)`. `saturated_loglik` is
    always `0.0` (every observation is binary, so the saturated model fits it exactly
    with no likelihood cost) -- kept as a return value only so callers built against
    Poisson's `(initial_state, deviance_null, saturated_loglik)` shape don't need a
    special case.
    """
    n = fixed_sums["n"]
    y_sum = fixed_sums["y_sum"]
    mu0 = np.clip(y_sum / n if n > 0 else 0.5, MU_EPS, 1.0 - MU_EPS)
    deviance_null = -2.0 * (y_sum * math.log(mu0) + (n - y_sum) * math.log(1.0 - mu0))
    initial_logit = math.log(mu0 / (1.0 - mu0))
    return initial_logit, deviance_null, 0.0


def local_binomial_sums(X: np.ndarray, y: np.ndarray, beta: np.ndarray | list[float]) -> dict:
    """One node's one-round IRLS weighted sums for a binomial GLM (logit link), given
    the current global `beta`.

    `beta` is accepted as a plain list as well as an array, same reason as
    `local_poisson_sums`: it crosses the wire as JSON.

    `n_extreme` counts rows whose fitted probability is within `SEPARATION_MU_THRESHOLD`
    of 0 or 1 -- a node-local, non-traceable *count*, safe to release like any other
    sum. `central()` turns a nonzero total into a (quasi-)separation warning. This is
    deliberately decoupled from `BINOMIAL_ETA_CLIP` (purely a numerical-overflow guard):
    a saturated fitted probability is visible within a handful of IRLS rounds, long
    before beta grows large enough to actually hit the eta clip -- keying the warning
    off the clip instead would silently miss it within a realistic `max_iterations`.
    """
    n = len(y)
    n_params = X.shape[1]
    if n == 0:
        return {
            "n": 0,
            "xtwx": np.zeros((n_params, n_params)).tolist(),
            "xtwz": [0.0] * n_params,
            "deviance": 0.0,
            "pearson_ssq": 0.0,
            "n_extreme": 0,
        }

    beta_arr = np.asarray(beta, dtype=float)
    eta = np.clip(X @ beta_arr, -BINOMIAL_ETA_CLIP, BINOMIAL_ETA_CLIP)
    mu = 1.0 / (1.0 + np.exp(-eta))
    mu_safe = np.clip(mu, MU_EPS, 1.0 - MU_EPS)

    weight = mu_safe * (1.0 - mu_safe)
    working_response = eta + (y - mu_safe) / weight

    xtwx = (X * weight[:, None]).T @ X
    xtwz = (X * weight[:, None]).T @ working_response

    # Every y is 0/1, so the saturated model's per-row loglik is exactly 0 --
    # deviance_i = -2*loglik_i with no y*log(y/mu) term to guard against log(0).
    deviance = float(-2.0 * np.sum(y * np.log(mu_safe) + (1.0 - y) * np.log(1.0 - mu_safe)))
    pearson_ssq = float(np.sum((y - mu_safe) ** 2 / weight))
    n_extreme = int(np.sum((mu_safe < SEPARATION_MU_THRESHOLD) | (mu_safe > 1.0 - SEPARATION_MU_THRESHOLD)))

    return {
        "n": n,
        "xtwx": xtwx.tolist(),
        "xtwz": xtwz.tolist(),
        "deviance": deviance,
        "pearson_ssq": pearson_ssq,
        "n_extreme": n_extreme,
    }


def sum_binomial_sums(
    local_results: list[dict], n_params: int
) -> tuple[np.ndarray, np.ndarray, float, float, int, int]:
    """Sum one IRLS round's per-node weighted sums into the pooled
    `(XtWX, XtWz, deviance, pearson_ssq, n, n_extreme)`."""
    xtwx_sum = np.zeros((n_params, n_params), dtype=float)
    xtwz_sum = np.zeros(n_params, dtype=float)
    deviance_sum = 0.0
    pearson_ssq_sum = 0.0
    n_total = 0
    n_extreme_total = 0
    for r in local_results:
        xtwx_sum += np.array(r["xtwx"], dtype=float)
        xtwz_sum += np.array(r["xtwz"], dtype=float)
        deviance_sum += float(r["deviance"])
        pearson_ssq_sum += float(r["pearson_ssq"])
        n_total += int(r["n"])
        n_extreme_total += int(r["n_extreme"])
    return xtwx_sum, xtwz_sum, deviance_sum, pearson_ssq_sum, n_total, n_extreme_total


def fit_binomial_round(
    xtwx_sum: np.ndarray, xtwz_sum: np.ndarray, beta_old: np.ndarray
) -> tuple[np.ndarray, float]:
    """One IRLS round's pooled solve: `beta_new = (X'WX)^-1 X'Wz`.

    Identical math to `fit_poisson_round` -- the weighted-least-squares normal-equations
    solve doesn't depend on which family produced `xtwx`/`xtwz`, only the per-row
    weights/working-response that built them do. Kept as its own function (rather than
    having Poisson call a shared helper) to match this module's existing one-function-
    per-family convention.
    """
    n_params = len(beta_old)
    check_rank(xtwx_sum, n_params)
    beta_new = safe_solve(xtwx_sum, xtwz_sum)
    delta = float(np.max(np.abs(beta_new - beta_old)))
    return beta_new, delta


def binomial_covariance(xtwx_final: np.ndarray) -> np.ndarray:
    """The coefficient covariance matrix after convergence: `(X'WX)^-1`, with no
    dispersion scaling (binomial's dispersion is fixed at 1, same reasoning as
    Poisson)."""
    return safe_inverse(xtwx_final)


def _binomial_admm_objective_and_grad(
    x: np.ndarray, X: np.ndarray, y: np.ndarray, z: np.ndarray, u: np.ndarray, rho: float, n_total: int
) -> tuple[float, np.ndarray]:
    """The local ADMM X-update objective (scaled logistic deviance plus the quadratic
    consensus penalty) and its gradient, both fully vectorised.

    `n_total` is the *pooled* row count across every qualifying organization, not just
    this one -- scaling every organization's local loss by `-2/n_total` (not its own
    local row count) is what makes the sum of every organization's local objective
    equal the pooled deviance, the same convention the legacy ADMM used.
    """
    eta = np.clip(X @ x, -BINOMIAL_ETA_CLIP, BINOMIAL_ETA_CLIP)
    mu = 1.0 / (1.0 + np.exp(-eta))
    mu_safe = np.clip(mu, MU_EPS, 1.0 - MU_EPS)

    loglik = np.sum(y * np.log(mu_safe) + (1.0 - y) * np.log(1.0 - mu_safe))
    diff = x - z + u
    value = (-2.0 / n_total) * loglik + 0.5 * rho * np.dot(diff, diff)

    grad_loss = (-2.0 / n_total) * (X.T @ (y - mu_safe))
    grad_quad = rho * diff
    return float(value), grad_loss + grad_quad


def binomial_admm_x_update(
    X: np.ndarray,
    y: np.ndarray,
    z: np.ndarray,
    u: np.ndarray,
    rho: float,
    n_total: int,
    x_prev: np.ndarray | list[float],
) -> np.ndarray:
    """One organization's local ADMM round: minimize this organization's share of the
    pooled logistic deviance plus the quadratic penalty tying its local `x` to the
    shared consensus `z` (AGENTS.md §3.2/§14's "ADMM: Boyd primal/dual convergence
    criterion and the L1 z-update" -- this is the X-update half of that).

    `X` must already be standardized (`v6core.standardize`) -- the L1 penalty applied
    centrally to `z` is only scale-invariant if every organization's local `x` is on
    the same standardized scale. `x_prev` (accepted as a plain list too: it crosses
    the wire as JSON, same reason as `local_poisson_sums`'s `beta`) is this
    organization's previous round's solution, used as the BFGS warm start.
    """
    x_prev_arr = np.asarray(x_prev, dtype=float)
    result = minimize(
        _binomial_admm_objective_and_grad,
        x0=x_prev_arr,
        args=(X, y, z, u, float(rho), int(n_total)),
        jac=True,
        method="BFGS",
    )
    return result.x
