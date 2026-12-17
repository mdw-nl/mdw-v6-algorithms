import keyring.backends.fail
import pytest

from v6run import keychain


class _AltFileBackend:
    """Stands in for `keyrings.alt`'s plaintext file backends -- only the module
    path matters for the guard, so a bare class with that `__module__` is enough."""


_AltFileBackend.__module__ = "keyrings.alt.file"


class _RealBackend:
    """Stands in for an actual OS keychain backend (e.g. SecretService/Keychain)."""


_RealBackend.__module__ = "keyring.backends.SecretService"


def test_assert_safe_backend_rejects_fail_backend(monkeypatch):
    monkeypatch.setattr(keychain.keyring, "get_keyring", lambda: keyring.backends.fail.Keyring())
    with pytest.raises(keychain.UnsafeKeyringBackendError, match="plaintext|no usable OS keychain"):
        keychain.assert_safe_backend()


def test_assert_safe_backend_rejects_keyrings_alt_file_backend(monkeypatch):
    monkeypatch.setattr(keychain.keyring, "get_keyring", lambda: _AltFileBackend())
    with pytest.raises(keychain.UnsafeKeyringBackendError, match="plaintext"):
        keychain.assert_safe_backend()


def test_assert_safe_backend_accepts_a_real_backend(monkeypatch):
    monkeypatch.setattr(keychain.keyring, "get_keyring", lambda: _RealBackend())
    keychain.assert_safe_backend()  # must not raise


def test_store_and_get_password_round_trip(monkeypatch):
    store: dict[str, str] = {}
    monkeypatch.setattr(
        keychain.keyring,
        "set_password",
        lambda service, account, password: store.__setitem__(account, password),
    )
    monkeypatch.setattr(keychain.keyring, "get_password", lambda service, account: store.get(account))
    monkeypatch.setattr(keychain, "assert_safe_backend", lambda: None)

    keychain.store_password("myproject", "researcher", "hunter2")

    assert keychain.get_password("myproject", "researcher") == "hunter2"
    assert keychain.get_password("myproject", "someone-else") is None


def test_delete_password_reports_whether_anything_was_removed(monkeypatch):
    import keyring.errors

    monkeypatch.setattr(keychain, "assert_safe_backend", lambda: None)

    def fake_delete(service, account):
        if account != "myproject:researcher":
            raise keyring.errors.PasswordDeleteError("not found")

    monkeypatch.setattr(keychain.keyring, "delete_password", fake_delete)

    assert keychain.delete_password("myproject", "researcher") is True
    assert keychain.delete_password("myproject", "nobody") is False
