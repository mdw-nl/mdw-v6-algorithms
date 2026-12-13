"""Integration tests through the vantage6 mock network (AGENTS.md §10).

These exercise `central()` end to end: envelope assembly, participation, quorum, the
IRLS/ADMM loops through `v6core.iteration`, and fault injection -- everything
`test_core.py` can't reach because it drives `core.py` directly without any vantage6
involvement. The mock client runs every org's federated calls in-process and
synchronously (see `vantage6.algorithm.tools.mock_client`), so these run fast with no
real network. ADMM is tested here rather than in `test_core.py` (unlike IRLS, which
has a hand-rolled no-vantage6 loop there too): its per-round kwargs differ per
organization and its standardization mean/std are recomputed from the live
`per_org_state` each round, both only exercised through the real
`v6core.iteration.run_admm_iteration` driver, not worth re-implementing a second time
just to keep this one path vantage6-free.
"""

import json

import numpy as np
import pandas as pd
import pytest
from vantage6.algorithm.tools.mock_client import MockAlgorithmClient

import logistic_regression as algorithm
from v6core import standardize

PREDICTOR_COLS = ["age"]
OUTCOME_COL = "event"


def _mock_client(dataframes: list[pd.DataFrame]) -> MockAlgorithmClient:
    datasets = [[{"database": df}] for df in dataframes]
    return MockAlgorithmClient(datasets=datasets, module="logistic_regression")


def _central(client: MockAlgorithmClient, **kwargs) -> dict:
    kwargs.setdefault("predictor_cols", PREDICTOR_COLS)
    kwargs.setdefault("outcome_col", OUTCOME_COL)
    return algorithm.central(mock_client=client, **kwargs)


@pytest.fixture
def three_healthy_shards(healthy_df) -> list[pd.DataFrame]:
    size = len(healthy_df) // 3
    return [healthy_df.iloc[:size], healthy_df.iloc[size : 2 * size], healthy_df.iloc[2 * size :]]


class TestHappyPath:
    def test_ok_status_and_coefficients(self, three_healthy_shards):
        client = _mock_client(three_healthy_shards)
        result = _central(client)

        assert result["status"] == "ok"
        assert {c["term"] for c in result["result"]["coefficients"]} == {"Intercept", *PREDICTOR_COLS}
        assert result["result"]["fit"]["method"] == "irls"
        assert result["result"]["fit"]["converged"] is True
        assert result["result"]["fit"]["iterations"] >= 1
        assert result["result"]["fit"]["n_events"] > 0
        assert len(result["participation"]) == 3
        assert all(p["status"] == "included" for p in result["participation"])
        assert result["algorithm"]["name"] == "logistic_regression"
        assert result["errors"] == []

    def test_outcome_representation_path_runs_end_to_end(self, healthy_df):
        df = healthy_df.assign(status=lambda d: d["event"].map({1: "dead", 0: "alive"}))
        client = _mock_client([df])
        result = _central(
            client,
            outcome_col="status",
            outcome_representation={"mode": "equals", "positive_value": "dead"},
        )

        assert result["status"] == "ok"
        assert result["result"]["coefficients"]

    def test_envelope_is_json_safe(self, three_healthy_shards):
        client = _mock_client(three_healthy_shards)
        result = _central(client)
        json.dumps(result)  # must not raise


