import numpy as np
import pytest

from v6core.standardize import combine_sums, local_sums, standardize, unstandardize_coefficients


def test_local_sums_matches_manual_computation():
    X = np.array([[1.0, 10.0], [3.0, 20.0]])
    stats = local_sums(X)
    assert stats["n"] == 2
    assert stats["sum"] == pytest.approx([4.0, 30.0])
    assert stats["sum_sq"] == pytest.approx([10.0, 500.0])


def test_local_sums_empty_input_returns_zeros():
    stats = local_sums(np.zeros((0, 2)))
    assert stats["n"] == 0
    assert stats["sum"] == [0.0, 0.0]


def test_combine_sums_matches_pooled_mean_and_std():
    rng = np.random.default_rng(0)
    X = rng.normal(loc=5.0, scale=2.0, size=(1000, 1))
    a, b = X[:500], X[500:]

    mean, std = combine_sums([local_sums(a), local_sums(b)])

    assert mean[0] == pytest.approx(X.mean(), abs=1e-8)
    assert std[0] == pytest.approx(X.std(), abs=1e-8)


def test_combine_sums_floors_near_zero_variance_to_scale_one():
    X = np.full((10, 1), 7.0)  # constant column: zero variance
    mean, std = combine_sums([local_sums(X)])
    assert mean[0] == pytest.approx(7.0)
    assert std[0] == pytest.approx(1.0)


def test_combine_sums_handles_all_nodes_reporting_zero_rows():
    mean, std = combine_sums([{"sum": [0.0], "sum_sq": [0.0], "n": 0}])
    assert mean[0] == 0.0
    assert std[0] == 1.0


def test_standardize_produces_zero_mean_unit_variance():
    rng = np.random.default_rng(1)
    X = rng.normal(loc=10.0, scale=3.0, size=(500, 2))
    mean, std = combine_sums([local_sums(X)])

    X_std = standardize(X, mean, std)
    assert X_std.mean(axis=0) == pytest.approx([0.0, 0.0], abs=1e-8)
    assert X_std.std(axis=0) == pytest.approx([1.0, 1.0], abs=1e-8)


def test_unstandardize_coefficients_recovers_the_raw_scale_fit():
    # y = 2 + 3*x1 - 1*x2 fit on standardized covariates must back-transform to
    # exactly the same raw-scale linear predictor for every row.
    rng = np.random.default_rng(2)
    X = rng.normal(loc=[5.0, -2.0], scale=[2.0, 4.0], size=(200, 2))
    mean, std = combine_sums([local_sums(X)])
    X_std = standardize(X, mean, std)

    beta_raw_true = np.array([2.0, 3.0, -1.0])
    eta_raw = beta_raw_true[0] + X @ beta_raw_true[1:]

    # Solve for the matching standardized-scale beta (the fit this function reverses):
    # eta = beta_std[0] + X_std @ beta_std[1:], so beta_std[1:] = beta_raw[1:] * std
    # and beta_std[0] = beta_raw[0] + beta_raw[1:] @ mean.
    beta_std = np.empty(3)
    beta_std[1:] = beta_raw_true[1:] * std
    beta_std[0] = beta_raw_true[0] + np.dot(beta_raw_true[1:], mean)
    eta_from_std = beta_std[0] + X_std @ beta_std[1:]
    assert eta_from_std == pytest.approx(eta_raw, abs=1e-8)

    beta_raw_recovered = unstandardize_coefficients(beta_std, mean, std)
    assert beta_raw_recovered == pytest.approx(beta_raw_true, abs=1e-8)


def test_unstandardize_coefficients_matches_coxph_style_formula_for_slopes():
    # No-intercept-adjustment sanity check: v6core.standardize's beta_raw[1:] formula
    # must reduce to the legacy coxph's `beta = beta_std / scale_vec` (coxph has no
    # intercept to adjust, logistic_regression does -- this checks the shared part).
    mean = np.array([3.0, -1.0])
    std = np.array([2.0, 5.0])
    beta_std = np.array([0.0, 4.0, -10.0])  # intercept=0 isolates the slope formula

    beta_raw = unstandardize_coefficients(beta_std, mean, std)
    assert beta_raw[1:] == pytest.approx(beta_std[1:] / std)
