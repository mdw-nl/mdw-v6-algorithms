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
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = REPO_ROOT / "scripts"
EXAMPLES_STUDIES_DIR = REPO_ROOT / "examples" / "studies"
README_PATH = REPO_ROOT / "README.md"
IMAGES_LOCK_PATH = REPO_ROOT / "runner" / "v6run" / "images.lock"
CONFIG_PATH = SCRIPTS_DIR / "config.yaml"
CONFIG_EXAMPLE_PATH = SCRIPTS_DIR / "config.example.yaml"

SCRIPT_PATHS = sorted(SCRIPTS_DIR.glob("run_*.py"))
STUDY_PATHS = sorted(EXAMPLES_STUDIES_DIR.glob("*.yaml"))


def _algorithm_name(script_path: Path) -> str:
    return script_path.stem.removeprefix("run_")


def _script_version(script_path: Path) -> str:
    match = re.search(r'^VERSION = "([^"]+)"', script_path.read_text(), re.MULTILINE)
    assert match, f"{script_path} has no VERSION constant"
    return match.group(1)


def _study_algorithm_and_version(study_path: Path) -> tuple[str, str]:
    text = study_path.read_text()
    algorithm = re.search(r"^algorithm:\s*(\S+)", text, re.MULTILINE)
    version = re.search(r"^version:\s*(\S+)", text, re.MULTILINE)
    assert algorithm and version, f"{study_path} has no 'algorithm:'/'version:' field"
    return algorithm.group(1), version.group(1)


def _images_lock_version(algorithm: str) -> str:
    lock = json.loads(IMAGES_LOCK_PATH.read_text())
    assert algorithm in lock["images"], f"images.lock has no entry for '{algorithm}'"
    return lock["images"][algorithm]["version"]


@pytest.mark.parametrize("script_path", SCRIPT_PATHS, ids=lambda p: p.name)
def test_script_version_matches_images_lock(script_path):
    # release.yml's sync-versions step keeps this in sync at every release, so
    # developers never hand-bump it -- a script on main always targets an image
    # that's actually been released, including in the gap between an algorithm's
    # pyproject.toml version bump and the release that actually ships it.
    algorithm = _algorithm_name(script_path)
    assert _script_version(script_path) == _images_lock_version(algorithm)


@pytest.mark.parametrize("study_path", STUDY_PATHS, ids=lambda p: p.name)
def test_example_study_version_matches_images_lock(study_path):
    algorithm, version = _study_algorithm_and_version(study_path)
    assert version == _images_lock_version(algorithm)


def test_readme_install_command_matches_images_lock_repo_tag():
    # The README's first install command (a real pinned tag, unlike its other
    # two mentions of this URL, which use a literal "<new-version>"/"<old-version>"
    # placeholder) must track the actual latest release -- release.yml's
    # sync-versions step updates it for every final (non pre-release) release.
    lock = json.loads(IMAGES_LOCK_PATH.read_text())
    repo_tag = lock["repo_tag"]
    # A pre-release (-rc.1, -test, ...) never touches the README -- it keeps
    # naming the last final release on purpose (sync_readme_install_version's
    # own behavior). Without this skip, cutting a pre-release ahead of a final
    # one would make `main` red and block that final release.
    if "-" in repo_tag.split("+", 1)[0]:
        pytest.skip(
            f"images.lock's repo_tag ({repo_tag!r}) is a pre-release; README keeps the last final one"
        )
    match = re.search(
        r'uv tool install "git\+https://github\.com/mdw-nl/mdw-v6-algorithms@(v\S+?)#subdirectory=runner"',
        README_PATH.read_text(),
    )
    assert match, "README.md's first install command not found"
    assert match.group(1) == repo_tag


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
def test_script_runs_up_to_the_login_step(script_path, temp_config_file):
    """Runs the real, unmodified script as a subprocess, against the real,
    committed images.lock -- no faking needed, since release.yml's sync-versions
    step keeps every script's VERSION equal to it already. No dev network runs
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
