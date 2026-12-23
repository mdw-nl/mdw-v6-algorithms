"""Loads scripts/config.yaml and builds the ServerProfile every script in this
folder connects with -- see config.example.yaml and README.md.

Not meant to be run directly (hence the leading underscore, matching
`scripts/_shared.py`'s own convention). USERNAME/PASSWORD are read from
environment variables, never from config.yaml itself -- see
config.example.yaml's header comment for why.
"""

import os
import sys
from pathlib import Path

import yaml

from v6run import ServerProfile

CONFIG_PATH = Path(__file__).resolve().parent / "config.yaml"

#: Fields that must be present and not left as the example's placeholder.
_REQUIRED_FIELDS = ("server_url", "collaboration_name", "initiating_org")


def _require_env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        sys.exit(
            f"Missing required environment variable {name!r}. Set it (from a file "
            f"OUTSIDE this repo, then `source` it) before running any script in this "
            f"folder -- see scripts/README.md."
        )
    return value


def _read_config() -> dict:
    """Parse config.yaml with no field-level validation -- `check_config.py`
    also uses this, so it must not exit over an individual missing or
    placeholder field the way `build_server_profile()` does.
    """
    if not CONFIG_PATH.exists():
        sys.exit(
            f"{CONFIG_PATH} does not exist. Copy it from config.example.yaml first -- see scripts/README.md."
        )
    raw = yaml.safe_load(CONFIG_PATH.read_text()) or {}
    if not isinstance(raw, dict):
        sys.exit(f"{CONFIG_PATH} must contain a YAML mapping, not a list or a bare value.")
    return raw


def build_server_profile() -> ServerProfile:
    """The `ServerProfile` every script in this folder connects with."""
    config = _read_config()
    missing_or_placeholder = [
        field for field in _REQUIRED_FIELDS if not config.get(field) or config.get(field) == "REPLACE_ME"
    ]
    if missing_or_placeholder:
        sys.exit(
            f"{CONFIG_PATH} is missing or still has 'REPLACE_ME' for: "
            f"{', '.join(missing_or_placeholder)} -- see scripts/README.md."
        )
    return ServerProfile(
        name="scripts/config.yaml",
        server_url=config["server_url"],
        port=config.get("server_port", 443),
        api_path=config.get("api_path", "/api"),
        username=_require_env("MDW_V6_USERNAME"),
        password=_require_env("MDW_V6_PASSWORD"),
        collaboration=config["collaboration_name"],
        initiating_org=config["initiating_org"],
        database_label=config.get("database_label", "default"),
        private_key_path=config.get("private_key_path"),
    )
