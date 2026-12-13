"""Integration tests through the vantage6 mock network (AGENTS.md §10).

These exercise `central()` end to end: envelope assembly, participation, quorum, and
fault injection -- everything `test_core.py` can't reach because it calls `core.py`
directly. The mock client runs every org's `compute_local_sums` call in-process and
synchronously (see `vantage6.algorithm.tools.mock_client`), so these run fast with no
real network.
"""

import json

import pandas as pd
import pytest
from vantage6.algorithm.tools.mock_client import MockAlgorithmClient

import linear_regression as algorithm

PREDICTOR_COLS = ["age", "num_visits"]
OUTCOME_COL = "time_to_event"


def _mock_client(dataframes: list[pd.DataFrame]) -> MockAlgorithmClient:
    datasets = [[{"database": df}] for df in dataframes]
    return MockAlgorithmClient(datasets=datasets, module="linear_regression")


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
        assert result["result"]["fit"]["converged"] is True
        assert len(result["participation"]) == 3
        assert all(p["status"] == "included" for p in result["participation"])
        assert result["algorithm"]["name"] == "linear_regression"
        assert result["errors"] == []

    def test_envelope_is_json_safe(self, three_healthy_shards):
        client = _mock_client(three_healthy_shards)
        result = _central(client)
        json.dumps(result)  # must not raise


class TestFaultInjection:
    """AGENTS.md §10.3: one bad node must not fail the whole run."""

    def test_one_node_with_missing_column_is_partial_not_a_crash(self, healthy_df, broken_df):
        # broken_df lacks the 'site' column, but that isn't one of our predictors --
        # use an outcome it genuinely can't provide instead, by requesting a column
        # broken_df has but with text in it ('age' as a predictor is fine numerically
        # after its own dropna, so use min_rows=1 to make the failure visible).
        client = _mock_client([healthy_df, broken_df])
        result = _central(client, predictor_cols=["age"], outcome_col="num_visits")

        assert result["status"] in ("partial", "ok")
        statuses = {p["organization"]: p["status"] for p in result["participation"]}
        assert any(status == "failed" for status in statuses.values())
        assert result["result"]["coefficients"]

    def test_node_below_min_rows_per_parameter_is_excluded_not_fatal(self, healthy_df):
        tiny = healthy_df.iloc[:15]  # clears min_rows=5, not min_rows_per_parameter=10 (3 params -> 30)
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

    def test_outcome_in_predictors_is_a_clean_error(self, healthy_df):
        client = _mock_client([healthy_df])
        result = _central(client, predictor_cols=["age", OUTCOME_COL])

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


class TestProvenanceGuard:
    def test_compute_local_sums_cannot_be_called_directly_on_a_real_client(self, healthy_df):
        class _FakeTokenClient:
            _access_token = None
            organization_id = 1

        envelope = algorithm.compute_local_sums(
            mock_data=[healthy_df],
            mock_client=_FakeTokenClient(),
            predictor_cols=PREDICTOR_COLS,
            outcome_col=OUTCOME_COL,
            filters=None,
            min_rows=5,
            min_rows_per_parameter=10,
        )
        assert envelope["status"] == "error"
        assert envelope["errors"][0]["code"] == "NOT_SUBTASK"
