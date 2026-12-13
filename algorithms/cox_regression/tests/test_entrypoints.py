"""Integration tests through the vantage6 mock network (AGENTS.md §10).

These exercise `central()` end to end: envelope assembly, participation, quorum,
the two-phase pooling + Newton-Raphson loop, and fault injection -- everything
`test_core.py` can't reach because it drives `core.py` directly without any
vantage6 involvement.
"""

import json

import pandas as pd
import pytest
from vantage6.algorithm.tools.mock_client import MockAlgorithmClient

import cox_regression as algorithm

TIME_COL = "time_to_event"
EVENT_COL = "event"
PREDICTOR_COLS = ["age"]


def _mock_client(dataframes: list[pd.DataFrame]) -> MockAlgorithmClient:
    datasets = [[{"database": df}] for df in dataframes]
    return MockAlgorithmClient(datasets=datasets, module="cox_regression")


def _central(client: MockAlgorithmClient, **kwargs) -> dict:
    kwargs.setdefault("time_col", TIME_COL)
    kwargs.setdefault("event_col", EVENT_COL)
    kwargs.setdefault("predictor_cols", PREDICTOR_COLS)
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
        assert {c["term"] for c in result["result"]["coefficients"]} == set(PREDICTOR_COLS)
        assert result["result"]["fit"]["method"] == "newton_raphson"
        assert result["result"]["fit"]["converged"] is True
        assert len(result["participation"]) == 3
        assert all(p["status"] == "included" for p in result["participation"])
        assert result["algorithm"]["name"] == "cox_regression"
        assert result["errors"] == []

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
        assert result["result"]["coefficients"]

    def test_node_below_min_events_is_excluded_not_fatal(self, healthy_df, few_events_df):
        client = _mock_client([healthy_df, few_events_df])
        result = _central(client, min_rows=5, min_events=10)

        reasons = {p["organization"]: p.get("reason") for p in result["participation"]}
        assert "BELOW_MIN_EVENTS" in reasons.values()
        assert result["result"]["coefficients"]

    def test_node_below_events_per_parameter_is_excluded_not_fatal(self, healthy_df):
        # 40 rows of 'healthy' has 11 events: clears the default min_events=10 floor
        # but not a deliberately strict min_events_per_parameter=12 (1 predictor).
        small = healthy_df.iloc[:40]
        client = _mock_client([healthy_df, small])
        result = _central(client, min_events_per_parameter=12)

        reasons = {p["organization"]: p.get("reason") for p in result["participation"]}
        assert "BELOW_MIN_EVENTS_PER_PARAMETER" in reasons.values()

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

    def test_predictor_col_same_as_event_col_is_a_clean_error(self, healthy_df):
        client = _mock_client([healthy_df])
        result = _central(client, predictor_cols=[EVENT_COL])

        assert result["status"] == "error"
        assert result["errors"][0]["code"] == "INVALID_PARAM"

    def test_unknown_organization_name_is_a_clean_error(self, healthy_df):
        client = _mock_client([healthy_df])
        result = _central(client, organizations=["does-not-exist"])

        assert result["status"] == "error"
        assert result["errors"][0]["code"] == "INVALID_PARAM"

    def test_max_iterations_reached_reports_non_convergence_not_a_failure(self, three_healthy_shards):
        client = _mock_client(three_healthy_shards)
        result = _central(client, max_iterations=1)

        assert result["status"] == "partial"
        assert result["result"]["fit"]["converged"] is False
        assert any("did not converge" in w for w in result["warnings"])


