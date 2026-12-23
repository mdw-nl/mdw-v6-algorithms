"""Report whether config.py is ready to use, without ever printing the real
values -- safe to run yourself, and safe to share the output of.

USERNAME/PASSWORD are required environment variables (see config.example.py) --
if either is missing, `import config` itself exits with a clear message before
this script gets to print anything further. That's config.py's own fail-fast
check, not a bug here.

Usage: python3 check_config.py
"""

from pathlib import Path

import config

NON_SECRET_FIELDS = [
    "SERVER_URL",
    "SERVER_PORT",
    "API_PATH",
    "COLLABORATION_NAME",
    "INITIATING_ORG",
    "PRIVATE_KEY_PATH",
    "DATABASE_LABEL",
]


def main() -> None:
    # If we got this far, USERNAME/PASSWORD env vars are set -- config.py's
    # _require_env() would already have exited otherwise.
    print("MDW_V6_USERNAME       environment variable set")
    print("MDW_V6_PASSWORD       environment variable set")
    print()

    print(f"{'Field':<20} Status")
    print("-" * 32)
    unfilled = []
    for name in NON_SECRET_FIELDS:
        value = getattr(config, name, "<missing from config.py>")
        if value == "REPLACE_ME":
            status = "NOT SET (still REPLACE_ME)"
            unfilled.append(name)
        elif value is None and name == "PRIVATE_KEY_PATH":
            status = "OK (None = collaboration doesn't enforce encryption)"
        elif value is None:
            status = "NOT SET (None)"
            unfilled.append(name)
        elif name == "PRIVATE_KEY_PATH":
            status = "set, file exists" if Path(value).exists() else "set, but file does NOT exist"
            if not Path(value).exists():
                unfilled.append(name)
        else:
            status = "set"  # never print the actual value
        print(f"{name:<20} {status}")

    print()
    if unfilled:
        print(f"Still need filling in: {', '.join(unfilled)}")
    else:
        print("All fields are filled in.")


if __name__ == "__main__":
    main()
