"""Server connection profiles (HANDOFF.md "current phase": profile file + keychain).

A one-time, interactive `v6run init` writes `~/.config/v6run/profiles.yaml`
(`platformdirs.user_config_dir("v6run")`, `chmod 600`) holding everything about *how
to connect* that doesn't change between studies: server URL/port/API path,
collaboration, initiating org, database label, username, the organization's existing
private key path, and where the password is stored. No secret is ever written into
that file itself -- the password goes through the OS keychain (`v6run.keychain`), is
asked every run (`password_storage: prompt`), or comes from `V6RUN_<NAME>_PASSWORD`
for automation.

`V6RUN_<NAME>_*` env vars still override any individual field on top of the profile
file -- CI, the `dev` profile and automated runs all depend on that continuing to
work exactly as before this phase. The 'dev' profile keeps its zero-setup built-in
defaults (including a literal fallback password); no other profile gets built-in
defaults, even for convenience -- connecting to anything real is always an explicit,
visible configuration step.
"""

import getpass
import os
from dataclasses import dataclass
from pathlib import Path

import platformdirs
import yaml

from v6run import keychain

CONFIG_DIR = Path(platformdirs.user_config_dir("v6run"))
PROFILES_PATH = CONFIG_DIR / "profiles.yaml"

_DEV_DEFAULTS = {
    # Matches dev-network/README.md's committed, fake dev_admin account, collaboration
    # name and the server port devnet.py actually starts on -- dev-only and fine to
    # default to since none of this is ever reused anywhere else.
    "SERVER_URL": "http://localhost",
    "PORT": "7601",
    "API_PATH": "/api",
    "USERNAME": "dev_admin",
    "PASSWORD": "ior8ahP7ahqu3ees",
    "DATABASE_LABEL": "default",
    "COLLABORATION": "mdw-dev",
    "INITIATING_ORG": "alpha",
}


class UnknownProfileError(Exception):
    pass


class ProfileFileError(Exception):
    """The profile file exists but isn't a valid YAML mapping of profiles."""


@dataclass(frozen=True, slots=True)
class ServerProfile:
    name: str
    server_url: str
    port: int
    api_path: str
    username: str
    password: str
    # `collaboration`/`initiating_org` are optional here: a study file may supply
    # either as an override (AGENTS.md §9.5), for a profile reused across more than
    # one collaboration.
    collaboration: str | None = None
    initiating_org: str | None = None
    database_label: str = "default"
    # Path to the organization's EXISTING node encryption private key (the same file
    # its node's own config.yaml points at), required only for a collaboration that
    # enforces encryption. None means "connect unencrypted" -- fine for the dev
    # network, fatal against a real encryption-enforcing collaboration.
    private_key_path: str | None = None


def load_profile_file() -> dict[str, dict]:
    """Every profile `v6run init` has written, keyed by name. `{}` if none exist yet."""
    if not PROFILES_PATH.exists():
        return {}
    raw = yaml.safe_load(PROFILES_PATH.read_text()) or {}
    if not isinstance(raw, dict):
        raise ProfileFileError(f"{PROFILES_PATH} must contain a YAML mapping of profile name -> settings.")
    return raw


def save_profile_file(profiles: dict[str, dict]) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    PROFILES_PATH.write_text(yaml.safe_dump(profiles, sort_keys=False))
    PROFILES_PATH.chmod(0o600)


def delete_profile(name: str) -> bool:
    """`True` if a profile named `name` existed and was removed."""
    profiles = load_profile_file()
    if name not in profiles:
        return False
    del profiles[name]
    save_profile_file(profiles)
    return True


def resolve_profile(name: str, *, prompt_password: bool = True) -> ServerProfile:
    """Resolve `name` to connection details: the profile file first, then
    `V6RUN_<NAME>_*` env vars overriding any individual field on top of it.

    `prompt_password=False` disables an interactive password prompt (keychain miss, or
    `password_storage: prompt`), raising `UnknownProfileError` instead -- use this for
    any non-interactive caller (tests, CI, scripts) that must never block on `input()`.
    """
    prefix = f"V6RUN_{name.upper()}_"
    file_entry = load_profile_file().get(name, {})
    defaults = _DEV_DEFAULTS if name == "dev" else {}

    def _optional(key: str, file_key: str) -> str | None:
        env_value = os.environ.get(prefix + key)
        if env_value:
            return env_value
        value = file_entry.get(file_key)
        if value:
            return str(value)
        return defaults.get(key)

    def _required(key: str, file_key: str) -> str:
        value = _optional(key, file_key)
        if not value:
            raise UnknownProfileError(
                f"Missing '{file_key}' for profile '{name}'. Run `v6run init`, or set "
                f"the environment variable '{prefix}{key}' -- see runner/README.md."
            )
        return value

    # Order matters: resolve (and fail on) the plain required fields before ever
    # touching password resolution, so a profile with nothing configured at all fails
    # on the first missing field instead of first prompting for a password that then
    # turns out to be useless.
    server_url = _required("SERVER_URL", "server_url")
    port = int(_required("PORT", "port"))
    api_path = _optional("API_PATH", "api_path") or "/api"
    username = _required("USERNAME", "username")
    password = _resolve_password(
        name,
        prefix,
        username,
        file_entry.get("password_storage"),
        defaults,
        prompt_password=prompt_password,
    )
    collaboration = _optional("COLLABORATION", "collaboration")
    initiating_org = _optional("INITIATING_ORG", "initiating_org")
    database_label = _optional("DATABASE_LABEL", "database_label") or "default"
    private_key_path = _optional("PRIVATE_KEY_PATH", "private_key_path")

    return ServerProfile(
        name=name,
        server_url=server_url,
        port=port,
        api_path=api_path,
        username=username,
        password=password,
        collaboration=collaboration,
        initiating_org=initiating_org,
        database_label=database_label,
        private_key_path=private_key_path,
    )


def _resolve_password(
    name: str,
    prefix: str,
    username: str,
    storage: str | None,
    defaults: dict,
    *,
    prompt_password: bool,
) -> str:
    env_password = os.environ.get(prefix + "PASSWORD")
    if env_password:
        return env_password

    if storage == "keychain":
        stored = keychain.get_password(name, username)
        if stored:
            return stored
        if not prompt_password:
            raise UnknownProfileError(
                f"No password stored in the OS keychain for profile '{name}' (looked up "
                f"as '{username}'). Run `v6run init` again to store one, or set "
                f"'{prefix}PASSWORD' for a non-interactive run."
            )
        return getpass.getpass(f"Password for {username}@{name} (not found in keychain): ")

    if storage == "prompt":
        if not prompt_password:
            raise UnknownProfileError(
                f"Profile '{name}' uses password_storage: prompt, which needs an "
                f"interactive run. Set '{prefix}PASSWORD' for a non-interactive one."
            )
        return getpass.getpass(f"Password for {username}@{name}: ")

    if "PASSWORD" in defaults:
        return defaults["PASSWORD"]

    raise UnknownProfileError(
        f"Missing password for profile '{name}'. Run `v6run init`, or set '{prefix}PASSWORD'."
    )