class TestRestartWithoutDrop:
    """Regression-shaped test for the class of bug HANDOFF.md flags for
    poisson_regression/logistic_regression: anything pooled across organizations
    (here, 'freq'/'mean'/'std'/'z_sum_std', which feed every Newton-Raphson round's
    derivative calculation, not just the final diagnostics) must be recomputed over
    the surviving set after a mid-iteration drop, not left at its pre-drop value."""

    def test_dropped_org_result_matches_surviving_set_not_the_original(
        self, three_healthy_shards, monkeypatch
    ):
        import cox_regression.entrypoints as entrypoints
        from v6core.iteration import IterationResult

        real_run_newton_raphson = entrypoints._run_newton_raphson
        already_dropped = False

        def fake_run_newton_raphson(client_arg, organizations, params, *args, **kwargs):
            nonlocal already_dropped
            if already_dropped:
                # The redo pass (after central() already saw the simulated drop
                # below): pass through unchanged, or every redo would drop another
                # organization and cascade well past the intended single drop.
                return real_run_newton_raphson(client_arg, organizations, params, *args, **kwargs)
            already_dropped = True
            survivors = organizations[:-1]
            dropped_id = organizations[-1]
            real_result = real_run_newton_raphson(client_arg, survivors, params, *args, **kwargs)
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

        monkeypatch.setattr(entrypoints, "_run_newton_raphson", fake_run_newton_raphson)
        dropped_run = _central(_mock_client(three_healthy_shards), on_node_failure="restart_without")

        assert dropped_run["result"]["fit"]["n_observations"] == reference["result"]["fit"]["n_observations"]
        by_term = {c["term"]: c for c in dropped_run["result"]["coefficients"]}
        ref_by_term = {c["term"]: c for c in reference["result"]["coefficients"]}
        for term in PREDICTOR_COLS:
            assert by_term[term]["estimate"] == pytest.approx(ref_by_term[term]["estimate"], rel=1e-6)
        # Sanity check the test is actually sensitive to the bug: the 2-org and
        # 3-org fits are genuinely different, so a stale pooled total would have
        # failed the assertion above instead of passing it vacuously.
        baseline_by_term = {c["term"]: c for c in baseline["result"]["coefficients"]}
        for term in PREDICTOR_COLS:
            assert by_term[term]["estimate"] != pytest.approx(baseline_by_term[term]["estimate"], rel=1e-6)


class TestProvenanceGuard:
    def test_get_local_event_times_cannot_be_called_directly_on_a_real_client(self, healthy_df):
        class _FakeTokenClient:
            _access_token = None
            organization_id = 1

        envelope = algorithm.get_local_event_times(
            mock_data=[healthy_df],
            mock_client=_FakeTokenClient(),
            time_col=TIME_COL,
            event_col=EVENT_COL,
            event_representation=None,
            filters=None,
            min_rows=0,
            min_events=0,
            n_params=1,
            min_events_per_parameter=0,
        )
        assert envelope["status"] == "error"
        assert envelope["errors"][0]["code"] == "NOT_SUBTASK"

    def test_compute_local_summed_z_cannot_be_called_directly_on_a_real_client(self, healthy_df):
        class _FakeTokenClient:
            _access_token = None
            organization_id = 1

        envelope = algorithm.compute_local_summed_z(
            mock_data=[healthy_df],
            mock_client=_FakeTokenClient(),
            event_col=EVENT_COL,
            event_representation=None,
            predictor_cols=PREDICTOR_COLS,
            filters=None,
        )
        assert envelope["status"] == "error"
        assert envelope["errors"][0]["code"] == "NOT_SUBTASK"

    def test_compute_local_iteration_round_cannot_be_called_directly_on_a_real_client(self, healthy_df):
        class _FakeTokenClient:
            _access_token = None
            organization_id = 1

        envelope = algorithm.compute_local_iteration_round(
            mock_data=[healthy_df],
            mock_client=_FakeTokenClient(),
            time_col=TIME_COL,
            predictor_cols=PREDICTOR_COLS,
            filters=None,
            beta=[0.0],
            unique_time_events=[10.0],
            mean=[0.0],
            std=[1.0],
        )
        assert envelope["status"] == "error"
        assert envelope["errors"][0]["code"] == "NOT_SUBTASK"
