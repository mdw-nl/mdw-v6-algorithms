"""Report whether config.yaml is ready to use, without ever printing the real
values -- safe to run yourself, and safe to share the output of.

Usage: uv run python scripts/check_config.py
"""

import os
import sys
from pathlib import Path

from _config_loader import CONFIG_PATH, _read_config

NON_SECRET_FIELDS = [
    "server_url",
    "server_port",
    "api_path",
    "collaboration_name",
    "initiating_org",
    "private_key_path",
    "database_label",
]


def main() -> int:
    for name in ("MDW_V6_USERNAME", "MDW_V6_PASSWORD"):
        if not os.environ.get(name):
            sys.exit(
                f"Missing required environment variable {name!r}. Set it (from a file "
                f"OUTSIDE this repo, then `source` it) before running any script in this "
                f"folder -- see scripts/README.md."
            )
    print("MDW_V6_USERNAME       environment variable set")
    print("MDW_V6_PASSWORD       environment variable set")
    print()

    config = _read_config()
    print(f"config file: {CONFIG_PATH}")
    print()
    print(f"{'Field':<20} Status")
    print("-" * 32)
    unfilled = []
    for name in NON_SECRET_FIELDS:
        value = config.get(name)
        if value == "REPLACE_ME":
            status = "NOT SET (still REPLACE_ME)"
            unfilled.append(name)
        elif value is None and name == "private_key_path":
            status = "OK (null = collaboration doesn't enforce encryption)"
        elif value is None:
            status = "NOT SET (missing from config.yaml)"
            unfilled.append(name)
        elif name == "private_key_path":
            # expanduser(): config.yaml may use "~/..." -- see _config_loader.py.
            exists = Path(value).expanduser().exists()
            status = "set, file exists" if exists else "set, but file does NOT exist"
            if not exists:
                unfilled.append(name)
        else:
            status = "set"  # never print the actual value
        print(f"{name:<20} {status}")

    print()
    if unfilled:
        print(f"Still need filling in: {', '.join(unfilled)}")
        return 1
    print("All fields are filled in.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
