"""vantage6 shell for `logistic_regression` (AGENTS.md §3.1): thin, no fit math here.

`central()` validates params, fans phase 1 out to every node, applies the
`min_rows`/`min_events`/`min_events_per_parameter`/quorum floors, then drives either
the IRLS loop (`params.l1_penalty == 0`, `v6core.iteration.run_iteration`) or the ADMM
loop (`params.l1_penalty > 0`, `v6core.iteration.run_admm_iteration`) -- the user never
chooses which; `fit.method` in the result reports which one ran.
`compute_local_row_stats()`/`compute_local_glm_round()`/`compute_local_admm_round()`
are the per-node functions; none is ever called directly (the provenance guard
refuses that, AGENTS.md §8.4) -- only as subtasks `run_iteration`/`run_admm_iteration`/
`fan_out` create.
"""

import importlib.metadata

import numpy as np
import pandas as pd
from vantage6.algorithm.client import AlgorithmClient
from vantage6.algorithm.tools.decorators import algorithm_client, data

from logistic_regression import core
from logistic_regression.params import LogisticRegressionParams
from v6core import glm, participation, standardize
from v6core.envelope import CentralError, CentralResult, NodeError, safe_federated
from v6core.inference import InferenceError
from v6core.iteration import IterationError, IterationResult, run_admm_iteration, run_iteration
from v6core.orchestration import fan_out
from v6core.params import ParamsError, parse_params
from v6core.participation import ParticipationError, min_events_per_parameter_floor
from v6core.privacy import PrivacyParamError, resolve_threshold

ALGORITHM_NAME = "logistic_regression"
ALGORITHM_VERSION = "0.2.1"


def _v6core_version() -> str:
    try:
        return importlib.metadata.version("v6core")
    except importlib.metadata.PackageNotFoundError:
        return "0.0.0+unknown"


@algorithm_client
def central(client: AlgorithmClient, **raw_params) -> dict:
    result = CentralResult(
        algorithm_name=ALGORITHM_NAME,
        algorithm_version=ALGORITHM_VERSION,
        v6core_version=_v6core_version(),
        params=raw_params,
    )

    try:
        params = parse_params(LogisticRegressionParams, raw_params)
    except ParamsError as exc:
        result.status = "error"
        result.errors = [CentralError("INVALID_PARAM", "node", m) for m in exc.messages]
        return result.to_dict()

    try:
        min_rows, rows_below_default = resolve_threshold("min_rows", params.min_rows)
        min_events, events_below_default = resolve_threshold("min_events", params.min_events)
        min_events_per_parameter, epp_below_default = resolve_threshold(
            "min_events_per_parameter", params.min_events_per_parameter
        )
    except PrivacyParamError as exc:
        result.status = "error"
        result.errors = [CentralError("INVALID_PARAM", "node", str(exc))]
        return result.to_dict()

    result.privacy = {
        "thresholds": {
            "min_rows": min_rows,
            "min_events": min_events,
            "min_events_per_parameter": min_events_per_parameter,
        },
        "below_default": [
            name
            for name, below in (
                ("min_rows", rows_below_default),
                ("min_events", events_below_default),
                ("min_events_per_parameter", epp_below_default),
            )
            if below
        ],
    }

    try:
        orgs = participation.select_organizations(client.organization.list(), params.organizations)
    except ParticipationError as exc:
        result.status = "error"
        result.errors = [exc.to_central_error()]
        return result.to_dict()

    org_name_by_id = {org["id"]: org["name"] for org in orgs}
    n_params = len(params.predictor_cols) + 1

    # ── Phase 1: local row/event stats + fixed sums (+ ADMM's standardization sums,
    # computed unconditionally -- see core.local_row_stats) ──────────────────────────
    outcomes = fan_out(
        client,
        method="compute_local_row_stats",
        organizations=list(org_name_by_id),
        kwargs={
            "predictor_cols": params.predictor_cols,
            "outcome_col": params.outcome_col,
            "outcome_representation": params.outcome_representation,
            "filters": params.filters,
            "min_rows": min_rows,
            "min_events": min_events,
            "min_events_per_parameter": min_events_per_parameter,
        },
        timeout_s=params.timeout_s,
        name="logistic_regression_row_stats",
        description="Compute local row/event counts and fixed sums for federated logistic regression",
    )

    usable_results: dict[int, dict] = {}
    failed: dict[int, str] = {}
    for org_id, outcome in outcomes.items():
        if outcome.status == "timeout":
            failed[org_id] = "TIMEOUT"
        elif outcome.status == "error":
            failed[org_id] = "NODE_FAILED"
        else:
            envelope = outcome.envelope or {}
            if envelope.get("status") == "error":
                node_errors = envelope.get("errors") or [{}]
                failed[org_id] = node_errors[0].get("code", "NODE_FAILED")
            else:
                usable_results[org_id] = envelope.get("result", {})
                for node_error in envelope.get("errors") or []:
                    org_name = org_name_by_id[org_id]
                    result.warnings.append(
                        f"{org_name}: {node_error.get('scope')}: {node_error.get('message')}"
                    )

    row_counts = {org_id: r.get("n") for org_id, r in usable_results.items()}
    qualifying_ids, below_rows = participation.apply_min_floor(row_counts, min_rows, reason="BELOW_MIN_ROWS")

    event_counts = {org_id: usable_results[org_id].get("n_events") for org_id in qualifying_ids}
    qualifying_ids, below_events = participation.apply_min_floor(
        event_counts, min_events, reason="BELOW_MIN_EVENTS"
    )

    remaining_event_counts = {org_id: event_counts[org_id] for org_id in qualifying_ids}
    qualifying_ids, below_per_param = participation.apply_min_floor(
        remaining_event_counts,
        min_events_per_parameter_floor(n_params, min_events_per_parameter),
        reason="BELOW_MIN_EVENTS_PER_PARAMETER",
    )
    failed.update({org_id: reason for org_id, reason in below_rows.items() if org_id not in failed})
    failed.update({org_id: reason for org_id, reason in below_events.items() if org_id not in failed})
    failed.update({org_id: reason for org_id, reason in below_per_param.items() if org_id not in failed})

    result.participation = [
        participation.Participant(
            organization=org_name_by_id[org_id],
            status="included" if org_id in qualifying_ids else "failed",
            reason=failed.get(org_id),
        ).to_dict()
        for org_id in org_name_by_id
    ]

    try:
        participation.check_quorum(len(qualifying_ids), params.min_organizations)
    except ParticipationError as exc:
        result.status = "error"
        result.errors = [exc.to_central_error()]
        return result.to_dict()

    if params.l1_penalty == 0:
        _run_irls(client, result, params, qualifying_ids, usable_results, org_name_by_id, failed, n_params)
    else:
        _run_admm(client, result, params, qualifying_ids, usable_results, org_name_by_id, failed, n_params)
    return result.to_dict()


