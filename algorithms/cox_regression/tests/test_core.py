import numpy as np
import pandas as pd
import pytest
from lifelines import CoxPHFitter
from statsmodels.duration.hazard_regression import PHReg

from cox_regression import core
from v6core.envelope import AlgorithmError
from v6core.iteration import IterationResult
from v6core.survival import SurvivalError

TIME_COL = "time_to_event"
EVENT_COL = "event"
MIN_ROWS = 0
MIN_EVENTS = 0
MIN_EVENTS_PER_PARAMETER = 0


def _shard(df: pd.DataFrame, n: int) -> list[pd.DataFrame]:
    size = -(-len(df) // n)  # ceil division, so n shards always covers every row
    return [df.iloc[i : i + size] for i in range(0, len(df), size)]


def _fit_federated(
    shards: list[pd.DataFrame],
    predictor_cols: list[str],
    time_col: str = TIME_COL,
    event_col: str = EVENT_COL,
    max_iterations: int = 50,
    tolerance: float = 1e-10,
    risk_set_min_change: int = 1,
    max_held_event_fraction: float | None = None,
) -> dict:
    """Drive both phases and the Newton-Raphson loop by hand over `core.py`'s pure
    functions -- mirrors what `entrypoints.central()` does, without any vantage6
    involvement (AGENTS.md §3.1)."""
    n_params = len(predictor_cols)
    times_results = [
        core.local_event_times(
            shard,
            time_col,
            event_col,
            None,
            predictor_cols,
            None,
            MIN_ROWS,
            MIN_EVENTS,
            MIN_EVENTS_PER_PARAMETER,
        )
        for shard in shards
    ]
    unique_time_events, freq = core.pool_event_times([r["times"] for r in times_results])

    summed_z_results = [
        core.local_summed_z(shard, time_col, event_col, None, predictor_cols, None) for shard in shards
    ]
    mean, std, z_sum_std = core.pool_standardization(summed_z_results)

    beta = np.zeros(n_params, dtype=float)
    converged = False
    iteration = 0
    diagnostics: dict = {}
    while iteration < max_iterations:
        iteration += 1
        round_results = [
            core.local_iteration_round(
                shard,
                time_col,
                event_col,
                None,
                predictor_cols,
                None,
                beta.tolist(),
                unique_time_events,
                mean.tolist(),
                std.tolist(),
            )
            for shard in shards
        ]
        outcome = core.aggregate_round(
            beta,
            round_results,
            predictor_cols,
            unique_time_events,
            freq,
            z_sum_std,
            risk_set_min_change,
            max_held_event_fraction,
        )
        beta = outcome.state
        diagnostics = outcome.diagnostics
        if outcome.delta <= tolerance:
            converged = True
            break

    total_n = sum(r["n"] for r in times_results)
    total_n_events = sum(r["n_events"] for r in times_results)
    iteration_result = IterationResult(
        state=beta,
        converged=converged,
        iterations=iteration,
        organizations=list(range(len(shards))),
        dropped={},
        diagnostics=diagnostics,
    )
    return core.build_result(
        iteration_result, mean, std, z_sum_std, freq, predictor_cols, total_n, total_n_events
    )


def _pooled_lifelines(df: pd.DataFrame, predictor_cols: list[str]) -> CoxPHFitter:
    cph = CoxPHFitter()
    cph.fit(df[[TIME_COL, EVENT_COL, *predictor_cols]], duration_col=TIME_COL, event_col=EVENT_COL)
    return cph


# AGENTS.md §10.1: federated must equal pooled, validated against lifelines
# (AGENTS.md §10's "lifelines for Cox/KM") on synthetic data -- no real patient
# data, unlike the legacy test's HEAD-NECK-RADIOMICS-HN1.csv (forbidden here,
# AGENTS.md §8).


def test_federated_equals_pooled_coefficients_and_se_match_lifelines(healthy_df):
    predictor_cols = ["age"]
    federated = _fit_federated(_shard(healthy_df, 4), predictor_cols)
    pooled = _pooled_lifelines(healthy_df, predictor_cols)

    by_term = {c["term"]: c for c in federated["coefficients"]}
    for term in predictor_cols:
        assert by_term[term]["estimate"] == pytest.approx(cph_param(pooled, term), abs=1e-4)
        assert by_term[term]["std_error"] == pytest.approx(cph_se(pooled, term), abs=1e-4)

    assert federated["fit"]["converged"] is True
    assert federated["fit"]["n_events"] == int(healthy_df[EVENT_COL].sum())


def test_federated_equals_pooled_multi_covariate_coefficients_and_se_match_lifelines(healthy_df):
    """Single-covariate matching above can't exercise the covariance
    back-transform's off-diagonals (`fisher_std / outer(std, std)` collapses to
    a scalar when there's only one covariate) or the multi-df Wald statistic --
    both exact to the one-covariate case and untested by it. `age`/`num_visits`
    are on different scales, so a transposed or elementwise-vs-matrix slip in
    the back-transform would show up here."""
    predictor_cols = ["age", "num_visits"]
    federated = _fit_federated(_shard(healthy_df, 4), predictor_cols)
    pooled = _pooled_lifelines(healthy_df, predictor_cols)

    by_term = {c["term"]: c for c in federated["coefficients"]}
    for term in predictor_cols:
        assert by_term[term]["estimate"] == pytest.approx(cph_param(pooled, term), abs=1e-4)
        assert by_term[term]["std_error"] == pytest.approx(cph_se(pooled, term), abs=1e-4)

    assert federated["fit"]["overall_test"]["df"] == 2
    assert federated["fit"]["converged"] is True


def test_federated_equals_pooled_exp_fields_are_populated(healthy_df):
    federated = _fit_federated([healthy_df], ["age"])
    for c in federated["coefficients"]:
        assert c["exp_estimate"] == pytest.approx(np.exp(c["estimate"]))


def test_federated_equals_pooled_statistic_is_z_not_t(healthy_df):
    federated = _fit_federated([healthy_df], ["age"])
    c = federated["coefficients"][0]
    assert c["statistic"] == pytest.approx(c["estimate"] / c["std_error"])


def test_federated_equals_pooled_overall_test_is_wald(healthy_df):
    federated = _fit_federated([healthy_df], ["age"])
    assert federated["fit"]["overall_test"]["type"] == "Wald"
    assert federated["fit"]["overall_test"]["df"] == 1


def test_federated_equals_pooled_risk_set_guard_does_not_change_the_fit_when_change_is_always_above_floor(
    healthy_df,
):
    baseline = _fit_federated([healthy_df], ["age"])
    guarded = _fit_federated([healthy_df], ["age"], risk_set_min_change=1)
    assert baseline["coefficients"] == guarded["coefficients"]


def cph_param(cph: CoxPHFitter, term: str) -> float:
    return float(cph.params_[term])


def cph_se(cph: CoxPHFitter, term: str) -> float:
    return float(cph.standard_errors_[term])


PREDICTOR_COLS = ["age"]


def test_privacy_node_below_min_rows_withholds_times_but_reports_truthful_counts(healthy_df):
    tiny = healthy_df.iloc[:2]
    stats = core.local_event_times(tiny, TIME_COL, EVENT_COL, None, PREDICTOR_COLS, None, 5, 0, 0)
    assert stats["n"] == 2
    assert stats["times"] is None


def test_privacy_node_below_min_events_withholds_times_but_reports_truthful_counts(few_events_df):
    stats = core.local_event_times(few_events_df, TIME_COL, EVENT_COL, None, PREDICTOR_COLS, None, 0, 10, 0)
    assert stats["n_events"] == 2
    assert stats["times"] is None


def test_privacy_node_below_events_per_parameter_withholds_times(healthy_df):
    # 1 param * min_events_per_parameter=1000 is unreachable.
    stats = core.local_event_times(healthy_df, TIME_COL, EVENT_COL, None, PREDICTOR_COLS, None, 0, 0, 1000)
    assert stats["times"] is None


def test_privacy_node_above_floors_releases_real_times(healthy_df):
    stats = core.local_event_times(healthy_df, TIME_COL, EVENT_COL, None, PREDICTOR_COLS, None, 5, 5, 5)
    assert stats["times"] is not None
    assert sum(stats["times"]["freq"]) == stats["n_events"]


def test_fault_isolation_missing_time_column_fails_the_whole_node(healthy_df):
    with pytest.raises(AlgorithmError) as exc_info:
        core.local_event_times(healthy_df, "does_not_exist", EVENT_COL, None, PREDICTOR_COLS, None, 0, 0, 0)
    assert exc_info.value.code == "MISSING_COLUMN"


def test_fault_isolation_non_numeric_time_column_fails_the_whole_node(broken_df):
    with pytest.raises(AlgorithmError) as exc_info:
        core.local_event_times(broken_df, "sex", EVENT_COL, None, ["num_visits"], None, 0, 0, 0)
    assert exc_info.value.code == "NON_NUMERIC"


def test_fault_isolation_non_numeric_time_column_error_does_not_echo_the_offending_value():
    # HANDOFF.md fix 1a: the researcher could read pandas' own coercion error, which
    # names the cell, in the subtask result.
    sentinel = "J. Jansen 12-03-1961"
    df = pd.DataFrame({TIME_COL: [1.0, 2.0, sentinel], EVENT_COL: [1, 0, 1], "age": [30.0, 40.0, 50.0]})
    with pytest.raises(AlgorithmError) as exc_info:
        core.local_event_times(df, TIME_COL, EVENT_COL, None, PREDICTOR_COLS, None, 0, 0, 0)
    assert sentinel not in exc_info.value.message


def test_fault_isolation_missing_predictor_column_fails_the_whole_node_in_phase_2(healthy_df):
    with pytest.raises(AlgorithmError) as exc_info:
        core.local_summed_z(healthy_df, TIME_COL, EVENT_COL, None, ["does_not_exist"], None)
    assert exc_info.value.code == "MISSING_COLUMN"


def test_fault_isolation_non_numeric_predictor_fails_the_whole_node_in_phase_3(healthy_df):
    with pytest.raises(AlgorithmError) as exc_info:
        core.local_iteration_round(
            healthy_df, TIME_COL, EVENT_COL, None, ["sex"], None, [0.0], [10.0], [0.0], [1.0]
        )
    assert exc_info.value.code == "NON_NUMERIC"


def test_fault_isolation_non_numeric_predictor_error_does_not_echo_the_offending_value_in_phase_3(healthy_df):
    # HANDOFF.md fix 1a: the researcher could read pandas' own coercion error, which
    # names the cell, in the subtask result.
    sentinel = "J. Jansen 12-03-1961"
    df = healthy_df.copy()
    df["age"] = df["age"].astype(object)
    df.loc[df.index[0], "age"] = sentinel
    with pytest.raises(AlgorithmError) as exc_info:
        core.local_iteration_round(
            df, TIME_COL, EVENT_COL, None, PREDICTOR_COLS, None, [0.0], [10.0], [0.0], [1.0]
        )
    assert sentinel not in exc_info.value.message


def test_fault_isolation_empty_after_filter_raises_whole_node_error(healthy_df):
    with pytest.raises(AlgorithmError) as exc_info:
        core.local_event_times(
            healthy_df, TIME_COL, EVENT_COL, None, PREDICTOR_COLS, {TIME_COL: {"gte": 1_000_000}}, 0, 0, 0
        )
    assert exc_info.value.code == "EMPTY_AFTER_FILTER"


# HANDOFF.md fix 2: phase 1 counted events without looking at predictors, phase 2
# ignored the time column, phase 3 ignored the event column -- so a row missing one
# of those could count in one phase and not another. All three must now agree on
# the same complete-case row set (AGENTS.md §3.3).


def test_row_cleaning_same_usable_row_set_in_every_phase():
    # Only the last row has every column present; each of the other three is
    # missing a different one of age/event/time.
    df = pd.DataFrame(
        {
            TIME_COL: [10.0, 20.0, np.nan, 40.0],
            EVENT_COL: [1.0, np.nan, 1.0, 1.0],
            "age": [np.nan, 30.0, 50.0, 60.0],
        }
    )
    times = core.local_event_times(df, TIME_COL, EVENT_COL, None, PREDICTOR_COLS, None, 0, 0, 0)
    summed_z = core.local_summed_z(df, TIME_COL, EVENT_COL, None, PREDICTOR_COLS, None)
    round_result = core.local_iteration_round(
        df, TIME_COL, EVENT_COL, None, PREDICTOR_COLS, None, [0.0], [40.0], [0.0], [1.0]
    )

    assert times["n"] == 1
    assert times["n_events"] == 1
    assert summed_z["n"] == 1
    assert round_result["at_risk_counts"] == [1]


def test_federated_equals_pooled_with_missing_values_matches_complete_case_statsmodels(missing_values_df):
    # Cox uses Breslow ties (statsmodels' PHReg(ties="breslow")), while lifelines
    # defaults to Efron -- so this uses PHReg, not CoxPHFitter, as the reference.
    predictor_cols = ["age", "num_visits"]
    shards = _shard(missing_values_df, 3)
    federated = _fit_federated(shards, predictor_cols)

    complete = missing_values_df.dropna(subset=[TIME_COL, EVENT_COL, *predictor_cols])
    reference = PHReg(
        complete[TIME_COL].to_numpy(dtype=float),
        complete[predictor_cols].to_numpy(dtype=float),
        status=complete[EVENT_COL].to_numpy(dtype=float),
        ties="breslow",
    ).fit()

    by_term = {c["term"]: c for c in federated["coefficients"]}
    for i, term in enumerate(predictor_cols):
        assert by_term[term]["estimate"] == pytest.approx(reference.params[i], abs=1e-4)
        assert by_term[term]["std_error"] == pytest.approx(reference.bse[i], abs=1e-4)

    assert federated["fit"]["n_observations"] == len(complete)
    assert federated["fit"]["n_events"] == int(complete[EVENT_COL].sum())


def test_numerical_edge_cases_collinear_predictors_give_a_condition_number_warning(collinear_df):
    # Unlike the GLM family (which calls v6core.inference.check_rank before
    # solving), the legacy coxph -- ported unchanged, AGENTS.md §14 -- has no
    # rank check: a singular Hessian falls back to the pseudo-inverse silently,
    # same as every other Newton-Raphson step. The poorly-conditioned result is
    # instead surfaced as a warning, not a hard failure.
    result = _fit_federated([collinear_df], ["age", "age_x2"])
    assert any("poorly conditioned" in w for w in result["warnings"])


def test_numerical_edge_cases_max_held_event_fraction_exceeded_raises_survival_error(healthy_df):
    with pytest.raises(SurvivalError):
        _fit_federated([healthy_df], ["age"], risk_set_min_change=50, max_held_event_fraction=0.01)
