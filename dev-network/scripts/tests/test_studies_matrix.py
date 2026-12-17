import sys

import studies_matrix as sm


def test_studies_for_real_repo_splits_logistic_regression_into_two_entries():
    # Grounds the test in this repo's actual examples/studies/, not a fabricated
    # fixture: confirms the one algorithm with two example studies (IRLS + ADMM)
    # really does produce two matrix entries, which is the whole point of this
    # script -- a fabricated-only test could pass while still matching only one
    # study per algorithm in reality.
    result = sm.studies_for(["logistic_regression"])
    assert {r["study"] for r in result} == {
        "examples/studies/logistic_regression.yaml",
        "examples/studies/logistic_regression_admm.yaml",
    }
    assert all(r["image"] == "logistic_regression" for r in result)


def test_studies_for_real_repo_single_study_algorithms():
    result = sm.studies_for(["descriptive_statistics"])
    assert result == [
        {"image": "descriptive_statistics", "study": "examples/studies/descriptive_statistics.yaml"}
    ]


def test_studies_for_ignores_algorithms_not_requested(tmp_path, monkeypatch):
    (tmp_path / "a.yaml").write_text("algorithm: wanted\nversion: 1.0.0\n")
    (tmp_path / "b.yaml").write_text("algorithm: unwanted\nversion: 1.0.0\n")
    monkeypatch.setattr(sm, "STUDIES_DIR", tmp_path)

    result = sm.studies_for(["wanted"])

    assert result == [{"image": "wanted", "study": "examples/studies/a.yaml"}]


def test_studies_for_multiple_studies_for_one_algorithm(tmp_path, monkeypatch):
    (tmp_path / "irls.yaml").write_text("algorithm: logistic_regression\nversion: 1.0.0\n")
    (tmp_path / "admm.yaml").write_text("algorithm: logistic_regression\nl1_penalty: 0.1\n")
    monkeypatch.setattr(sm, "STUDIES_DIR", tmp_path)

    result = sm.studies_for(["logistic_regression"])

    assert result == [
        {"image": "logistic_regression", "study": "examples/studies/admm.yaml"},
        {"image": "logistic_regression", "study": "examples/studies/irls.yaml"},
    ]


def test_studies_for_empty_images_list_returns_nothing(tmp_path, monkeypatch):
    (tmp_path / "a.yaml").write_text("algorithm: something\n")
    monkeypatch.setattr(sm, "STUDIES_DIR", tmp_path)

    assert sm.studies_for([]) == []


def test_main_prints_json_array(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["studies_matrix.py", '["descriptive_statistics"]'])

    exit_code = sm.main()

    assert exit_code == 0
    import json

    printed = json.loads(capsys.readouterr().out)
    assert printed == [
        {"image": "descriptive_statistics", "study": "examples/studies/descriptive_statistics.yaml"}
    ]


def test_main_wrong_arg_count_reports_usage(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["studies_matrix.py"])

    exit_code = sm.main()

    assert exit_code == 2
    assert "Usage" in capsys.readouterr().err
