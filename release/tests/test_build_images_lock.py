import json
from unittest.mock import patch

import build_images_lock as bil
import pytest


@pytest.fixture
def fake_repo(tmp_path, monkeypatch):
    """A fabricated `algorithms/<name>/pyproject.toml` tree + v6core/versions.toml,
    so tests don't depend on (or break against) this repo's real, ever-changing
    version numbers."""
    algorithms_dir = tmp_path / "algorithms"
    for name, version in [("alpha_algo", "1.0.0"), ("beta_algo", "2.3.0")]:
        algo_dir = algorithms_dir / name
        algo_dir.mkdir(parents=True)
        (algo_dir / "pyproject.toml").write_text(f'[project]\nname = "{name}"\nversion = "{version}"\n')

    v6core_pyproject = tmp_path / "v6core_pyproject.toml"
    v6core_pyproject.write_text('[project]\nname = "v6core"\nversion = "9.9.9"\n')

    versions_toml = tmp_path / "versions.toml"
    versions_toml.write_text('[vantage6]\nversion = "4.14.0"\n')

    monkeypatch.setattr(bil, "ALGORITHMS_DIR", algorithms_dir)
    monkeypatch.setattr(bil, "V6CORE_PYPROJECT", v6core_pyproject)
    monkeypatch.setattr(bil, "VERSIONS_TOML", versions_toml)
    return algorithms_dir


def test_algorithm_names_lists_every_algorithm_with_a_pyproject(fake_repo):
    assert bil.algorithm_names() == ["alpha_algo", "beta_algo"]


def test_algorithm_version_reads_pyproject_toml(fake_repo):
    assert bil.algorithm_version("alpha_algo") == "1.0.0"
    assert bil.algorithm_version("beta_algo") == "2.3.0"


def test_v6core_and_vantage6_versions(fake_repo):
    assert bil.v6core_version() == "9.9.9"
    assert bil.vantage6_version() == "4.14.0"


def test_load_lock_returns_empty_shape_when_file_is_missing(tmp_path):
    lock = bil.load_lock(tmp_path / "does-not-exist.lock")
    assert lock == {"format": 1, "images": {}}


def test_load_lock_rejects_an_unsupported_format(tmp_path):
    path = tmp_path / "images.lock"
    path.write_text(json.dumps({"format": 2, "images": {}}))
    with pytest.raises(ValueError, match="unsupported"):
        bil.load_lock(path)


def test_plan_is_everything_when_there_is_no_previous_lock(fake_repo):
    assert bil.plan({"format": 1, "images": {}}) == ["alpha_algo", "beta_algo"]


def test_plan_skips_algorithms_whose_version_is_unchanged(fake_repo):
    previous = {
        "format": 1,
        "images": {
            "alpha_algo": {"version": "1.0.0", "digest": "sha256:" + "a" * 64},
            "beta_algo": {"version": "2.2.0", "digest": "sha256:" + "b" * 64},  # stale -- will be released
        },
    }
    assert bil.plan(previous) == ["beta_algo"]


def test_parse_pushed_digest_extracts_the_digest_line():
    output = (
        "The push refers to repository [localhost:5151/alpha_algo]\ndev: digest: sha256:"
        + "c" * 64
        + " size: 856\n"
    )
    assert bil.parse_pushed_digest(output) == "sha256:" + "c" * 64


def test_parse_pushed_digest_raises_clearly_when_absent():
    with pytest.raises(ValueError, match="Could not find a digest"):
        bil.parse_pushed_digest("no digest here")


def test_build_lock_carries_forward_unchanged_and_releases_the_rest(fake_repo):
    previous = {
        "format": 1,
        "images": {
            "alpha_algo": {"version": "1.0.0", "digest": "sha256:" + "a" * 64},
            "beta_algo": {"version": "2.2.0", "digest": "sha256:" + "b" * 64},
        },
    }

    with patch.object(bil, "build_and_push", return_value="sha256:" + "f" * 64) as fake_build:
        new_lock = bil.build_lock("ghcr.io/org/repo", previous, commit="abc123", repo_tag="v1.0.0")

    fake_build.assert_called_once_with("beta_algo", "2.3.0", "ghcr.io/org/repo", "abc123")
    assert new_lock["images"]["alpha_algo"] == {"version": "1.0.0", "digest": "sha256:" + "a" * 64}
    assert new_lock["images"]["beta_algo"] == {"version": "2.3.0", "digest": "sha256:" + "f" * 64}
    assert new_lock["repo_tag"] == "v1.0.0"
    assert new_lock["commit"] == "abc123"


