"""Pure survival math for `kaplan_meier` (AGENTS.md §3.1): no vantage6 imports.

Two node-side phases, no `v6core.iteration` loop needed (there's no convergence,
just two fixed fan-out rounds): phase 1 (`local_time_range`) learns each node's
usable row/event count and local maximum time, so `entrypoints.py` can size the
shared time grid; phase 2 (`local_event_counts`) reports each node's at-risk/event
counts over that shared grid. `build_curve` is the central aggregation glue: sum
phase 2's counts, apply the risk-set guard once, then the product-limit estimator --
all three from `v6core.survival`.
"""

import pandas as pd

from v6core import spec, survival
from v6core.coerce import derive_binary_outcome
from v6core.envelope import AlgorithmError


def _clean_time_event(
    df: pd.DataFrame,
    time_col: str,
    event_col: str,
    event_representation: dict | None,
    filters: dict | None,
) -> pd.DataFrame:
    """Apply filters, require both columns, coerce `time_col` to numeric, derive
    `event_col` to 0/1 (via `event_representation` if given), and drop unusable rows.

    Shared by both phases so the usable row set is identical in each (AGENTS.md
    §3.3: "the same row set is used in every phase of a run").
    """
    working = spec.apply_filters(df, filters)
    if working.empty:
        raise AlgorithmError("EMPTY_AFTER_FILTER", "node", "No rows remain after applying 'filters'")

    missing = [c for c in (time_col, event_col) if c not in working.columns]
    if missing:
        raise AlgorithmError(
            "MISSING_COLUMN",
            "node",
            f"Column(s) {missing} not found in dataset; available columns: {list(working.columns)}",
        )
    try:
        time = pd.to_numeric(working[time_col], errors="raise")
    except (ValueError, TypeError) as exc:
        raise AlgorithmError("NON_NUMERIC", "node", f"Column '{time_col}' must be numeric ({exc})") from exc

    event = derive_binary_outcome(working[event_col], event_representation, event_col)
    clean = pd.concat([time.rename(time_col), event.rename(event_col)], axis=1).dropna()
    return clean


def local_time_range(
    df: pd.DataFrame,
    time_col: str,
    event_col: str,
    event_representation: dict | None,
    filters: dict | None,
    min_rows: int,
    min_events: int,
    time_resolution: int,
) -> dict:
    """Phase 1: this node's usable row/event count, plus its local maximum time.

    `n`/`n_events` are always truthful (`central()` needs them for participation
    accounting, AGENTS.md §8.1). `max_time` is withheld (`None`) below `min_rows` or
    `min_events` -- it would otherwise shape the shared time grid even for a node
    that doesn't qualify to contribute anything else. Otherwise it's rounded up to
    `time_resolution` (`v6core.survival.cap_to_resolution`) *before* it ever leaves
    this node: the exact value is a single-patient maximum follow-up time (AGENTS.md
    §8.1), traceable even though it only crosses the wire to the aggregator and
    never reaches the final output -- AGENTS.md §14's "exact per-node maximum time"
    fix has to happen here, not just by excluding it from the final result/logs.
    """
    clean = _clean_time_event(df, time_col, event_col, event_representation, filters)
    n = len(clean)
    n_events = int(clean[event_col].sum())
    if n < min_rows or n_events < min_events:
        return {"n": n, "n_events": n_events, "max_time": None}
    capped_max_time = survival.cap_to_resolution(float(clean[time_col].max()), time_resolution)
    return {"n": n, "n_events": n_events, "max_time": capped_max_time}


def local_event_counts(
    df: pd.DataFrame,
    time_col: str,
    event_col: str,
    event_representation: dict | None,
    filters: dict | None,
    time_steps: list[int],
) -> dict:
    """Phase 2: this node's at-risk/event counts over the shared `time_steps` grid.

    Participation was already decided in phase 1 (only qualifying organizations
    ever receive this call) -- always computes real counts.
    """
    clean = _clean_time_event(df, time_col, event_col, event_representation, filters)
    time = clean[time_col].to_numpy(dtype=float)
    event = clean[event_col].to_numpy(dtype=float)
    return survival.local_risk_event_counts(time, event, time_steps)


def build_curve(
    local_counts: list[dict],
    time_steps: list[int],
    risk_set_min_change: int,
    max_held_event_fraction: float | None,
) -> tuple[list[dict], dict]:
    """Combine qualifying nodes' phase-2 counts into the final curve.

    Raises `v6core.survival.SurvivalError` if the risk-set guard holds more than
    `max_held_event_fraction` of events -- propagates to `entrypoints.py` uncaught,
    same as any other central-level fit failure.
    """
    pooled = survival.aggregate_risk_event_counts(local_counts)
    n_risk, n_events, guard_stats = survival.apply_risk_set_guard(
        pooled["n_risk"], pooled["n_events"], risk_set_min_change, max_held_event_fraction
    )
    curve = survival.kaplan_meier_curve(time_steps, n_risk, n_events)
    return curve, guard_stats
