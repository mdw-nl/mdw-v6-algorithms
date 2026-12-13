import numpy as np
import pytest

from v6core.inference import (
    InferenceError,
    check_rank,
    coefficient_table,
    condition_number_warning,
    overall_f_test,
    overall_lr_test,
    overall_wald_test,
    safe_inverse,
    safe_solve,
)


def test_check_rank_passes_for_full_rank_matrix():
    matrix = np.array([[2.0, 0.0], [0.0, 2.0]])
    assert check_rank(matrix, 2) == 2


def test_check_rank_raises_rank_deficient():
    matrix = np.array([[1.0, 2.0], [2.0, 4.0]])  # second row = 2x first
    with pytest.raises(InferenceError) as exc_info:
        check_rank(matrix, 2)
    assert exc_info.value.code == "RANK_DEFICIENT"


def test_safe_solve_returns_solution():
    matrix = np.array([[2.0, 0.0], [0.0, 2.0]])
    vector = np.array([4.0, 6.0])
    assert np.allclose(safe_solve(matrix, vector), [2.0, 3.0])


def test_safe_solve_raises_singular_matrix():
    matrix = np.zeros((2, 2))
    with pytest.raises(InferenceError) as exc_info:
        safe_solve(matrix, np.array([1.0, 1.0]))
    assert exc_info.value.code == "SINGULAR_MATRIX"


def test_safe_inverse_falls_back_to_pseudo_inverse():
    matrix = np.zeros((2, 2))
    inv = safe_inverse(matrix)
    assert inv.shape == (2, 2)


def test_condition_number_warning_none_for_well_conditioned_matrix():
    assert condition_number_warning(np.eye(3)) is None


def test_condition_number_warning_present_for_ill_conditioned_matrix():
    matrix = np.array([[1.0, 1.0], [1.0, 1.0 + 1e-12]])
    assert condition_number_warning(matrix) is not None


def test_coefficient_table_t_statistic_path():
    beta = np.array([1.0, 2.0])
    se = np.array([0.5, 1.0])
    rows = coefficient_table(beta, se, ["Intercept", "x"], df_residual=20)

    assert rows[0]["term"] == "Intercept"
    assert rows[1]["statistic"] == pytest.approx(2.0)
    assert rows[0]["exp_estimate"] is None  # identity link: no exp_* fields


def test_coefficient_table_z_statistic_path_when_no_df_residual():
    beta = np.array([1.0])
    se = np.array([0.5])
    rows = coefficient_table(beta, se, ["x"], df_residual=None)

    assert rows[0]["p_value"] < 1.0


def test_coefficient_table_exp_fields_for_log_link():
    beta = np.array([0.0])
    se = np.array([1.0])
    rows = coefficient_table(beta, se, ["x"], df_residual=None, exp_fields=True)

    assert rows[0]["exp_estimate"] == pytest.approx(1.0)


def test_coefficient_table_penalized_reports_only_estimate():
    beta = np.array([0.5, 0.0])
    rows = coefficient_table(beta, None, ["Intercept", "x"], df_residual=None, penalized=True)

    assert rows[0]["estimate"] == pytest.approx(0.5)
    assert rows[1]["estimate"] == pytest.approx(0.0)
    for row in rows:
        assert row["std_error"] is None
        assert row["statistic"] is None
        assert row["p_value"] is None
        assert row["ci_lower"] is None
        assert row["ci_upper"] is None
        assert row["exp_ci_lower"] is None
        assert row["exp_ci_upper"] is None


def test_coefficient_table_penalized_still_fills_exp_estimate_when_requested():
    beta = np.array([1.0])
    rows = coefficient_table(beta, None, ["x"], df_residual=None, penalized=True, exp_fields=True)

    assert rows[0]["exp_estimate"] == pytest.approx(np.exp(1.0))
    assert rows[0]["exp_ci_lower"] is None


def test_overall_f_test_no_predictors_returns_nulls():
    result = overall_f_test(rss=10.0, tss=10.0, n_predictors=0, df_residual=5)
    assert result["statistic"] is None
    assert result["p_value"] is None


def test_overall_f_test_computes_statistic_and_p_value():
    result = overall_f_test(rss=5.0, tss=20.0, n_predictors=2, df_residual=10)
    assert result["statistic"] == pytest.approx(((20.0 - 5.0) / 2) / (5.0 / 10))
    assert 0.0 <= result["p_value"] <= 1.0


def test_overall_lr_test_no_predictors_returns_nulls():
    result = overall_lr_test(deviance_null=10.0, deviance_fitted=10.0, n_predictors=0)
    assert result["statistic"] is None
    assert result["p_value"] is None


def test_overall_lr_test_computes_statistic_and_p_value():
    result = overall_lr_test(deviance_null=50.0, deviance_fitted=20.0, n_predictors=3)
    assert result["statistic"] == pytest.approx(30.0)
    assert 0.0 <= result["p_value"] <= 1.0


def test_overall_lr_test_clamps_negative_statistic_to_zero():
    # deviance_fitted should never exceed deviance_null in a correct fit, but clamp
    # defensively against floating-point noise rather than reporting a negative
    # statistic.
    result = overall_lr_test(deviance_null=10.0, deviance_fitted=10.0001, n_predictors=1)
    assert result["statistic"] == 0.0


def test_overall_wald_test_no_predictors_returns_nulls():
    result = overall_wald_test(beta=np.zeros(0), information=np.zeros((0, 0)), n_predictors=0)
    assert result["statistic"] is None
    assert result["p_value"] is None


def test_overall_wald_test_computes_statistic_and_p_value():
    beta = np.array([0.5, -0.3])
    information = np.array([[4.0, 0.0], [0.0, 9.0]])
    result = overall_wald_test(beta, information, n_predictors=2)
    assert result["type"] == "Wald"
    assert result["statistic"] == pytest.approx(float(beta @ information @ beta))
    assert 0.0 <= result["p_value"] <= 1.0


def test_overall_wald_test_zero_beta_gives_zero_statistic():
    beta = np.zeros(2)
    information = np.eye(2)
    result = overall_wald_test(beta, information, n_predictors=2)
    assert result["statistic"] == 0.0
    assert result["p_value"] == pytest.approx(1.0)
