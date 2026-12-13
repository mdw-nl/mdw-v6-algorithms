import numpy as np
import pytest

from v6core.glm import (
    _binomial_admm_objective_and_grad,
    binomial_admm_x_update,
    binomial_covariance,
    binomial_null_model,
    build_design_matrix,
    fit_binomial_round,
    fit_gaussian,
    fit_poisson_round,
    local_binomial_fixed_sums,
    local_binomial_sums,
    local_gaussian_sums,
    local_poisson_fixed_sums,
    local_poisson_sums,
    poisson_covariance,
    poisson_null_model,
    sum_binomial_fixed_sums,
    sum_binomial_sums,
    sum_gaussian_sums,
    sum_poisson_fixed_sums,
    sum_poisson_sums,
)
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


class TestPoisson:
    def test_local_poisson_fixed_sums_empty_input_returns_zeros(self):
        stats = local_poisson_fixed_sums(np.zeros(0))
        assert stats == {
            "n": 0,
            "y_sum": 0.0,
            "y_log_y_sum": 0.0,
            "log_factorial_sum": 0.0,
            "exposure_sum": 0.0,
            "y_log_exposure_sum": 0.0,
        }

    def test_local_poisson_fixed_sums_no_exposure_matches_manual(self):
        y = np.array([0.0, 2.0, 5.0])
        stats = local_poisson_fixed_sums(y)

        assert stats["n"] == 3
        assert stats["y_sum"] == pytest.approx(7.0)
        assert stats["exposure_sum"] == pytest.approx(3.0)  # exposure=1 per row
        assert stats["y_log_exposure_sum"] == pytest.approx(0.0)  # log(1) == 0

    def test_sum_poisson_fixed_sums_adds_across_nodes(self):
        a = local_poisson_fixed_sums(np.array([1.0, 2.0]))
        b = local_poisson_fixed_sums(np.array([3.0]))
        totals = sum_poisson_fixed_sums([a, b])
        assert totals["n"] == 3
        assert totals["y_sum"] == pytest.approx(6.0)

    def test_poisson_null_model_matches_closed_form_intercept_mle(self):
        y = np.array([2.0, 4.0, 6.0, 8.0])  # mean = 5
        fixed_sums = sum_poisson_fixed_sums([local_poisson_fixed_sums(y)])

        initial_log_rate, deviance_null, saturated_loglik = poisson_null_model(fixed_sums)

        assert initial_log_rate == pytest.approx(np.log(5.0))
        assert deviance_null >= 0.0

    def test_local_poisson_sums_no_offset_matches_manual_computation(self):
        X = np.array([[1.0, 0.0], [1.0, 1.0]])
        y = np.array([2.0, 5.0])
        beta = np.array([0.0, 0.0])  # eta=0 -> mu=1 everywhere

        stats = local_poisson_sums(X, y, beta)

        mu = np.ones(2)
        weight = mu
        working_response = 0.0 + (y - mu) / mu
        expected_xtwz = (X * weight[:, None]).T @ working_response
        assert np.allclose(stats["xtwz"], expected_xtwz)
        assert stats["n"] == 2

    def test_local_poisson_sums_with_exposure_offset_reduces_correctly(self):
        X = np.array([[1.0]])
        y = np.array([4.0])
        beta = np.array([0.0])
        exposure = np.array([2.0])

        stats = local_poisson_sums(X, y, beta, exposure=exposure)
        # eta = log(2) + 0, mu = 2; deviance/weights should reflect the offset, not
        # silently ignore it.
        mu = 2.0
        expected_deviance = 2.0 * (y[0] * np.log(y[0] / mu) - (y[0] - mu))
        assert stats["deviance"] == pytest.approx(expected_deviance)

    def test_local_poisson_sums_empty_input_returns_zeros(self):
        stats = local_poisson_sums(np.zeros((0, 2)), np.zeros(0), np.zeros(2))
        assert stats["n"] == 0
        assert np.allclose(stats["xtwx"], 0.0)

    def test_fit_poisson_round_recovers_rate_after_irls_convergence(self):
        # y ~ Poisson(mu=5) for every row, no predictors beyond the intercept: IRLS
        # should converge beta[0] to log(mean(y)).
        rng = np.random.default_rng(0)
        y = rng.poisson(lam=5.0, size=2000).astype(float)
        X = build_design_matrix(np.zeros((len(y), 0)))  # intercept-only design matrix

        beta = np.zeros(1)
        for _ in range(25):
            stats = local_poisson_sums(X, y, beta)
            xtwx_sum, xtwz_sum, _, _, _ = sum_poisson_sums([stats], n_params=1)
            beta_new, delta = fit_poisson_round(xtwx_sum, xtwz_sum, beta)
            beta = beta_new
            if delta <= 1e-10:
                break

        assert beta[0] == pytest.approx(np.log(y.mean()), abs=1e-6)

    def test_fit_poisson_round_raises_rank_deficient_for_collinear_predictors(self):
        x = np.array([1.0, 2.0, 3.0, 4.0, 5.0])
        X = np.column_stack([np.ones(5), x, 2 * x + 1])
        y = np.array([1.0, 2.0, 3.0, 4.0, 5.0])
        beta = np.zeros(3)

        stats = local_poisson_sums(X, y, beta)
        xtwx_sum, xtwz_sum, _, _, _ = sum_poisson_sums([stats], n_params=3)

        with pytest.raises(InferenceError) as exc_info:
            fit_poisson_round(xtwx_sum, xtwz_sum, beta)
        assert exc_info.value.code == "RANK_DEFICIENT"

    def test_poisson_covariance_no_dispersion_scaling(self):
        xtwx = np.eye(2) * 4.0
        cov = poisson_covariance(xtwx)
        assert np.allclose(cov, np.eye(2) * 0.25)