class TestFaultInjection:
    """AGENTS.md §10.3: one bad node must not fail the whole run."""

    def test_one_node_with_non_numeric_column_is_partial_not_a_crash(self, healthy_df, broken_df):
        client = _mock_client([healthy_df, broken_df])
        result = _central(client)

        assert result["status"] in ("partial", "ok")
        statuses = {p["organization"]: p["status"] for p in result["participation"]}
        assert any(status == "failed" for status in statuses.values())
        assert result["result"]["coefficients"]

    def test_node_below_min_events_per_parameter_is_excluded_not_fatal(self, healthy_df):
        tiny = healthy_df.iloc[
            :20
        ]  # clears min_events=5 (6 events), not min_events_per_parameter=10 (2 params -> 20)
        client = _mock_client([healthy_df, tiny])
        result = _central(client, min_events=5, min_events_per_parameter=10)

        reasons = {p["organization"]: p.get("reason") for p in result["participation"]}
        assert "BELOW_MIN_EVENTS_PER_PARAMETER" in reasons.values()
        assert result["result"]["coefficients"]

    def test_quorum_not_met_is_a_clean_error_not_an_exception(self, healthy_df):
        tiny = healthy_df.iloc[:2]
        client = _mock_client([tiny])
        result = _central(client, min_rows=5, min_organizations=1)

        assert result["status"] == "error"
        assert result["errors"][0]["code"] == "QUORUM_NOT_MET"

    def test_invalid_param_is_a_clean_error_naming_the_problem(self, healthy_df):
        client = _mock_client([healthy_df])
        result = _central(client, predictor_cols=["age", "age"])

        assert result["status"] == "error"
        assert result["errors"][0]["code"] == "INVALID_PARAM"

    def test_unknown_representation_mode_is_a_clean_error(self, healthy_df):
        client = _mock_client([healthy_df])
        result = _central(client, outcome_representation={"mode": "bogus"})

        assert result["status"] == "error"
        assert result["errors"][0]["code"] == "INVALID_PARAM"

    def test_invalid_on_node_failure_is_a_clean_error(self, healthy_df):
        client = _mock_client([healthy_df])
        result = _central(client, on_node_failure="bogus")

        assert result["status"] == "error"
        assert result["errors"][0]["code"] == "INVALID_PARAM"

    def test_unknown_organization_name_is_a_clean_error(self, healthy_df):
        client = _mock_client([healthy_df])
        result = _central(client, organizations=["does-not-exist"])

        assert result["status"] == "error"
        assert result["errors"][0]["code"] == "INVALID_PARAM"

    def test_collinear_predictors_is_a_clean_rank_deficient_error(self, collinear_df):
        client = _mock_client([collinear_df])
        result = _central(client, predictor_cols=["age", "age_x2"])

        assert result["status"] == "error"
        assert result["errors"][0]["code"] == "RANK_DEFICIENT"

    def test_max_iterations_reached_reports_non_convergence_not_a_failure(self, three_healthy_shards):
        client = _mock_client(three_healthy_shards)
        result = _central(client, max_iterations=1)

        assert result["status"] == "partial"
        assert result["result"]["fit"]["converged"] is False
        assert any("did not converge" in w for w in result["warnings"])


class TestRestartWithoutFixedSums:
    """Regression test (caught in review on poisson_regression, applied here from the
    start): when 'restart_without' drops an organization mid-iteration, the pooled
    fixed sums (hence `n_events`/null-model deviance/LR test/AIC) must be recomputed
    over the surviving organizations, not left at phase 1's pre-drop values. See
    `poisson_regression/tests/test_entrypoints.py::TestRestartWithoutFixedSums` for the
    full rationale -- same fix, same test shape, different family.
    """

    def test_dropped_org_fixed_sums_match_surviving_set_not_the_original(
        self, three_healthy_shards, monkeypatch
    ):
        import logistic_regression.entrypoints as entrypoints
        from v6core.iteration import IterationResult

        real_run_iteration = entrypoints.run_iteration

        def fake_run_iteration(client_arg, *, organizations, **kwargs):
            survivors = organizations[:-1]
            dropped_id = organizations[-1]
            real_result = real_run_iteration(client_arg, organizations=survivors, **kwargs)
            return IterationResult(
                state=real_result.state,
                converged=real_result.converged,
                iterations=real_result.iterations,
                organizations=real_result.organizations,
                dropped={**real_result.dropped, dropped_id: "NODE_FAILED"},
                diagnostics=real_result.diagnostics,
            )

        baseline = _central(_mock_client(three_healthy_shards), on_node_failure="restart_without")
        reference = _central(_mock_client(three_healthy_shards[:2]), on_node_failure="restart_without")

        monkeypatch.setattr(entrypoints, "run_iteration", fake_run_iteration)
        dropped_run = _central(_mock_client(three_healthy_shards), on_node_failure="restart_without")

        assert dropped_run["result"]["fit"]["n_events"] == reference["result"]["fit"]["n_events"]
        assert dropped_run["result"]["fit"]["null_deviance"] == pytest.approx(
            reference["result"]["fit"]["null_deviance"], rel=1e-6
        )
        # Sanity check the test is actually sensitive to the bug.
        assert dropped_run["result"]["fit"]["n_events"] != baseline["result"]["fit"]["n_events"]


