"""Shared driver for iterative fits (IRLS/Newton/ADMM) (AGENTS.md §3.2/§7.3).

Handles the convergence loop itself -- `max_iterations`, `tolerance`, NaN/Inf
detection, non-convergence reporting, and what happens when an organization that
already qualified in phase 1 fails mid-iteration -- so each iterative algorithm
(Poisson now; logistic/ADMM later) only supplies the per-round math (how to build this
round's kwargs from the current state, and how to aggregate a round's results into a
new state), not the loop around it.

Participation is decided once, before this driver ever runs (AGENTS.md §7.3: "later
rounds only go to the organizations that qualified") -- `run_iteration` takes the
already-qualified `organizations` as a starting point; it only ever *removes*
organizations from that set (under `on_node_failure="restart_without"`), never adds
one.
"""

import math
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from v6core._typing import AnyAlgorithmClient
from v6core.envelope import CentralError
from v6core.orchestration import fan_out

ON_NODE_FAILURE_POLICIES = frozenset({"abort", "restart_without"})


class IterationError(Exception):
    """The iteration cannot proceed (AGENTS.md §7.1's central-side codes)."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message

    def to_central_error(self, scope: str = "node") -> CentralError:
        return CentralError(self.code, scope, self.message)


@dataclass(frozen=True, slots=True)
class RoundOutcome:
    """What one round's aggregation produced.

    `state` is opaque to this driver (e.g. the current beta vector) -- only
    `aggregate_fn` and `kwargs_fn` need to understand its shape. `delta` is whatever
    convergence metric the algorithm uses (legacy IRLS: `max(|beta_new - beta_old|)`),
    checked against `tolerance` and against NaN/Inf. `diagnostics` is this round's
    extra output (e.g. deviance) -- the driver keeps only the *final* round's
    diagnostics (AGENTS.md §7.3: "central() only keeps the final round's values once
    IRLS has converged"), never accumulates them.
    """

    state: Any
    delta: float
    diagnostics: dict = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class IterationResult:
    state: Any
    converged: bool
    iterations: int
    organizations: list[int]
    dropped: dict[int, str]
    diagnostics: dict


def run_iteration(
    client: AnyAlgorithmClient,
    *,
    method: str,
    organizations: list[int],
    initial_state: Any,
    kwargs_fn: Callable[[Any], dict],
    aggregate_fn: Callable[[Any, list[dict]], RoundOutcome],
    max_iterations: int,
    tolerance: float,
    timeout_s: float,
    min_organizations: int = 1,
    on_node_failure: str = "abort",
    name: str = "iteration_round",
) -> IterationResult:
    """Drive the round-trip loop: fan out one round, aggregate, check convergence, repeat.

    Raises `IterationError`:
    - `NUMERICAL_FAILURE` if a round's `delta` is NaN/Inf.
    - `NODE_FAILED` (or the node's own error code) if an organization fails mid-round
      and `on_node_failure="abort"` -- stopping rather than silently changing the
      estimand by continuing without it (AGENTS.md §7.3).
    - `QUORUM_NOT_MET` if `on_node_failure="restart_without"` drops organizations
      below `min_organizations`.

    Never raises for ordinary non-convergence: `max_iterations` reached without
    `delta <= tolerance` returns normally with `converged=False` -- the caller reports
    that as a warning, not a failure (AGENTS.md §7.3).

    `aggregate_fn` may itself raise (e.g. `v6core.inference.InferenceError` for a
    rank-deficient round) -- this driver doesn't catch it; it propagates to the caller
    exactly like any other fit-level failure.
    """
    if on_node_failure not in ON_NODE_FAILURE_POLICIES:
        raise ValueError(f"'on_node_failure' must be one of {sorted(ON_NODE_FAILURE_POLICIES)}")

    orgs = list(organizations)
    dropped: dict[int, str] = {}

    while True:
        state = initial_state
        converged = False
        diagnostics: dict = {}
        iteration = 0
        restart = False

        for iteration in range(1, max_iterations + 1):
            outcomes = fan_out(
                client,
                method=method,
                organizations=orgs,
                kwargs=kwargs_fn(state),
                timeout_s=timeout_s,
                name=f"{name}_round_{iteration}",
                description=f"{name}, iteration {iteration}",
            )

            failed_this_round: dict[int, str] = {}
            round_results: list[dict] = []
            for org_id in orgs:
                outcome = outcomes[org_id]
                if outcome.status == "timeout":
                    failed_this_round[org_id] = "TIMEOUT"
                elif outcome.status == "error":
                    failed_this_round[org_id] = "NODE_FAILED"
                else:
                    envelope = outcome.envelope or {}
                    if envelope.get("status") == "error":
                        node_errors = envelope.get("errors") or [{}]
                        failed_this_round[org_id] = node_errors[0].get("code", "NODE_FAILED")
                    else:
                        round_results.append(envelope.get("result", {}))

            if failed_this_round:
                if on_node_failure == "abort":
                    raise IterationError(
                        "NODE_FAILED",
                        f"Organization(s) {sorted(failed_this_round)} failed during iteration "
                        f"{iteration}; aborting rather than silently changing the estimand "
                        "('on_node_failure'=\"abort\").",
                    )
                dropped.update(failed_this_round)
                orgs = [o for o in orgs if o not in failed_this_round]
                if len(orgs) < min_organizations:
                    raise IterationError(
                        "QUORUM_NOT_MET",
                        f"Only {len(orgs)} organization(s) remain after dropping failed "
                        f"organization(s) {sorted(failed_this_round)} mid-iteration, but "
                        f"'min_organizations' requires at least {min_organizations}.",
                    )
                restart = True
                break

            round_outcome = aggregate_fn(state, round_results)
            if math.isnan(round_outcome.delta) or math.isinf(round_outcome.delta):
                raise IterationError(
                    "NUMERICAL_FAILURE",
                    "The iteration produced a NaN/Inf update. This usually means extreme "
                    "predictor scales or a near-perfect fit; consider rescaling predictors.",
                )

            state = round_outcome.state
            diagnostics = round_outcome.diagnostics
            if round_outcome.delta <= tolerance:
                converged = True
                break

        if not restart:
            return IterationResult(
                state=state,
                converged=converged,
                iterations=iteration,
                organizations=orgs,
                dropped=dropped,
                diagnostics=diagnostics,
            )
        # 'restart_without' dropped an organization: restart from `initial_state`
        # with the smaller `orgs` set -- continuing from the current `state` would mix
        # a trajectory fit on one set of organizations with rounds fit on another.
