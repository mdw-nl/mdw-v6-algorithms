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


@pytest.fixture
def fake_release_tree(tmp_path, monkeypatch):
    """A fabricated scripts/, examples/studies/ and README.md tree, so
    sync-versions tests don't depend on (or break against) this repo's own
    real, ever-changing files."""
    scripts_dir = tmp_path / "scripts"
    scripts_dir.mkdir()
    (scripts_dir / "run_alpha_algo.py").write_text(
        'VERSION = "1.0.0"  # a released version of this image -- see runner/v6run/images.lock\n'
    )
    (scripts_dir / "run_beta_algo.py").write_text(
        'VERSION = "2.2.0"  # a released version of this image -- see runner/v6run/images.lock\n'
    )

    studies_dir = tmp_path / "examples" / "studies"
    studies_dir.mkdir(parents=True)
    (studies_dir / "alpha_algo.yaml").write_text(
        "study_format: 1\nprofile: dev\nalgorithm: alpha_algo\nversion: 1.0.0\noutput: results/alpha_algo\n"
    )
    # A second study for the SAME algorithm as another one, under an unrelated
    # filename -- the real repo's logistic_regression_admm.yaml is exactly this
    # shape (algorithm: logistic_regression, not "logistic_regression_admm").
    (studies_dir / "beta_algo_variant.yaml").write_text(
        "study_format: 1\nprofile: dev\nalgorithm: beta_algo\nversion: 2.2.0\noutput: results/beta_algo\n"
    )

    readme_path = tmp_path / "README.md"
    readme_path.write_text(
        "## Install\n\n"
        '```bash\nuv tool install "git+https://github.com/mdw-nl/mdw-v6-algorithms@'
        'v1.0.0#subdirectory=runner"\n```\n\n'
        "Upgrading:\n\n"
        '```bash\nuv tool install --force "git+https://github.com/mdw-nl/mdw-v6-algorithms@'
        'v<new-version>#subdirectory=runner"\n```\n'
    )

    monkeypatch.setattr(bil, "SCRIPTS_DIR", scripts_dir)
    monkeypatch.setattr(bil, "EXAMPLES_STUDIES_DIR", studies_dir)
    monkeypatch.setattr(bil, "README_PATH", readme_path)
    return {"scripts_dir": scripts_dir, "studies_dir": studies_dir, "readme_path": readme_path}


_SYNC_SAMPLE_LOCK = {
    "format": 1,
    "repo_tag": "v1.1.0",
    "commit": "abc123",
    "images": {
        "alpha_algo": {"version": "1.1.0", "digest": "sha256:" + "a" * 64},  # bumped
        "beta_algo": {"version": "2.2.0", "digest": "sha256:" + "b" * 64},  # unchanged
    },
}


def test_is_prerelease():
    assert bil._is_prerelease("v1.1.0") is False
    assert bil._is_prerelease("v1.1.0+build.5") is False  # build metadata, not a pre-release
    assert bil._is_prerelease("v1.1.0-rc.1") is True
    assert bil._is_prerelease("v1.1.0-test") is True
    assert bil._is_prerelease("v1.1.0-rc.1+build.5") is True


def test_sync_script_versions_updates_only_mismatched_scripts(fake_release_tree):
    changed = bil.sync_script_versions(_SYNC_SAMPLE_LOCK)

    assert [p.name for p in changed] == ["run_alpha_algo.py"]
    updated = (fake_release_tree["scripts_dir"] / "run_alpha_algo.py").read_text()
    assert 'VERSION = "1.1.0"' in updated
    assert "images.lock" in updated  # trailing comment preserved
    assert 'VERSION = "2.2.0"' in (fake_release_tree["scripts_dir"] / "run_beta_algo.py").read_text()


def test_sync_script_versions_skips_an_algorithm_with_no_lock_entry(fake_release_tree):
    (fake_release_tree["scripts_dir"] / "run_gamma_algo.py").write_text('VERSION = "0.1.0"\n')

    changed = bil.sync_script_versions(_SYNC_SAMPLE_LOCK)

    assert "run_gamma_algo.py" not in [p.name for p in changed]
    assert 'VERSION = "0.1.0"' in (fake_release_tree["scripts_dir"] / "run_gamma_algo.py").read_text()


def test_sync_example_study_versions_keys_off_the_algorithm_field_not_filename(fake_release_tree):
    changed = bil.sync_example_study_versions(_SYNC_SAMPLE_LOCK)

    assert [p.name for p in changed] == ["alpha_algo.yaml"]
    assert "version: 1.1.0" in (fake_release_tree["studies_dir"] / "alpha_algo.yaml").read_text()
    # beta_algo's version didn't change, so its oddly-named study file (matching
    # logistic_regression_admm.yaml's real shape) is correctly left alone.
    assert "version: 2.2.0" in (fake_release_tree["studies_dir"] / "beta_algo_variant.yaml").read_text()


def test_sync_readme_install_version_updates_the_first_command_only(fake_release_tree):
    changed = bil.sync_readme_install_version(_SYNC_SAMPLE_LOCK)

    assert changed == [fake_release_tree["readme_path"]]
    text = fake_release_tree["readme_path"].read_text()
    assert "mdw-v6-algorithms@v1.1.0#subdirectory=runner" in text
    # The placeholder in the second (upgrade) command must never be touched.
    assert "mdw-v6-algorithms@v<new-version>#subdirectory=runner" in text


def test_sync_readme_install_version_is_a_noop_for_a_prerelease(fake_release_tree):
    prerelease_lock = {**_SYNC_SAMPLE_LOCK, "repo_tag": "v1.1.0-rc.1"}

    changed = bil.sync_readme_install_version(prerelease_lock)

    assert changed == []
    assert "mdw-v6-algorithms@v1.0.0#subdirectory=runner" in fake_release_tree["readme_path"].read_text()
