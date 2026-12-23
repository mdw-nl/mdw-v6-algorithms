"""vantage6 shell for `cox_regression` (AGENTS.md §3.1): thin, no partial-likelihood
math here.

`central()` validates params, fans phase 1 out to learn row/event counts and each
node's unique event times, applies the `min_rows`/`min_events`/
`min_events_per_parameter`/quorum floors, fans phase 2 out for standardization sums,
pools them, then drives Newton-Raphson through `v6core.iteration.run_iteration`
(shared global `beta`, like IRLS -- not per-organization consensus state, so
`run_admm_iteration` doesn't apply here). `get_local_event_times()`/
`compute_local_summed_z()`/`compute_local_iteration_round()` are the per-node
functions; none is ever called directly (the provenance guard refuses that,
AGENTS.md §8.4) -- only as subtasks `central()` creates through
`v6core.orchestration.fan_out`.
"""

import importlib.metadata

import numpy as np
import pandas as pd
from vantage6.algorithm.client import AlgorithmClient
from vantage6.algorithm.tools.decorators import algorithm_client, data

from cox_regression import core
from cox_regression.params import CoxRegressionParams
from v6core import participation, survival
from v6core.envelope import CentralError, CentralResult, NodeError, safe_federated
from v6core.inference import InferenceError
from v6core.iteration import IterationError, IterationResult, run_iteration
from v6core.orchestration import fan_out
from v6core.params import ParamsError, parse_params
from v6core.participation import ParticipationError, min_events_per_parameter_floor
from v6core.privacy import PrivacyParamError, resolve_threshold

ALGORITHM_NAME = "cox_regression"
ALGORITHM_VERSION = "0.1.1"


def _v6core_version() -> str:
    try:
        return importlib.metadata.version("v6core")
    except importlib.metadata.PackageNotFoundError:
        return "0.0.0+unknown"


def _collect_outcomes(
    outcomes: dict, org_name_by_id: dict[int, str], warnings: list[str]
) -> tuple[dict[int, dict], dict[int, str]]:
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
                    warnings.append(
                        f"{org_name_by_id[org_id]}: {node_error.get('scope')}: {node_error.get('message')}"
                    )
    return usable_results, failed


