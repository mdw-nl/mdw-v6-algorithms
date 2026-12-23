"""Regression tests for scripts/*.py (AGENTS.md §9.4).

Every script used to fail with "Could not import '<name>.params'": each one had
the same name as its own algorithm package, so running `python
scripts/<name>.py` put `scripts/` first on `sys.path`, and the script shadowed
the installed package it needed to import. Fixed by renaming every script to
`run_<name>.py`. That bug only reproduces when a script is actually executed
(sys.path[0] is only set this way for the thing Python was told to run), not
when imported in-process, so the regression test below runs each one as a real
subprocess rather than importing it.
"""

import json
import re
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = REPO_ROOT / "scripts"
ALGORITHMS_DIR = REPO_ROOT / "algorithms"
IMAGES_LOCK_PATH = REPO_ROOT / "runner" / "v6run" / "images.lock"
CONFIG_PATH = SCRIPTS_DIR / "config.yaml"
CONFIG_EXAMPLE_PATH = SCRIPTS_DIR / "config.example.yaml"

SCRIPT_PATHS = sorted(SCRIPTS_DIR.glob("run_*.py"))


def _algorithm_name(script_path: Path) -> str:
    return script_path.stem.removeprefix("run_")


def _script_version(script_path: Path) -> str:
    match = re.search(r'^VERSION = "([^"]+)"', script_path.read_text(), re.MULTILINE)
    assert match, f"{script_path} has no VERSION constant"
    return match.group(1)


def _pyproject_version(algorithm: str) -> str:
    pyproject = ALGORITHMS_DIR / algorithm / "pyproject.toml"
    with pyproject.open("rb") as f:
        return tomllib.load(f)["project"]["version"]


@pytest.mark.parametrize("script_path", SCRIPT_PATHS, ids=lambda p: p.name)
def test_version_matches_pyproject_toml(script_path):
    # Regression test for the README's stale-example bug (logistic_regression
    # "1.2.0", which was never a real released version): a script's own VERSION
    # must track its algorithm's actual pyproject.toml, not drift from it.
    algorithm = _algorithm_name(script_path)
    assert _script_version(script_path) == _pyproject_version(algorithm)


@pytest.fixture
def images_lock_matching_scripts():
    """Swap the real images.lock for one whose versions match every script's
    current VERSION, for the duration of the subprocess tests below -- restored
    unconditionally afterward.

    Scripts are deliberately kept a step ahead of images.lock (set to the
    version about to be released, AGENTS.md §11): the real, not-yet-released
    lock would otherwise reject every script at validate() before it ever
    reached the login step these tests check for.
    """
    original = IMAGES_LOCK_PATH.read_text()
    fake = {
        "commit": "0" * 40,
        "format": 1,
        "repo_tag": "vtest",
        "images": {
            _algorithm_name(p): {"version": _script_version(p), "digest": "sha256:" + "0" * 64}
            for p in SCRIPT_PATHS
        },
    }
    IMAGES_LOCK_PATH.write_text(json.dumps(fake))
    try:
        yield
    finally:
        IMAGES_LOCK_PATH.write_text(original)


@pytest.fixture
def temp_config_file(monkeypatch):
    """A scripts/config.yaml pointing at the local dev network, for the
    duration of the subprocess tests below -- restored (or removed)
    unconditionally afterward, so a developer's own real config.yaml is never
    disturbed.

    Built from config.example.yaml's own template (REPLACE_ME values swapped
    for the dev network's fixed ones), not a hand-written duplicate, so this
    fixture can't silently drift out of sync with the real template's
    structure.
    """
    original = CONFIG_PATH.read_text() if CONFIG_PATH.exists() else None
    monkeypatch.setenv("MDW_V6_USERNAME", "dev_admin")
    monkeypatch.setenv("MDW_V6_PASSWORD", "ior8ahP7ahqu3ees")
    raw = CONFIG_EXAMPLE_PATH.read_text()
    substitutions = {
        'server_url: "REPLACE_ME"': 'server_url: "http://localhost"',
        "server_port: 443": "server_port: 7601",
        'collaboration_name: "REPLACE_ME"': 'collaboration_name: "mdw-dev"',
        'initiating_org: "REPLACE_ME"': 'initiating_org: "alpha"',
    }
    for old in substitutions:
        assert old in raw, f"config.example.yaml changed ({old!r} not found there); update this fixture"
    dev_config = raw
    for old, new in substitutions.items():
        dev_config = dev_config.replace(old, new)
    CONFIG_PATH.write_text(dev_config)
    try:
        yield
    finally:
        if original is None:
            CONFIG_PATH.unlink()
        else:
            CONFIG_PATH.write_text(original)


@pytest.mark.parametrize("script_path", SCRIPT_PATHS, ids=lambda p: p.name)
def test_script_runs_up_to_the_login_step(script_path, images_lock_matching_scripts, temp_config_file):
    """Runs the real, unmodified script as a subprocess. No dev network runs
    during `make test`, so it's expected to fail at the actual login attempt
    (`client.authenticate()`) -- getting that far proves every earlier step
    (import, STUDY construction, params validation, profile/image resolution)
    succeeded.
    """
    result = subprocess.run(
        [sys.executable, str(script_path)],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=20,
    )
    output = result.stdout + result.stderr
    assert "Could not import" not in output, output
    assert "Invalid study" not in output, output
    assert "Traceback (most recent call last)" not in output, output
    assert "Authentication failed" in output, output
    assert result.returncode == 1


def _run_check_config() -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(SCRIPTS_DIR / "check_config.py")],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=10,
    )


def test_check_config_exits_1_when_fields_are_unfilled(monkeypatch):
    original = CONFIG_PATH.read_text() if CONFIG_PATH.exists() else None
    monkeypatch.setenv("MDW_V6_USERNAME", "dev_admin")
    monkeypatch.setenv("MDW_V6_PASSWORD", "ior8ahP7ahqu3ees")
    CONFIG_PATH.write_text(CONFIG_EXAMPLE_PATH.read_text())  # still has REPLACE_ME placeholders
    try:
        result = _run_check_config()
    finally:
        if original is None:
            CONFIG_PATH.unlink()
        else:
            CONFIG_PATH.write_text(original)

    assert result.returncode == 1
    assert "Still need filling in" in result.stdout


def test_check_config_exits_0_when_everything_is_filled(temp_config_file):
    result = _run_check_config()

    assert result.returncode == 0
    assert "All fields are filled in." in result.stdout