class TestAdmmHappyPath:
    """AGENTS.md §3.4: l1_penalty > 0 routes to ADMM, never exposed to the user as a
    separate method choice -- `fit.method` reports which one ran."""

    def test_ok_status_method_and_null_inference_fields(self, healthy_df):
        client = _mock_client([healthy_df])
        result = _central(client, l1_penalty=0.05, admm_max_iterations=2000)

        assert result["status"] == "ok"
        assert result["result"]["fit"]["method"] == "admm"
        assert result["result"]["fit"]["converged"] is True
        assert result["result"]["fit"]["aic"] is None
        assert result["result"]["fit"]["overall_test"] is None
        assert result["result"]["fit"]["deviance"] is not None
        assert result["result"]["fit"]["null_deviance"] is not None
        for c in result["result"]["coefficients"]:
            assert c["estimate"] is not None
            assert c["std_error"] is None
            assert c["p_value"] is None
            assert c["ci_lower"] is None
            assert c["ci_upper"] is None

    def test_json_safe(self, healthy_df):
        client = _mock_client([healthy_df])
        result = _central(client, l1_penalty=0.05, admm_max_iterations=2000)
        json.dumps(result)  # must not raise


class TestAdmmInvariance:
    """The cheapest end-to-end check of the standardize -> fit -> unstandardize
    plumbing: ADMM standardizes covariates internally for the L1 penalty to be
    scale-invariant, so (unlike a model fit directly on raw covariates) rescaling an
    input covariate must leave the fit itself unchanged -- the raw-scale coefficient
    scales by exactly the inverse factor, and the intercept is unaffected."""

    def test_rescaling_a_covariate_leaves_the_fit_invariant_after_back_transform(self, healthy_df):
        rescaled_df = healthy_df.assign(age=healthy_df["age"] * 1000.0)

        natural = _central(_mock_client([healthy_df]), l1_penalty=0.01, admm_max_iterations=2000)
        rescaled = _central(_mock_client([rescaled_df]), l1_penalty=0.01, admm_max_iterations=2000)

        coef_natural = {c["term"]: c["estimate"] for c in natural["result"]["coefficients"]}
        coef_rescaled = {c["term"]: c["estimate"] for c in rescaled["result"]["coefficients"]}

        assert coef_rescaled["age"] == pytest.approx(coef_natural["age"] / 1000.0, rel=1e-4)
        assert coef_rescaled["Intercept"] == pytest.approx(coef_natural["Intercept"], abs=1e-6)


class TestAdmmBrackets:
    """Bracket the parameterization before trusting any single external reference
    (confirmed empirically, not assumed): at l1_penalty -> 0, ADMM's consensus
    optimization must recover the same solution IRLS already matches against
    statsmodels; at a large l1_penalty, the shrinkage must actually zero out a weak
    predictor's coefficient."""

    def test_tiny_l1_penalty_recovers_the_irls_solution(self, healthy_df):
        client_irls = _mock_client([healthy_df])
        irls = _central(client_irls, l1_penalty=0)

        client_admm = _mock_client([healthy_df])
        admm = _central(client_admm, l1_penalty=1e-8, admm_max_iterations=2000)

        coef_irls = {c["term"]: c["estimate"] for c in irls["result"]["coefficients"]}
        coef_admm = {c["term"]: c["estimate"] for c in admm["result"]["coefficients"]}
        assert coef_admm["Intercept"] == pytest.approx(coef_irls["Intercept"], abs=1e-3)
        assert coef_admm["age"] == pytest.approx(coef_irls["age"], abs=1e-3)

    def test_large_l1_penalty_zeroes_the_non_intercept_coefficient(self, healthy_df):
        client = _mock_client([healthy_df])
        result = _central(client, l1_penalty=10.0, admm_max_iterations=2000)

        coef = {c["term"]: c["estimate"] for c in result["result"]["coefficients"]}
        assert coef["age"] == 0.0
        assert coef["Intercept"] != 0.0  # the intercept is never penalized


