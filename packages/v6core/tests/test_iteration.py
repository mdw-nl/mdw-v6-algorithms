import pytest

from v6core.iteration import IterationError, RoundOutcome, run_iteration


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
