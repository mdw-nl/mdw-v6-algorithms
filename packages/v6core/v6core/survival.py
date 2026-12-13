"""Shared survival-analysis building blocks (AGENTS.md §3.4): time binning, the
risk-set merge guard, and the Kaplan-Meier product-limit estimator. Pure, no
vantage6 imports (§3.1) -- `kaplan_meier` is the first consumer; `cox_regression`
is expected to share the risk-set-guard shape later, not this module's binning
(Cox uses exact event times, not a fixed grid).

Event derivation itself isn't here: `v6core.coerce.derive_binary_outcome` already
covers it (every binary-outcome algorithm, including this one, shares it).
"""

import numpy as np

from v6core.envelope import CentralError


class SurvivalError(Exception):
    """A central-level survival-analysis failure (e.g. the risk-set guard held too
    many events). Raised by `apply_risk_set_guard`, never by a node-side function."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message

    def to_central_error(self) -> CentralError:
        return CentralError(self.code, "node", self.message)


def cap_to_resolution(value: float, resolution: int) -> int:
    """Round `value` up to the next multiple of `resolution`.

    A node's exact maximum follow-up time is a single-patient value (AGENTS.md
    §8.1) and must never cross the wire unbinned, even internally (to the
    aggregator, before any final-output filtering) -- rounding it up to the same
    resolution the final curve is binned to means `build_time_grid`'s output is
    unaffected (the ceiling always lands in the same final bin the raw max would
    have), while no exact value is ever transmitted.
    """
    return -(-int(value) // resolution) * resolution


def build_time_grid(max_time: float, resolution: int) -> list[int]:
    """A uniform time grid from 0 to `max_time`, inclusive, in steps of `resolution`.

    Matches the legacy `kaplan_meier`'s `range(0, int(global_max) + step_days,
    step_days)`: the grid always extends one step past `max_time` so the last
    observed time falls inside the final bin rather than exactly on its edge.
    """
    return list(range(0, int(max_time) + resolution, resolution))


def local_risk_event_counts(time: np.ndarray, event: np.ndarray, time_steps: list[int]) -> dict:
    """One node's at-risk/event counts at each step of the shared `time_steps` grid.

    `n_risk[i]` counts rows still at risk at `time_steps[i]` (`time >=
    time_steps[i]`); `n_events[i]` counts events in the half-open interval
    `[time_steps[i], time_steps[i+1])`. The last step has no explicit upper bound in
    `time_steps`, so it's given one implicitly (`time_steps[i] + step_size`, the
    grid's own step size) -- same convention as the legacy `compute_events`.
    """
    n_steps = len(time_steps)
    step_size = time_steps[1] - time_steps[0] if n_steps > 1 else (time_steps[0] if n_steps else 0)

    n_risk = []
    n_events = []
    for i, t in enumerate(time_steps):
        t_next = time_steps[i + 1] if i + 1 < n_steps else t + step_size
        n_risk.append(int((time >= t).sum()))
        n_events.append(int(((time >= t) & (time < t_next) & (event == 1)).sum()))
    return {"n_risk": n_risk, "n_events": n_events}


def aggregate_risk_event_counts(local_counts: list[dict]) -> dict:
    """Elementwise sum of qualifying nodes' `n_risk`/`n_events` arrays over the
    shared grid -- every node reports on the same `time_steps`, so this is a plain
    sum, not an approximation (AGENTS.md §3.1/§10.1: federated must equal pooled)."""
    n_steps = len(local_counts[0]["n_risk"]) if local_counts else 0
    n_risk = np.zeros(n_steps, dtype=int)
    n_events = np.zeros(n_steps, dtype=int)
    for counts in local_counts:
        n_risk += np.asarray(counts["n_risk"], dtype=int)
        n_events += np.asarray(counts["n_events"], dtype=int)
    return {"n_risk": n_risk, "n_events": n_events}


def apply_risk_set_guard(
    n_risk: np.ndarray,
    n_events: np.ndarray,
    min_change: int,
    max_held_event_fraction: float | None,
) -> tuple[np.ndarray, np.ndarray, dict]:
    """Hold a step's `n_risk` at the last released value whenever fewer than
    `min_change` individuals left the risk set since that release, instead of
    releasing a fresh (thin) one -- two consecutive released risk sets differing by
    one individual reveals whether that one person, at a specific node, in a narrow
    time window, had an event or was censored (AGENTS.md §8.1's "two releases that
    differ by one patient"). A held step's `n_events` is never dropped: it's carried
    forward and folded into whichever later step finally releases, so
    `n_events.sum()` is identical before and after.

    Runs once, centrally, on the pooled arrays (not per node) -- see the repo's
    kaplan_meier implementation notes for why a correct per-node version would need
    each node to independently re-time its own small-delta events onto a grid every
    node must otherwise share identically for sums to stay valid; the per-node
    `min_rows`/`min_events` floor (applied before this ever runs) is the per-node
    half of this protection.

    Raises `SurvivalError` if `max_held_event_fraction` is given and the fraction of
    events folded into a held step exceeds it, instead of silently returning a
    curve with degraded time resolution.

    Returns `(n_risk, n_events, guard_stats)` where `guard_stats` is
    `{"steps_held": int, "held_event_fraction": float}`.
    """
    n_steps = len(n_risk)
    held_mask = np.zeros(n_steps, dtype=bool)
    out_risk = np.array(n_risk, dtype=int, copy=True)
    out_events = np.array(n_events, dtype=int, copy=True)

    if min_change > 1 and n_steps > 0:
        last_released = out_risk[0]
        pending_events = 0
        for i in range(1, n_steps):
            departed = last_released - out_risk[i]
            if departed < min_change:
                held_mask[i] = True
                out_risk[i] = last_released
                pending_events += out_events[i]
                out_events[i] = 0
            else:
                last_released = out_risk[i]
                out_events[i] += pending_events
                pending_events = 0
        if pending_events:
            out_events[-1] += pending_events

    original_total = int(n_events.sum())
    held_event_fraction = (
        float(np.asarray(n_events)[held_mask].sum()) / original_total if original_total > 0 else 0.0
    )
    if (
        max_held_event_fraction is not None
        and held_mask.any()
        and held_event_fraction > max_held_event_fraction
    ):
        raise SurvivalError(
            "MAX_HELD_EVENT_FRACTION_EXCEEDED",
            f"{held_event_fraction:.1%} of events were folded into a coarser time step by the "
            f"'risk_set_min_change' guard, exceeding 'max_held_event_fraction'="
            f"{max_held_event_fraction:.1%}. Lower 'risk_set_min_change' or raise "
            "'max_held_event_fraction' to proceed.",
        )

    return (
        out_risk,
        out_events,
        {"steps_held": int(held_mask.sum()), "held_event_fraction": held_event_fraction},
    )


def kaplan_meier_curve(time_steps: list[int], n_risk: np.ndarray, n_events: np.ndarray) -> list[dict]:
    """The product-limit survival curve with Greenwood's-formula standard errors and
    normal-approximation 95% CIs (clamped to `[0, 1]`), over `n_risk`/`n_events`
    already combined (and, typically, risk-set-guarded) centrally.

    `survival[0] = 1.0` by definition; `survival[i] = survival[i-1] * (1 -
    n_events[i-1] / n_risk[i-1])` otherwise (no rounding, AGENTS.md §9.2 -- the
    runner formats numbers for display, algorithms don't).
    """
    n_steps = len(time_steps)
    survival = np.ones(n_steps)
    for i in range(1, n_steps):
        n, d = n_risk[i - 1], n_events[i - 1]
        survival[i] = survival[i - 1] * (1 - d / n) if n > 0 else survival[i - 1]

    greenwood = np.zeros(n_steps)
    cumsum = 0.0
    for i in range(1, n_steps):
        n, d = n_risk[i - 1], n_events[i - 1]
        if n > d > 0:
            cumsum += d / (n * (n - d))
        greenwood[i] = cumsum

    se = survival * np.sqrt(greenwood)
    ci_lower = np.maximum(survival - 1.96 * se, 0.0)
    ci_upper = np.minimum(survival + 1.96 * se, 1.0)

    return [
        {
            "time": int(time_steps[i]),
            "n_risk": int(n_risk[i]),
            "n_events": int(n_events[i]),
            "survival": float(survival[i]),
            "se": float(se[i]),
            "ci_lower": float(ci_lower[i]),
            "ci_upper": float(ci_upper[i]),
        }
        for i in range(n_steps)
    ]