def _pool_phase1_and_2(
    org_ids: list[int], times_by_org: dict[int, dict], summed_z_by_org: dict[int, dict]
) -> tuple[list[float], np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Recombine already-fetched phase-1/phase-2 per-organization results over
    exactly `org_ids` -- called once up front, and again if `on_node_failure=
    "restart_without"` drops an organization (AGENTS.md's "recompute on drop" rule:
    `freq` feeds every Newton-Raphson round's derivative calculation, so a stale
    value computed over the pre-drop set would be wrong for every subsequent round,
    not just the final diagnostics -- unlike `poisson_regression`'s fixed sums,
    which only need recomputing once, at the end)."""
    unique_time_events, freq = core.pool_event_times([times_by_org[org_id]["times"] for org_id in org_ids])
    mean, std, z_sum_std = core.pool_standardization([summed_z_by_org[org_id] for org_id in org_ids])
    return unique_time_events, freq, mean, std, z_sum_std


def _run_newton_raphson(
    client: AlgorithmClient,
    organizations: list[int],
    params: CoxRegressionParams,
    unique_time_events: list[float],
    freq: np.ndarray,
    mean: np.ndarray,
    std: np.ndarray,
    z_sum_std: np.ndarray,
) -> IterationResult:
    n_params = len(params.predictor_cols)
    return run_iteration(
        client,
        method="compute_local_iteration_round",
        organizations=organizations,
        initial_state=np.zeros(n_params, dtype=float),
        kwargs_fn=lambda beta: {
            "time_col": params.time_col,
            "event_col": params.event_col,
            "event_representation": params.event_representation,
            "predictor_cols": params.predictor_cols,
            "filters": params.filters,
            "beta": list(beta),
            "unique_time_events": unique_time_events,
            "mean": mean.tolist(),
            "std": std.tolist(),
        },
        aggregate_fn=lambda beta_old, round_results: core.aggregate_round(
            beta_old,
            round_results,
            params.predictor_cols,
            unique_time_events,
            freq,
            z_sum_std,
            params.risk_set_min_change,
            params.max_held_event_fraction,
        ),
        max_iterations=params.max_iterations,
        tolerance=params.tolerance,
        timeout_s=params.timeout_s,
        min_organizations=params.min_organizations,
        on_node_failure=params.on_node_failure,
        name="cox_regression_newton_raphson",
    )


@algorithm_client
def central(client: AlgorithmClient, **raw_params) -> dict:
    result = CentralResult(
        algorithm_name=ALGORITHM_NAME,
        algorithm_version=ALGORITHM_VERSION,
        v6core_version=_v6core_version(),
        params=raw_params,
    )

    try:
        params = parse_params(CoxRegressionParams, raw_params)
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
    n_params = len(params.predictor_cols)

    # ── Phase 1: local row/event counts and unique event times ──────────────────
    outcomes = fan_out(
        client,
        method="get_local_event_times",
        organizations=list(org_name_by_id),
        kwargs={
            "time_col": params.time_col,
            "event_col": params.event_col,
            "event_representation": params.event_representation,
            "predictor_cols": params.predictor_cols,
            "filters": params.filters,
            "min_rows": min_rows,
            "min_events": min_events,
            "min_events_per_parameter": min_events_per_parameter,
        },
        timeout_s=params.timeout_s,
        name="cox_regression_event_times",
        description="Compute local row/event counts and unique event times",
    )
    times_by_org, failed = _collect_outcomes(outcomes, org_name_by_id, result.warnings)

    row_counts = {org_id: r.get("n") for org_id, r in times_by_org.items()}
    event_counts = {org_id: r.get("n_events") for org_id, r in times_by_org.items()}
    qualifying_ids, below_rows = participation.apply_min_floor(row_counts, min_rows, reason="BELOW_MIN_ROWS")
    remaining_events = {org_id: event_counts[org_id] for org_id in qualifying_ids}
    qualifying_ids, below_events = participation.apply_min_floor(
        remaining_events, min_events, reason="BELOW_MIN_EVENTS"
    )
    remaining_events = {org_id: event_counts[org_id] for org_id in qualifying_ids}
    epp_floor = min_events_per_parameter_floor(n_params, min_events_per_parameter)
    qualifying_ids, below_epp = participation.apply_min_floor(
        remaining_events, epp_floor, reason="BELOW_MIN_EVENTS_PER_PARAMETER"
    )
    for below in (below_rows, below_events, below_epp):
        failed.update({org_id: reason for org_id, reason in below.items() if org_id not in failed})

    def _set_participation(included_ids: set[int]) -> None:
        result.participation = [
            participation.Participant(
                organization=org_name_by_id[org_id],
                status="included" if org_id in included_ids else "failed",
                reason=failed.get(org_id),
            ).to_dict()
            for org_id in org_name_by_id
        ]

    _set_participation(set(qualifying_ids))

    try:
        participation.check_quorum(len(qualifying_ids), params.min_organizations)
    except ParticipationError as exc:
        result.status = "error"
        result.errors = [exc.to_central_error()]
        return result.to_dict()

    # ── Phase 2: local event-case covariate sums ─────────────────────────────────
    outcomes = fan_out(
        client,
        method="compute_local_summed_z",
        organizations=qualifying_ids,
        kwargs={
            "time_col": params.time_col,
            "event_col": params.event_col,
            "event_representation": params.event_representation,
            "predictor_cols": params.predictor_cols,
            "filters": params.filters,
        },
        timeout_s=params.timeout_s,
        name="cox_regression_summed_z",
        description="Compute local event-case covariate sums",
    )
    summed_z_by_org, phase2_failed = _collect_outcomes(outcomes, org_name_by_id, result.warnings)
    if phase2_failed:
        failed.update(phase2_failed)
        qualifying_ids = [org_id for org_id in qualifying_ids if org_id not in phase2_failed]
        _set_participation(set(qualifying_ids))
        try:
            participation.check_quorum(len(qualifying_ids), params.min_organizations)
        except ParticipationError as exc:
            result.status = "error"
            result.errors = [exc.to_central_error()]
            return result.to_dict()

    unique_time_events, freq, mean, std, z_sum_std = _pool_phase1_and_2(
        qualifying_ids, times_by_org, summed_z_by_org
    )

    # ── Phase 3: Newton-Raphson iterations ───────────────────────────────────────
    try:
        iteration_result = _run_newton_raphson(
            client, qualifying_ids, params, unique_time_events, freq, mean, std, z_sum_std
        )
    except (IterationError, survival.SurvivalError) as exc:
        result.status = "error"
        result.errors = [exc.to_central_error()]
        return result.to_dict()

    # 'restart_without' may have dropped organizations mid-iteration (AGENTS.md
    # §7.3) -- `freq`/`mean`/`std`/`z_sum_std` are pooled-across-orgs quantities
    # baked into every round's shared kwargs (unlike IRLS's per-round sums, which
    # don't depend on any such pooled total until the final diagnostics step), so a
    # drop requires a full redo over the surviving set, not just a final recompute.
    if iteration_result.dropped:
        failed.update(iteration_result.dropped)
        survivors = iteration_result.organizations
        _set_participation(set(survivors))
        unique_time_events, freq, mean, std, z_sum_std = _pool_phase1_and_2(
            survivors, times_by_org, summed_z_by_org
        )
        try:
            iteration_result = _run_newton_raphson(
                client, survivors, params, unique_time_events, freq, mean, std, z_sum_std
            )
        except (IterationError, survival.SurvivalError) as exc:
            result.status = "error"
            result.errors = [exc.to_central_error()]
            return result.to_dict()
        if iteration_result.dropped:
            failed.update(iteration_result.dropped)
            _set_participation(set(iteration_result.organizations))

    total_n = sum(times_by_org[org_id]["n"] for org_id in iteration_result.organizations)
    total_n_events = sum(times_by_org[org_id]["n_events"] for org_id in iteration_result.organizations)

    try:
        fit = core.build_result(
            iteration_result, mean, std, z_sum_std, freq, params.predictor_cols, total_n, total_n_events
        )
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
def get_local_event_times(
    client: AlgorithmClient,
    df: pd.DataFrame,
    time_col: str,
    event_col: str,
    event_representation: dict | None,
    predictor_cols: list[str],
    filters: dict | None,
    min_rows: int,
    min_events: int,
    min_events_per_parameter: int,
) -> tuple[dict, list[NodeError]]:
    return (
        core.local_event_times(
            df,
            time_col,
            event_col,
            event_representation,
            predictor_cols,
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
def compute_local_summed_z(
    client: AlgorithmClient,
    df: pd.DataFrame,
    time_col: str,
    event_col: str,
    event_representation: dict | None,
    predictor_cols: list[str],
    filters: dict | None,
) -> tuple[dict, list[NodeError]]:
    return core.local_summed_z(df, time_col, event_col, event_representation, predictor_cols, filters), []


@data(1)
@algorithm_client
@safe_federated()
def compute_local_iteration_round(
    client: AlgorithmClient,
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
) -> tuple[dict, list[NodeError]]:
    return (
        core.local_iteration_round(
            df,
            time_col,
            event_col,
            event_representation,
            predictor_cols,
            filters,
            beta,
            unique_time_events,
            mean,
            std,
        ),
        [],
    )
