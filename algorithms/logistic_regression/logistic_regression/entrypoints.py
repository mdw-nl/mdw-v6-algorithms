"""vantage6 shell for `logistic_regression` (AGENTS.md §3.1): thin, no IRLS math here.

`central()` validates params, fans phase 1 out to every node, applies the
`min_rows`/`min_events`/`min_events_per_parameter`/quorum floors, then drives the IRLS
loop through `v6core.iteration.run_iteration`. `compute_local_row_stats()`/
`compute_local_glm_round()` are the per-node functions; neither is ever called directly
(the provenance guard refuses that, AGENTS.md §8.4) -- only as subtasks
`run_iteration`/`fan_out` create.

Increment 1 only (AGENTS.md §3.4): the `l1_penalty == 0` (IRLS) path.
"""

import importlib.metadata

import numpy as np
import pandas as pd
from vantage6.algorithm.client import AlgorithmClient
from vantage6.algorithm.tools.decorators import algorithm_client, data

from logistic_regression import core
from logistic_regression.params import LogisticRegressionParams
from v6core import glm, participation
from v6core.envelope import CentralError, CentralResult, NodeError, safe_federated
from v6core.inference import InferenceError
from v6core.iteration import IterationError, run_iteration
from v6core.orchestration import fan_out
from v6core.params import ParamsError, parse_params
from v6core.participation import ParticipationError, min_events_per_parameter_floor
from v6core.privacy import PrivacyParamError, resolve_threshold

ALGORITHM_NAME = "logistic_regression"
ALGORITHM_VERSION = "0.1.0"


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

    # ── Phase 1: local row/event stats + fixed sums ──────────────────────────────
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

    fixed_sums_total = glm.sum_binomial_fixed_sums(
        [usable_results[org_id]["fixed_sums"] for org_id in qualifying_ids]
    )
    initial_logit, _, _ = glm.binomial_null_model(fixed_sums_total)
    beta0 = np.zeros(n_params, dtype=float)
    beta0[0] = initial_logit

    # ── Phase 2: IRLS iterations ──────────────────────────────────────────────────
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
        return result.to_dict()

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
        fit = core.build_result(iteration_result, fixed_sums_total, params.predictor_cols)
    except InferenceError as exc:
        result.status = "error"
        result.errors = [exc.to_central_error()]
        return result.to_dict()

    result.warnings.extend(fit.pop("warnings"))
    result.result = fit
    result.status = (
        "partial" if result.warnings or len(iteration_result.organizations) < len(org_name_by_id) else "ok"
    )
    return result.to_dict()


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
