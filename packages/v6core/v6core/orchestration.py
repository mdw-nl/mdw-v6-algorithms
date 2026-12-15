"""Fan-out with a real timeout, never a bare `wait_for_results()` (AGENTS.md §7.2).

`client.wait_for_results()` polls forever -- an organization that's registered in the
collaboration but has no node running then hangs the whole run. `fan_out()` instead
creates the subtask(s) itself and polls `client.run.from_task()` against a deadline,
converting a timeout, a crashed run, a missing result or a malformed envelope into an
`Outcome` instead of letting any of them raise or hang.

Results are matched to organizations through each decoded envelope's own
`organization_id` field (every envelope `v6core.envelope.node_envelope` builds carries
one), never by list position (AGENTS.md §7.2) -- and deliberately not through
`client.result.get(result_id)` either: against a real vantage6 4.14.0-rc8 node, that
single-result endpoint 500s (`proxy_results() got an unexpected keyword argument
'id'`, a route/view mismatch inside the node's local proxy server -- a real bug, only
visible against a real node, not something in our control). `client.result.from_task()`
-- the listing endpoint -- works fine and is fetched once per task rather than once per
organization, which is also simply fewer round trips.
"""

import time
from dataclasses import dataclass
from typing import Any, cast

from vantage6.common.task_status import TaskStatus, has_task_failed, has_task_finished

from v6core._typing import AnyAlgorithmClient
from v6core.task_input import build_task_input

POLL_INTERVAL_S = 2.0


@dataclass(frozen=True, slots=True)
class Outcome:
    status: str  # "ok" | "error" | "timeout"
    envelope: dict | None = None
    reason: str | None = None


def fan_out(
    client: AnyAlgorithmClient,
    *,
    method: str,
    organizations: list[int],
    kwargs: dict | None = None,
    per_org_kwargs: dict[int, dict] | None = None,
    timeout_s: float = 300.0,
    name: str = "subtask",
    description: str | None = None,
) -> dict[int, Outcome]:
    """Fan a federated call out to `organizations` and collect their outcomes.

    - `kwargs` is sent to every organization when `per_org_kwargs` is not given (one
      task, one input, shared across organizations -- a single vantage6 task supports
      exactly this).
    - `per_org_kwargs` gives each organization different kwargs (merged on top of
      `kwargs`), which vantage6 can only do with one task per organization -- so this
      creates every task first, then polls all of them concurrently.

    Returns `{organization_id: Outcome}` for every id in `organizations`, regardless of
    whether its task ever finishes.
    """
    kwargs = kwargs or {}
    per_org_kwargs = per_org_kwargs or {}
    description = description or name

    outcomes: dict[int, Outcome] = {}
    task_id_by_org: dict[int, int] = {}

    if per_org_kwargs:
        for org_id in organizations:
            merged = {**kwargs, **per_org_kwargs.get(org_id, {})}
            # build_task_input, not a bare {"method", "kwargs"} dict: works around a
            # vantage6 server bug that 500s on certain input lengths -- see AGENTS.md
            # "Known upstream bugs" (§7.5).
            task_id, reason = _create_subtask(
                client,
                input_=build_task_input(method, merged),
                organizations=[org_id],
                name=name,
                description=description,
            )
            if reason is not None:
                outcomes[org_id] = Outcome(status="error", reason=reason)
            else:
                task_id_by_org[org_id] = cast(int, task_id)
    else:
        # See the comment on the per_org_kwargs branch above.
        task_id, reason = _create_subtask(
            client,
            input_=build_task_input(method, kwargs),
            organizations=list(organizations),
            name=name,
            description=description,
        )
        for org_id in organizations:
            if reason is not None:
                outcomes[org_id] = Outcome(status="error", reason=reason)
            else:
                task_id_by_org[org_id] = cast(int, task_id)

    # Tracked per *organization*, not per task: when kwargs are shared, several
    # organizations' runs live under the same task id (AGENTS.md §7.2), and one
    # organization with no node running must never hold up -- or time out -- the
    # others sharing that task. Each run is collected the moment it finishes; only
    # the organizations still pending when the deadline passes are timed out.
    pending_org_ids = {org_id for org_id in task_id_by_org if org_id not in outcomes}
    deadline = time.monotonic() + timeout_s

    while pending_org_ids and time.monotonic() < deadline:
        task_ids_to_poll = {task_id_by_org[org_id] for org_id in pending_org_ids}
        newly_resolved: set[int] = set()
        for task_id in task_ids_to_poll:
            runs = client.run.from_task(task_id)
            finished_runs = [
                run
                for run in runs
                if _organization_id_of(run) in pending_org_ids and has_task_finished(_run_status(run))
            ]
            if not finished_runs:
                continue
            envelopes_by_org = _envelopes_by_organization(client, task_id)
            for run in finished_runs:
                org_id = _organization_id_of(run)
                if org_id is None:
                    continue
                outcomes[org_id] = _outcome_from_run(run, envelopes_by_org.get(org_id))
                newly_resolved.add(org_id)
        pending_org_ids -= newly_resolved
        if pending_org_ids:
            time.sleep(min(POLL_INTERVAL_S, max(0.0, deadline - time.monotonic())))

    for org_id in pending_org_ids:
        outcomes[org_id] = Outcome(status="timeout", reason=f"No result within {timeout_s}s")

    return outcomes


