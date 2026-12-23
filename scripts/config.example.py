"""Shared server connection config for every script in this folder.

Every script in this folder (run_descriptive_statistics.py, run_linear_regression.py,
run_logistic_regression.py, run_poisson_regression.py, run_kaplan_meier.py,
run_cox_regression.py) imports from here instead of duplicating these constants.

This is a deliberate alternative to `v6run init` (the root README's "Security"
section covers the OS-keychain/profile-file route used by `v6run run` and the
rest of this file's Python API -- it does not apply to this folder). Running a
script here needs no v6run profile and nothing stored outside this repo except
the two environment variables below: everything else lives in this file.

This file holds no secrets itself -- USERNAME/PASSWORD are read from environment
variables (see _require_env below), not written here as literals. That's deliberate:
this file lives inside the project directory, which an editor, IDE extension or
coding-agent file watcher can surface the plaintext of the moment it changes --
regardless of any Read/Edit permission rule on that path (a real incident in a
sibling project, not a hypothetical). The only reliable fix is: don't put anything
secret in any file inside the project directory at all.

Set the required environment variables from a file OUTSIDE this repository (e.g.
~/.mdw-v6-credentials.env, chmod 600, `source`d before running any script here) --
never inside the project directory, or you're right back to the same exposure path
this file itself avoids. See scripts/README.md for the exact setup.

COLLABORATION_NAME/INITIATING_ORG/DATABASE_LABEL/PRIVATE_KEY_PATH below ARE plain
values in this file -- they identify things, not credentials, so there's nothing
secret to protect by moving them.

Two-factor authentication needs no setup here: `v6run.run()` (which every script
calls through `_shared.run_and_report`) already tries without a code first and
prompts interactively only if the server asks for one -- same as `v6run run`.

Organization-restriction (which organizations a run fans out to) is NOT here --
that's a per-run choice, not a connection detail, so it stays as each script's own
`ORGANIZATIONS` constant.
"""

import os
import sys

from v6run import ServerProfile

SERVER_URL = "REPLACE_ME"  # e.g. "https://vantage6.example.org"
SERVER_PORT = 443
API_PATH = "/api"

# --- REQUIRED: fill these in before running any script in this folder -----
COLLABORATION_NAME = "REPLACE_ME"
# Organization whose node executes each script's central() task itself (it then
# fans sub-tasks out to the whole collaboration, or to a script's own
# ORGANIZATIONS if it sets one).
INITIATING_ORG = "REPLACE_ME"
# ---------------------------------------------------------------------------

# Path to your organization's EXISTING encryption private key -- the SAME file
# your node's own config.yaml already points at under encryption.private_key, not
# a new one. Leave as None if this collaboration doesn't enforce encryption.
# `v6run.run()` already refuses to proceed (AGENTS.md "Security") if this doesn't
# match what the server has registered for your organization -- generating a
# different key here instead would overwrite it and break your node's own
# ability to decrypt tasks.
PRIVATE_KEY_PATH = None

# Must match what every real node registered its database under -- ask your
# node admin if you don't already know it.
DATABASE_LABEL = "default"


def _require_env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        sys.exit(
            f"Missing required environment variable {name!r}. Set it (from a file "
            f"OUTSIDE this repo, then `source` it) before running any script in this "
            f"folder -- see scripts/README.md."
        )
    return value


# Login credentials for a vantage6 USER account (not the node's api_key). Never
# written here as literals; see the module docstring for why.
USERNAME = _require_env("MDW_V6_USERNAME")
PASSWORD = _require_env("MDW_V6_PASSWORD")


def build_server_profile() -> ServerProfile:
    """The `ServerProfile` every script in this folder connects with."""
    if SERVER_URL == "REPLACE_ME" or COLLABORATION_NAME == "REPLACE_ME" or INITIATING_ORG == "REPLACE_ME":
        sys.exit(
            "config.py still has REPLACE_ME placeholder(s). Fill in SERVER_URL, "
            "COLLABORATION_NAME and INITIATING_ORG before running any script in this "
            "folder -- see scripts/README.md."
        )
    return ServerProfile(
        name="scripts/config.py",
        server_url=SERVER_URL,
        port=SERVER_PORT,
        api_path=API_PATH,
        username=USERNAME,
        password=PASSWORD,
        collaboration=COLLABORATION_NAME,
        initiating_org=INITIATING_ORG,
        database_label=DATABASE_LABEL,
        private_key_path=PRIVATE_KEY_PATH,
    )
