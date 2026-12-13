import numpy as np
import pytest

from v6core.iteration import (
    AdmmRoundOutcome,
    IterationError,
    RoundOutcome,
    admm_dual_update,
    admm_residuals,
    admm_z_update,
    run_admm_iteration,
    run_iteration,
    soft_threshold,
)


class _FakeTaskClient:
    def __init__(self):
        self._next_id = 1
        self.created: list[dict] = []

    def create(self, input_: dict, organizations: list[int], name: str = "subtask", description=None) -> dict:
        task_id = self._next_id
        self._next_id += 1
        self.created.append({"input_": input_, "organizations": list(organizations), "id": task_id})
        return {"id": task_id}

    def get(self, task_id: int) -> dict:
        raise AssertionError("not used in these tests")


class _FakeRunClient:
    def __init__(self, runs_by_task: dict[int, list[dict]]):
        self._runs_by_task = runs_by_task

    def from_task(self, task_id: int) -> list[dict]:
        return self._runs_by_task.get(task_id, [])


class _FakeResultClient:
    def __init__(self, envelopes_by_task: dict[int, list]):
        self._envelopes_by_task = envelopes_by_task

    def from_task(self, task_id: int) -> list:
        return self._envelopes_by_task.get(task_id, [])


class _FakeClient:
    def __init__(self, runs_by_task: dict, envelopes_by_task: dict):
        self.task = _FakeTaskClient()
        self.run = _FakeRunClient(runs_by_task)
        self.result = _FakeResultClient(envelopes_by_task)
        self.organization_id = 0


def _run(org_id: int, status: str = "completed") -> dict:
    return {"organization": {"id": org_id}, "status": status, "results": {"id": org_id}}


def _envelope(org_id: int) -> dict:
    return {"status": "ok", "organization_id": org_id, "result": {}}


def test_converges_before_max_iterations():
    client = _FakeClient(
        runs_by_task={1: [_run(1), _run(2)], 2: [_run(1), _run(2)]},
        envelopes_by_task={1: [_envelope(1), _envelope(2)], 2: [_envelope(1), _envelope(2)]},
    )
    deltas = iter([10.0, 0.0])

    def aggregate_fn(state, round_results):
        return RoundOutcome(state=state + 1, delta=next(deltas))

    result = run_iteration(
        client,
        method="m",
        organizations=[1, 2],
        initial_state=0,
        kwargs_fn=lambda state: {"state": state},
        aggregate_fn=aggregate_fn,
        max_iterations=5,
        tolerance=1e-6,
        timeout_s=5,
    )

    assert result.converged is True
    assert result.iterations == 2
    assert result.state == 2
    assert result.organizations == [1, 2]
    assert result.dropped == {}


def test_reaches_max_iterations_without_converging():
    runs_by_task = {i: [_run(1)] for i in range(1, 4)}
    envelopes_by_task = {i: [_envelope(1)] for i in range(1, 4)}
    client = _FakeClient(runs_by_task, envelopes_by_task)

    result = run_iteration(
        client,
        method="m",
        organizations=[1],
        initial_state=0,
        kwargs_fn=lambda state: {},
        aggregate_fn=lambda state, round_results: RoundOutcome(state=state, delta=10.0),
        max_iterations=3,
        tolerance=1e-6,
        timeout_s=5,
    )

    assert result.converged is False
    assert result.iterations == 3


def test_nan_delta_raises_numerical_failure():
    client = _FakeClient({1: [_run(1)]}, {1: [_envelope(1)]})

    with pytest.raises(IterationError) as exc_info:
        run_iteration(
            client,
            method="m",
            organizations=[1],
            initial_state=0,
            kwargs_fn=lambda state: {},
            aggregate_fn=lambda state, round_results: RoundOutcome(state=state, delta=float("nan")),
            max_iterations=5,
            tolerance=1e-6,
            timeout_s=5,
        )
    assert exc_info.value.code == "NUMERICAL_FAILURE"


def test_abort_on_node_failure_raises():
    client = _FakeClient(
        runs_by_task={1: [_run(1, "completed"), _run(2, "crashed")]},
        envelopes_by_task={1: [_envelope(1)]},  # org 2 crashed: no envelope at all
    )

    def aggregate_fn(state, round_results):
        raise AssertionError("aggregate_fn must not be called when a node fails")

    with pytest.raises(IterationError) as exc_info:
        run_iteration(
            client,
            method="m",
            organizations=[1, 2],
            initial_state=0,
            kwargs_fn=lambda state: {},
            aggregate_fn=aggregate_fn,
            max_iterations=5,
            tolerance=1e-6,
            timeout_s=5,
            on_node_failure="abort",
        )
    assert exc_info.value.code == "NODE_FAILED"


