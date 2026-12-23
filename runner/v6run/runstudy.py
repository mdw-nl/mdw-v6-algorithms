"""Run a study against a live vantage6 server (AGENTS.md §9.4/§9.5).

`client.wait_for_results()` (and the lower-level `wait_for_task_completion` it calls)
polls forever -- the same hazard `v6core.orchestration.fan_out` exists to avoid on the
node side. `_wait_for_task` here polls the same `task/{id}/status` endpoint directly,
against an explicit deadline, instead.
"""

import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, cast

from vantage6.client import Client
from vantage6.common import Singleton
from vantage6.common.encryption import RSACryptor
from vantage6.common.task_status import TaskStatus, has_task_finished

from v6core.task_input import build_task_input
from v6run.images_lock import (
    ImagesLockError,
    check_for_newer_release,
    installed_runner_commit,
    load_images_lock,
    resolve_image_reference,
)
from v6run.profiles import ServerProfile, resolve_profile
from v6run.reporting import print_summary, write_summary_md
from v6run.study import Study
from v6run.validate import validate

POLL_INTERVAL_S = 2.0
DEFAULT_WAIT_TIMEOUT_S = 600.0

# Matched against `ClientBase.authenticate`'s raised `Exception(data["msg"])` -- the
# server's exact wording for "this account needs a 2FA code and none was sent"
# (`UserToken.post`, vantage6-server `resource/token.py`), confirmed by reading the
# server source directly rather than guessing. A wrong/stale code instead gets a 401
# (`AuthenticationException`, generic message) -- that's just a plain auth failure.
_MFA_CODE_NEEDED_MARKER = "two-factor authentication code"


class RunnerError(Exception):
    """A study could not be run -- invalid study, organization not found, timeout, ..."""


@dataclass(frozen=True, slots=True)
class RunResult:
    study: Study
    task_id: int
    envelope: dict
    out_dir: Path


class _RequestClient(Protocol):
    """The one method `_wait_for_task` needs -- narrower than `vantage6.client.Client`
    so a test double doesn't have to stand in for the whole thing. Positional-only
    (`/`): the real client names this parameter `endpoint`; we only ever call it
    positionally, so the name shouldn't matter structurally."""

    def request(self, path: str, /) -> dict: ...


def _wait_for_task(client: _RequestClient, task_id: int, timeout_s: float) -> TaskStatus:
    deadline = time.monotonic() + timeout_s
    while True:
        # The server hands back the status as its plain string value (JSON has no
        # enum type); TaskStatus is a `str` Enum, so it compares equal to that string.
        status = cast(TaskStatus, client.request(f"task/{task_id}/status").get("status"))
        if has_task_finished(status):
            return status
        if time.monotonic() >= deadline:
            raise RunnerError(f"Task {task_id} did not finish within {timeout_s}s (last status: '{status}').")
        time.sleep(min(POLL_INTERVAL_S, max(0.0, deadline - time.monotonic())))


def _lookup_id(items: list[dict], name: str, kind: str) -> int:
    match = next((item for item in items if item["name"] == name), None)
    if match is None:
        available = sorted(item["name"] for item in items)
        raise RunnerError(f"{kind} '{name}' not found; available: {available}")
    return match["id"]


class _AuthClient(Protocol):
    """Narrower than `vantage6.client.Client` -- just what `_authenticate` needs.
    `token` is a read-only property on the real client (`ClientBase.token`), so it's
    declared the same way here, not as a plain writable attribute."""

    @property
    def token(self) -> str | None: ...
    def authenticate(self, username: str, password: str, mfa_code: Any = None) -> None: ...


