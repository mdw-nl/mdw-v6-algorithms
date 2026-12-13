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

import numpy as np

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


# ── ADMM: consensus optimization (AGENTS.md §3.2/§7.3, `logistic_regression`'s
# `l1_penalty > 0` path) ──────────────────────────────────────────────────────────────
#
# `run_iteration` doesn't fit ADMM's round shape: every organization needs *different*
# kwargs each round (its own dual variable `u_i` and warm-start `x_i`, not the single
# shared `kwargs` `fan_out` sends identically to everyone), the state is richer (a
# global consensus `z` plus one local state per organization, not one shared vector),
# and the convergence test is Boyd's two-threshold primal/dual residual check, not one
# delta compared against one tolerance. `fan_out`'s `per_org_kwargs` already supports
# per-organization kwargs; `run_iteration` just never needed it before. The functions
# below (`soft_threshold`/`admm_z_update`/`admm_dual_update`/`admm_residuals`) are the
# generic consensus-ADMM-with-L1 math (Boyd, Parikh & Chu et al. 2011, §8.3) -- they
# don't know what the local loss is, only the per-organization `x_i`, the shared `z`,
# and the dual variables. The per-family local solve (e.g. binomial deviance +
# quadratic penalty) lives in `v6core.glm` instead, same split as IRLS's
# family-specific `fit_poisson_round`/`fit_binomial_round` next to this family-agnostic
# driver.

ADMM_L1_SKIP_INDEX = 0  # the intercept is never penalized (same convention as legacy ADMM and Cox).


def soft_threshold(a: np.ndarray, threshold: float) -> np.ndarray:
    """The L1 proximal operator: `sign(a) * max(|a| - threshold, 0)`, elementwise."""
    return np.sign(a) * np.clip(np.abs(a) - threshold, a_min=0.0, a_max=None)


def admm_z_update(
    x_hat_mean: np.ndarray, u_mean: np.ndarray, rho: float, l1_penalty: float, n_orgs: int
) -> np.ndarray:
    """The closed-form global Z-update: `z = argmin_z [l1_penalty * ||z_{1:}||_1 +
    (n_orgs*rho/2) * ||z - (x_hat_mean + u_mean)||^2]`, intercept excluded from the
    penalty.

    This decomposes elementwise into one 1-D soft-threshold proximal step per
    non-intercept coordinate (threshold `l1_penalty / (n_orgs * rho)`) and a direct
    assignment for the intercept -- the exact minimizer, not an iterative
    approximation of it. The legacy ADMM called `scipy.optimize.minimize` (BFGS) for
    this same subproblem; the closed form is both cheaper and exact, and doesn't
    change the estimand (it's the same convex problem's unique solution either way).
    """
    a = x_hat_mean + u_mean
    z = np.empty_like(a)
    z[ADMM_L1_SKIP_INDEX] = a[ADMM_L1_SKIP_INDEX]
    threshold = l1_penalty / (n_orgs * rho)
    mask = np.ones_like(a, dtype=bool)
    mask[ADMM_L1_SKIP_INDEX] = False
    z[mask] = soft_threshold(a[mask], threshold)
    return z


def admm_dual_update(u_i: np.ndarray, x_hat_i: np.ndarray, z_new: np.ndarray) -> np.ndarray:
    """One organization's scaled-dual-variable update: `u_i + (x_hat_i - z_new)`."""
    return u_i + (x_hat_i - z_new)


def admm_residuals(
    x_by_org: dict[int, np.ndarray],
    z_new: np.ndarray,
    z_old: np.ndarray,
    u_by_org: dict[int, np.ndarray],
    rho: float,
    abs_tol: float,
    rel_tol: float,
) -> tuple[float, float, float, float]:
    """Boyd's primal/dual residuals and their stopping tolerances (Boyd et al. 2011,
    §3.3), used to decide `AdmmRoundOutcome.converged`: `r_norm < eps_pri and s_norm <
    eps_dual`. Ports the legacy ADMM's `_check_convergence` formula unchanged."""
    x_mat = np.column_stack(list(x_by_org.values()))
    u_mat = np.column_stack(list(u_by_org.values()))
    n_features, n_orgs = x_mat.shape
    z_mat = np.tile(z_new.reshape(-1, 1), (1, n_orgs))
    z_old_mat = np.tile(z_old.reshape(-1, 1), (1, n_orgs))

    r_norm = float(np.linalg.norm(x_mat - z_mat, ord="fro"))
    s_norm = float(np.linalg.norm(rho * (z_mat - z_old_mat), ord="fro"))

    eps_pri = math.sqrt(n_orgs * n_features) * abs_tol + rel_tol * max(
        float(np.linalg.norm(x_mat, "fro")), float(np.linalg.norm(z_mat, "fro"))
    )
    eps_dual = math.sqrt(n_orgs * n_features) * abs_tol + rel_tol * float(np.linalg.norm(rho * u_mat, "fro"))
    return r_norm, s_norm, eps_pri, eps_dual


