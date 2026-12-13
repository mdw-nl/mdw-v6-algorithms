import numpy as np
import pytest

from v6core.glm import build_design_matrix, fit_gaussian, local_gaussian_sums, sum_gaussian_sums
from v6core.inference import InferenceError


def test_build_design_matrix_prepends_intercept():
    predictors = np.array([[1.0, 2.0], [3.0, 4.0]])
    X = build_design_matrix(predictors)
    assert np.allclose(X, [[1.0, 1.0, 2.0], [1.0, 3.0, 4.0]])


def test_local_gaussian_sums_empty_input_returns_zeros():
    stats = local_gaussian_sums(np.zeros((0, 2)), np.zeros(0))
    assert stats["n"] == 0
    assert np.allclose(stats["xtx"], 0.0)


def test_local_gaussian_sums_matches_manual_computation():
    X = np.array([[1.0, 2.0], [1.0, 4.0]])
    y = np.array([3.0, 7.0])
    stats = local_gaussian_sums(X, y)

    assert stats["n"] == 2
    assert np.allclose(stats["xtx"], X.T @ X)
    assert np.allclose(stats["xty"], X.T @ y)
    assert stats["yty"] == pytest.approx(float(y @ y))


def test_sum_gaussian_sums_adds_across_nodes():
    a = local_gaussian_sums(np.array([[1.0, 2.0]]), np.array([3.0]))
    b = local_gaussian_sums(np.array([[1.0, 4.0]]), np.array([7.0]))

    xtx_sum, xty_sum, yty_sum, n_total = sum_gaussian_sums([a, b], n_params=2)

    assert n_total == 2
    assert np.allclose(xtx_sum, np.array(a["xtx"]) + np.array(b["xtx"]))
    assert yty_sum == pytest.approx(a["yty"] + b["yty"])


def test_fit_gaussian_recovers_exact_coefficients_on_noiseless_data():
    # y = 1 + 2*x, no noise: OLS must recover beta exactly.
    rng = np.random.default_rng(0)
    x = rng.uniform(0, 10, size=50)
    y = 1.0 + 2.0 * x
    X = build_design_matrix(x[:, None])

    stats = local_gaussian_sums(X, y)
    xtx_sum, xty_sum, yty_sum, n_total = sum_gaussian_sums([stats], n_params=2)
    fit = fit_gaussian(xtx_sum, xty_sum, yty_sum, n_params=2, n_total=n_total)

    assert np.allclose(fit["beta"], [1.0, 2.0], atol=1e-8)
    assert fit["rss"] == pytest.approx(0.0, abs=1e-6)
    assert fit["df_residual"] == 48


def test_fit_gaussian_raises_too_few_observations_when_df_residual_not_positive():
    X = build_design_matrix(np.array([[1.0], [2.0]]))
    y = np.array([1.0, 2.0])
    stats = local_gaussian_sums(X, y)
    xtx_sum, xty_sum, yty_sum, n_total = sum_gaussian_sums([stats], n_params=2)

    with pytest.raises(InferenceError) as exc_info:
        fit_gaussian(xtx_sum, xty_sum, yty_sum, n_params=2, n_total=n_total)
    assert exc_info.value.code == "TOO_FEW_OBSERVATIONS"


def test_fit_gaussian_raises_rank_deficient_for_collinear_predictors():
    x = np.array([1.0, 2.0, 3.0, 4.0, 5.0])
    X = np.column_stack([np.ones(5), x, 2 * x + 1])  # third column perfectly collinear
    y = np.array([1.0, 2.0, 1.5, 3.0, 2.5])

    stats = local_gaussian_sums(X, y)
    xtx_sum, xty_sum, yty_sum, n_total = sum_gaussian_sums([stats], n_params=3)

    with pytest.raises(InferenceError) as exc_info:
        fit_gaussian(xtx_sum, xty_sum, yty_sum, n_params=3, n_total=n_total)
    assert exc_info.value.code == "RANK_DEFICIENT"
