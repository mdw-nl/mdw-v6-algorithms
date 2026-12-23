"""Pure Cox partial-likelihood math for `cox_regression` (AGENTS.md §3.1): no
vantage6 imports.

Ported from the legacy `coxph.py` unchanged (AGENTS.md §14): Newton-Raphson on the
partial likelihood, no intercept, covariates standardized before iterating (pure
numerics -- the partial likelihood is invariant to this affine transform) and
back-transformed once at the end. Not generalized into `v6core`: unlike the GLM
family (gaussian/Poisson/binomial sharing one IRLS driver), no other algorithm here
shares Cox's Newton-Raphson structure, so there's nothing to generalize yet
(AGENTS.md §3.2's "if two algorithms need it" bar isn't met).

One shared row-cleaning tier (`_clean_cox_data`), used by all three phases, that
requires `time_col`, `event_col` *and* every one of `predictor_cols` and drops any
row missing one of them (AGENTS.md §3.3: "the same row set is used in every phase
of a run") -- the pattern `logistic_regression._clean_data` already uses for its own
two phases. Earlier, each phase cleaned only the columns its own computation
touched (phase 1 only `[time_col, event_col]`, phase 2 only
`[event_col, *predictor_cols]`, phase 3 only `[time_col, *predictor_cols]`), which
the legacy `coxph` also did -- so a row missing a predictor could still count toward
phase 1's event/row totals while silently vanishing from phase 2/3's sums, making
the reported standard errors too small and the coefficients subtly wrong whenever a
covariate had missing values (HANDOFF.md fix 2). Phase 3 doesn't need `event_col`'s
*value* for its own computation (risk-set membership and X are all it uses per time
point; event status is captured via `freq` from phase 1 and used centrally in
`compute_derivatives`), only for this shared row-cleaning pass.
"""

import math

import numpy as np
import pandas as pd

from v6core import inference, participation, spec, standardize, survival
from v6core.coerce import derive_binary_outcome
from v6core.envelope import AlgorithmError
from v6core.iteration import RoundOutcome


def _apply_filters_required(df: pd.DataFrame, filters: dict | None, columns: list[str]) -> pd.DataFrame:
    working = spec.apply_filters(df, filters)
    if working.empty:
        raise AlgorithmError("EMPTY_AFTER_FILTER", "node", "No rows remain after applying 'filters'")
    missing = [c for c in columns if c not in working.columns]
    if missing:
        raise AlgorithmError(
            "MISSING_COLUMN",
            "node",
            f"Column(s) {missing} not found in dataset; available columns: {list(working.columns)}",
        )
    return working


def _numeric_or_raise(series: pd.Series, column_name: str) -> pd.Series:
    try:
        return pd.to_numeric(series, errors="raise")
    except (ValueError, TypeError) as exc:
        raise AlgorithmError("NON_NUMERIC", "node", f"Column '{column_name}' must be numeric") from exc


def _numeric_columns_or_raise(df: pd.DataFrame, columns: list[str]) -> pd.DataFrame:
    try:
        return df[columns].apply(pd.to_numeric, errors="raise")
    except (ValueError, TypeError) as exc:
        raise AlgorithmError("NON_NUMERIC", "node", f"Column(s) {columns} must all be numeric") from exc


def _clean_cox_data(
    df: pd.DataFrame,
    time_col: str,
    event_col: str,
    event_representation: dict | None,
    predictor_cols: list[str],
    filters: dict | None,
) -> pd.DataFrame:
    """Require `time_col`, `event_col` and every one of `predictor_cols`, coerce
    each to numeric, and drop any row missing one of them -- shared by all three
    phases (AGENTS.md §3.3: "the same row set is used in every phase of a run"),
    the pattern `logistic_regression._clean_data` already uses for its own two
    phases (HANDOFF.md fix 2)."""
    working = _apply_filters_required(df, filters, [time_col, event_col, *predictor_cols])
    time = _numeric_or_raise(working[time_col], time_col)
    event = derive_binary_outcome(working[event_col], event_representation, event_col)
    predictors = _numeric_columns_or_raise(working, predictor_cols)
    return pd.concat([time.rename(time_col), event.rename(event_col), predictors], axis=1).dropna()