def test_build_lock_with_an_empty_plan_is_a_runner_only_release(fake_repo):
    # A release where no algorithm's version changed (e.g. a runner-only release,
    # HANDOFF.md "current phase" work item 8a) must still carry every entry forward
    # unchanged and write the new repo_tag/commit -- it's a normal case, not an
    # error, and `release.yml` no longer refuses it.
    previous = {
        "format": 1,
        "images": {
            "alpha_algo": {"version": "1.0.0", "digest": "sha256:" + "a" * 64},
            "beta_algo": {"version": "2.3.0", "digest": "sha256:" + "b" * 64},
        },
    }

    with patch.object(bil, "build_and_push") as fake_build:
        new_lock = bil.build_lock("ghcr.io/org/repo", previous, commit="def456", repo_tag="v1.1.0")

    fake_build.assert_not_called()
    assert new_lock["images"] == previous["images"]
    assert new_lock["repo_tag"] == "v1.1.0"
    assert new_lock["commit"] == "def456"


def test_build_lock_raises_clearly_when_an_unreleased_algorithm_has_no_lock_entry(fake_repo):
    # Forces `plan()` to say "nothing needs releasing" (not reachable through a real
    # `previous_lock`, which would naturally include alpha_algo in the plan when its
    # entry is missing) -- this isolates `build_lock`'s own defensive assertion,
    # which exists for the case a previous lock is stale in some way `plan()` alone
    # wouldn't catch.
    previous = {"format": 1, "images": {"beta_algo": {"version": "2.3.0", "digest": "sha256:" + "b" * 64}}}
    with patch.object(bil, "plan", return_value=[]):
        with pytest.raises(AssertionError, match="no previous images.lock entry"):
            bil.build_lock("ghcr.io/org/repo", previous, commit="abc123", repo_tag="v1.0.0")


def test_build_and_push_adopts_an_already_published_tag_instead_of_rebuilding(monkeypatch, capsys):
    # Regression test: a real release run pushed 4/6 images successfully, crashed
    # on a 5th, and -- because images.lock was never written -- a retry would
    # otherwise try to rebuild all six and immediately refuse on the four that, by
    # the time of the retry, already exist. Adopting instead of refusing is what
    # makes that retry possible at all.
    monkeypatch.setattr(bil, "remote_tag_exists", lambda ref: True)
    monkeypatch.setattr(bil, "resolve_existing_digest", lambda ref: "sha256:" + "e" * 64)
    with patch.object(bil, "subprocess") as fake_subprocess:
        digest = bil.build_and_push("alpha_algo", "1.0.0", "ghcr.io/org/repo", "abc123")

    assert digest == "sha256:" + "e" * 64
    fake_subprocess.run.assert_not_called()  # never rebuilds or pushes
    assert "already exists" in capsys.readouterr().out


def test_push_with_retries_succeeds_after_a_transient_failure(monkeypatch):
    monkeypatch.setattr(bil.time, "sleep", lambda _seconds: None)
    attempts = []

    def fake_run(cmd, **kwargs):
        from types import SimpleNamespace

        attempts.append(cmd)
        if len(attempts) == 1:
            return SimpleNamespace(returncode=1, stdout="", stderr="error from registry: denied")
        return SimpleNamespace(
            returncode=0, stdout="dev: digest: sha256:" + "d" * 64 + " size: 1\n", stderr=""
        )

    monkeypatch.setattr(bil.subprocess, "run", fake_run)

    digest = bil._push_with_retries("ghcr.io/org/repo/alpha_algo:1.0.0")

    assert digest == "sha256:" + "d" * 64
    assert len(attempts) == 2


def test_push_with_retries_raises_with_full_output_after_exhausting_attempts(monkeypatch):
    monkeypatch.setattr(bil.time, "sleep", lambda _seconds: None)

    def always_fails(cmd, **kwargs):
        from types import SimpleNamespace

        return SimpleNamespace(returncode=1, stdout="", stderr="error from registry: denied")

    monkeypatch.setattr(bil.subprocess, "run", always_fails)

    with pytest.raises(RuntimeError, match="denied"):
        bil._push_with_retries("ghcr.io/org/repo/alpha_algo:1.0.0")