class TestBinomial:
    def test_local_binomial_fixed_sums_empty_input_returns_zeros(self):
        stats = local_binomial_fixed_sums(np.zeros(0))
        assert stats == {"n": 0, "y_sum": 0.0}

    def test_local_binomial_fixed_sums_matches_manual_computation(self):
        y = np.array([0.0, 1.0, 1.0, 0.0, 1.0])
        stats = local_binomial_fixed_sums(y)
        assert stats["n"] == 5
        assert stats["y_sum"] == pytest.approx(3.0)

    def test_sum_binomial_fixed_sums_adds_across_nodes(self):
        a = local_binomial_fixed_sums(np.array([1.0, 0.0]))
        b = local_binomial_fixed_sums(np.array([1.0]))
        totals = sum_binomial_fixed_sums([a, b])
        assert totals["n"] == 3
        assert totals["y_sum"] == pytest.approx(2.0)

    def test_binomial_null_model_matches_closed_form_intercept_mle(self):
        y = np.array([1.0, 1.0, 1.0, 0.0])  # mean = 0.75
        fixed_sums = sum_binomial_fixed_sums([local_binomial_fixed_sums(y)])

        initial_logit, deviance_null, saturated_loglik = binomial_null_model(fixed_sums)

        assert initial_logit == pytest.approx(np.log(0.75 / 0.25))
        assert deviance_null >= 0.0
        assert saturated_loglik == 0.0

    def test_local_binomial_sums_matches_manual_computation(self):
        X = np.array([[1.0, 0.0], [1.0, 1.0]])
        y = np.array([0.0, 1.0])
        beta = np.array([0.0, 0.0])  # eta=0 -> mu=0.5 everywhere

        stats = local_binomial_sums(X, y, beta)

        mu = np.full(2, 0.5)
        weight = mu * (1.0 - mu)
        working_response = 0.0 + (y - mu) / weight
        expected_xtwz = (X * weight[:, None]).T @ working_response
        assert np.allclose(stats["xtwz"], expected_xtwz)
        assert stats["n"] == 2
        assert stats["n_extreme"] == 0

    def test_local_binomial_sums_empty_input_returns_zeros(self):
        stats = local_binomial_sums(np.zeros((0, 2)), np.zeros(0), np.zeros(2))
        assert stats["n"] == 0
        assert np.allclose(stats["xtwx"], 0.0)
        assert stats["n_extreme"] == 0

    def test_local_binomial_sums_counts_rows_with_saturated_fitted_probability(self):
        X = np.array([[1.0], [1.0]])
        y = np.array([1.0, 0.0])
        beta = np.array([100.0])  # eta=100, way past the +-30 clip bound -> extreme

        stats = local_binomial_sums(X, y, beta)
        assert stats["n_extreme"] == 2

    def test_local_binomial_sums_flags_extreme_probability_well_before_the_eta_clip(self):
        # eta=10 isn't anywhere near BINOMIAL_ETA_CLIP (30), but mu=sigmoid(10) is
        # already ~0.99995 -- within SEPARATION_MU_THRESHOLD of 1. This is the case the
        # eta-clip-based count used to miss (only ~30 IRLS rounds in on a separable
        # fixture, past the default max_iterations=25).
        X = np.array([[1.0], [1.0]])
        y = np.array([1.0, 0.0])
        beta = np.array([10.0])

        stats = local_binomial_sums(X, y, beta)
        assert stats["n_extreme"] == 2

    def test_fit_binomial_round_recovers_intercept_after_irls_convergence(self):
        # y ~ Bernoulli(p=0.3) for every row, no predictors beyond the intercept: IRLS
        # should converge beta[0] to logit(mean(y)).
        rng = np.random.default_rng(0)
        y = (rng.uniform(size=5000) < 0.3).astype(float)
        X = build_design_matrix(np.zeros((len(y), 0)))  # intercept-only design matrix

        beta = np.zeros(1)
        for _ in range(25):
            stats = local_binomial_sums(X, y, beta)
            xtwx_sum, xtwz_sum, _, _, _, _ = sum_binomial_sums([stats], n_params=1)
            beta_new, delta = fit_binomial_round(xtwx_sum, xtwz_sum, beta)
            beta = beta_new
            if delta <= 1e-10:
                break

        mean_y = y.mean()
        assert beta[0] == pytest.approx(np.log(mean_y / (1.0 - mean_y)), abs=1e-6)

    def test_fit_binomial_round_raises_rank_deficient_for_collinear_predictors(self):
        x = np.array([1.0, 2.0, 3.0, 4.0, 5.0])
        X = np.column_stack([np.ones(5), x, 2 * x + 1])
        y = np.array([0.0, 1.0, 0.0, 1.0, 1.0])
        beta = np.zeros(3)

        stats = local_binomial_sums(X, y, beta)
        xtwx_sum, xtwz_sum, _, _, _, _ = sum_binomial_sums([stats], n_params=3)

        with pytest.raises(InferenceError) as exc_info:
            fit_binomial_round(xtwx_sum, xtwz_sum, beta)
        assert exc_info.value.code == "RANK_DEFICIENT"

    def test_binomial_covariance_no_dispersion_scaling(self):
        xtwx = np.eye(2) * 4.0
        cov = binomial_covariance(xtwx)
        assert np.allclose(cov, np.eye(2) * 0.25)