def test_restart_without_drops_failed_org_and_retries():
    client = _FakeClient(
        runs_by_task={1: [_run(1, "completed"), _run(2, "crashed")], 2: [_run(1, "completed")]},
        envelopes_by_task={1: [_envelope(1)], 2: [_envelope(1)]},
    )

    result = run_iteration(
        client,
        method="m",
        organizations=[1, 2],
        initial_state=0,
        kwargs_fn=lambda state: {},
        aggregate_fn=lambda state, round_results: RoundOutcome(state=state + 1, delta=0.0),
        max_iterations=5,
        tolerance=1e-6,
        timeout_s=5,
        on_node_failure="restart_without",
    )

    assert result.converged is True
    assert result.organizations == [1]
    assert result.dropped == {2: "NODE_FAILED"}


def test_restart_without_below_quorum_raises():
    client = _FakeClient(runs_by_task={1: [_run(1, "crashed")]}, envelopes_by_task={1: []})

    def aggregate_fn(state, round_results):
        raise AssertionError("aggregate_fn must not be called -- the only org crashed")

    with pytest.raises(IterationError) as exc_info:
        run_iteration(
            client,
            method="m",
            organizations=[1],
            initial_state=0,
            kwargs_fn=lambda state: {},
            aggregate_fn=aggregate_fn,
            max_iterations=5,
            tolerance=1e-6,
            timeout_s=5,
            on_node_failure="restart_without",
            min_organizations=1,
        )
    assert exc_info.value.code == "QUORUM_NOT_MET"


def test_invalid_on_node_failure_raises_value_error():
    client = _FakeClient({}, {})
    with pytest.raises(ValueError):
        run_iteration(
            client,
            method="m",
            organizations=[1],
            initial_state=0,
            kwargs_fn=lambda state: {},
            aggregate_fn=lambda state, round_results: RoundOutcome(state=state, delta=0.0),
            max_iterations=1,
            tolerance=1e-6,
            timeout_s=5,
            on_node_failure="bogus",
        )


class TestAdmmConsensusMath:
    def test_soft_threshold_shrinks_and_zeroes_small_values(self):
        a = np.array([5.0, -5.0, 0.5, -0.5, 0.0])
        result = soft_threshold(a, threshold=1.0)
        assert result == pytest.approx([4.0, -4.0, 0.0, 0.0, 0.0])

    def test_admm_z_update_leaves_intercept_unpenalized(self):
        x_hat_mean = np.array([10.0, 10.0])
        u_mean = np.array([0.0, 0.0])
        z = admm_z_update(x_hat_mean, u_mean, rho=1.0, l1_penalty=5.0, n_orgs=1)
        assert z[0] == pytest.approx(10.0)  # intercept: no shrinkage
        assert z[1] == pytest.approx(5.0)  # non-intercept: shrunk by threshold=5/1=5

    def test_admm_z_update_large_penalty_zeroes_non_intercept_terms(self):
        x_hat_mean = np.array([10.0, 0.3])
        u_mean = np.array([0.0, 0.0])
        z = admm_z_update(x_hat_mean, u_mean, rho=1.0, l1_penalty=100.0, n_orgs=1)
        assert z[1] == 0.0

    def test_admm_dual_update_matches_manual_computation(self):
        u_i = np.array([1.0, 2.0])
        x_hat_i = np.array([3.0, 3.0])
        z_new = np.array([2.0, 2.0])
        assert admm_dual_update(u_i, x_hat_i, z_new) == pytest.approx([2.0, 3.0])

    def test_admm_residuals_zero_when_every_org_matches_z(self):
        z_new = np.array([1.0, 1.0])
        z_old = np.array([1.0, 1.0])
        x_by_org = {1: np.array([1.0, 1.0]), 2: np.array([1.0, 1.0])}
        u_by_org = {1: np.array([0.0, 0.0]), 2: np.array([0.0, 0.0])}
        r_norm, s_norm, eps_pri, eps_dual = admm_residuals(
            x_by_org, z_new, z_old, u_by_org, rho=1.0, abs_tol=1e-6, rel_tol=1e-6
        )
        assert r_norm == pytest.approx(0.0)
        assert s_norm == pytest.approx(0.0)
        assert eps_pri > 0.0
        assert eps_dual >= 0.0

    def test_admm_residuals_nonzero_when_orgs_disagree_with_z(self):
        z_new = np.array([0.0, 0.0])
        z_old = np.array([0.0, 0.0])
        x_by_org = {1: np.array([5.0, 5.0]), 2: np.array([5.0, 5.0])}
        u_by_org = {1: np.array([0.0, 0.0]), 2: np.array([0.0, 0.0])}
        r_norm, _, eps_pri, _ = admm_residuals(
            x_by_org, z_new, z_old, u_by_org, rho=1.0, abs_tol=1e-6, rel_tol=1e-6
        )
        assert r_norm > eps_pri


