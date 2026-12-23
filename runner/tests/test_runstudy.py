import json
from dataclasses import dataclass
from unittest.mock import patch

import pytest
from cryptography.hazmat.backends import default_backend
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from v6run.images_lock import ImagesLock, load_images_lock
from v6run.profiles import ServerProfile
from v6run.runstudy import (
    RunnerError,
    _fresh_cryptor,
    _lookup_id,
    _setup_encryption,
    _verify_registered_key_matches,
    _wait_for_task,
    run,
)

#: Matches study_dict's algorithm/version exactly, so most tests don't have to
#: think about images.lock at all -- just that *some* image resolves so the rest
#: of run() can proceed. The version comes from this repo's real images.lock
#: (same source as conftest.py's study_dict fixture) rather than a hard-coded
#: literal, so the two can't drift apart across a real release bumping it
#: (HANDOFF.md: "fix the runner test fixture, or main goes red at the release
#: commit") -- only the digest and repo_tag/commit are faked.
_REAL_IMAGES_LOCK = load_images_lock()
assert _REAL_IMAGES_LOCK is not None, "runner/v6run/images.lock is missing from this checkout"
_DESCRIPTIVE_STATISTICS_VERSION = _REAL_IMAGES_LOCK.images["descriptive_statistics"]["version"]
_FAKE_IMAGES_LOCK = ImagesLock(
    repo_tag="v9.9.9-test",
    commit="deadbeef",
    images={
        "descriptive_statistics": {
            "version": _DESCRIPTIVE_STATISTICS_VERSION,
            "digest": "sha256:" + "f" * 64,
        }
    },
)


@pytest.fixture(autouse=True)
def _default_images_lock(monkeypatch):
    monkeypatch.setattr("v6run.runstudy.load_images_lock", lambda: _FAKE_IMAGES_LOCK)
    monkeypatch.setattr("v6run.runstudy.check_for_newer_release", lambda _lock: None)
    monkeypatch.setattr("v6run.runstudy.installed_runner_commit", lambda: "fake-commit-sha")
    return _FAKE_IMAGES_LOCK


def _write_private_key(path) -> str:
    """Writes a fresh RSA keypair to `path` and returns its public key (base64 PEM,
    matching what the server would hand back as `organization.public_key`).

    Uses `_fresh_cryptor`, not `RSACryptor(path)` directly: `RSACryptor` is a
    process-wide singleton (see `_fresh_cryptor`'s docstring in runstudy.py), so a
    bare `RSACryptor(path)` here would silently return a previous test's cached
    instance instead of reflecting the key just written whenever more than one test
    in this file creates a key in the same pytest process.
    """
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048, backend=default_backend())
    pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.TraditionalOpenSSL,
        encryption_algorithm=serialization.NoEncryption(),
    )
    path.write_bytes(pem)
    return _fresh_cryptor(path).public_key_str


def test_lookup_id_finds_match():
    items = [{"id": 1, "name": "alpha"}, {"id": 2, "name": "beta"}]
    assert _lookup_id(items, "beta", "Organization") == 2


def test_lookup_id_raises_clear_error_when_missing():
    items = [{"id": 1, "name": "alpha"}]
    with pytest.raises(RunnerError, match="alpha"):
        _lookup_id(items, "does-not-exist", "Organization")


class _FakeClient:
    def __init__(self, status_sequence):
        self._status_sequence = list(status_sequence)
        self.requested_paths = []

    def request(self, path):
        self.requested_paths.append(path)
        status = self._status_sequence.pop(0) if len(self._status_sequence) > 1 else self._status_sequence[0]
        return {"status": status}


def test_wait_for_task_returns_on_first_completed_status():
    client = _FakeClient(["completed"])
    status = _wait_for_task(client, task_id=1, timeout_s=5)
    assert status == "completed"


def test_wait_for_task_times_out_on_a_stuck_task():
    client = _FakeClient(["pending"])
    with pytest.raises(RunnerError, match="did not finish"):
        _wait_for_task(client, task_id=1, timeout_s=0.05)


class _FakeSubClient:
    def __init__(self, data):
        self._data = data

    def list(self):
        return {"data": self._data}


