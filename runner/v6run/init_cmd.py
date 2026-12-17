"""`v6run init` / `v6run logout`: write and remove a profile (HANDOFF.md "current
phase", 'do' 8/9). Interactive by design -- this is the one-time setup step a
researcher runs before ever touching a study file.
"""

import getpass

import keyring.errors
from vantage6.client import Client

from v6run import keychain
from v6run.profiles import PROFILES_PATH, load_profile_file, save_profile_file
from v6run.runstudy import RunnerError, _authenticate, _lookup_id, _prompt_mfa_code, _setup_encryption

_STORAGE_CHOICES = ("keychain", "prompt")


def _ask(prompt: str, default: str | None = None) -> str:
    suffix = f" [{default}]" if default else ""
    while True:
        raw = input(f"{prompt}{suffix}: ").strip()
        value = raw or (default or "")
        if value:
            return value
        print("This value is required.")


def _ask_optional(prompt: str) -> str | None:
    return input(f"{prompt} (optional, Enter to skip): ").strip() or None


def _ask_choice(prompt: str, choices: tuple[str, ...], default: str) -> str:
    while True:
        raw = input(f"{prompt} ({'/'.join(choices)}) [{default}]: ").strip().lower()
        value = raw or default
        if value in choices:
            return value
        print(f"Enter one of: {', '.join(choices)}")


def _ask_yes_no(prompt: str, default: bool) -> bool:
    suffix = "Y/n" if default else "y/N"
    raw = input(f"{prompt} ({suffix}): ").strip().lower()
    if not raw:
        return default
    return raw in ("y", "yes")


def _test_login(name: str, entry: dict, password: str) -> None:
    """Best-effort: a profile is already saved and usable even if this fails or is
    skipped. Reuses `v6run.runstudy`'s own auth/encryption-guard/lookup helpers so
    `v6run init`'s test exercises exactly the same code path `v6run run` will."""
    client = Client(entry["server_url"], entry["port"], entry.get("api_path", "/api"), log_level="warn")
    _authenticate(client, entry["username"], password, initial_mfa_code=None, prompt_mfa=_prompt_mfa_code)
    _setup_encryption(client, entry.get("private_key_path"))

    collaborations = client.collaboration.list()["data"]
    collaboration_id = _lookup_id(collaborations, entry["collaboration"], "Collaboration")
    client.setup_collaboration(collaboration_id)

    organizations = client.organization.list()["data"]
    _lookup_id(organizations, entry["initiating_org"], "Organization")
    print("Test login succeeded: credentials, collaboration and organization all resolved.")


def run_init(name: str | None = None) -> int:
    print("v6run init -- writes a profile for connecting to a vantage6 server.")
    print(f"Profile file: {PROFILES_PATH}\n")

    profiles = load_profile_file()
    name = name or _ask("Profile name (e.g. your project's short name)")
    if name in profiles and not _ask_yes_no(f"Profile '{name}' already exists. Overwrite?", default=False):
        print("Aborted.")
        return 1

    entry: dict = {
        "server_url": _ask("Server URL (e.g. https://vantage6.example.org)"),
        "port": int(_ask("Port", default="443")),
        "api_path": _ask("API path", default="/api"),
        "collaboration": _ask("Collaboration name"),
        "initiating_org": _ask("Your organization's name (the one creating tasks)"),
        "database_label": _ask("Database label", default="default"),
        "username": _ask("Username"),
    }
    private_key_path = _ask_optional(
        "Path to your organization's EXISTING node private key "
        "(leave empty if this collaboration doesn't enforce encryption)"
    )
    if private_key_path:
        entry["private_key_path"] = private_key_path

    storage = _ask_choice(
        "Store your password in this machine's OS keychain, or ask every run?",
        _STORAGE_CHOICES,
        default="keychain",
    )
    if storage == "keychain":
        try:
            keychain.assert_safe_backend()
        except keychain.UnsafeKeyringBackendError as exc:
            print(f"\n{exc}\nFalling back to password_storage: prompt for this profile.\n")
            storage = "prompt"
    entry["password_storage"] = storage

    password = getpass.getpass(f"Password for {entry['username']}: ")
    if storage == "keychain":
        try:
            keychain.store_password(name, entry["username"], password)
            print("Password stored in the OS keychain.")
        except keyring.errors.KeyringError as exc:
            # The backend *type* passed `assert_safe_backend()` (it's a real OS
            # store, not a plaintext/"fail" one), but storing can still fail at
            # runtime -- no D-Bus session, a locked keyring, a dismissed unlock
            # prompt, a headless environment with no actual Secret Service running.
            # Confirmed live, not theoretical: `InitError: Failed to create the
            # collection: Prompt dismissed.` in a plain headless shell with no
            # desktop session. Fall back to asking every run rather than silently
            # losing the password or crashing `v6run init` with a traceback.
            entry["password_storage"] = "prompt"
            print(
                f"\nCould not store the password in the OS keychain ({exc}).\n"
                "Falling back to password_storage: prompt for this profile -- v6run will "
                "ask for it every run.\n"
            )
    else:
        print("Password will be asked for on every `v6run run` (not stored).")

    profiles[name] = entry
    save_profile_file(profiles)
    print(f"\nProfile '{name}' written to {PROFILES_PATH} (chmod 600).")

    if _ask_yes_no("Test this profile now by logging in?", default=True):
        try:
            _test_login(name, entry, password)
        except RunnerError as exc:
            print(
                f"\nTest login failed: {exc}\nThe profile is still saved -- fix the issue above and re-run."
            )
        except Exception as exc:  # noqa: BLE001 -- surfaced to the user, never crashes init
            print(
                f"\nTest login failed: {exc}\nThe profile is still saved -- fix the issue above and re-run."
            )

    print(f"\nNext: `v6run new <algorithm> -o study.yaml` (profile: {name}), then `v6run run study.yaml`.")
    return 0


def run_logout(name: str) -> int:
    profiles = load_profile_file()
    entry = profiles.get(name)
    if entry is None:
        print(f"No profile named '{name}' in {PROFILES_PATH}.")
        return 1
    username = entry.get("username")
    deleted = keychain.delete_password(name, username) if username else False
    if deleted:
        print(f"Removed the stored password for profile '{name}' from the OS keychain.")
    else:
        storage = entry.get("password_storage")
        print(f"No stored password found for profile '{name}' (password_storage: {storage}).")
    return 0
