import yaml

from v6run.validate import validate


def test_valid_study_validates_cleanly(study_file):
    result = validate(str(study_file))
    assert result.ok
    assert result.problems == []
    assert result.study is not None


def test_valid_study_dict_validates_cleanly(study_dict):
    # scripts/*.py (AGENTS.md §9.4) pass a dict directly, with no YAML file at all.
    result = validate(study_dict)
    assert result.ok
    assert result.problems == []
    assert result.study is not None


def test_invalid_params_in_a_dict_are_all_reported(study_dict):
    study_dict["params"] = {"statistics": {"age": {"stats": ["not_a_real_statistic"]}}, "min_rows": -5}

    result = validate(study_dict)

    assert not result.ok
    assert len(result.problems) >= 1


def test_invalid_params_are_all_reported(tmp_path, study_dict):
    study_dict["params"] = {"statistics": {"age": {"stats": ["not_a_real_statistic"]}}, "min_rows": -5}
    path = tmp_path / "study.yaml"
    path.write_text(yaml.safe_dump(study_dict))

    result = validate(str(path))

    assert not result.ok
    assert len(result.problems) >= 1


def test_malformed_study_file_is_reported_not_raised(tmp_path, study_dict):
    study_dict["version"] = "latest"
    path = tmp_path / "study.yaml"
    path.write_text(yaml.safe_dump(study_dict))

    result = validate(str(path))

    assert not result.ok
    assert any("latest" in p.lower() or "version" in p.lower() for p in result.problems)


def test_unknown_algorithm_is_reported_not_raised(tmp_path, study_dict):
    study_dict["algorithm"] = "does_not_exist"
    path = tmp_path / "study.yaml"
    path.write_text(yaml.safe_dump(study_dict))

    result = validate(str(path))

    assert not result.ok
    assert any("does_not_exist" in p for p in result.problems)


def test_version_not_in_images_lock_is_reported_not_left_for_run_to_discover(tmp_path, study_dict):
    # A study whose params are otherwise perfectly valid must still fail validate
    # if `run` would refuse it later over an unreleased/mismatched version --
    # "9.9.9" is never going to be the real, committed `descriptive_statistics`
    # version in `images.lock` (see conftest.py's study_dict fixture).
    study_dict["version"] = "9.9.9"
    path = tmp_path / "study.yaml"
    path.write_text(yaml.safe_dump(study_dict))

    result = validate(str(path))

    assert not result.ok
    assert any("9.9.9" in p for p in result.problems)


def test_image_override_skips_the_images_lock_check(tmp_path, study_dict):
    study_dict["version"] = "9.9.9"
    study_dict["image"] = "ghcr.io/mdw-nl/mdw-v6-algorithms/dev/descriptive_statistics:sha-abc123"
    path = tmp_path / "study.yaml"
    path.write_text(yaml.safe_dump(study_dict))

    result = validate(str(path))

    assert result.ok
    assert result.problems == []