class _FakeAdmmTaskClient:
    """Unlike `_FakeTaskClient`, `fan_out`'s `per_org_kwargs` path creates one task
    *per organization* (never a shared task) -- this records which organization each
    created task belongs to, so the run/result fakes below can look it up."""

    def __init__(self):
        self._next_id = 1
        self.task_org: dict[int, int] = {}

    def create(self, input_: dict, organizations: list[int], name: str = "subtask", description=None) -> dict:
        assert len(organizations) == 1, "per_org_kwargs always creates one task per organization"
        task_id = self._next_id
        self._next_id += 1
        self.task_org[task_id] = organizations[0]
        return {"id": task_id}

    def get(self, task_id: int) -> dict:
        raise AssertionError("not used in these tests")


class _FakeAdmmRunClient:
    def __init__(self, task_org: dict[int, int], status_by_org: dict[int, str]):
        self.task_org = task_org
        self.status_by_org = status_by_org

    def from_task(self, task_id: int) -> list[dict]:
        org_id = self.task_org[task_id]
        status = self.status_by_org.get(org_id, "completed")
        return [{"organization": {"id": org_id}, "status": status, "results": {"id": org_id}}]


class _FakeAdmmResultClient:
    def __init__(self, task_org: dict[int, int], envelope_by_org: dict[int, dict]):
        self.task_org = task_org
        self.envelope_by_org = envelope_by_org

    def from_task(self, task_id: int) -> list:
        org_id = self.task_org[task_id]
        envelope = self.envelope_by_org.get(org_id)
        return [envelope] if envelope is not None else []


class _FakeAdmmClient:
    def __init__(self, status_by_org: dict[int, str], envelope_by_org: dict[int, dict]):
        self.task = _FakeAdmmTaskClient()
        self.run = _FakeAdmmRunClient(self.task.task_org, status_by_org)
        self.result = _FakeAdmmResultClient(self.task.task_org, envelope_by_org)
        self.organization_id = 0


def _admm_envelope(org_id: int) -> dict:
    return {"status": "ok", "organization_id": org_id, "result": {"x": [0.0]}}


