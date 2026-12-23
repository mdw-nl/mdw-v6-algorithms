"""vantage6 shell for `linear_regression` (AGENTS.md §3.1): thin, no OLS math here.

`central()` validates params, fans the request out to every node, applies the
`min_rows`/`min_rows_per_parameter`/quorum floors, and solves. `compute_local_sums()`
is the per-node function; it's never called directly (the provenance guard refuses
that, AGENTS.md §8.4) -- only as a subtask `central()` creates through
`v6core.orchestration.fan_out`.
"""

import importlib.metadata

import pandas as pd
from vantage6.algorithm.client import AlgorithmClient
from vantage6.algorithm.tools.decorators import algorithm_client, data

from linear_regression import core
from linear_regression.params import LinearRegressionParams
from v6core import participation
from v6core.envelope import CentralError, CentralResult, NodeError, safe_federated
from v6core.inference import InferenceError
from v6core.orchestration import fan_out
from v6core.params import ParamsError, parse_params
from v6core.participation import ParticipationError, min_rows_per_parameter_floor
from v6core.privacy import PrivacyParamError, resolve_threshold

ALGORITHM_NAME = "linear_regression"
ALGORITHM_VERSION = "0.1.1"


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
        params = parse_params(LinearRegressionParams, raw_params)
    except ParamsError as exc:
        result.status = "error"
        result.errors = [CentralError("INVALID_PARAM", "node", m) for m in exc.messages]
        return result.to_dict()

    try:
        min_rows, rows_below_default = resolve_threshold("min_rows", params.min_rows)
        min_rows_per_parameter, rpp_below_default = resolve_threshold(
            "min_rows_per_parameter", params.min_rows_per_parameter
        )
    except PrivacyParamError as exc:
        result.status = "error"
        result.errors = [CentralError("INVALID_PARAM", "node", str(exc))]
        return result.to_dict()

    result.privacy = {
        "thresholds": {"min_rows": min_rows, "min_rows_per_parameter": min_rows_per_parameter},
        "below_default": [
            name
            for name, below in (
                ("min_rows", rows_below_default),
                ("min_rows_per_parameter", rpp_below_default),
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

    outcomes = fan_out(
        client,
        method="compute_local_sums",
        organizations=list(org_name_by_id),
        kwargs={
            "predictor_cols": params.predictor_cols,
            "outcome_col": params.outcome_col,
            "filters": params.filters,
            "min_rows": min_rows,
            "min_rows_per_parameter": min_rows_per_parameter,
        },
        timeout_s=params.timeout_s,
        name="linear_regression_local_sums",
        description="Compute local design-matrix sums for federated OLS",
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

    # Two floors, applied in sequence so the participation reason names the one that
    # actually excluded an organization (AGENTS.md §8.1: node-side sums are already
    # zeroed below either floor -- this is reporting which one, not re-enforcing it).
    row_counts = {org_id: r.get("n") for org_id, r in usable_results.items()}
    qualifying_ids, below_rows = participation.apply_min_floor(row_counts, min_rows, reason="BELOW_MIN_ROWS")
    remaining_counts = {org_id: row_counts[org_id] for org_id in qualifying_ids}
    qualifying_ids, below_per_param = participation.apply_min_floor(
        remaining_counts,
        min_rows_per_parameter_floor(n_params, min_rows_per_parameter),
        reason="BELOW_MIN_ROWS_PER_PARAMETER",
    )
    failed.update({org_id: reason for org_id, reason in below_rows.items() if org_id not in failed})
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

    try:
        fit = core.aggregate_fit([usable_results[org_id] for org_id in qualifying_ids], params.predictor_cols)
    except InferenceError as exc:
        result.status = "error"
        result.errors = [exc.to_central_error()]
        return result.to_dict()

    result.warnings.extend(fit.pop("warnings"))
    result.result = fit
    result.status = "partial" if result.warnings or len(qualifying_ids) < len(org_name_by_id) else "ok"
    return result.to_dict()


@data(1)
@algorithm_client
@safe_federated()
def compute_local_sums(
    client: AlgorithmClient,
    df: pd.DataFrame,
    predictor_cols: list[str],
    outcome_col: str,
    filters: dict | None,
    min_rows: int,
    min_rows_per_parameter: int,
) -> tuple[dict, list[NodeError]]:
    return core.local_sums(df, predictor_cols, outcome_col, filters, min_rows, min_rows_per_parameter), []