class _FakeTaskClient:
    def __init__(self, task_id):
        self._task_id = task_id
        self.created_with: dict = {}

    def create(self, **kwargs):
        self.created_with = kwargs
        return {"id": self._task_id}


class _FakeResultClient:
    def __init__(self, envelope):
        self._envelope = envelope

    def from_task(self, task_id):
        return {"data": [{"result": json.dumps(self._envelope)}]}


class _FakeUtilClient:
    def get_server_version(self):
        return {"version": "4.14.0"}


@dataclass
class _FakeWhoAmI:
    organization_id: int = 10


class _FakeVantage6Client:
    instances: list["_FakeVantage6Client"] = []

    def __init__(self, *args, **kwargs):
        _FakeVantage6Client.instances.append(self)
        self.encryption_key_path = None
        self.organization = _FakeSubClient([{"id": 10, "name": "alpha"}, {"id": 20, "name": "beta"}])
        self.collaboration = _FakeSubClient([{"id": 1, "name": "demo"}])
        self.task = _FakeTaskClient(task_id=99)
        envelope = {
            "status": "ok",
            "algorithm": {"name": "descriptive_statistics", "version": "0.1.0", "v6core_version": "0.1.0"},
            "params": {},
            "participation": [{"organization": "alpha", "status": "included"}],
            "result": {"columns": {"age": {"mean": 42.0}}},
            "warnings": [],
            "errors": [],
            "privacy": {"thresholds": {}},
        }
        self.result = _FakeResultClient(envelope)
        self.util = _FakeUtilClient()
        self.authenticated_with = None
        self.whoami = _FakeWhoAmI()
        self.organization_public_key: str | None = None
        self._status_calls = 0
        self.token = None

    def authenticate(self, username, password, mfa_code=None):
        self.authenticated_with = (username, password, mfa_code)
        self.token = "fake-token"

    def setup_encryption(self, key):
        self.encryption_key_path = key

    def setup_collaboration(self, collaboration_id):
        self.collaboration_id = collaboration_id

    def request(self, path):
        if path.startswith("organization/"):
            return {"public_key": self.organization_public_key}
        self._status_calls += 1
        return {"status": "completed"}


def test_run_end_to_end_against_a_fake_server(study_file, tmp_path):
    out_dir = tmp_path / "out"
    with patch("v6run.runstudy.Client", _FakeVantage6Client) as fake_cls:
        result = run(str(study_file), out_dir=str(out_dir))

    assert result.task_id == 99
    assert result.envelope["status"] == "ok"
    assert (out_dir / "result.json").exists()
    assert (out_dir / "params.json").exists()
    assert (out_dir / "run_info.json").exists()
    assert (out_dir / "summary.md").exists()

    written_envelope = json.loads((out_dir / "result.json").read_text())
    assert written_envelope["result"]["columns"]["age"]["mean"] == 42.0

    # study_dict's top-level `organizations: [alpha, beta]` must reach the task's
    # kwargs, not be silently dropped (AGENTS.md §9.5).
    client = fake_cls.instances[-1]
    assert client.task.created_with["input_"]["kwargs"]["organizations"] == ["alpha", "beta"]
    assert client.task.created_with["databases"] == [{"label": "default"}]

    # params.json must record the *resolved* kwargs (organizations merged in),
    # not the raw study.params -- those can disagree whenever a study sets the
    # top-level organizations field (AGENTS.md §9.5).
    written_params = json.loads((out_dir / "params.json").read_text())
    assert written_params["organizations"] == ["alpha", "beta"]
    assert written_params["statistics"] == {"age": {"stats": ["mean"]}}

    written_run_info = json.loads((out_dir / "run_info.json").read_text())
    assert written_run_info == {
        "runner_version": "v9.9.9-test",
        "runner_commit": "fake-commit-sha",
        "image": "ghcr.io/mdw-nl/mdw-v6-algorithms/descriptive_statistics@sha256:" + "f" * 64,
        "study_format": 1,
        "profile": "dev",
        "vantage6_server_version": "4.14.0",
    }