def _authenticate(
    client: _AuthClient,
    username: str,
    password: str,
    *,
    initial_mfa_code: str | None,
    prompt_mfa,
) -> None:
    """Log in, asking for a 2FA code only when the server actually asks for one.

    Replaces the old `--mfa` flag (HANDOFF.md "current phase", 'do' 11): try without a
    code first; if the server comes back asking for one, prompt and retry exactly
    once. `initial_mfa_code` (e.g. piped in non-interactively) skips the first,
    code-less attempt and goes straight to the one actual login call.
    """
    if initial_mfa_code is not None:
        try:
            client.authenticate(username, password, mfa_code=initial_mfa_code)
        except Exception as exc:
            raise RunnerError(f"Authentication failed: {exc}") from exc
    else:
        try:
            client.authenticate(username, password, mfa_code=None)
        except Exception as exc:
            if _MFA_CODE_NEEDED_MARKER not in str(exc):
                raise RunnerError(f"Authentication failed: {exc}") from exc
            if prompt_mfa is None:
                raise RunnerError(
                    "This account requires a two-factor authentication code, but none "
                    "was available for a non-interactive run."
                ) from exc
            code = prompt_mfa()
            try:
                client.authenticate(username, password, mfa_code=code)
            except Exception as exc2:
                raise RunnerError(f"Authentication failed: {exc2}") from exc2

    if not client.token:
        # Falls through here (no exception, but no token either) when the account has
        # 2FA enabled but never finished setup: the server returns 200 with a
        # `qr_uri`, `ClientBase.authenticate` prints the QR code and returns False,
        # and `UserClient.authenticate` just returns without raising.
        raise RunnerError(
            "Login did not complete. If this account has two-factor authentication "
            "enabled but not yet configured, scan the QR code just printed with your "
            "authenticator app, then run again."
        )


class _EncryptionClient(Protocol):
    """Narrower than `vantage6.client.Client` so a test double only has to implement
    these, not the whole real client. Positional-only (`/`) on `setup_encryption`: we
    only ever call it positionally, so a test double's parameter name shouldn't
    matter structurally."""

    whoami: Any

    def setup_encryption(self, private_key_file: str | None, /) -> None: ...
    def request(self, path: str, /) -> dict: ...


def _fresh_cryptor(private_key_path: Path) -> RSACryptor:
    """`RSACryptor` is a process-wide singleton (`vantage6.common.Singleton`): calling
    `RSACryptor(path)` a second time in the same process silently returns the FIRST
    instance ever built, ignoring `path` entirely -- confirmed by reading
    `vantage6/common/__init__.py`'s `Singleton.__call__`, not assumed. That's a real
    hazard for the Python API (AGENTS.md §9.4: `from v6run import run` in a notebook,
    or any script that calls `run()` more than once for a different profile/
    organization in one process) -- a second call would silently keep verifying
    against the *first* call's key. Reset the cache before every use so a cryptor
    always reflects the path just given, never a stale one from an earlier call in
    this same process.
    """
    Singleton._instances.pop(RSACryptor, None)
    # `Singleton.__call__` (the metaclass behind `RSACryptor`) is typed `-> object`,
    # not `-> Self` -- a real cast, not a narrowing one, is needed to recover the
    # concrete type for callers.
    return cast(RSACryptor, RSACryptor(private_key_path))


def _verify_registered_key_matches(client: _EncryptionClient, private_key_path: Path) -> None:
    """Abort BEFORE `client.setup_encryption()` can upload a mismatched key.

    `setup_encryption()` (vantage6-common's `ClientBase.setup_encryption`) uploads the
    local public key whenever it doesn't match what the server has registered for this
    organization, **and also when the server has no key registered at all** -- exactly
    the two situations a researcher pointing `private_key_path` at the wrong (or a
    freshly generated) file would hit. Confirmed by reading `client_base.py` directly
    (HANDOFF.md "current phase", 'do' 10): this is the single most important safety
    item in this phase, so it's checked here first, before that upload-capable method
    is ever called.
    """
    organization = client.request(f"organization/{client.whoami.organization_id}")
    registered_public_key = organization.get("public_key")
    cryptor = _fresh_cryptor(private_key_path)

    if not registered_public_key:
        raise RunnerError(
            "This organization has no public key registered on the server yet. "
            "Proceeding would upload this key file's public half and make it the "
            "organization's permanent registered key. STOP: ask your node admin "
            "whether this is really the organization's existing node private key -- "
            "never generate a new one here."
        )
    if not cryptor.verify_public_key(registered_public_key):
        raise RunnerError(
            f"The key at '{private_key_path}' does not match this organization's public "
            "key already registered on the server. Proceeding would overwrite that "
            "registered key and break the organization's node's ability to decrypt "
            "tasks. STOP: ask your node admin for the organization's existing private "
            "key; never generate a new one."
        )


