import pytest

from v6run import init_cmd, profiles
from v6run.profiles import load_profile_file


@pytest.fixture(autouse=True)
def _isolated_profile_file(tmp_path, monkeypatch):
    monkeypatch.setattr(profiles, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(profiles, "PROFILES_PATH", tmp_path / "profiles.yaml")


@pytest.fixture
def fake_keychain(monkeypatch):
    store: dict[str, str] = {}

    def fake_delete_password(profile, username):
        return store.pop(f"{profile}:{username}", None) is not None

    monkeypatch.setattr(
        init_cmd.keychain,
        "store_password",
        lambda profile, username, password: store.__setitem__(f"{profile}:{username}", password),
    )
    monkeypatch.setattr(init_cmd.keychain, "delete_password", fake_delete_password)
    monkeypatch.setattr(init_cmd.keychain, "assert_safe_backend", lambda: None)
    return store


def _answers(*values):
    it = iter(values)

    def _input(_prompt=""):
        return next(it)

    return _input


def test_init_writes_a_profile_with_no_secret_in_it(monkeypatch, fake_keychain):
    monkeypatch.setattr(
        "builtins.input",
        _answers(
            "myproject",  # name
            "https://v6.example.org",  # server url
            "",  # port -> default 443
            "",  # api path -> default /api
            "lung-study",  # collaboration
            "alpha",  # initiating org
            "",  # database label -> default
            "researcher",  # username
            "",  # private key path -> skip
            "keychain",  # password storage
            "n",  # skip test login
        ),
    )
    monkeypatch.setattr("getpass.getpass", lambda *_a, **_k: "hunter2")

    exit_code = init_cmd.run_init()

    assert exit_code == 0
    written = load_profile_file()
    assert written["myproject"]["server_url"] == "https://v6.example.org"
    assert written["myproject"]["port"] == 443
    assert written["myproject"]["collaboration"] == "lung-study"
    assert written["myproject"]["password_storage"] == "keychain"
    assert "password" not in written["myproject"]
    assert "private_key_path" not in written["myproject"]
    assert fake_keychain["myproject:researcher"] == "hunter2"
    assert (profiles.PROFILES_PATH.stat().st_mode & 0o777) == 0o600


def test_init_prompt_storage_never_touches_keychain(monkeypatch, fake_keychain):
    monkeypatch.setattr(
        "builtins.input",
        _answers(
            "myproject",
            "https://v6.example.org",
            "",
            "",
            "lung-study",
            "alpha",
            "",
            "researcher",
            "",
            "prompt",
            "n",
        ),
    )
    monkeypatch.setattr("getpass.getpass", lambda *_a, **_k: "hunter2")

    init_cmd.run_init()

    assert load_profile_file()["myproject"]["password_storage"] == "prompt"
    assert "myproject:researcher" not in fake_keychain


def test_init_falls_back_to_prompt_when_keychain_store_fails_at_runtime(monkeypatch, fake_keychain):
    # Regression test: a real headless sandbox hit `InitError: Failed to create the
    # collection: Prompt dismissed.` here -- the backend *type* is a real OS store
    # (passes assert_safe_backend), but storing can still fail at runtime (no D-Bus
    # session, a locked keyring, no desktop session at all). Must not crash `v6run
    # init` with a traceback.
    import keyring.errors

    def _raise(profile, username, password):
        raise keyring.errors.InitError("Failed to create the collection: Prompt dismissed.")

    monkeypatch.setattr(init_cmd.keychain, "store_password", _raise)
    monkeypatch.setattr(
        "builtins.input",
        _answers(
            "myproject",
            "https://v6.example.org",
            "",
            "",
            "lung-study",
            "alpha",
            "",
            "researcher",
            "",
            "keychain",
            "n",
        ),
    )
    monkeypatch.setattr("getpass.getpass", lambda *_a, **_k: "hunter2")

    exit_code = init_cmd.run_init()

    assert exit_code == 0
    assert load_profile_file()["myproject"]["password_storage"] == "prompt"
    assert "myproject:researcher" not in fake_keychain


def test_logout_removes_stored_password(monkeypatch, fake_keychain):
    profiles.save_profile_file({"myproject": {"username": "researcher", "password_storage": "keychain"}})
    fake_keychain["myproject:researcher"] = "hunter2"

    exit_code = init_cmd.run_logout("myproject")

    assert exit_code == 0
    assert "myproject:researcher" not in fake_keychain


def test_logout_unknown_profile_reports_clearly(capsys):
    exit_code = init_cmd.run_logout("does-not-exist")
    assert exit_code == 1
    assert "No profile named" in capsys.readouterr().out
