"""Integration tests through the vantage6 mock network (AGENTS.md §10).

These exercise `central()` end to end: envelope assembly, participation, quorum, the
IRLS loop through `v6core.iteration`, and fault injection -- everything `test_core.py`
can't reach because it drives `core.py` directly without any vantage6 involvement. The
mock client runs every org's federated calls in-process and synchronously (see
`vantage6.algorithm.tools.mock_client`), so these run fast with no real network.
"""

import json

import pandas as pd
import pytest
from vantage6.algorithm.tools.mock_client import MockAlgorithmClient

import poisson_regression as algorithm

PREDICTOR_COLS = ["age"]
OUTCOME_COL = "num_visits"


def _mock_client(dataframes: list[pd.DataFrame]) -> MockAlgorithmClient:
    datasets = [[{"database": df}] for df in dataframes]
    return MockAlgorithmClient(datasets=datasets, module="poisson_regression")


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
        assert len(result["participation"]) == 3
        assert all(p["status"] == "included" for p in result["participation"])
        assert result["algorithm"]["name"] == "poisson_regression"
        assert result["errors"] == []

    def test_exposure_col_offset_path(self, three_healthy_shards):
        client = _mock_client(three_healthy_shards)
        result = _central(client, exposure_col="person_years")

        # 'partial', not 'ok', is the correct outcome here: num_visits/person_years
        # are independently generated in the synthetic data, so the fit is genuinely
        # overdispersed relative to Poisson's Var(y)==mean(y) assumption, and that
        # warning alone is enough to make the result 'partial' (still usable).
        assert result["status"] in ("ok", "partial")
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

    def test_node_below_min_rows_per_parameter_is_excluded_not_fatal(self, healthy_df):
        tiny = healthy_df.iloc[:15]  # clears min_rows=5, not min_rows_per_parameter=10 (2 params -> 20)
        client = _mock_client([healthy_df, tiny])
        result = _central(client, min_rows=5, min_rows_per_parameter=10)

        reasons = {p["organization"]: p.get("reason") for p in result["participation"]}
        assert "BELOW_MIN_ROWS_PER_PARAMETER" in reasons.values()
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

    def test_exposure_col_same_as_outcome_is_a_clean_error(self, healthy_df):
        client = _mock_client([healthy_df])
        result = _central(client, exposure_col=OUTCOME_COL)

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
        result = _central(client, predictor_cols=["age", "age_x2"], min_rows_per_parameter=1)

        assert result["status"] == "error"
        assert result["errors"][0]["code"] == "RANK_DEFICIENT"

    def test_max_iterations_reached_reports_non_convergence_not_a_failure(self, three_healthy_shards):
        client = _mock_client(three_healthy_shards)
        result = _central(client, max_iterations=1)

        assert result["status"] == "partial"
        assert result["result"]["fit"]["converged"] is False
        assert any("did not converge" in w for w in result["warnings"])


class TestRestartWithoutFixedSums:
    """Regression test for a bug the advisor caught before this was committed: when
    'restart_without' drops an organization mid-iteration, `fixed_sums_total` must be
    recomputed over the surviving organizations. Otherwise the null-model deviance (and
    the LR test/AIC derived from it) would be computed over a different, larger row set
    than the fitted deviance -- a silently wrong result, not an error.

    `v6core.iteration.run_iteration` itself has no natural way to fail only after
    phase 1 in a deterministic mock test (every org's per-round call behaves
    identically across rounds), so this wraps the real `run_iteration` and simulates
    the drop happening before round 1 -- which exercises exactly the code path in
    `entrypoints.central()` that handles `iteration_result.dropped`, without needing to
    fake the loop's internals.
    """

    def test_dropped_org_fixed_sums_match_surviving_set_not_the_original(
        self, three_healthy_shards, monkeypatch
    ):
        import poisson_regression.entrypoints as entrypoints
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

        assert dropped_run["result"]["fit"]["null_deviance"] == pytest.approx(
            reference["result"]["fit"]["null_deviance"], rel=1e-6
        )
        # Sanity check the test is actually sensitive to the bug: the 2-org and 3-org
        # null deviances are genuinely different, so a stale `fixed_sums_total` would
        # have failed the assertion above instead of passing it vacuously.
        assert dropped_run["result"]["fit"]["null_deviance"] != pytest.approx(
            baseline["result"]["fit"]["null_deviance"], rel=1e-6
        )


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
            exposure_col=None,
            filters=None,
            min_rows=5,
            min_rows_per_parameter=10,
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
            exposure_col=None,
            beta=[0.0, 0.0],
            filters=None,
        )
        assert envelope["status"] == "error"
        assert envelope["errors"][0]["code"] == "NOT_SUBTASK"