def local_event_times(
    df: pd.DataFrame,
    time_col: str,
    event_col: str,
    event_representation: dict | None,
    predictor_cols: list[str],
    filters: dict | None,
    min_rows: int,
    min_events: int,
    min_events_per_parameter: int,
) -> dict:
    """Phase 1: this node's usable row/event count, plus its unique event times and
    their frequencies (the accepted exact-event-times exception, AGENTS.md §8.1).

    `n`/`n_events` are always truthful (`central()` needs them for participation
    accounting). `times` is withheld (`None`) below `min_rows`, `min_events`, or the
    events-per-parameter floor (AGENTS.md §14's fix: the legacy check counted
    non-null outcome rows, not actual events; moved here from a pooled-total-only
    check to a per-node floor, same as every other per-node guard in this repo).
    """
    usable = _clean_cox_data(df, time_col, event_col, event_representation, predictor_cols, filters)

    n = len(usable)
    n_events = int((usable[event_col] == 1.0).sum())
    n_params = len(predictor_cols)
    events_floor = participation.min_events_per_parameter_floor(n_params, min_events_per_parameter)
    if n < min_rows or n_events < min_events or n_events < events_floor:
        return {"n": n, "n_events": n_events, "times": None}

    grouped = usable.loc[usable[event_col] == 1.0].groupby(time_col).size()
    return {
        "n": n,
        "n_events": n_events,
        "times": {"time": grouped.index.tolist(), "freq": grouped.to_numpy(dtype=int).tolist()},
    }


def local_summed_z(
    df: pd.DataFrame,
    time_col: str,
    event_col: str,
    event_representation: dict | None,
    predictor_cols: list[str],
    filters: dict | None,
) -> dict:
    """Phase 2: this node's event-case covariate sums, for the pooled standardization
    `central()` derives (AGENTS.md §14's "worth keeping" standardization). Only ever
    called for organizations that already qualified in phase 1."""
    clean = _clean_cox_data(df, time_col, event_col, event_representation, predictor_cols, filters)
    event_rows = clean.loc[clean[event_col] == 1.0, predictor_cols].to_numpy(dtype=float)
    return standardize.local_sums(event_rows)


def local_iteration_round(
    df: pd.DataFrame,
    time_col: str,
    event_col: str,
    event_representation: dict | None,
    predictor_cols: list[str],
    filters: dict | None,
    beta: list[float],
    unique_time_events: list[float],
    mean: list[float],
    std: list[float],
) -> dict:
    """Phase 3, one Newton-Raphson round: for each unique event time `t`, the
    exp-weighted risk-set size (`agg1`), covariate sum (`agg2`), and second-moment
    matrix (`agg3`), on standardized covariates -- ports the legacy
    `perform_iteration` exactly. Only ever called for organizations that already
    qualified in phase 1. `event_col`/`event_representation` are only needed to
    agree with phase 1/2 on the usable row set -- this phase's own computation
    never reads the event value itself (see the module docstring)."""
    n_times = len(unique_time_events)
    n_params = len(predictor_cols)
    clean = _clean_cox_data(df, time_col, event_col, event_representation, predictor_cols, filters)

    if clean.empty:
        zero_vec = [0.0] * n_params
        zero_mat = [[0.0] * n_params for _ in range(n_params)]
        return {
            "agg1": [0.0] * n_times,
            "agg2": [list(zero_vec) for _ in range(n_times)],
            "agg3": [[row[:] for row in zero_mat] for _ in range(n_times)],
            "at_risk_counts": [0] * n_times,
        }

    X = (clean[predictor_cols].to_numpy(dtype=float) - np.asarray(mean, dtype=float)) / np.asarray(
        std, dtype=float
    )
    times = clean[time_col].to_numpy(dtype=float)
    exp_xb = np.exp(X @ np.asarray(beta, dtype=float))

    agg1, agg2, agg3, at_risk_counts = [], [], [], []
    for t in unique_time_events:
        mask = times >= float(t)
        at_risk_counts.append(int(mask.sum()))
        if not np.any(mask):
            agg1.append(0.0)
            agg2.append([0.0] * n_params)
            agg3.append([[0.0] * n_params for _ in range(n_params)])
            continue
        Xi = X[mask]
        exp_i = exp_xb[mask]
        weighted = Xi * exp_i[:, None]
        agg1.append(float(exp_i.sum()))
        agg2.append(weighted.sum(axis=0).tolist())
        agg3.append((Xi.T @ weighted).tolist())

    return {"agg1": agg1, "agg2": agg2, "agg3": agg3, "at_risk_counts": at_risk_counts}