class TestAdmmEqualsPooledL1:
    """Federated-ADMM-equals-pooled-L1, checked via the KKT stationarity conditions of
    the pooled standardized-space objective rather than an external solver: sklearn's
    L1 logistic regression has its own parameterization/solver quirks (e.g. liblinear
    penalizing the intercept unless specifically configured not to) that risk looking
    like a convergence bug when they're really a reference mismatch. The KKT check is
    self-contained and exact: at the true minimizer of
    `(-2/n)*deviance + l1_penalty*||z_{1:}||_1`, the pooled gradient must be exactly 0
    for the (unpenalized) intercept, and for each non-intercept coefficient `z_j`,
    either `z_j == 0` and `|gradient_j| <= l1_penalty`, or `z_j != 0` and
    `gradient_j == -l1_penalty * sign(z_j)`.
    """

    def test_converged_admm_solution_satisfies_pooled_kkt_conditions(self, healthy_df, three_healthy_shards):
        # Sharded across 3 orgs, not 1: on a single node, consensus (z tracking x,
        # u staying ~0, n_total == local n) degenerates and can't catch a bug in the
        # cross-org n_total scaling or mean/std combine. The KKT check itself is still
        # against the full pooled data -- that's the property under test.
        l1_penalty = 0.05
        n_total = len(healthy_df)
        client = _mock_client(three_healthy_shards)
        result = _central(
            client, l1_penalty=l1_penalty, admm_max_iterations=3000, admm_abs_tol=1e-8, admm_rel_tol=1e-6
        )
        assert result["result"]["fit"]["converged"] is True

        coef = {c["term"]: c["estimate"] for c in result["result"]["coefficients"]}
        beta_raw = np.array([coef["Intercept"], coef["age"]])

        X_raw = healthy_df[["age"]].to_numpy(dtype=float)
        y = healthy_df["event"].to_numpy(dtype=float)
        mean, std = standardize.combine_sums([standardize.local_sums(X_raw)])
        X_std_design = np.column_stack([np.ones(n_total), standardize.standardize(X_raw, mean, std)[:, 0]])

        # Forward-transform the reported raw-scale beta back to the standardized
        # space the penalty was actually applied in (the inverse of
        # v6core.standardize.unstandardize_coefficients).
        z_std = np.empty(2)
        z_std[1] = beta_raw[1] * std[0]
        z_std[0] = beta_raw[0] + beta_raw[1] * mean[0]

        eta = X_std_design @ z_std
        mu = 1.0 / (1.0 + np.exp(-eta))
        gradient = (-2.0 / n_total) * (X_std_design.T @ (y - mu))

        assert gradient[0] == pytest.approx(0.0, abs=1e-3)  # intercept: unpenalized
        if abs(z_std[1]) > 1e-9:
            assert gradient[1] == pytest.approx(-l1_penalty * np.sign(z_std[1]), abs=1e-3)
        else:
            assert abs(gradient[1]) <= l1_penalty + 1e-3