class TestRunAdmmIteration:
    def test_converges_before_max_iterations(self):
        client = _FakeAdmmClient(
            status_by_org={1: "completed", 2: "completed"},
            envelope_by_org={1: _admm_envelope(1), 2: _admm_envelope(2)},
        )
        converged_flags = iter([False, True])

        def aggregate_fn(global_state, per_org_state, round_results):
            return AdmmRoundOutcome(
                global_state=global_state + 1,
                per_org_state=per_org_state,
                converged=next(converged_flags),
            )

        result = run_admm_iteration(
            client,
            method="m",
            organizations=[1, 2],
            initial_global_state=np.array([0.0]),
            initial_per_org_state={1: {}, 2: {}},
            kwargs_fn=lambda global_state, per_org_state: {org_id: {} for org_id in per_org_state},
            aggregate_fn=aggregate_fn,
            max_iterations=5,
            timeout_s=5,
        )

        assert result.converged is True
        assert result.iterations == 2
        assert result.global_state == pytest.approx([2.0])
        assert result.organizations == [1, 2]
        assert result.dropped == {}

    def test_reaches_max_iterations_without_converging(self):
        client = _FakeAdmmClient(status_by_org={1: "completed"}, envelope_by_org={1: _admm_envelope(1)})

        result = run_admm_iteration(
            client,
            method="m",
            organizations=[1],
            initial_global_state=np.array([0.0]),
            initial_per_org_state={1: {}},
            kwargs_fn=lambda global_state, per_org_state: {org_id: {} for org_id in per_org_state},
            aggregate_fn=lambda gs, pos, rr: AdmmRoundOutcome(
                global_state=gs, per_org_state=pos, converged=False
            ),
            max_iterations=3,
            timeout_s=5,
        )

        assert result.converged is False
        assert result.iterations == 3

    def test_non_finite_global_state_raises_numerical_failure(self):
        client = _FakeAdmmClient(status_by_org={1: "completed"}, envelope_by_org={1: _admm_envelope(1)})

        with pytest.raises(IterationError) as exc_info:
            run_admm_iteration(
                client,
                method="m",
                organizations=[1],
                initial_global_state=np.array([0.0]),
                initial_per_org_state={1: {}},
                kwargs_fn=lambda global_state, per_org_state: {org_id: {} for org_id in per_org_state},
                aggregate_fn=lambda gs, pos, rr: AdmmRoundOutcome(
                    global_state=np.array([float("nan")]), per_org_state=pos, converged=False
                ),
                max_iterations=5,
                timeout_s=5,
            )
        assert exc_info.value.code == "NUMERICAL_FAILURE"

    def test_abort_on_node_failure_raises(self):
        client = _FakeAdmmClient(
            status_by_org={1: "completed", 2: "crashed"},
            envelope_by_org={1: _admm_envelope(1)},  # org 2 crashed: no envelope at all
        )

        def aggregate_fn(gs, pos, rr):
            raise AssertionError("aggregate_fn must not be called when a node fails")

        with pytest.raises(IterationError) as exc_info:
            run_admm_iteration(
                client,
                method="m",
                organizations=[1, 2],
                initial_global_state=np.array([0.0]),
                initial_per_org_state={1: {}, 2: {}},
                kwargs_fn=lambda global_state, per_org_state: {org_id: {} for org_id in per_org_state},
                aggregate_fn=aggregate_fn,
                max_iterations=5,
                timeout_s=5,
                on_node_failure="abort",
            )
        assert exc_info.value.code == "NODE_FAILED"

    def test_restart_without_drops_failed_org_and_retries(self):
        client = _FakeAdmmClient(
            status_by_org={1: "completed", 2: "crashed"},
            envelope_by_org={1: _admm_envelope(1)},
        )

        # kwargs_fn only sees the surviving org(s) after the drop -- this is what lets
        # a derived-from-live-orgs value (e.g. a pooled standardization mean/std)
        # naturally recompute over the survivors without a separate hook.
        seen_org_sets: list[frozenset] = []

        def kwargs_fn(global_state, per_org_state):
            seen_org_sets.append(frozenset(per_org_state))
            return {org_id: {} for org_id in per_org_state}

        result = run_admm_iteration(
            client,
            method="m",
            organizations=[1, 2],
            initial_global_state=np.array([0.0]),
            initial_per_org_state={1: {}, 2: {}},
            kwargs_fn=kwargs_fn,
            aggregate_fn=lambda gs, pos, rr: AdmmRoundOutcome(
                global_state=gs + 1, per_org_state=pos, converged=True
            ),
            max_iterations=5,
            timeout_s=5,
            on_node_failure="restart_without",
        )

        assert result.converged is True
        assert result.organizations == [1]
        assert result.dropped == {2: "NODE_FAILED"}
        # Round 1 (both orgs, before the drop), then round 1 of the restart (org 1 only).
        assert seen_org_sets == [frozenset({1, 2}), frozenset({1})]

    def test_restart_without_below_quorum_raises(self):
        client = _FakeAdmmClient(status_by_org={1: "crashed"}, envelope_by_org={})

        def aggregate_fn(gs, pos, rr):
            raise AssertionError("aggregate_fn must not be called -- the only org crashed")

        with pytest.raises(IterationError) as exc_info:
            run_admm_iteration(
                client,
                method="m",
                organizations=[1],
                initial_global_state=np.array([0.0]),
                initial_per_org_state={1: {}},
                kwargs_fn=lambda global_state, per_org_state: {org_id: {} for org_id in per_org_state},
                aggregate_fn=aggregate_fn,
                max_iterations=5,
                timeout_s=5,
                on_node_failure="restart_without",
                min_organizations=1,
            )
        assert exc_info.value.code == "QUORUM_NOT_MET"

    def test_invalid_on_node_failure_raises_value_error(self):
        client = _FakeAdmmClient(status_by_org={}, envelope_by_org={})
        with pytest.raises(ValueError):
            run_admm_iteration(
                client,
                method="m",
                organizations=[1],
                initial_global_state=np.array([0.0]),
                initial_per_org_state={1: {}},
                kwargs_fn=lambda global_state, per_org_state: {org_id: {} for org_id in per_org_state},
                aggregate_fn=lambda gs, pos, rr: AdmmRoundOutcome(
                    global_state=gs, per_org_state=pos, converged=True
                ),
                max_iterations=1,
                timeout_s=5,
                on_node_failure="bogus",
            )
