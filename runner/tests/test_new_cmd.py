import importlib.metadata

import pytest
import yaml

from v6run.images_lock import load_images_lock
from v6run.new_cmd import NewStudyError, render_template, run_new
from v6run.study import Study


def test_render_template_includes_the_envelope_fields():
    content = render_template("descriptive_statistics", profile="myproject")

    assert "study_format: 1" in content
    assert "profile: myproject" in content
    assert "algorithm: descriptive_statistics" in content
    assert "output: results/descriptive_statistics" in content


def test_render_template_takes_the_version_from_images_lock_not_the_installed_package():
    # This repo's own bundled images.lock (real, committed by the v0.0.1-test
    # release) names a version for descriptive_statistics -- `new` must prefer
    # that over whatever happens to be installed, since that's the version `run`
    # will actually accept (HANDOFF.md "current phase", work item 5).
    lock = load_images_lock()
    assert lock is not None
    expected_version = lock.images["descriptive_statistics"]["version"]

    content = render_template("descriptive_statistics", profile="dev")

    assert f"version: {expected_version}" in content


def test_render_template_falls_back_to_the_installed_version_when_lock_has_no_entry(monkeypatch):
    from v6run.images_lock import ImagesLock

    fake_lock = ImagesLock(repo_tag="v0.0.1-test", commit="deadbeef", images={})
    monkeypatch.setattr("v6run.new_cmd.load_images_lock", lambda: fake_lock)

    content = render_template("descriptive_statistics", profile="dev")

    assert f"version: {importlib.metadata.version('descriptive_statistics')}" in content


def test_render_template_skips_organizations_in_the_params_block():
    # Study's own top-level `organizations` field already covers this (AGENTS.md
    # §9.5) -- it must not also show up inside `params:`. `min_organizations` (a
    # genuinely different, algorithm-level field) must still be there.
    content = render_template("logistic_regression")
    params_lines = content.split("params:", 1)[1].splitlines()
    assert not any(line.strip().lstrip("#").strip().startswith("organizations:") for line in params_lines)
    assert any("min_organizations:" in line for line in params_lines)


def test_render_template_shows_required_fields_uncommented_with_a_placeholder():
    content = render_template("logistic_regression")
    assert "  predictor_cols: []  # REQUIRED:" in content
    assert '  outcome_col: ""  # REQUIRED:' in content


def test_render_template_comments_out_optional_fields_with_their_default():
    content = render_template("logistic_regression")
    assert "  # min_organizations: 1  #" in content
    assert "  # l1_penalty: 0.0  #" in content


def test_render_template_unknown_algorithm_raises_clear_error():
    with pytest.raises(NewStudyError, match="not-a-real-algorithm"):
        render_template("not-a-real-algorithm")


def test_render_template_filled_in_actually_validates(tmp_path, monkeypatch):
    """Not just "does it parse" -- the generated shape must round-trip through the
    exact same `Study`/params validation `v6run validate` runs."""
    content = render_template("descriptive_statistics", profile="dev")
    data = yaml.safe_load(content)
    data["collaboration"] = "demo"
    data["initiating_org"] = "alpha"
    data["params"]["statistics"] = {"age": {"stats": ["mean"]}}

    study = Study.model_validate(data)
    assert study.algorithm == "descriptive_statistics"
    assert study.study_format == 1


def test_run_new_writes_a_file(tmp_path):
    out = tmp_path / "study.yaml"
    exit_code = run_new("descriptive_statistics", str(out), profile="dev")

    assert exit_code == 0
    assert out.exists()
    assert "algorithm: descriptive_statistics" in out.read_text()


def test_run_new_unknown_algorithm_reports_an_error_and_writes_nothing(tmp_path, capsys):
    out = tmp_path / "study.yaml"
    exit_code = run_new("not-a-real-algorithm", str(out), profile="dev")

    assert exit_code == 1
    assert not out.exists()
    assert "Error" in capsys.readouterr().out
