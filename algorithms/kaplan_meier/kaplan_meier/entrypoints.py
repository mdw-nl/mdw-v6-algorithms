"""vantage6 shell for `kaplan_meier` (AGENTS.md §3.1): thin, no survival math here.

`central()` validates params, fans phase 1 out to every node to learn row/event
counts and local maxima, applies the `min_rows`/`min_events`/quorum floors, sizes
the shared time grid, fans phase 2 out to the qualifying nodes, and combines their
counts into the final curve. `get_time_range()`/`compute_risk_event_counts()` are
the per-node functions; neither is ever called directly (the provenance guard
refuses that, AGENTS.md §8.4) -- only as subtasks `central()` creates through
`v6core.orchestration.fan_out`.
"""

import importlib.metadata

import pandas as pd
from vantage6.algorithm.client import AlgorithmClient
from vantage6.algorithm.tools.decorators import algorithm_client, data

from kaplan_meier import core
from kaplan_meier.params import KaplanMeierParams
from v6core import participation, survival
from v6core.envelope import CentralError, CentralResult, NodeError, safe_federated
from v6core.orchestration import fan_out
from v6core.params import ParamsError, parse_params
from v6core.participation import ParticipationError
from v6core.privacy import PrivacyParamError, resolve_threshold

ALGORITHM_NAME = "kaplan_meier"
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


@algorithm_client
def central(client: AlgorithmClient, **raw_params) -> dict:
    result = CentralResult(
        algorithm_name=ALGORITHM_NAME,
        algorithm_version=ALGORITHM_VERSION,
        v6core_version=_v6core_version(),
        params=raw_params,
    )

    try:
        params = parse_params(KaplanMeierParams, raw_params)
    except ParamsError as exc:
        result.status = "error"
        result.errors = [CentralError("INVALID_PARAM", "node", m) for m in exc.messages]
        return result.to_dict()

    try:
        min_rows, rows_below_default = resolve_threshold("min_rows", params.min_rows)
        min_events, events_below_default = resolve_threshold("min_events", params.min_events)
        time_resolution, resolution_below_default = resolve_threshold(
            "time_resolution", params.time_resolution
        )
    except PrivacyParamError as exc:
        result.status = "error"
        result.errors = [CentralError("INVALID_PARAM", "node", str(exc))]
        return result.to_dict()

    result.privacy = {
        "thresholds": {
            "min_rows": min_rows,
            "min_events": min_events,
            "time_resolution": time_resolution,
        },
        "below_default": [
            name
            for name, below in (
                ("min_rows", rows_below_default),
                ("min_events", events_below_default),
                ("time_resolution", resolution_below_default),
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

    # ── Phase 1: local row/event counts and maximum time ────────────────────────
    outcomes = fan_out(
        client,
        method="get_time_range",
        organizations=list(org_name_by_id),
        kwargs={
            "time_col": params.time_col,
            "event_col": params.event_col,
            "event_representation": params.event_representation,
            "filters": params.filters,
            "min_rows": min_rows,
            "min_events": min_events,
            "time_resolution": time_resolution,
        },
        timeout_s=params.timeout_s,
        name="kaplan_meier_time_range",
        description="Compute local row/event counts and maximum survival time",
    )
    usable_results, failed = _collect_outcomes(outcomes, org_name_by_id, result.warnings)

    row_counts = {org_id: r.get("n") for org_id, r in usable_results.items()}
    event_counts = {org_id: r.get("n_events") for org_id, r in usable_results.items()}
    qualifying_ids, below_rows = participation.apply_min_floor(row_counts, min_rows, reason="BELOW_MIN_ROWS")
    remaining_events = {org_id: event_counts[org_id] for org_id in qualifying_ids}
    qualifying_ids, below_events = participation.apply_min_floor(
        remaining_events, min_events, reason="BELOW_MIN_EVENTS"
    )
    failed.update({org_id: reason for org_id, reason in below_rows.items() if org_id not in failed})
    failed.update({org_id: reason for org_id, reason in below_events.items() if org_id not in failed})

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

    global_max_time = max(usable_results[org_id]["max_time"] for org_id in qualifying_ids)
    time_steps = survival.build_time_grid(global_max_time, time_resolution)

    # ── Phase 2: local at-risk/event counts over the shared time grid ───────────
    outcomes = fan_out(
        client,
        method="compute_risk_event_counts",
        organizations=qualifying_ids,
        kwargs={
            "time_col": params.time_col,
            "event_col": params.event_col,
            "event_representation": params.event_representation,
            "filters": params.filters,
            "time_steps": time_steps,
        },
        timeout_s=params.timeout_s,
        name="kaplan_meier_event_counts",
        description="Compute at-risk/event counts at each time step",
    )
    count_results, phase2_failed = _collect_outcomes(outcomes, org_name_by_id, result.warnings)

    final_qualifying_ids = [org_id for org_id in qualifying_ids if org_id in count_results]
    if phase2_failed:
        failed.update(phase2_failed)
        _set_participation(set(final_qualifying_ids))

    try:
        participation.check_quorum(len(final_qualifying_ids), params.min_organizations)
    except ParticipationError as exc:
        result.status = "error"
        result.errors = [exc.to_central_error()]
        return result.to_dict()

    try:
        curve, guard_stats = core.build_curve(
            [count_results[org_id] for org_id in final_qualifying_ids],
            time_steps,
            params.risk_set_min_change,
            params.max_held_event_fraction,
        )
    except survival.SurvivalError as exc:
        result.status = "error"
        result.errors = [exc.to_central_error()]
        return result.to_dict()

    result.result = {
        "time_col": params.time_col,
        "event_col": params.event_col,
        "time_resolution": time_resolution,
        "n_patients": sum(usable_results[org_id]["n"] for org_id in final_qualifying_ids),
        "n_events": sum(point["n_events"] for point in curve),
        "risk_set_guard": guard_stats,
        "curve": curve,
    }
    result.status = "partial" if result.warnings or len(final_qualifying_ids) < len(org_name_by_id) else "ok"
    return result.to_dict()


@data(1)
@algorithm_client
@safe_federated()
def get_time_range(
    client: AlgorithmClient,
    df: pd.DataFrame,
    time_col: str,
    event_col: str,
    event_representation: dict | None,
    filters: dict | None,
    min_rows: int,
    min_events: int,
    time_resolution: int,
) -> tuple[dict, list[NodeError]]:
    return (
        core.local_time_range(
            df, time_col, event_col, event_representation, filters, min_rows, min_events, time_resolution
        ),
        [],
    )


@data(1)
@algorithm_client
@safe_federated()
def compute_risk_event_counts(
    client: AlgorithmClient,
    df: pd.DataFrame,
    time_col: str,
    event_col: str,
    event_representation: dict | None,
    filters: dict | None,
    time_steps: list[int],
) -> tuple[dict, list[NodeError]]:
    return core.local_event_counts(df, time_col, event_col, event_representation, filters, time_steps), []