def _run_irls(
    client: AlgorithmClient,
    result: CentralResult,
    params: LogisticRegressionParams,
    qualifying_ids: list[int],
    usable_results: dict[int, dict],
    org_name_by_id: dict[int, str],
    failed: dict[int, str],
    n_params: int,
) -> None:
    """`l1_penalty == 0`: the unpenalized path, driven by `v6core.iteration.run_iteration`."""
    fixed_sums_total = glm.sum_binomial_fixed_sums(
        [usable_results[org_id]["fixed_sums"] for org_id in qualifying_ids]
    )
    initial_logit, _, _ = glm.binomial_null_model(fixed_sums_total)
    beta0 = np.zeros(n_params, dtype=float)
    beta0[0] = initial_logit

    try:
        iteration_result = run_iteration(
            client,
            method="compute_local_glm_round",
            organizations=qualifying_ids,
            initial_state=beta0,
            kwargs_fn=lambda beta: {
                "predictor_cols": params.predictor_cols,
                "outcome_col": params.outcome_col,
                "outcome_representation": params.outcome_representation,
                "beta": list(beta),
                "filters": params.filters,
            },
            aggregate_fn=lambda beta_old, round_results: core.aggregate_round(
                beta_old, round_results, n_params
            ),
            max_iterations=params.max_iterations,
            tolerance=params.tolerance,
            timeout_s=params.timeout_s,
            min_organizations=params.min_organizations,
            on_node_failure=params.on_node_failure,
            name="logistic_regression_irls",
        )
    except (IterationError, InferenceError) as exc:
        result.status = "error"
        result.errors = [exc.to_central_error()]
        return

    # 'restart_without' may have dropped organizations mid-iteration (AGENTS.md §7.3)
    # -- reflect that in participation instead of leaving phase 1's "included" stale,
    # and recompute the fixed sums over the surviving set so the null-model deviance
    # (and everything derived from it: the LR test, AIC, n_events) is comparable to the
    # fitted deviance, which `aggregate_round` already narrowed to the surviving
    # organizations (poisson_regression's entrypoints.py has the same fix, applied
    # after being caught in review there -- applied here from the start).
    if iteration_result.dropped:
        failed.update(iteration_result.dropped)
        final_included = set(iteration_result.organizations)
        result.participation = [
            participation.Participant(
                organization=org_name_by_id[org_id],
                status="included" if org_id in final_included else "failed",
                reason=failed.get(org_id),
            ).to_dict()
            for org_id in org_name_by_id
        ]
        fixed_sums_total = glm.sum_binomial_fixed_sums(
            [usable_results[org_id]["fixed_sums"] for org_id in iteration_result.organizations]
        )

    try:
        fit = core.build_result(iteration_result, fixed_sums_total, params.predictor_cols, method="irls")
    except InferenceError as exc:
        result.status = "error"
        result.errors = [exc.to_central_error()]
        return

    result.warnings.extend(fit.pop("warnings"))
    result.result = fit
    result.status = (
        "partial" if result.warnings or len(iteration_result.organizations) < len(org_name_by_id) else "ok"
    )