def test_run_accepts_a_study_dict_with_no_yaml_file_at_all(study_dict, tmp_path):
    # scripts/*.py (AGENTS.md §9.4) build this dict as plain Python constants and pass
    # it straight to run() -- no YAML round-trip, so the dict itself must work.
    out_dir = tmp_path / "out"
    with patch("v6run.runstudy.Client", _FakeVantage6Client) as fake_cls:
        result = run(study_dict, out_dir=str(out_dir))

    assert result.envelope["status"] == "ok"
    client = fake_cls.instances[-1]
    assert client.task.created_with["description"] == "v6run study (dev / descriptive_statistics)"


def test_run_uses_a_given_server_profile_instead_of_resolving_the_study_profile(study_dict, tmp_path):
    # scripts/_config_loader.py (AGENTS.md §9.4) builds a ServerProfile from
    # scripts/config.yaml -- study.profile must never be looked up against
    # v6run init's profile file in that case, so give it a name no profile/env
    # var defines at all; this must still work purely from the explicit
    # server_profile.
    study_dict["profile"] = "no-such-profile-exists-anywhere"
    out_dir = tmp_path / "out"
    custom_profile = ServerProfile(
        name="scripts/config.yaml",
        server_url="https://example.org",
        port=8443,
        api_path="/api",
        username="someone",
        password="hunter2",
        collaboration="demo",
        initiating_org="alpha",
        database_label="custom_label",
    )

    with patch("v6run.runstudy.Client", _FakeVantage6Client) as fake_cls:
        result = run(study_dict, out_dir=str(out_dir), server_profile=custom_profile)

    assert result.envelope["status"] == "ok"
    client = fake_cls.instances[-1]
    assert client.authenticated_with == ("someone", "hunter2", None)
    assert client.task.created_with["databases"] == [{"label": "custom_label"}]

    written_run_info = json.loads((out_dir / "run_info.json").read_text())
    assert written_run_info["profile"] == "scripts/config.yaml"


def test_run_uses_an_explicit_image_override_with_a_warning(study_dict, tmp_path, capsys):
    import yaml

    study_dict["image"] = "localhost:5151/descriptive_statistics:dev"
    path = tmp_path / "study.yaml"
    path.write_text(yaml.safe_dump(study_dict))

    with patch("v6run.runstudy.Client", _FakeVantage6Client) as fake_cls:
        run(str(path), out_dir=str(tmp_path / "out"))

    client = fake_cls.instances[-1]
    assert client.task.created_with["image"] == "localhost:5151/descriptive_statistics:dev"
    assert "unreleased image override" in capsys.readouterr().out


def test_run_raises_runner_error_when_no_images_lock_and_no_image_override(study_file, tmp_path, monkeypatch):
    monkeypatch.setattr("v6run.runstudy.load_images_lock", lambda: None)

    with pytest.raises(RunnerError, match="No images.lock is bundled"):
        run(str(study_file), out_dir=str(tmp_path / "out"))


def test_run_raises_runner_error_on_an_images_lock_version_mismatch(study_dict, tmp_path):
    import yaml

    study_dict["version"] = "9.9.9"  # _FAKE_IMAGES_LOCK only has _DESCRIPTIVE_STATISTICS_VERSION
    path = tmp_path / "study.yaml"
    path.write_text(yaml.safe_dump(study_dict))

    expected = f"only knows 'descriptive_statistics' version '{_DESCRIPTIVE_STATISTICS_VERSION}'"
    with pytest.raises(RunnerError, match=expected):
        run(str(path), out_dir=str(tmp_path / "out"))