class TestBinomialAdmm:
    def test_objective_gradient_matches_finite_differences(self):
        rng = np.random.default_rng(0)
        X = build_design_matrix(rng.normal(size=(30, 2)))
        y = (rng.uniform(size=30) < 0.4).astype(float)
        z = np.array([0.1, -0.2, 0.3])
        u = np.array([0.05, 0.0, -0.1])
        x = np.array([0.2, 0.1, -0.3])
        rho, n_total = 2.0, 30

        _, analytic_grad = _binomial_admm_objective_and_grad(x, X, y, z, u, rho, n_total)

        eps = 1e-6
        numeric_grad = np.zeros_like(x)
        for i in range(len(x)):
            x_plus, x_minus = x.copy(), x.copy()
            x_plus[i] += eps
            x_minus[i] -= eps
            v_plus, _ = _binomial_admm_objective_and_grad(x_plus, X, y, z, u, rho, n_total)
            v_minus, _ = _binomial_admm_objective_and_grad(x_minus, X, y, z, u, rho, n_total)
            numeric_grad[i] = (v_plus - v_minus) / (2 * eps)

        assert analytic_grad == pytest.approx(numeric_grad, abs=1e-4)

    def test_x_update_with_zero_penalty_and_z_equal_x_prev_recovers_unpenalized_mle(self):
        # rho -> effectively irrelevant when z=u=0 and the quadratic term is the only
        # thing tying x to z: with u=0, z=x_prev=0, a tiny rho barely regularizes, so
        # the X-update should land close to the plain (unstandardized-equivalent)
        # logistic MLE recovered by IRLS on the same data.
        rng = np.random.default_rng(0)
        X_raw = rng.normal(size=(2000, 1))
        true_beta = np.array([0.3, 1.2])
        p = 1.0 / (1.0 + np.exp(-(true_beta[0] + true_beta[1] * X_raw[:, 0])))
        y = (rng.uniform(size=2000) < p).astype(float)
        X = build_design_matrix(X_raw)

        z = np.zeros(2)
        u = np.zeros(2)
        x_new = binomial_admm_x_update(X, y, z, u, rho=1e-6, n_total=2000, x_prev=np.zeros(2))

        # IRLS reference (unpenalized, same data) via local_binomial_sums/fit_binomial_round.
        beta = np.zeros(2)
        for _ in range(25):
            stats = local_binomial_sums(X, y, beta)
            xtwx_sum, xtwz_sum, _, _, _, _ = sum_binomial_sums([stats], n_params=2)
            beta_new, delta = fit_binomial_round(xtwx_sum, xtwz_sum, beta)
            beta = beta_new
            if delta <= 1e-10:
                break

        assert x_new == pytest.approx(beta, abs=1e-2)

    def test_x_update_pulls_toward_z_as_rho_grows(self):
        rng = np.random.default_rng(1)
        X = build_design_matrix(rng.normal(size=(200, 1)))
        y = (rng.uniform(size=200) < 0.5).astype(float)
        z = np.array([5.0, -5.0])  # far from any reasonable MLE
        u = np.zeros(2)

        x_loose = binomial_admm_x_update(X, y, z, u, rho=1e-4, n_total=200, x_prev=np.zeros(2))
        x_tight = binomial_admm_x_update(X, y, z, u, rho=1e4, n_total=200, x_prev=np.zeros(2))

        # A much larger rho should pull the local solution much closer to z.
        assert np.linalg.norm(x_tight - z) < np.linalg.norm(x_loose - z)