def _run_admm(
    client: AlgorithmClient,
    result: CentralResult,
    params: LogisticRegressionParams,
    qualifying_ids: list[int],
    usable_results: dict[int, dict],
    org_name_by_id: dict[int, str],
    failed: dict[int, str],
    n_params: int,
) -> None:
    """`l1_penalty > 0`: the ADMM path, absorbing the legacy `admm_logistic_regression`
    (AGENTS.md §3.4), driven by `v6core.iteration.run_admm_iteration`."""
    standardize_sums_by_org = {
        org_id: usable_results[org_id]["standardize_sums"] for org_id in qualifying_ids
    }

    fixed_sums_total = glm.sum_binomial_fixed_sums(
        [usable_results[org_id]["fixed_sums"] for org_id in qualifying_ids]
    )
    initial_logit, _, _ = glm.binomial_null_model(fixed_sums_total)
    z0 = np.zeros(n_params, dtype=float)
    z0[0] = initial_logit
    initial_per_org_state = {org_id: {"x": z0.copy(), "u": np.zeros(n_params)} for org_id in qualifying_ids}

    def kwargs_fn(global_state: np.ndarray, per_org_state: dict[int, dict]) -> dict[int, dict]:
        # Recomputed from the *live* org set every round (`per_org_state`'s keys) --
        # a 'restart_without' drop then automatically re-standardizes over the
        # survivors, the same "recompute on drop" rule phase-1 pooled totals need
        # elsewhere, without a separate hook (AGENTS.md §7.3).
        live_ids = list(per_org_state)
        mean, std = standardize.combine_sums([standardize_sums_by_org[org_id] for org_id in live_ids])
        n_total = sum(standardize_sums_by_org[org_id]["n"] for org_id in live_ids)
        return {
            org_id: {
                "predictor_cols": params.predictor_cols,
                "outcome_col": params.outcome_col,
                "outcome_representation": params.outcome_representation,
                "z": list(global_state),
                "u": list(per_org_state[org_id]["u"]),
                "x_prev": list(per_org_state[org_id]["x"]),
                "rho": params.admm_rho,
                "n_total": n_total,
                "mean": mean.tolist(),
                "std": std.tolist(),
                "filters": params.filters,
            }
            for org_id in live_ids
        }

    try:
        admm_result = run_admm_iteration(
            client,
            method="compute_local_admm_round",
            organizations=qualifying_ids,
            initial_global_state=z0,
            initial_per_org_state=initial_per_org_state,
            kwargs_fn=kwargs_fn,
            aggregate_fn=lambda gs, pos, rr: core.aggregate_admm_round(
                gs,
                pos,
                rr,
                admm_rho=params.admm_rho,
                admm_relaxation=params.admm_relaxation,
                l1_penalty=params.l1_penalty,
                admm_abs_tol=params.admm_abs_tol,
                admm_rel_tol=params.admm_rel_tol,
            ),
            max_iterations=params.admm_max_iterations,
            timeout_s=params.timeout_s,
            min_organizations=params.min_organizations,
            on_node_failure=params.on_node_failure,
            name="logistic_regression_admm",
        )
    except (IterationError, InferenceError) as exc:
        result.status = "error"
        result.errors = [exc.to_central_error()]
        return

    if admm_result.dropped:
        failed.update(admm_result.dropped)
        final_included = set(admm_result.organizations)
        result.participation = [
            participation.Participant(
                organization=org_name_by_id[org_id],
                status="included" if org_id in final_included else "failed",
                reason=failed.get(org_id),
            ).to_dict()
            for org_id in org_name_by_id
        ]

    final_mean, final_std = standardize.combine_sums(
        [standardize_sums_by_org[org_id] for org_id in admm_result.organizations]
    )
    beta_raw = standardize.unstandardize_coefficients(admm_result.global_state, final_mean, final_std)
    fixed_sums_total = glm.sum_binomial_fixed_sums(
        [usable_results[org_id]["fixed_sums"] for org_id in admm_result.organizations]
    )

    # One evaluation pass on the raw covariate scale (AGENTS.md §7.3: "evaluate once,
    # after convergence") -- reuses the exact same per-node federated function the
    # IRLS path calls every round. An organization that fails only this last call
    # (having survived every real ADMM round) doesn't invalidate the converged
    # coefficients -- it's excluded from the reported fit statistics with a warning,
    # not from participation (it did contribute to fitting the model).
    eval_outcomes = fan_out(
        client,
        method="compute_local_glm_round",
        organizations=admm_result.organizations,
        kwargs={
            "predictor_cols": params.predictor_cols,
            "outcome_col": params.outcome_col,
            "outcome_representation": params.outcome_representation,
            "beta": beta_raw.tolist(),
            "filters": params.filters,
        },
        timeout_s=params.timeout_s,
        name="logistic_regression_admm_final_eval",
        description="Evaluate the converged ADMM fit on the raw covariate scale",
    )
    eval_round_results = []
    eval_failed_org_ids = []
    for org_id in admm_result.organizations:
        outcome = eval_outcomes[org_id]
        envelope = outcome.envelope or {}
        if outcome.status != "ok" or envelope.get("status") == "error":
            eval_failed_org_ids.append(org_id)
            continue
        eval_round_results.append(envelope.get("result", {}))
    if eval_failed_org_ids:
        names = sorted(org_name_by_id[org_id] for org_id in eval_failed_org_ids)
        result.warnings.append(
            f"Organization(s) {names} failed the post-convergence evaluation pass; excluded from "
            "the reported fit statistics (n_observations, deviance, ...). The converged coefficients "
            "themselves still reflect every organization that participated in fitting."
        )

    try:
        diagnostics = core.evaluate_round_sums(eval_round_results, n_params)
        fake_iteration_result = IterationResult(
            state=beta_raw,
            converged=admm_result.converged,
            iterations=admm_result.iterations,
            organizations=admm_result.organizations,
            dropped=admm_result.dropped,
            diagnostics=diagnostics,
        )
        fit = core.build_result(
            fake_iteration_result, fixed_sums_total, params.predictor_cols, method="admm", penalized=True
        )
    except InferenceError as exc:
        result.status = "error"
        result.errors = [exc.to_central_error()]
        return

    result.warnings.extend(fit.pop("warnings"))
    result.result = fit
    result.status = (
        "partial" if result.warnings or len(admm_result.organizations) < len(org_name_by_id) else "ok"
    )