def test_run_prints_a_notice_when_a_newer_runner_release_exists(study_file, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(
        "v6run.runstudy.check_for_newer_release", lambda _lock: "A newer runner release exists"
    )

    with patch("v6run.runstudy.Client", _FakeVantage6Client):
        run(str(study_file), out_dir=str(tmp_path / "out"))

    assert "A newer runner release exists" in capsys.readouterr().out


def test_run_passes_mfa_code_to_authenticate(study_file, tmp_path):
    with patch("v6run.runstudy.Client", _FakeVantage6Client) as fake_cls:
        run(str(study_file), out_dir=str(tmp_path / "out"), mfa_code="123456")

    client = fake_cls.instances[-1]
    assert client.authenticated_with == ("dev_admin", "ior8ahP7ahqu3ees", "123456")


def test_run_prompts_for_mfa_code_only_when_the_server_asks_for_one(study_file, tmp_path, monkeypatch):
    class _Needs2FAClient(_FakeVantage6Client):
        def authenticate(self, username, password, mfa_code=None):
            if mfa_code is None:
                raise Exception("Please include your two-factor authentication code")
            super().authenticate(username, password, mfa_code)

    monkeypatch.setattr("v6run.runstudy._prompt_mfa_code", lambda: "654321")
    with patch("v6run.runstudy.Client", _Needs2FAClient) as fake_cls:
        run(str(study_file), out_dir=str(tmp_path / "out"))

    client = fake_cls.instances[-1]
    assert client.authenticated_with == ("dev_admin", "ior8ahP7ahqu3ees", "654321")


def test_run_raises_clear_error_on_plain_authentication_failure(study_file, tmp_path):
    class _BadPasswordClient(_FakeVantage6Client):
        def authenticate(self, username, password, mfa_code=None):
            raise Exception("Failed to authenticate")

    with patch("v6run.runstudy.Client", _BadPasswordClient):
        with pytest.raises(RunnerError, match="Authentication failed"):
            run(str(study_file), out_dir=str(tmp_path / "out"))


def test_organizations_conflict_between_top_level_and_params_is_a_runner_error(study_dict, tmp_path):
    import yaml

    study_dict["params"]["organizations"] = ["beta"]  # disagrees with top-level [alpha, beta]
    path = tmp_path / "study.yaml"
    path.write_text(yaml.safe_dump(study_dict))

    with patch("v6run.runstudy.Client", _FakeVantage6Client):
        with pytest.raises(RunnerError, match="organizations"):
            run(str(path), out_dir=str(tmp_path / "out"))


def test_setup_encryption_uses_dummy_encryptor_when_no_key_configured():
    client = _FakeVantage6Client()
    _setup_encryption(client, private_key_path=None)
    # No exception, no key path -- the dummy/unencrypted path.


def test_setup_encryption_raises_clearly_when_key_file_is_missing(tmp_path):
    client = _FakeVantage6Client()
    missing = tmp_path / "does-not-exist.pem"
    with pytest.raises(RunnerError, match="does not exist"):
        _setup_encryption(client, private_key_path=str(missing))


def test_setup_encryption_uses_real_key_when_it_matches_the_server(tmp_path):
    key_path = tmp_path / "privkey.pem"
    public_key = _write_private_key(key_path)
    client = _FakeVantage6Client()
    client.organization_public_key = public_key

    _setup_encryption(client, private_key_path=str(key_path))

    assert client.encryption_key_path == str(key_path)


def test_setup_encryption_expands_a_tilde_in_private_key_path(tmp_path, monkeypatch):
    # scripts/config.yaml and v6run profiles both just store whatever string the
    # user typed -- "~/..." must resolve against the real home directory here,
    # not be passed through literally (which would always fail "does not exist").
    monkeypatch.setenv("HOME", str(tmp_path))
    key_path = tmp_path / "privkey.pem"
    public_key = _write_private_key(key_path)
    client = _FakeVantage6Client()
    client.organization_public_key = public_key

    _setup_encryption(client, private_key_path="~/privkey.pem")

    assert client.encryption_key_path == str(key_path)


def test_setup_encryption_aborts_when_server_has_no_registered_key(tmp_path):
    """HANDOFF.md "current phase" 'do' 10 -- this is the case most likely to silently
    overwrite an organization's key: a freshly generated or wrong key, pointed at an
    organization that has never registered one yet. Must never reach the real
    `setup_encryption()` call, which would upload it."""
    key_path = tmp_path / "privkey.pem"
    _write_private_key(key_path)
    client = _FakeVantage6Client()
    client.organization_public_key = None

    with pytest.raises(RunnerError, match="no public key registered"):
        _setup_encryption(client, private_key_path=str(key_path))
    assert client.encryption_key_path is None


def test_setup_encryption_aborts_when_key_does_not_match_registered_key(tmp_path):
    key_path = tmp_path / "privkey.pem"
    _write_private_key(key_path)
    other_key_path = tmp_path / "other.pem"
    other_public_key = _write_private_key(other_key_path)

    client = _FakeVantage6Client()
    client.organization_public_key = other_public_key  # registered key belongs to a DIFFERENT key pair

    with pytest.raises(RunnerError, match="does not match"):
        _setup_encryption(client, private_key_path=str(key_path))
    assert client.encryption_key_path is None


def test_verify_registered_key_matches_is_the_function_setup_encryption_delegates_to(tmp_path):
    key_path = tmp_path / "privkey.pem"
    public_key = _write_private_key(key_path)
    client = _FakeVantage6Client()
    client.organization_public_key = public_key

    _verify_registered_key_matches(client, key_path)  # must not raise


def test_run_pads_task_input_to_dodge_the_server_encryption_check_bug(study_file, tmp_path):
    # Regression test for the vantage6 server bug in AGENTS.md "Known upstream bugs"
    # (§7.5): the server 500s when the serialized input length is a multiple of 3.
    with patch("v6run.runstudy.Client", _FakeVantage6Client) as fake_cls:
        run(str(study_file), out_dir=str(tmp_path / "out"))

    client = fake_cls.instances[-1]
    input_ = client.task.created_with["input_"]
    assert input_["method"] == "central"
    assert len(json.dumps(input_).encode("utf-8")) % 3 != 0


def test_run_uses_profile_database_label(study_file, tmp_path, monkeypatch):
    monkeypatch.setenv("V6RUN_DEV_DATABASE_LABEL", "dataset_custom")
    with patch("v6run.runstudy.Client", _FakeVantage6Client) as fake_cls:
        run(str(study_file), out_dir=str(tmp_path / "out"))

    client = fake_cls.instances[-1]
    assert client.task.created_with["databases"] == [{"label": "dataset_custom"}]


def test_run_raises_runner_error_for_invalid_study(tmp_path, study_dict):
    import yaml

    study_dict["version"] = "latest"
    path = tmp_path / "study.yaml"
    path.write_text(yaml.safe_dump(study_dict))

    with pytest.raises(RunnerError):
        run(str(path))


def test_run_raises_runner_error_for_unknown_organization(study_dict, tmp_path):
    import yaml

    study_dict["initiating_org"] = "does-not-exist"
    path = tmp_path / "study.yaml"
    path.write_text(yaml.safe_dump(study_dict))

    with patch("v6run.runstudy.Client", _FakeVantage6Client):
        with pytest.raises(RunnerError, match="does-not-exist"):
            run(str(path))


def test_run_raises_runner_error_when_study_and_profile_both_omit_collaboration(
    study_dict, tmp_path, monkeypatch
):
    import yaml

    # The 'dev' profile now defaults collaboration/initiating_org (matching the dev
    # network's fixed 'mdw-dev'/'alpha') -- use a fresh, fully env-var-configured
    # profile instead, to test the generic "nowhere to get it from" path rather than
    # a dev-profile quirk.
    study_dict["profile"] = "bare"
    del study_dict["collaboration"]
    del study_dict["initiating_org"]
    monkeypatch.setenv("V6RUN_BARE_SERVER_URL", "http://localhost")
    monkeypatch.setenv("V6RUN_BARE_PORT", "7601")
    monkeypatch.setenv("V6RUN_BARE_USERNAME", "someone")
    monkeypatch.setenv("V6RUN_BARE_PASSWORD", "hunter2")
    path = tmp_path / "study.yaml"
    path.write_text(yaml.safe_dump(study_dict))

    with patch("v6run.runstudy.Client", _FakeVantage6Client):
        with pytest.raises(RunnerError, match="collaboration"):
            run(str(path))


def test_run_raises_clear_error_when_the_server_rejects_task_creation(study_file, tmp_path):
    # E.g. the collaboration requires encryption but private_key_path was never
    # set -- the server rejects the task outright and `client.task.create()`
    # returns its error response (no "id" key), not a created task. Must surface
    # as a clear RunnerError, not an uncaught KeyError.
    class _RejectingTaskClient:
        def create(self, **_kwargs):
            return {"msg": "Your collaboration requires encryption, but input is not encrypted!"}

    class _EncryptionRejectedClient(_FakeVantage6Client):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.task = _RejectingTaskClient()

    with patch("v6run.runstudy.Client", _EncryptionRejectedClient):
        with pytest.raises(RunnerError, match="requires encryption"):
            run(str(study_file), out_dir=str(tmp_path / "out"))