def _setup_encryption(client: _EncryptionClient, private_key_path: str | None) -> None:
    """Enable real end-to-end encryption when the profile names an existing key.

    `client.setup_encryption(None)` (a no-op "dummy" encryptor) only works on an
    *unencrypted* collaboration -- a real, encryption-enforcing server rejects it
    outright ("Your collaboration requires encryption, but input is not encrypted!").

    This deliberately never generates a new key: vantage6 encryption keys are
    per-organization, shared with the node, so `private_key_path` must point at the
    SAME private key file the organization's own node already uses.
    """
    if private_key_path is None:
        client.setup_encryption(None)
        return
    path = Path(private_key_path).expanduser()
    if not path.exists():
        raise RunnerError(
            f"Profile's private_key_path ({path}) does not exist. This must be the "
            "organization's existing node private key -- see runner/README.md."
        )
    if path.stat().st_mode & 0o077:
        print(f"Warning: '{path}' is readable by group or others -- consider `chmod 600 {path}`.")
    _verify_registered_key_matches(client, path)
    client.setup_encryption(str(path))


def _prompt_mfa_code() -> str:
    return input("Two-factor authentication code: ").strip()


def run(
    study_source: str | dict,
    out_dir: str | None = None,
    wait_timeout_s: float = DEFAULT_WAIT_TIMEOUT_S,
    mfa_code: str | None = None,
    server_profile: ServerProfile | None = None,
) -> RunResult:
    """Validate, then run `study_source` against its profile's server; write results.

    `study_source` is either a path to a study YAML file, or an already-loaded dict of
    the same shape (what `scripts/*.py` passes directly, AGENTS.md §9.4/§9.5).

    `server_profile`, if given, is used directly instead of resolving `study.profile`
    against `v6run init`'s profile file -- `scripts/_config_loader.py` builds one
    straight from `scripts/config.yaml`, deliberately independent of the
    profile/keychain system (AGENTS.md §9.4). `study.profile` is then never read;
    any non-empty placeholder satisfies the schema.

    Raises `RunnerError` for anything that should stop the run cleanly (invalid study,
    unknown organization, a task that never finishes). Never silently hangs: the wait
    for task completion is bounded by `wait_timeout_s`, independent of any
    algorithm-internal `timeout_s` the request itself carries.
    """
    validation = validate(study_source)
    if not validation.ok or validation.study is None:
        raise RunnerError("Invalid study file:\n" + "\n".join(f"  - {p}" for p in validation.problems))
    study = validation.study

    profile = server_profile if server_profile is not None else resolve_profile(study.profile)

    collaboration_name = study.collaboration or profile.collaboration
    if not collaboration_name:
        raise RunnerError(
            "No collaboration set -- add 'collaboration' to the study file, or to profile "
            f"'{study.profile}' (re-run `v6run init`)."
        )
    initiating_org_name = study.initiating_org or profile.initiating_org
    if not initiating_org_name:
        raise RunnerError(
            "No initiating_org set -- add 'initiating_org' to the study file, or to profile "
            f"'{study.profile}' (re-run `v6run init`)."
        )

    images_lock = load_images_lock()
    if study.image:
        print(f"Warning: using unreleased image override '{study.image}' instead of a published release.")
        image = study.image
    elif images_lock is None:
        raise RunnerError(
            "No images.lock is bundled with this runner (no release has happened yet, or this "
            "is a dev/workspace install) -- set the study's 'image:' field explicitly (dev/"
            "testing only), or install a released version of this runner."
        )
    else:
        try:
            image = resolve_image_reference(images_lock, study.algorithm, study.version)
        except ImagesLockError as exc:
            raise RunnerError(str(exc)) from exc

    client = Client(profile.server_url, profile.port, profile.api_path, log_level="warn")
    _authenticate(
        client, profile.username, profile.password, initial_mfa_code=mfa_code, prompt_mfa=_prompt_mfa_code
    )
    _setup_encryption(client, profile.private_key_path)
    vantage6_server_version = client.util.get_server_version().get("version")

    collaborations = client.collaboration.list()["data"]
    collaboration_id = _lookup_id(collaborations, collaboration_name, "Collaboration")
    client.setup_collaboration(collaboration_id)

    organizations = client.organization.list()["data"]
    initiating_org_id = _lookup_id(organizations, initiating_org_name, "Organization")

    try:
        kwargs = study.effective_params()
    except ValueError as exc:
        raise RunnerError(str(exc)) from exc

    # build_task_input, not a bare {"method", "kwargs"} dict: works around a vantage6
    # server bug that 500s on certain input lengths -- see AGENTS.md "Known upstream
    # bugs" (§7.5).
    task = client.task.create(
        collaboration=collaboration_id,
        organizations=[initiating_org_id],
        name=f"{study.algorithm} ({study.version})",
        description=f"v6run study ({study.profile} / {study.algorithm})",
        image=image,
        input_=build_task_input("central", kwargs),
        databases=[{"label": profile.database_label}],
    )
    if "id" not in task:
        # E.g. the collaboration requires encryption but private_key_path was never
        # set (profile.private_key_path is None, so _setup_encryption above used the
        # unencrypted dummy encryptor) -- the server rejects the task outright instead
        # of ever creating one, and `task` is its error response, not a created task.
        raise RunnerError(f"Task creation failed: {task.get('msg', task)}")
    task_id = task["id"]
    print(f"Task created (id={task_id}, image={image}); waiting up to {wait_timeout_s:.0f}s...")

    _wait_for_task(client, task_id, wait_timeout_s)

    results = client.result.from_task(task_id)
    items = results.get("data", []) if isinstance(results, dict) else results
    if not items:
        raise RunnerError(f"Task {task_id} finished but returned no results.")

    raw_result = items[0].get("result") if isinstance(items[0], dict) else items[0]
    if not raw_result:
        raise RunnerError(
            f"Task {task_id} finished but its result was empty (the algorithm may have crashed)."
        )
    envelope: dict[str, Any] = json.loads(raw_result) if isinstance(raw_result, str) else raw_result

    resolved_out_dir = Path(out_dir or study.output)
    resolved_out_dir.mkdir(parents=True, exist_ok=True)
    (resolved_out_dir / "result.json").write_text(json.dumps(envelope, indent=2))
    # The resolved kwargs actually sent (organizations merged in, AGENTS.md §9.5),
    # not the raw study.params -- those can differ whenever a study sets the
    # top-level organizations field, and "what was actually sent" should mean that.
    (resolved_out_dir / "params.json").write_text(json.dumps(kwargs, indent=2))
    (resolved_out_dir / "run_info.json").write_text(
        json.dumps(
            {
                "runner_version": images_lock.repo_tag if images_lock else None,
                # The exact installed commit, not just the nearest release tag above
                # -- that tag is stale for an install done straight off `main` if
                # commits have landed there since the last release.
                "runner_commit": installed_runner_commit(),
                "image": image,
                "study_format": study.study_format,
                "profile": profile.name,
                "vantage6_server_version": vantage6_server_version,
            },
            indent=2,
        )
    )

    write_summary_md(envelope, resolved_out_dir / "summary.md")
    print_summary(envelope)

    newer_release_notice = check_for_newer_release(images_lock)
    if newer_release_notice:
        print(newer_release_notice)

    return RunResult(study=study, task_id=task_id, envelope=envelope, out_dir=resolved_out_dir)
