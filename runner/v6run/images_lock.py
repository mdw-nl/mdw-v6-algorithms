"""Resolves an algorithm+version to a published image reference, from the
`images.lock` this runner release was built with (HANDOFF.md "current phase",
'do' 4/5/6/7).

Bundled as package data (`runner/v6run/images.lock`, written by
`release/build_images_lock.py` and committed into the tagged release commit) --
confirmed live: `hatchling` includes it in the wheel with zero extra packaging
config, a real `uv tool install` from the `v0.0.1-test` tag has it at
`site-packages/v6run/images.lock`. Absent entirely for a workspace/editable dev
install (no release has ever happened in this checkout) -- callers must treat
that as a normal case, not an error.
"""

import importlib.metadata
import importlib.resources
import json
import subprocess
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

#: This repo's own GHCR path (AGENTS.md §9.4: "This library is our own").
GHCR_REPOSITORY = "ghcr.io/mdw-nl/mdw-v6-algorithms"
RELEASES_URL = "https://github.com/mdw-nl/mdw-v6-algorithms/releases"
_LATEST_RELEASE_API_URL = "https://api.github.com/repos/mdw-nl/mdw-v6-algorithms/releases/latest"


class ImagesLockError(Exception):
    """A study's algorithm+version can't be resolved against this runner's
    images.lock -- unknown algorithm, or a version mismatch."""


@dataclass(frozen=True, slots=True)
class ImagesLock:
    repo_tag: str | None
    commit: str | None
    images: dict[str, dict[str, str]]  # name -> {"version": ..., "digest": ...}


def load_images_lock() -> ImagesLock | None:
    """`None` if this runner has no bundled images.lock -- always true for a
    workspace/editable dev install, since no release has happened in it yet."""
    try:
        text = importlib.resources.files("v6run").joinpath("images.lock").read_text()
    except FileNotFoundError:
        return None
    data = json.loads(text)
    return ImagesLock(repo_tag=data.get("repo_tag"), commit=data.get("commit"), images=data["images"])


def resolve_image_reference(lock: ImagesLock, algorithm: str, version: str) -> str:
    """`ghcr.io/.../<algorithm>@sha256:<digest>` for `algorithm`'s `version` in
    `lock`, or raises `ImagesLockError` with a clear, actionable message.

    Deliberately does not try to name the exact other runner release that has a
    mismatched version: a single images.lock only ever records the versions
    current as of *this* release, not a full history of every past one -- see
    the error message's pointer to the releases page instead.
    """
    release_name = lock.repo_tag or "this runner release"
    entry = lock.images.get(algorithm)
    if entry is None:
        raise ImagesLockError(f"{release_name} doesn't know about an algorithm named '{algorithm}' at all.")
    if entry["version"] != version:
        raise ImagesLockError(
            f"{release_name} only knows '{algorithm}' version '{entry['version']}', but the "
            f"study asks for '{version}'. If this is an older study you need to rerun exactly, "
            f"check {RELEASES_URL} for the runner release that was current when it was written "
            "-- its own images.lock will have this version. If you meant to use the current "
            f"version, change the study's 'version' to '{entry['version']}'."
        )
    return f"{GHCR_REPOSITORY}/{algorithm}@{entry['digest']}"


def installed_runner_commit() -> str | None:
    """The exact git commit `v6run` was installed from, straight from the PEP 610
    `direct_url.json` that `uv`/`pip` write alongside the package metadata for any
    VCS install -- a release tag, a branch, or a bare SHA all record their resolved
    `commit_id` here. This is more precise than `images.lock`'s own `repo_tag`:
    that only names the *release* a lock file was built for, which is stale for an
    install done straight off `main` if commits landed there since (e.g. `uv tool
    install .../mdw-v6-algorithms@main#subdirectory=runner`) -- exactly what caused
    `run_info.json` to report the wrong runner identity.

    Falls back to `git rev-parse HEAD` of the checkout this file lives in when
    there's no `direct_url.json` VCS info -- an editable/workspace install (`uv
    sync`, what a clone of this repo always uses, including `scripts/*.py`,
    AGENTS.md §9.4) isn't VCS-resolved, so without this fallback `run_info.json`
    reported `runner_commit: null` for every run made straight from a clone.

    `None` only if neither works at all: a wheel install with no `direct_url.json`
    that also isn't inside a git checkout, or git itself isn't available.
    """
    try:
        text = importlib.metadata.distribution("v6run").read_text("direct_url.json")
    except importlib.metadata.PackageNotFoundError:
        text = None
    if text is not None:
        commit = json.loads(text).get("vcs_info", {}).get("commit_id")
        if commit:
            return commit
    return _git_head_commit()


def _git_head_commit() -> str | None:
    """`git rev-parse HEAD` run from this file's own directory -- for an editable
    install this resolves inside the real checkout; for anything else (a wheel
    install, or no git available) it just fails cleanly, never raises.
    """
    try:
        result = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=Path(__file__).resolve().parent,
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    return result.stdout.strip()


def check_for_newer_release(lock: ImagesLock | None, *, timeout_s: float = 2.0) -> str | None:
    """A one-line notice if a newer runner release exists than the one this
    process was installed from, or `None`. Advisory only -- never raises: no
    internet, GitHub being unreachable, or a rate limit should all just silently
    skip this, never block or fail an otherwise-successful run.
    """
    if lock is None or not lock.repo_tag:
        return None
    try:
        request = urllib.request.Request(
            _LATEST_RELEASE_API_URL, headers={"Accept": "application/vnd.github+json"}
        )
        with urllib.request.urlopen(request, timeout=timeout_s) as response:  # noqa: S310
            latest_tag = json.loads(response.read())["tag_name"]
    except (urllib.error.URLError, TimeoutError, OSError, ValueError, KeyError):
        return None
    if latest_tag and latest_tag != lock.repo_tag:
        if _git_head_commit() is not None:
            # Running from a clone (every scripts/*.py use, and any editable/
            # workspace dev install, AGENTS.md §9.4) -- `uv tool install` isn't
            # how this install gets updated, `git pull` is.
            upgrade = "git pull"
        else:
            upgrade = (
                f'uv tool install --force "git+https://github.com/mdw-nl/mdw-v6-algorithms@'
                f'{latest_tag}#subdirectory=runner"'
            )
        return f"A newer runner release exists ({latest_tag}, you have {lock.repo_tag}). To use it: {upgrade}"
    return None