def _create_subtask(
    client: AnyAlgorithmClient,
    *,
    input_: dict,
    organizations: list[int],
    name: str,
    description: str,
) -> tuple[int | None, str | None]:
    """Create one subtask, returning `(task_id, None)` or `(None, reason)`.

    Never raises: both a client-side exception (network, auth, ...) and a server-side
    rejection become a `reason` string instead.

    `client.task.create()` itself never raises on a non-2xx response -- it returns the
    server's JSON body as-is (`vantage6.common.client.client_base.ClientBase.request`
    logs the error and returns e.g. `{"msg": "..."}` rather than raising). A server
    rejection -- including the 500 from AGENTS.md "Known upstream bugs" (§7.5) --
    therefore shows up here as a dict with no "id" key, not as an exception. Surfacing
    the server's own message (when there is one) keeps this from being mistaken for a
    node or data failure, which is what a bare `KeyError: 'id'` from indexing the
    missing key would otherwise look like.
    """
    try:
        task = client.task.create(
            input_=input_, organizations=organizations, name=name, description=description
        )
    except Exception as exc:
        return None, f"Could not create subtask: {exc}"

    # `MockAlgorithmClient.Task.create` is annotated `-> int` upstream even though it
    # returns the same dict shape as the real client (see v6core._typing); `isinstance`
    # here (rather than a bare cast) is also what lets a non-dict error response be
    # told apart from a successfully created task.
    if not isinstance(task, dict) or "id" not in task:
        message = task.get("msg") if isinstance(task, dict) else None
        return None, "Server rejected the subtask" + (f": {message}" if message else "")

    return task["id"], None


def _organization_id_of(run: dict) -> int | None:
    org = run.get("organization")
    if isinstance(org, dict):
        return org.get("id")
    return None


def _run_status(run: dict) -> TaskStatus:
    # The server/mock client hand back the status as its plain string value (JSON has
    # no enum type); TaskStatus is a `str` Enum, so it compares equal to that string.
    return cast(TaskStatus, run.get("status", ""))


def _envelopes_by_organization(client: AnyAlgorithmClient, task_id: int) -> dict[int, Any]:
    """Every decoded envelope for `task_id`, keyed by its own `organization_id` field.

    One listing call per task rather than one `result.get()` per organization -- see
    the module docstring for why `result.get()` is avoided entirely.
    """
    envelopes: dict[int, Any] = {}
    for envelope in client.result.from_task(task_id):
        if isinstance(envelope, dict) and isinstance(envelope.get("organization_id"), int):
            envelopes[envelope["organization_id"]] = envelope
    return envelopes


def _outcome_from_run(run: dict, envelope: Any) -> Outcome:
    status = _run_status(run)
    if has_task_failed(status):
        return Outcome(status="error", reason=f"Node run ended with status '{status}'")

    if not isinstance(envelope, dict) or "status" not in envelope:
        return Outcome(status="error", reason="Malformed or missing envelope returned by node")

    return Outcome(status="ok", envelope=envelope)
