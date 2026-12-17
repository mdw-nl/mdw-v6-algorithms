"""OS keychain-backed password storage for profiles (HANDOFF.md "current phase", 'do' 9).

A profile's `password_storage: keychain` must mean an actual OS secret store (macOS
Keychain, Windows Credential Manager, Secret Service/KWallet on Linux) -- never a
plaintext file. `keyring`'s pluggable backend system includes exactly that kind of
plaintext fallback (`keyrings.alt`'s file backends) and a "no backend available"
placeholder (`keyring.backends.fail.Keyring`); both are refused here rather than
silently "succeeding" by writing a password to disk unencrypted.
"""

import keyring
import keyring.errors

_SERVICE = "v6run"

_DISALLOWED_BACKEND_MODULE_PREFIXES = (
    "keyring.backends.fail",
    "keyrings.alt",
)


class UnsafeKeyringBackendError(Exception):
    """The active keyring backend stores secrets in plaintext, or there is none."""


def _account(profile_name: str, username: str) -> str:
    return f"{profile_name}:{username}"


def assert_safe_backend() -> None:
    """Raise `UnsafeKeyringBackendError` unless the active backend is a real OS store."""
    try:
        backend = keyring.get_keyring()
    except keyring.errors.KeyringError as exc:
        raise UnsafeKeyringBackendError(
            "No usable OS keychain backend was found on this machine. Use "
            "`password_storage: prompt` in this profile instead (v6run will ask for "
            "the password every run), or set V6RUN_<NAME>_PASSWORD for automation."
        ) from exc

    module = type(backend).__module__
    if any(module.startswith(prefix) for prefix in _DISALLOWED_BACKEND_MODULE_PREFIXES):
        raise UnsafeKeyringBackendError(
            f"The active keyring backend ({module}.{type(backend).__name__}) stores "
            "secrets in plaintext, or there is no usable OS keychain on this machine. "
            "Use `password_storage: prompt` in this profile instead (v6run will ask for "
            "the password every run), or set V6RUN_<NAME>_PASSWORD for automation."
        )


def store_password(profile_name: str, username: str, password: str) -> None:
    assert_safe_backend()
    keyring.set_password(_SERVICE, _account(profile_name, username), password)


def get_password(profile_name: str, username: str) -> str | None:
    """`None` if nothing is stored, or if the backend can't be reached right now --
    the caller (`v6run.profiles`) treats that the same as "not stored" and falls back
    to prompting or a clear error, rather than crashing on a transient keychain issue."""
    assert_safe_backend()
    try:
        return keyring.get_password(_SERVICE, _account(profile_name, username))
    except keyring.errors.KeyringError:
        return None


def delete_password(profile_name: str, username: str) -> bool:
    """`True` if a stored password was actually removed."""
    assert_safe_backend()
    try:
        keyring.delete_password(_SERVICE, _account(profile_name, username))
        return True
    except keyring.errors.PasswordDeleteError:
        return False
