import pytest
import yaml

from v6run import profiles
from v6run.profiles import ServerProfile, UnknownProfileError, resolve_profile

_ALL_KEYS = [
    "SERVER_URL",
    "PORT",
    "API_PATH",
    "USERNAME",
    "PASSWORD",
    "DATABASE_LABEL",
    "PRIVATE_KEY_PATH",
    "COLLABORATION",
    "INITIATING_ORG",
]


@pytest.fixture(autouse=True)
def _isolated_profile_file(tmp_path, monkeypatch):
    """Every test gets its own, empty profile file -- never the real
    `~/.config/v6run/profiles.yaml` on whatever machine runs these tests."""
    monkeypatch.setattr(profiles, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(profiles, "PROFILES_PATH", tmp_path / "profiles.yaml")


@pytest.fixture
def fake_keychain(monkeypatch):
    """A dict-backed stand-in for the OS keychain -- real tests must never touch
    whatever keyring backend happens to be configured on the machine running them."""
    store: dict[str, str] = {}

    def _account(profile_name, username):
        return f"{profile_name}:{username}"

    def fake_store_password(profile_name, username, password):
        store[_account(profile_name, username)] = password

    def fake_get_password(profile_name, username):
        return store.get(_account(profile_name, username))

    monkeypatch.setattr(profiles.keychain, "store_password", fake_store_password)
    monkeypatch.setattr(profiles.keychain, "get_password", fake_get_password)
    return store


def test_dev_profile_has_working_defaults_with_no_env_vars_set(monkeypatch):
    for key in _ALL_KEYS:
        monkeypatch.delenv(f"V6RUN_DEV_{key}", raising=False)

    profile = resolve_profile("dev")

    assert profile.server_url == "http://localhost"
    assert profile.port == 7601
    assert profile.api_path == "/api"
    assert profile.username == "dev_admin"
    assert profile.password == "ior8ahP7ahqu3ees"
    assert profile.database_label == "default"
    assert profile.private_key_path is None
    assert profile.collaboration == "mdw-dev"
    assert profile.initiating_org == "alpha"


def test_dev_profile_env_vars_override_defaults(monkeypatch):
    monkeypatch.setenv("V6RUN_DEV_USERNAME", "someone_else")
    monkeypatch.setenv("V6RUN_DEV_PORT", "9999")

    profile = resolve_profile("dev")

    assert profile.username == "someone_else"
    assert profile.port == 9999


def test_unknown_profile_without_env_vars_or_file_raises_clear_error(monkeypatch):
    for key in ["SERVER_URL", "PORT", "USERNAME", "PASSWORD"]:
        monkeypatch.delenv(f"V6RUN_PROD_{key}", raising=False)

    with pytest.raises(UnknownProfileError, match="V6RUN_PROD_SERVER_URL"):
        resolve_profile("prod")


def test_profile_fully_configured_via_env_vars_has_no_hidden_defaults(monkeypatch):
    monkeypatch.setenv("V6RUN_PROD_SERVER_URL", "https://vantage6.example.org")
    monkeypatch.setenv("V6RUN_PROD_PORT", "443")
    monkeypatch.setenv("V6RUN_PROD_USERNAME", "researcher")
    monkeypatch.setenv("V6RUN_PROD_PASSWORD", "hunter2")
    monkeypatch.setenv("V6RUN_PROD_DATABASE_LABEL", "dataset_main")
    monkeypatch.setenv("V6RUN_PROD_PRIVATE_KEY_PATH", "/keys/org.pem")

    profile = resolve_profile("prod")

    assert profile.server_url == "https://vantage6.example.org"
    assert profile.port == 443
    assert profile.api_path == "/api"  # no override set -- falls back to the one shared default
    assert profile.username == "researcher"
    assert profile.password == "hunter2"
    assert profile.database_label == "dataset_main"
    assert profile.private_key_path == "/keys/org.pem"


def _write_profile_file(path, profiles_dict):
    path.write_text(yaml.safe_dump(profiles_dict))


def test_profile_file_supplies_every_field_with_password_storage_keychain(
    tmp_path, monkeypatch, fake_keychain
):
    _write_profile_file(
        profiles.PROFILES_PATH,
        {
            "myproject": {
                "server_url": "https://v6.example.org",
                "port": 443,
                "api_path": "/api",
                "collaboration": "lung-study",
                "initiating_org": "alpha",
                "database_label": "dataset_main",
                "username": "researcher",
                "private_key_path": "/keys/alpha.pem",
                "password_storage": "keychain",
            }
        },
    )
    fake_keychain["myproject:researcher"] = "stored-secret"
    for key in _ALL_KEYS + ["COLLABORATION", "INITIATING_ORG"]:
        monkeypatch.delenv(f"V6RUN_MYPROJECT_{key}", raising=False)

    profile = resolve_profile("myproject")

    assert profile == ServerProfile(
        name="myproject",
        server_url="https://v6.example.org",
        port=443,
        api_path="/api",
        username="researcher",
        password="stored-secret",
        collaboration="lung-study",
        initiating_org="alpha",
        database_label="dataset_main",
        private_key_path="/keys/alpha.pem",
    )


def test_profile_file_keychain_miss_without_prompt_raises_clear_error(monkeypatch, fake_keychain):
    _write_profile_file(
        profiles.PROFILES_PATH,
        {
            "myproject": {
                "server_url": "https://v6.example.org",
                "port": 443,
                "username": "researcher",
                "password_storage": "keychain",
            }
        },
    )
    for key in _ALL_KEYS:
        monkeypatch.delenv(f"V6RUN_MYPROJECT_{key}", raising=False)

    with pytest.raises(UnknownProfileError, match="keychain"):
        resolve_profile("myproject", prompt_password=False)


def test_profile_file_password_storage_prompt_without_prompt_raises_clear_error(monkeypatch):
    _write_profile_file(
        profiles.PROFILES_PATH,
        {
            "myproject": {
                "server_url": "https://v6.example.org",
                "port": 443,
                "username": "researcher",
                "password_storage": "prompt",
            }
        },
    )
    for key in _ALL_KEYS:
        monkeypatch.delenv(f"V6RUN_MYPROJECT_{key}", raising=False)

    with pytest.raises(UnknownProfileError, match="interactive"):
        resolve_profile("myproject", prompt_password=False)


def test_env_var_password_overrides_profile_file_keychain_entry(monkeypatch, fake_keychain):
    _write_profile_file(
        profiles.PROFILES_PATH,
        {
            "myproject": {
                "server_url": "https://v6.example.org",
                "port": 443,
                "username": "researcher",
                "password_storage": "keychain",
            }
        },
    )
    fake_keychain["myproject:researcher"] = "stored-secret"
    monkeypatch.setenv("V6RUN_MYPROJECT_PASSWORD", "env-override")

    profile = resolve_profile("myproject", prompt_password=False)

    assert profile.password == "env-override"


def test_study_file_collaboration_override_is_not_resolved_here(monkeypatch, fake_keychain):
    # resolve_profile only ever returns the *profile's* collaboration/initiating_org --
    # a study file's override is applied by the caller (v6run.runstudy.run), not here.
    _write_profile_file(
        profiles.PROFILES_PATH,
        {
            "myproject": {
                "server_url": "https://v6.example.org",
                "port": 443,
                "username": "researcher",
                "collaboration": "default-collab",
                "password_storage": "keychain",
            }
        },
    )
    fake_keychain["myproject:researcher"] = "stored-secret"
    for key in _ALL_KEYS:
        monkeypatch.delenv(f"V6RUN_MYPROJECT_{key}", raising=False)

    profile = resolve_profile("myproject")

    assert profile.collaboration == "default-collab"