@data(1)
@algorithm_client
@safe_federated()
def compute_local_row_stats(
    client: AlgorithmClient,
    df: pd.DataFrame,
    predictor_cols: list[str],
    outcome_col: str,
    outcome_representation: dict | None,
    filters: dict | None,
    min_rows: int,
    min_events: int,
    min_events_per_parameter: int,
) -> tuple[dict, list[NodeError]]:
    return (
        core.local_row_stats(
            df,
            predictor_cols,
            outcome_col,
            outcome_representation,
            filters,
            min_rows,
            min_events,
            min_events_per_parameter,
        ),
        [],
    )


@data(1)
@algorithm_client
@safe_federated()
def compute_local_glm_round(
    client: AlgorithmClient,
    df: pd.DataFrame,
    predictor_cols: list[str],
    outcome_col: str,
    outcome_representation: dict | None,
    beta: list[float],
    filters: dict | None,
) -> tuple[dict, list[NodeError]]:
    return core.local_glm_round(df, predictor_cols, outcome_col, outcome_representation, beta, filters), []


@data(1)
@algorithm_client
@safe_federated()
def compute_local_admm_round(
    client: AlgorithmClient,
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
) -> tuple[dict, list[NodeError]]:
    return (
        core.local_admm_round(
            df,
            predictor_cols,
            outcome_col,
            outcome_representation,
            z,
            u,
            x_prev,
            rho,
            n_total,
            mean,
            std,
            filters,
        ),
        [],
    )