def pool_event_times(times_results: list[dict | None]) -> tuple[list[float], np.ndarray]:
    """Combine qualifying nodes' unique event times/frequencies into one globally
    shared, sorted grid, pooling the frequency of any time observed by more than one
    node -- `central()` calls this once per organization-set (initially, and again
    if `on_node_failure="restart_without"` drops one, AGENTS.md's "recompute on
    drop" rule): `freq` feeds every Newton-Raphson round's derivative calculation,
    not just the final diagnostics, so it must reflect exactly the surviving set."""
    totals: dict[float, int] = {}
    for times in times_results:
        if times is None:
            continue
        for t, f in zip(times["time"], times["freq"], strict=True):
            totals[t] = totals.get(t, 0) + f
    sorted_times = sorted(totals)
    freq = np.array([totals[t] for t in sorted_times], dtype=float)
    return sorted_times, freq


def pool_standardization(summed_z_results: list[dict]) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Pooled per-covariate `(mean, std)` (`v6core.standardize.combine_sums`) plus
    the standardized pooled event-case covariate sum `z_sum_std` the Newton-Raphson
    derivative needs -- `(sum - count*mean) / std`, the legacy `coxph`'s exact
    formula (algebraically, the sum of each event row's own standardized value)."""
    mean, std = standardize.combine_sums(summed_z_results)
    count_total = sum(r["n"] for r in summed_z_results)
    sum_total = np.sum([np.asarray(r["sum"], dtype=float) for r in summed_z_results], axis=0)
    z_sum_std = (sum_total - count_total * mean) / std
    return mean, std, z_sum_std


def compute_derivatives(
    summed_agg1: np.ndarray,
    summed_agg2: np.ndarray,
    summed_agg3: np.ndarray,
    freq: np.ndarray,
    z_sum_std: np.ndarray,
) -> tuple[np.ndarray, np.ndarray]:
    """The partial likelihood's first/second derivatives, ported from the legacy
    `compute_derivatives` exactly."""
    n_params = len(z_sum_std)
    tot_p1 = np.zeros(n_params)
    tot_p2 = np.zeros((n_params, n_params))
    for i, f in enumerate(freq):
        denom = float(summed_agg1[i])
        if denom <= 0.0:
            continue
        s1 = f * (summed_agg2[i] / denom)
        first_part = summed_agg3[i] / denom
        second_part = np.outer(summed_agg2[i], summed_agg2[i]) / (denom * denom)
        tot_p1 += s1
        tot_p2 += f * (first_part - second_part)

    primary_derivative = z_sum_std - tot_p1
    secondary_derivative = -tot_p2
    return primary_derivative, secondary_derivative


def aggregate_round(
    beta_old: np.ndarray,
    round_results: list[dict],
    predictor_cols: list[str],
    unique_time_events: list[float],
    freq: np.ndarray,
    z_sum_std: np.ndarray,
    risk_set_min_change: int,
    max_held_event_fraction: float | None,
) -> RoundOutcome:
    """Build one Newton-Raphson round's `RoundOutcome`: sum the qualifying nodes'
    agg1/agg2/agg3, apply the risk-set guard once centrally
    (`v6core.survival.apply_cox_risk_set_guard`, which may raise `SurvivalError` --
    propagates through `v6core.iteration.run_iteration` uncaught, like any other
    fit-level failure), then the derivative/Newton-Raphson update, pseudo-inverse
    fallback on a singular Hessian (ported from the legacy `_safe_inverse`)."""
    n_times = len(unique_time_events)
    n_params = len(predictor_cols)
    summed_agg1 = np.zeros(n_times)
    summed_agg2 = np.zeros((n_times, n_params))
    summed_agg3 = np.zeros((n_times, n_params, n_params))
    summed_at_risk = np.zeros(n_times)
    for r in round_results:
        summed_agg1 += np.asarray(r["agg1"], dtype=float)
        summed_agg2 += np.asarray(r["agg2"], dtype=float)
        summed_agg3 += np.asarray(r["agg3"], dtype=float)
        summed_at_risk += np.asarray(r["at_risk_counts"], dtype=float)

    summed_agg1, summed_agg2, summed_agg3, guard_stats = survival.apply_cox_risk_set_guard(
        summed_agg1,
        summed_agg2,
        summed_agg3,
        summed_at_risk,
        freq,
        risk_set_min_change,
        max_held_event_fraction,
    )

    primary, secondary = compute_derivatives(summed_agg1, summed_agg2, summed_agg3, freq, z_sum_std)
    try:
        delta_beta = np.linalg.solve(secondary, primary)
    except np.linalg.LinAlgError:
        delta_beta = inference.safe_inverse(secondary) @ primary

    beta_new = beta_old - delta_beta
    delta = float(np.max(np.abs(beta_new - beta_old))) if n_params else 0.0
    return RoundOutcome(
        state=beta_new,
        delta=delta,
        diagnostics={
            "summed_agg1": summed_agg1,
            "secondary_derivative": secondary,
            "guard_stats": guard_stats,
        },
    )


def _compute_log_likelihood(
    z_sum_std: np.ndarray, beta: np.ndarray, summed_agg1: np.ndarray, freq: np.ndarray
) -> float:
    linear_part = float(np.dot(z_sum_std, beta))
    risk_set_part = 0.0
    for denom, f in zip(summed_agg1, freq, strict=True):
        if denom <= 0.0:
            continue
        risk_set_part += float(f) * math.log(float(denom))
    return linear_part - risk_set_part


PERFECT_PREDICTION_WARNING_THRESHOLD = 10.0


def build_result(
    iteration_result,
    mean: np.ndarray,
    std: np.ndarray,
    z_sum_std: np.ndarray,
    freq: np.ndarray,
    predictor_cols: list[str],
    total_n: int,
    total_n_events: int,
) -> dict:
    """Combine the converged (or non-converged) fit into the final §9.3 result
    shape: log-likelihood/AIC on the standardized beta (invariant to the transform,
    so must use the standardized `z_sum_std`/`summed_agg1` that are actually
    consistent with it), then back-transform to raw covariate units
    (`beta_raw = beta_std / std`, no intercept to adjust -- Cox's one formula
    difference from every `v6core.glm` consumer here)."""
    beta_std = iteration_result.state
    summed_agg1_final = iteration_result.diagnostics["summed_agg1"]
    secondary_derivative_final = iteration_result.diagnostics["secondary_derivative"]
    guard_stats = iteration_result.diagnostics["guard_stats"]

    warnings: list[str] = []
    log_likelihood = _compute_log_likelihood(z_sum_std, beta_std, summed_agg1_final, freq)
    if math.isfinite(log_likelihood):
        aic = float(-2.0 * log_likelihood + 2.0 * len(beta_std))
    else:
        warnings.append(f"Could not compute a valid AIC (log-likelihood={log_likelihood}).")
        log_likelihood = None
        aic = None

    scale_outer = np.outer(std, std)
    information_std = -secondary_derivative_final
    fisher_std = inference.safe_inverse(information_std)
    beta_raw = beta_std / std
    fisher_raw = fisher_std / scale_outer
    information_raw = information_std * scale_outer
    se = np.sqrt(np.clip(np.diag(fisher_raw), a_min=0.0, a_max=None))

    overall_test = inference.overall_wald_test(beta_raw, information_raw, len(beta_raw))
    coefficients = inference.coefficient_table(
        beta_raw, se, predictor_cols, df_residual=None, exp_fields=True, penalized=False
    )

    if not iteration_result.converged:
        warnings.append("Newton-Raphson did not converge within 'max_iterations'; results may be unreliable.")
    cond_warning = inference.condition_number_warning(information_std)
    if cond_warning:
        warnings.append(cond_warning)
    for term, coef, std_err in zip(predictor_cols, beta_raw, se, strict=True):
        if (
            abs(coef) > PERFECT_PREDICTION_WARNING_THRESHOLD
            or not math.isfinite(coef)
            or abs(std_err) > PERFECT_PREDICTION_WARNING_THRESHOLD
            or not math.isfinite(std_err)
        ):
            warnings.append(
                f"Covariate '{term}' may perfectly predict the event (coef={coef}, SE={std_err}). "
                "Results may be unreliable."
            )

    return {
        "coefficients": coefficients,
        "fit": {
            "method": "newton_raphson",
            "n_observations": total_n,
            "n_events": total_n_events,
            "df_residual": None,
            "converged": iteration_result.converged,
            "iterations": iteration_result.iterations,
            "log_likelihood": log_likelihood,
            "aic": aic,
            "deviance": None,
            "null_deviance": None,
            "overall_test": overall_test,
            "model_specific": {"r_squared": None, "dispersion": None},
        },
        "risk_set_guard": guard_stats,
        "evaluation": None,
        "warnings": warnings,
    }
