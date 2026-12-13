"""Integration tests through the vantage6 mock network (AGENTS.md §10).

These exercise `central()` end to end: envelope assembly, participation, quorum,
the two-phase fan-out, and fault injection -- everything `test_core.py` can't reach
because it drives `core.py` directly without any vantage6 involvement.
"""

import json

import pandas as pd
import pytest
from vantage6.algorithm.tools.mock_client import MockAlgorithmClient

import kaplan_meier as algorithm

TIME_COL = "time_to_event"
EVENT_COL = "event"


def _mock_client(dataframes: list[pd.DataFrame]) -> MockAlgorithmClient:
    datasets = [[{"database": df}] for df in dataframes]
    return MockAlgorithmClient(datasets=datasets, module="kaplan_meier")


def _central(client: MockAlgorithmClient, **kwargs) -> dict:
    kwargs.setdefault("time_col", TIME_COL)
    kwargs.setdefault("event_col", EVENT_COL)
    return algorithm.central(mock_client=client, **kwargs)


@pytest.fixture
def three_healthy_shards(healthy_df) -> list[pd.DataFrame]:
    size = len(healthy_df) // 3
    return [healthy_df.iloc[:size], healthy_df.iloc[size : 2 * size], healthy_df.iloc[2 * size :]]


class TestHappyPath:
    def test_ok_status_and_curve_shape(self, three_healthy_shards):
        client = _mock_client(three_healthy_shards)
        result = _central(client)

        assert result["status"] == "ok"
        assert result["result"]["curve"]
        for point in result["result"]["curve"]:
            assert set(point) == {"time", "n_risk", "n_events", "survival", "se", "ci_lower", "ci_upper"}
        assert len(result["participation"]) == 3
        assert all(p["status"] == "included" for p in result["participation"])
        assert result["algorithm"]["name"] == "kaplan_meier"
        assert result["errors"] == []

    def test_survival_curve_is_monotonically_non_increasing(self, three_healthy_shards):
        client = _mock_client(three_healthy_shards)
        result = _central(client)
        survival = [point["survival"] for point in result["result"]["curve"]]
        assert all(a >= b for a, b in zip(survival, survival[1:], strict=False))

    def test_envelope_is_json_safe(self, three_healthy_shards):
        client = _mock_client(three_healthy_shards)
        result = _central(client)
        json.dumps(result)  # must not raise


class TestFaultInjection:
    """AGENTS.md §10.3: one bad node must not fail the whole run."""

    def test_node_below_min_rows_is_excluded_not_fatal(self, healthy_df):
        tiny = healthy_df.iloc[:2]
        client = _mock_client([healthy_df, tiny])
        result = _central(client, min_rows=5)

        reasons = {p["organization"]: p.get("reason") for p in result["participation"]}
        assert "BELOW_MIN_ROWS" in reasons.values()
        assert result["result"]["curve"]

    def test_node_below_min_events_is_excluded_not_fatal(self, healthy_df, few_events_df):
        client = _mock_client([healthy_df, few_events_df])
        result = _central(client, min_rows=5, min_events=10)

        reasons = {p["organization"]: p.get("reason") for p in result["participation"]}
        assert "BELOW_MIN_EVENTS" in reasons.values()
        assert result["result"]["curve"]

    def test_quorum_not_met_is_a_clean_error_not_an_exception(self, healthy_df):
        tiny = healthy_df.iloc[:2]
        client = _mock_client([tiny])
        result = _central(client, min_rows=5, min_organizations=1)

        assert result["status"] == "error"
        assert result["errors"][0]["code"] == "QUORUM_NOT_MET"

    def test_invalid_event_representation_mode_is_a_clean_error(self, healthy_df):
        client = _mock_client([healthy_df])
        result = _central(client, event_representation={"mode": "bogus"})

        assert result["status"] == "error"
        assert result["errors"][0]["code"] == "INVALID_PARAM"

    def test_unknown_organization_name_is_a_clean_error(self, healthy_df):
        client = _mock_client([healthy_df])
        result = _central(client, organizations=["does-not-exist"])

        assert result["status"] == "error"
        assert result["errors"][0]["code"] == "INVALID_PARAM"

    def test_max_held_event_fraction_exceeded_is_a_clean_error(self, healthy_df):
        client = _mock_client([healthy_df])
        result = _central(client, time_resolution=7, risk_set_min_change=25, max_held_event_fraction=0.01)

        assert result["status"] == "error"
        assert result["errors"][0]["code"] == "MAX_HELD_EVENT_FRACTION_EXCEEDED"


class TestProvenanceGuard:
    def test_get_time_range_cannot_be_called_directly_on_a_real_client(self, healthy_df):
        class _FakeTokenClient:
            _access_token = None
            organization_id = 1

        envelope = algorithm.get_time_range(
            mock_data=[healthy_df],
            mock_client=_FakeTokenClient(),
            time_col=TIME_COL,
            event_col=EVENT_COL,
            event_representation=None,
            filters=None,
            min_rows=0,
            min_events=0,
            time_resolution=30,
        )
        assert envelope["status"] == "error"
        assert envelope["errors"][0]["code"] == "NOT_SUBTASK"

    def test_compute_risk_event_counts_cannot_be_called_directly_on_a_real_client(self, healthy_df):
        class _FakeTokenClient:
            _access_token = None
            organization_id = 1

        envelope = algorithm.compute_risk_event_counts(
            mock_data=[healthy_df],
            mock_client=_FakeTokenClient(),
            time_col=TIME_COL,
            event_col=EVENT_COL,
            event_representation=None,
            filters=None,
            time_steps=[0, 30, 60],
        )
        assert envelope["status"] == "error"
        assert envelope["errors"][0]["code"] == "NOT_SUBTASK"
