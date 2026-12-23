import numpy as np
import pandas as pd
import pytest

from kaplan_meier import core
from v6core import survival
from v6core.envelope import AlgorithmError

TIME_COL = "time_to_event"
EVENT_COL = "event"


def _shard(df: pd.DataFrame, n: int) -> list[pd.DataFrame]:
    size = -(-len(df) // n)  # ceil division, so n shards always covers every row
    return [df.iloc[i : i + size] for i in range(0, len(df), size)]


def _run_federated(
    shards: list[pd.DataFrame],
    time_col: str = TIME_COL,
    event_col: str = EVENT_COL,
    event_representation: dict | None = None,
    filters: dict | None = None,
    min_rows: int = 0,
    min_events: int = 0,
    time_resolution: int = 30,
    risk_set_min_change: int = 1,
    max_held_event_fraction: float | None = None,
) -> dict:
    """Drive both phases by hand over `core.py`'s pure functions -- mirrors what
    `entrypoints.central()` does, without any vantage6 involvement (AGENTS.md §3.1)."""
    phase1 = [
        core.local_time_range(
            s, time_col, event_col, event_representation, filters, min_rows, min_events, time_resolution
        )
        for s in shards
    ]
    qualifying = [i for i, p in enumerate(phase1) if p["max_time"] is not None]
    global_max = max(phase1[i]["max_time"] for i in qualifying)
    time_steps = survival.build_time_grid(global_max, time_resolution)

    phase2 = [
        core.local_event_counts(shards[i], time_col, event_col, event_representation, filters, time_steps)
        for i in qualifying
    ]
    curve, guard_stats = core.build_curve(phase2, time_steps, risk_set_min_change, max_held_event_fraction)
    return {
        "curve": curve,
        "guard_stats": guard_stats,
        "n_patients": sum(phase1[i]["n"] for i in qualifying),
        "n_events": sum(point["n_events"] for point in curve),
    }


# AGENTS.md §10.1: federated must equal pooled, exact equality (no approximation).


def test_federated_equals_pooled_curve_matches_across_shard_counts(healthy_df):
    pooled = _run_federated([healthy_df])
    split = _run_federated(_shard(healthy_df, 4))

    assert split["n_patients"] == pooled["n_patients"]
    assert split["n_events"] == pooled["n_events"]
    assert split["curve"] == pooled["curve"]


def test_federated_equals_pooled_curve_matches_with_risk_set_guard_active(healthy_df):
    pooled = _run_federated([healthy_df], risk_set_min_change=3)
    split = _run_federated(_shard(healthy_df, 3), risk_set_min_change=3)

    assert split["curve"] == pooled["curve"]


def test_event_representation_presence_representation_matches_equivalent_binary_column():
    df_dates = pd.DataFrame(
        {
            TIME_COL: [10, 20, 30, 40, 50],
            "death_date": ["2020-01-01", None, "2020-03-01", None, "2020-05-01"],
        }
    )
    df_binary = pd.DataFrame({TIME_COL: [10, 20, 30, 40, 50], EVENT_COL: [1, 0, 1, 0, 1]})

    with_dates = _run_federated(
        [df_dates], event_col="death_date", event_representation={"mode": "presence"}, time_resolution=10
    )
    with_binary = _run_federated([df_binary], time_resolution=10)
    assert with_dates["curve"] == with_binary["curve"]


def test_privacy_node_below_min_rows_withholds_max_time_but_reports_truthful_counts(healthy_df):
    tiny = healthy_df.iloc[:2]
    stats = core.local_time_range(
        tiny, TIME_COL, EVENT_COL, None, None, min_rows=5, min_events=0, time_resolution=30
    )
    assert stats["n"] == 2
    assert stats["max_time"] is None


def test_privacy_node_below_min_events_withholds_max_time_but_reports_truthful_counts(few_events_df):
    stats = core.local_time_range(
        few_events_df, TIME_COL, EVENT_COL, None, None, min_rows=0, min_events=10, time_resolution=30
    )
    assert stats["n"] == len(few_events_df)
    assert stats["n_events"] == 2
    assert stats["max_time"] is None


def test_privacy_node_above_floors_releases_max_time_capped_to_resolution_not_the_exact_value(healthy_df):
    stats = core.local_time_range(
        healthy_df, TIME_COL, EVENT_COL, None, None, min_rows=5, min_events=5, time_resolution=30
    )
    exact_max = float(healthy_df[TIME_COL].max())
    assert stats["max_time"] >= exact_max
    assert stats["max_time"] % 30 == 0
    # Exact single-patient value must not be what crosses the wire (AGENTS.md
    # §8.1) -- only coincidentally equal if the real max happens to land on a
    # resolution boundary, which this dataset's max doesn't.
    assert stats["max_time"] != exact_max


def test_fault_isolation_missing_column_fails_the_whole_node(healthy_df):
    with pytest.raises(AlgorithmError) as exc_info:
        core.local_time_range(healthy_df, "does_not_exist", EVENT_COL, None, None, 0, 0, 30)
    assert exc_info.value.code == "MISSING_COLUMN"


def test_fault_isolation_non_numeric_time_col_fails_the_whole_node(broken_df):
    with pytest.raises(AlgorithmError) as exc_info:
        core.local_time_range(broken_df, "sex", EVENT_COL, None, None, 0, 0, 30)
    assert exc_info.value.code == "NON_NUMERIC"


def test_fault_isolation_non_numeric_time_col_error_does_not_echo_the_offending_value():
    # HANDOFF.md fix 1a: the researcher could read pandas' own coercion error, which
    # names the cell, in the subtask result.
    sentinel = "J. Jansen 12-03-1961"
    df = pd.DataFrame({TIME_COL: [1.0, 2.0, sentinel], EVENT_COL: [1, 0, 1]})
    with pytest.raises(AlgorithmError) as exc_info:
        core.local_time_range(df, TIME_COL, EVENT_COL, None, None, 0, 0, 30)
    assert sentinel not in exc_info.value.message


def test_fault_isolation_empty_after_filter_raises_whole_node_error(healthy_df):
    with pytest.raises(AlgorithmError) as exc_info:
        core.local_time_range(healthy_df, TIME_COL, EVENT_COL, None, {TIME_COL: {"gte": 1_000_000}}, 0, 0, 30)
    assert exc_info.value.code == "EMPTY_AFTER_FILTER"


def test_fault_isolation_non_binary_event_col_without_representation_fails_the_whole_node(healthy_df):
    with pytest.raises(AlgorithmError) as exc_info:
        core.local_time_range(healthy_df, TIME_COL, "sex", None, None, 0, 0, 30)
    assert exc_info.value.code == "NON_NUMERIC"


def test_risk_set_guard_propagation_max_held_event_fraction_exceeded_raises_survival_error():
    rng = np.random.default_rng(2)
    df = pd.DataFrame(
        {TIME_COL: rng.integers(1, 200, size=30).astype(float), EVENT_COL: rng.integers(0, 2, size=30)}
    )
    with pytest.raises(survival.SurvivalError):
        _run_federated([df], time_resolution=1, risk_set_min_change=25, max_held_event_fraction=0.1)


def test_risk_set_guard_propagation_guard_stats_report_zero_when_default_min_change(healthy_df):
    result = _run_federated([healthy_df])
    assert result["guard_stats"] == {"steps_held": 0, "held_event_fraction": 0.0}