@dataclass(frozen=True, slots=True)
class AdmmRoundOutcome:
    """What one ADMM round's aggregation produced.

    Unlike IRLS's single `delta` compared against one `tolerance`, ADMM's convergence
    test needs both the new global state and every organization's new local state to
    evaluate (Boyd's two-threshold primal/dual residual check) -- so `aggregate_fn`
    decides `converged` directly and reports it, rather than returning a scalar this
    driver compares against a tolerance it doesn't have.
    """

    global_state: Any
    per_org_state: dict[int, Any]
    converged: bool
    diagnostics: dict = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class AdmmIterationResult:
    global_state: Any
    per_org_state: dict[int, Any]
    converged: bool
    iterations: int
    organizations: list[int]
    dropped: dict[int, str]
    diagnostics: dict


def run_admm_iteration(
    client: AnyAlgorithmClient,
    *,
    method: str,
    organizations: list[int],
    initial_global_state: Any,
    initial_per_org_state: dict[int, Any],
    kwargs_fn: Callable[[Any, dict[int, Any]], dict[int, dict]],
    aggregate_fn: Callable[[Any, dict[int, Any], dict[int, dict]], AdmmRoundOutcome],
    max_iterations: int,
    timeout_s: float,
    min_organizations: int = 1,
    on_node_failure: str = "abort",
    name: str = "admm_round",
) -> AdmmIterationResult:
    """Drive ADMM's round-trip loop: fan out one round with per-organization kwargs,
    aggregate, check convergence, repeat.

    `kwargs_fn(global_state, per_org_state)` builds this round's `{org_id: kwargs}` --
    it sees the *current* set of organizations (`per_org_state`'s keys), so anything
    derived from "every currently-participating organization" (e.g. a pooled
    standardization mean/std) is naturally recomputed over the survivors after a
    `restart_without` drop, the same way phase-1 pooled totals must be (AGENTS.md's
    "recompute on drop" rule) -- without this driver needing a separate hook for it.

    Raises `IterationError`:
    - `NUMERICAL_FAILURE` if `aggregate_fn`'s new `global_state` is non-finite.
    - `NODE_FAILED` (or the node's own error code) if an organization fails mid-round
      and `on_node_failure="abort"`.
    - `QUORUM_NOT_MET` if `on_node_failure="restart_without"` drops organizations below
      `min_organizations`.

    Never raises for ordinary non-convergence: `max_iterations` reached without
    `aggregate_fn` reporting `converged=True` returns normally with `converged=False`.

    On a `restart_without` drop, both `global_state` and every surviving organization's
    local state restart from `initial_global_state`/`initial_per_org_state` -- same
    reasoning as `run_iteration`: continuing from the current state would mix a
    trajectory fit on one set of organizations with rounds fit on another. This is
    more expensive for ADMM (tens-to-hundreds of rounds) than IRLS (~5-10), but is
    spec-mandated (AGENTS.md §7.3) regardless of the cost.
    """
    if on_node_failure not in ON_NODE_FAILURE_POLICIES:
        raise ValueError(f"'on_node_failure' must be one of {sorted(ON_NODE_FAILURE_POLICIES)}")

    orgs = list(organizations)
    dropped: dict[int, str] = {}

    while True:
        global_state = initial_global_state
        per_org_state = {org_id: initial_per_org_state[org_id] for org_id in orgs}
        converged = False
        diagnostics: dict = {}
        iteration = 0
        restart = False

        for iteration in range(1, max_iterations + 1):
            per_org_kwargs = kwargs_fn(global_state, per_org_state)
            outcomes = fan_out(
                client,
                method=method,
                organizations=orgs,
                per_org_kwargs=per_org_kwargs,
                timeout_s=timeout_s,
                name=f"{name}_round_{iteration}",
                description=f"{name}, iteration {iteration}",
            )

            failed_this_round: dict[int, str] = {}
            round_results: dict[int, dict] = {}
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
                        round_results[org_id] = envelope.get("result", {})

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

            round_outcome = aggregate_fn(global_state, per_org_state, round_results)
            state_arr = np.asarray(round_outcome.global_state, dtype=float)
            if not np.all(np.isfinite(state_arr)):
                raise IterationError(
                    "NUMERICAL_FAILURE",
                    "ADMM produced a NaN/Inf consensus state. This usually means extreme "
                    "predictor scales, 'admm_rho' too small, or a near-perfect fit; consider "
                    "rescaling predictors or increasing 'admm_rho'.",
                )

            global_state = round_outcome.global_state
            per_org_state = round_outcome.per_org_state
            diagnostics = round_outcome.diagnostics
            if round_outcome.converged:
                converged = True
                break

        if not restart:
            return AdmmIterationResult(
                global_state=global_state,
                per_org_state=per_org_state,
                converged=converged,
                iterations=iteration,
                organizations=orgs,
                dropped=dropped,
                diagnostics=diagnostics,
            )
        # 'restart_without' dropped an organization: restart from the initial states
        # with the smaller `orgs` set -- see this function's docstring.