class TestAdmmRestartWithoutRecompute:
    """Same bug class as `TestRestartWithoutFixedSums` (IRLS), applied to the ADMM
    path: when 'restart_without' drops an organization mid-ADMM, the final evaluation
    pass's fixed sums (hence `n_events`/null-model deviance) must be recomputed over
    the surviving organizations. Unlike IRLS, ADMM's *standardization* mean/std are
    already safe by construction (`kwargs_fn` recomputes them from the live
    `per_org_state` every round, not from a baked-in constant) -- this test is scoped
    to the one remaining recompute-on-drop risk: the post-convergence evaluation pass.
    """

    def test_dropped_org_fixed_sums_match_surviving_set_not_the_original(self, monkeypatch, healthy_df):
        import logistic_regression.entrypoints as entrypoints
        from v6core.iteration import AdmmIterationResult

        shards = [healthy_df.iloc[:200], healthy_df.iloc[200:350], healthy_df.iloc[350:]]
        real_run_admm_iteration = entrypoints.run_admm_iteration

        def fake_run_admm_iteration(client_arg, *, organizations, **kwargs):
            survivors = organizations[:-1]
            dropped_id = organizations[-1]
            real_result = real_run_admm_iteration(client_arg, organizations=survivors, **kwargs)
            return AdmmIterationResult(
                global_state=real_result.global_state,
                per_org_state=real_result.per_org_state,
                converged=real_result.converged,
                iterations=real_result.iterations,
                organizations=real_result.organizations,
                dropped={**real_result.dropped, dropped_id: "NODE_FAILED"},
                diagnostics=real_result.diagnostics,
            )

        kwargs = {"l1_penalty": 0.01, "admm_max_iterations": 2000, "on_node_failure": "restart_without"}
        baseline = _central(_mock_client(shards), **kwargs)
        reference = _central(_mock_client(shards[:2]), **kwargs)

        monkeypatch.setattr(entrypoints, "run_admm_iteration", fake_run_admm_iteration)
        dropped_run = _central(_mock_client(shards), **kwargs)

        assert dropped_run["result"]["fit"]["n_events"] == reference["result"]["fit"]["n_events"]
        assert dropped_run["result"]["fit"]["null_deviance"] == pytest.approx(
            reference["result"]["fit"]["null_deviance"], rel=1e-6
        )
        assert dropped_run["result"]["fit"]["n_events"] != baseline["result"]["fit"]["n_events"]


class TestProvenanceGuard:
    def test_compute_local_row_stats_cannot_be_called_directly_on_a_real_client(self, healthy_df):
        class _FakeTokenClient:
            _access_token = None
            organization_id = 1

        envelope = algorithm.compute_local_row_stats(
            mock_data=[healthy_df],
            mock_client=_FakeTokenClient(),
            predictor_cols=PREDICTOR_COLS,
            outcome_col=OUTCOME_COL,
            outcome_representation=None,
            filters=None,
            min_rows=5,
            min_events=10,
            min_events_per_parameter=10,
        )
        assert envelope["status"] == "error"
        assert envelope["errors"][0]["code"] == "NOT_SUBTASK"

    def test_compute_local_glm_round_cannot_be_called_directly_on_a_real_client(self, healthy_df):
        class _FakeTokenClient:
            _access_token = None
            organization_id = 1

        envelope = algorithm.compute_local_glm_round(
            mock_data=[healthy_df],
            mock_client=_FakeTokenClient(),
            predictor_cols=PREDICTOR_COLS,
            outcome_col=OUTCOME_COL,
            outcome_representation=None,
            beta=[0.0, 0.0],
            filters=None,
        )
        assert envelope["status"] == "error"
        assert envelope["errors"][0]["code"] == "NOT_SUBTASK"

    def test_compute_local_admm_round_cannot_be_called_directly_on_a_real_client(self, healthy_df):
        class _FakeTokenClient:
            _access_token = None
            organization_id = 1

        envelope = algorithm.compute_local_admm_round(
            mock_data=[healthy_df],
            mock_client=_FakeTokenClient(),
            predictor_cols=PREDICTOR_COLS,
            outcome_col=OUTCOME_COL,
            outcome_representation=None,
            z=[0.0, 0.0],
            u=[0.0, 0.0],
            x_prev=[0.0, 0.0],
            rho=3.0,
            n_total=100,
            mean=[0.0],
            std=[1.0],
            filters=None,
        )
        assert envelope["status"] == "error"
        assert envelope["errors"][0]["code"] == "NOT_SUBTASK"
