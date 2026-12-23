import importlib.metadata
import json
import re
from unittest.mock import MagicMock

import pytest

from v6run.images_lock import (
    ImagesLock,
    ImagesLockError,
    _git_head_commit,
    check_for_newer_release,
    installed_runner_commit,
    load_images_lock,
    resolve_image_reference,
)


def test_load_images_lock_returns_none_when_no_file_is_bundled(monkeypatch):
    fake_files = MagicMock()
    fake_files.joinpath.return_value.read_text.side_effect = FileNotFoundError
    monkeypatch.setattr("v6run.images_lock.importlib.resources.files", lambda _pkg: fake_files)

    assert load_images_lock() is None


def test_load_images_lock_parses_a_bundled_file(monkeypatch):
    contents = json.dumps(
        {
            "format": 1,
            "repo_tag": "v1.2.3",
            "commit": "abc123",
            "images": {"descriptive_statistics": {"version": "0.1.0", "digest": "sha256:" + "a" * 64}},
        }
    )
    fake_files = MagicMock()
    fake_files.joinpath.return_value.read_text.return_value = contents
    monkeypatch.setattr("v6run.images_lock.importlib.resources.files", lambda _pkg: fake_files)

    lock = load_images_lock()

    assert lock is not None
    assert lock.repo_tag == "v1.2.3"
    assert lock.commit == "abc123"
    assert lock.images["descriptive_statistics"]["version"] == "0.1.0"


def test_load_images_lock_against_the_real_bundled_file():
    # This repo's own runner/v6run/images.lock, written by a real release (as of
    # writing, v1.0.0) -- not a fabricated fixture, confirms the actual packaged
    # file parses with this exact schema. Checks shape, not an exact pinned
    # version/tag: those change on every release, which would otherwise make this
    # test fail on a schedule unrelated to anything it's actually meant to catch.
    lock = load_images_lock()
    assert lock is not None
    assert lock.repo_tag is not None
    assert re.fullmatch(r"v\d+\.\d+\.\d+(-[0-9A-Za-z.-]+)?(\+[0-9A-Za-z.-]+)?", lock.repo_tag)
    assert "logistic_regression" in lock.images
    assert re.fullmatch(r"\d+\.\d+\.\d+", lock.images["logistic_regression"]["version"])
    assert lock.images["logistic_regression"]["digest"].startswith("sha256:")


def test_installed_runner_commit_reads_the_vcs_commit_from_direct_url_json(monkeypatch):
    direct_url = json.dumps(
        {
            "url": "https://github.com/mdw-nl/mdw-v6-algorithms.git",
            "vcs_info": {"vcs": "git", "requested_revision": "main", "commit_id": "f" * 40},
        }
    )
    fake_distribution = MagicMock()
    fake_distribution.read_text.return_value = direct_url
    monkeypatch.setattr("v6run.images_lock.importlib.metadata.distribution", lambda _name: fake_distribution)

    assert installed_runner_commit() == "f" * 40


def test_installed_runner_commit_is_none_without_vcs_info_or_git(monkeypatch):
    # An editable/workspace install's direct_url.json has `dir_info`, not `vcs_info`.
    # Also no git fallback here (monkeypatched away) -- a wheel install with
    # neither, HANDOFF.md's one truly unknowable case.
    direct_url = json.dumps({"url": "file:///workspace/runner", "dir_info": {"editable": True}})
    fake_distribution = MagicMock()
    fake_distribution.read_text.return_value = direct_url
    monkeypatch.setattr("v6run.images_lock.importlib.metadata.distribution", lambda _name: fake_distribution)
    monkeypatch.setattr("v6run.images_lock._git_head_commit", lambda: None)

    assert installed_runner_commit() is None


def test_installed_runner_commit_is_none_when_direct_url_json_is_absent_and_no_git(monkeypatch):
    fake_distribution = MagicMock()
    fake_distribution.read_text.return_value = None
    monkeypatch.setattr("v6run.images_lock.importlib.metadata.distribution", lambda _name: fake_distribution)
    monkeypatch.setattr("v6run.images_lock._git_head_commit", lambda: None)

    assert installed_runner_commit() is None


def test_installed_runner_commit_is_none_when_package_metadata_is_missing_and_no_git(monkeypatch):
    def _raise(_name):
        raise importlib.metadata.PackageNotFoundError

    monkeypatch.setattr("v6run.images_lock.importlib.metadata.distribution", _raise)
    monkeypatch.setattr("v6run.images_lock._git_head_commit", lambda: None)

    assert installed_runner_commit() is None


def test_installed_runner_commit_falls_back_to_git_for_an_editable_install(monkeypatch):
    # The actual bug this fixes: `scripts/*.py` always runs from an editable/
    # workspace install (a clone, AGENTS.md §9.4) -- without the git fallback,
    # run_info.json reported `runner_commit: null` for every run made that way.
    direct_url = json.dumps({"url": "file:///workspace/runner", "dir_info": {"editable": True}})
    fake_distribution = MagicMock()
    fake_distribution.read_text.return_value = direct_url
    monkeypatch.setattr("v6run.images_lock.importlib.metadata.distribution", lambda _name: fake_distribution)
    monkeypatch.setattr("v6run.images_lock._git_head_commit", lambda: "f" * 40)

    assert installed_runner_commit() == "f" * 40


