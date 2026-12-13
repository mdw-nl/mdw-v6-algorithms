"""Pure binomial-GLM math for `logistic_regression` (AGENTS.md §3.1): no vantage6 imports.

Binomial family, logit link: the federated fit needs genuine iteration -- the
per-round weights and working response depend on the *current* beta -- driven by
either `v6core.iteration.run_iteration` (`l1_penalty == 0`, IRLS, exactly like
`poisson_regression`) or `run_admm_iteration` (`l1_penalty > 0`, ADMM, absorbing the
legacy `admm_logistic_regression`). `local_row_stats` runs once, before any round, to
learn each node's usable row/event count, the beta-independent sums needed for the
closed-form null-model deviance (`v6core.glm.local_binomial_fixed_sums`), and the
covariate sums ADMM's standardization needs. `local_glm_round` runs once per IRLS
round (and once more, after ADMM converges, to evaluate the final raw-scale
diagnostics -- see `evaluate_round_sums`); `local_admm_round` runs once per ADMM
round.
"""

import numpy as np
import pandas as pd

from v6core import glm, inference, spec, standardize
from v6core.coerce import derive_binary_outcome
from v6core.envelope import AlgorithmError
from v6core.iteration import (
    AdmmRoundOutcome,
    IterationResult,
    RoundOutcome,
    admm_dual_update,
    admm_residuals,
    admm_z_update,
)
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
    closed-form null-model deviance, and (AGENTS.md §7.3: fold into the existing
    phase-1 round rather than add a separate one) the covariate sums ADMM's
    standardization needs if `l1_penalty > 0` -- unused by the IRLS path, but cheap
    enough (two column sums) that computing it unconditionally avoids a second
    floor-gated fan-out just for it.

    `n`/`n_events` are always truthful -- `central()` needs them for participation
    accounting (floor labeling) regardless of whether this node qualifies.
    `fixed_sums`/`standardize_sums` (the beta-independent sums the pooled null-model
    deviance and ADMM's standardization are built from) are the ones zeroed below
    `min_rows`, `min_events` or the events-per-parameter floor (AGENTS.md §8.1), same
    as `linear_regression`/`poisson_regression`. Keeping these separate from `n`/
    `n_events` (rather than one flat dict like Poisson's, which only has one
    floor-relevant count) matters here because logistic regression has two: a node can
    clear `min_rows` while still having too few events to release anything derived
    from them.
    """
    clean = _clean_data(df, predictor_cols, outcome_col, outcome_representation, filters)
    n = len(clean)
    n_events = int(clean[outcome_col].sum())
    n_params = len(predictor_cols) + 1
    events_floor = min_events_per_parameter_floor(n_params, min_events_per_parameter)

    if n == 0 or n < min_rows or n_events < min_events or n_events < events_floor:
        n_predictors = len(predictor_cols)
        return {
            "n": n,
            "n_events": n_events,
            "fixed_sums": {"n": 0, "y_sum": 0.0},
            "standardize_sums": {"sum": [0.0] * n_predictors, "sum_sq": [0.0] * n_predictors, "n": 0},
        }

    y = clean[outcome_col].to_numpy(dtype=float)
    X_raw = clean[predictor_cols].to_numpy(dtype=float)
    return {
        "n": n,
        "n_events": n_events,
        "fixed_sums": glm.local_binomial_fixed_sums(y),
        "standardize_sums": standardize.local_sums(X_raw),
    }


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


def local_admm_round(
    df: pd.DataFrame,
    predictor_cols: list[str],
    outcome_col: str,
    outcome_representation: dict | None,
    z: list[float],
    u: list[float],
    x_prev: list[float],
    rho: float,
    n_total: int,
    mean: list[float],
    std: list[float],
    filters: dict | None,
) -> dict:
    """One ADMM round's local X-update: minimize this organization's share of the
    pooled logistic deviance (scaled by the *pooled* `n_total`, recomputed centrally
    each round over whichever organizations currently qualify -- see
    `entrypoints.py`'s `kwargs_fn`) plus the quadratic penalty tying this
    organization's `x` to the shared consensus `z`.

    Standardizes with the *pooled* `mean`/`std` (not this organization's own), same
    reasoning `v6core.standardize` documents: every organization's local `x` must be
    on the same scale for the central Z-update's L1 penalty to mean the same thing
    everywhere.
    """
    clean = _clean_data(df, predictor_cols, outcome_col, outcome_representation, filters)
    X_raw = clean[predictor_cols].to_numpy(dtype=float)
    X_std = glm.build_design_matrix(standardize.standardize(X_raw, np.asarray(mean), np.asarray(std)))
    y = clean[outcome_col].to_numpy(dtype=float)
    x_new = glm.binomial_admm_x_update(X_std, y, np.asarray(z), np.asarray(u), rho, n_total, x_prev)
    return {"x": x_new.tolist()}


def aggregate_admm_round(
    global_state: np.ndarray,
    per_org_state: dict[int, dict],
    round_results: dict[int, dict],
    *,
    admm_rho: float,
    admm_relaxation: float,
    l1_penalty: float,
    admm_abs_tol: float,
    admm_rel_tol: float,
) -> AdmmRoundOutcome:
    """Build one ADMM round's `AdmmRoundOutcome`: the over-relaxed X-update, the
    closed-form Z-update (L1 soft-thresholding), the dual update, and Boyd's
    primal/dual residual convergence test -- all family-agnostic math from
    `v6core.iteration`, operating on this round's per-organization `x_i` results.
    """
    z_old = global_state
    orgs = list(per_org_state)
    n_orgs = len(orgs)

    x_by_org = {org_id: np.array(round_results[org_id]["x"], dtype=float) for org_id in orgs}
    x_hat_by_org = {
        org_id: admm_relaxation * x_by_org[org_id] + (1.0 - admm_relaxation) * z_old for org_id in orgs
    }
    x_hat_mean = np.mean(list(x_hat_by_org.values()), axis=0)
    u_mean = np.mean([per_org_state[org_id]["u"] for org_id in orgs], axis=0)

    z_new = admm_z_update(x_hat_mean, u_mean, admm_rho, l1_penalty, n_orgs)

    new_per_org_state = {}
    u_by_org_new: dict[int, np.ndarray] = {}
    for org_id in orgs:
        u_new = admm_dual_update(per_org_state[org_id]["u"], x_hat_by_org[org_id], z_new)
        u_by_org_new[org_id] = u_new
        new_per_org_state[org_id] = {"x": x_by_org[org_id], "u": u_new}

    r_norm, s_norm, eps_pri, eps_dual = admm_residuals(
        x_by_org, z_new, z_old, u_by_org_new, admm_rho, admm_abs_tol, admm_rel_tol
    )
    converged = r_norm < eps_pri and s_norm < eps_dual

    return AdmmRoundOutcome(
        global_state=z_new,
        per_org_state=new_per_org_state,
        converged=converged,
        diagnostics={"r_norm": r_norm, "s_norm": s_norm, "eps_pri": eps_pri, "eps_dual": eps_dual},
    )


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


def evaluate_round_sums(round_results: list[dict], n_params: int) -> dict:
    """Pure diagnostics for a *given* beta's per-round sums, without solving for a new
    beta -- the ADMM path's one raw-scale evaluation pass after converging in
    standardized space (AGENTS.md §7.3: "evaluate once, after convergence", not a
    per-round task). Reuses `compute_local_glm_round`, the exact same per-node
    federated function the IRLS path calls every round, so the IRLS and ADMM paths
    share one node-side implementation and one `build_result`.
    """
    xtwx_sum, xtwz_sum, deviance_sum, pearson_ssq_sum, n_total, n_extreme_total = glm.sum_binomial_sums(
        round_results, n_params
    )
    return {
        "xtwx": xtwx_sum,
        "deviance": deviance_sum,
        "pearson_ssq": pearson_ssq_sum,
        "n_total": n_total,
        "n_extreme": n_extreme_total,
    }


def build_result(
    iteration_result: IterationResult,
    fixed_sums_total: dict,
    predictor_cols: list[str],
    *,
    method: str = "irls",
    penalized: bool = False,
) -> dict:
    """Combine the converged (or non-converged) fit into the final §9.3 result shape.

    `method`/`penalized` are the only two things that differ between the IRLS
    (`l1_penalty == 0`) and ADMM (`l1_penalty > 0`) paths by the time this is called --
    the ADMM path reaches here via `evaluate_round_sums` to get the same `diagnostics`
    shape at its final (unstandardized) beta, wrapped in an `IterationResult` so both
    paths share this one function (AGENTS.md §3.4: the user never sees two separate
    result shapes for one algorithm).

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

    _, deviance_null, saturated_loglik = glm.binomial_null_model(fixed_sums_total)
    loglik_fitted = saturated_loglik - deviance_final / 2.0
    dispersion_estimate = pearson_ssq_final / df_residual

    # Penalized ⇒ classical SEs (and anything built from them: the z-statistic,
    # p-values, CIs, the LR test, AIC -- the effective degrees of freedom under L1
    # are ill-defined) are invalid and reported as null. The final diagnostics pass
    # still yields an `xtwx_final` (needed for the condition-number warning), but it
    # must not be turned into a covariance/SE here.
    if penalized:
        se = None
        overall_test = None
        aic = None
    else:
        covariance = glm.binomial_covariance(xtwx_final)
        se = np.sqrt(np.clip(np.diag(covariance), a_min=0.0, a_max=None))
        n_predictors = n_params - 1
        overall_test = inference.overall_lr_test(deviance_null, deviance_final, n_predictors)
        aic = float(-2.0 * loglik_fitted + 2.0 * n_params)

    warnings = []
    if not iteration_result.converged:
        max_iterations_param = "admm_max_iterations" if method == "admm" else "max_iterations"
        warnings.append(
            f"{method.upper()} did not converge within '{max_iterations_param}'; results may be unreliable."
        )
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

    coefficients = inference.coefficient_table(
        beta, se, term_names, df_residual=None, exp_fields=True, penalized=penalized
    )

    return {
        "coefficients": coefficients,
        "fit": {
            "method": method,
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