def test_git_head_commit_resolves_against_this_real_checkout():
    # Not mocked: confirms `git rev-parse HEAD` actually runs and returns a real
    # commit hash from the checkout this test itself lives in.
    commit = _git_head_commit()
    assert commit is not None
    assert re.fullmatch(r"[0-9a-f]{40}", commit)


def test_git_head_commit_is_none_without_git_available(monkeypatch):
    def _raise(*_args, **_kwargs):
        raise FileNotFoundError("git not found")

    monkeypatch.setattr("v6run.images_lock.subprocess.run", _raise)

    assert _git_head_commit() is None


def test_git_head_commit_is_none_outside_a_git_checkout(monkeypatch):
    class _NotAGitRepo:
        returncode = 128
        stdout = ""
        stderr = "fatal: not a git repository (or any of the parent directories): .git"

    monkeypatch.setattr("v6run.images_lock.subprocess.run", lambda *_a, **_kw: _NotAGitRepo())

    assert _git_head_commit() is None


@pytest.fixture
def sample_lock() -> ImagesLock:
    return ImagesLock(
        repo_tag="v1.0.0",
        commit="abc123",
        images={"descriptive_statistics": {"version": "0.1.0", "digest": "sha256:" + "a" * 64}},
    )


def test_resolve_image_reference_builds_the_digest_pinned_ghcr_ref(sample_lock):
    ref = resolve_image_reference(sample_lock, "descriptive_statistics", "0.1.0")
    assert ref == "ghcr.io/mdw-nl/mdw-v6-algorithms/descriptive_statistics@sha256:" + "a" * 64


def test_resolve_image_reference_raises_clearly_for_an_unknown_algorithm(sample_lock):
    with pytest.raises(ImagesLockError, match="doesn't know about an algorithm named 'not_real'"):
        resolve_image_reference(sample_lock, "not_real", "0.1.0")


def test_resolve_image_reference_raises_clearly_on_a_version_mismatch(sample_lock):
    with pytest.raises(ImagesLockError, match="only knows 'descriptive_statistics' version '0.1.0'"):
        resolve_image_reference(sample_lock, "descriptive_statistics", "9.9.9")


def test_check_for_newer_release_returns_none_when_lock_is_missing():
    assert check_for_newer_release(None) is None


def test_check_for_newer_release_returns_none_when_repo_tag_is_missing():
    lock = ImagesLock(repo_tag=None, commit=None, images={})
    assert check_for_newer_release(lock) is None


def test_check_for_newer_release_returns_none_on_any_network_error(monkeypatch, sample_lock):
    def _raise(*_args, **_kwargs):
        raise OSError("network unreachable")

    monkeypatch.setattr("v6run.images_lock.urllib.request.urlopen", _raise)

    assert check_for_newer_release(sample_lock) is None


def test_check_for_newer_release_notices_a_newer_tag_from_a_vcs_install(monkeypatch, sample_lock):
    response = MagicMock()
    response.read.return_value = json.dumps({"tag_name": "v2.0.0"}).encode()
    response.__enter__.return_value = response
    monkeypatch.setattr("v6run.images_lock.urllib.request.urlopen", lambda *a, **k: response)
    monkeypatch.setattr("v6run.images_lock._git_head_commit", lambda: None)

    notice = check_for_newer_release(sample_lock)

    assert notice is not None
    assert "v2.0.0" in notice
    assert "v1.0.0" in notice
    assert "uv tool install --force" in notice


def test_check_for_newer_release_suggests_git_pull_from_a_clone(monkeypatch, sample_lock):
    # Every scripts/*.py run (AGENTS.md §9.4) is from a clone -- `uv tool install`
    # isn't how that install gets updated.
    response = MagicMock()
    response.read.return_value = json.dumps({"tag_name": "v2.0.0"}).encode()
    response.__enter__.return_value = response
    monkeypatch.setattr("v6run.images_lock.urllib.request.urlopen", lambda *a, **k: response)
    monkeypatch.setattr("v6run.images_lock._git_head_commit", lambda: "f" * 40)

    notice = check_for_newer_release(sample_lock)

    assert notice is not None
    assert "git pull" in notice
    assert "uv tool install" not in notice


def test_check_for_newer_release_is_silent_when_already_on_the_latest(monkeypatch, sample_lock):
    response = MagicMock()
    response.read.return_value = json.dumps({"tag_name": "v1.0.0"}).encode()
    response.__enter__.return_value = response
    monkeypatch.setattr("v6run.images_lock.urllib.request.urlopen", lambda *a, **k: response)

    assert check_for_newer_release(sample_lock) is None
