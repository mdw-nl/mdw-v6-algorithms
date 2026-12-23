import numpy as np
import pandas as pd
import pytest
import statsmodels.api as sm

from linear_regression import core
from v6core.envelope import AlgorithmError
from v6core.inference import InferenceError

PREDICTOR_COLS = ["age", "num_visits"]
OUTCOME_COL = "time_to_event"
MIN_ROWS = 5
MIN_ROWS_PER_PARAMETER = 10


def _shard(df: pd.DataFrame, n: int) -> list[pd.DataFrame]:
    size = -(-len(df) // n)  # ceil division, so n shards always covers every row
    return [df.iloc[i : i + size] for i in range(0, len(df), size)]


def _local_sums(df: pd.DataFrame, **kwargs) -> dict:
    kwargs.setdefault("filters", None)
    kwargs.setdefault("min_rows", MIN_ROWS)
    kwargs.setdefault("min_rows_per_parameter", MIN_ROWS_PER_PARAMETER)
    return core.local_sums(df, PREDICTOR_COLS, OUTCOME_COL, **kwargs)


def _fit_federated(shards: list[pd.DataFrame]) -> dict:
    local_results = [_local_sums(shard) for shard in shards]
    return core.aggregate_fit(local_results, PREDICTOR_COLS)


def _pooled_ols(df: pd.DataFrame):
    X = sm.add_constant(df[PREDICTOR_COLS].astype(float))
    return sm.OLS(df[OUTCOME_COL].astype(float), X).fit()


# AGENTS.md §10.1: federated must equal pooled, tight tolerances on coefficients and SEs.


def test_federated_equals_pooled_coefficients_and_se_match_statsmodels_ols(healthy_df):
    federated = _fit_federated(_shard(healthy_df, 4))
    pooled = _pooled_ols(healthy_df)

    by_term = {c["term"]: c for c in federated["coefficients"]}
    for term, pooled_estimate, pooled_se in zip(
        ["Intercept", *PREDICTOR_COLS], pooled.params, pooled.bse, strict=True
    ):
        assert by_term[term]["estimate"] == pytest.approx(pooled_estimate, abs=1e-6)
        assert by_term[term]["std_error"] == pytest.approx(pooled_se, abs=1e-6)

    assert federated["fit"]["n_observations"] == len(healthy_df)
    assert federated["fit"]["df_residual"] == int(pooled.df_resid)
    assert federated["fit"]["model_specific"]["r_squared"] == pytest.approx(pooled.rsquared, abs=1e-6)
    assert federated["fit"]["overall_test"]["statistic"] == pytest.approx(pooled.fvalue, abs=1e-6)
    assert federated["fit"]["overall_test"]["p_value"] == pytest.approx(pooled.f_pvalue, abs=1e-6)
    assert federated["fit"]["converged"] is True
    assert federated["fit"]["iterations"] == 1


def test_federated_equals_pooled_single_shard_matches_pooled_exactly(healthy_df):
    # No federation at all (one "node") should reproduce the pooled fit to numerical precision.
    federated = _fit_federated([healthy_df])
    pooled = _pooled_ols(healthy_df)

    by_term = {c["term"]: c for c in federated["coefficients"]}
    for term, pooled_estimate in zip(["Intercept", *PREDICTOR_COLS], pooled.params, strict=True):
        assert by_term[term]["estimate"] == pytest.approx(pooled_estimate, abs=1e-9)


# AGENTS.md §8.1: sums computed on too few rows must never leave the node.


def test_privacy_node_below_min_rows_releases_zeroed_sums(healthy_df):
    tiny = healthy_df.iloc[:2]
    stats = _local_sums(tiny, min_rows=5, min_rows_per_parameter=1)

    assert stats["n"] == 2
    assert np.allclose(stats["xtx"], 0.0)
    assert np.allclose(stats["xty"], 0.0)
    assert stats["yty"] == 0.0


def test_privacy_node_below_rows_per_parameter_releases_zeroed_sums(healthy_df):
    # 15 rows clears min_rows=5 but not min_rows_per_parameter=10 with 3 params (30).
    shard = healthy_df.iloc[:15]
    stats = _local_sums(shard, min_rows=5, min_rows_per_parameter=10)

    assert stats["n"] == 15
    assert np.allclose(stats["xtx"], 0.0)


def test_privacy_node_above_both_floors_releases_real_sums(healthy_df):
    shard = healthy_df.iloc[:40]
    stats = _local_sums(shard, min_rows=5, min_rows_per_parameter=10)

    assert stats["n"] == 40
    assert not np.allclose(stats["xtx"], 0.0)


def test_fault_isolation_missing_column_fails_the_whole_node(healthy_df):
    with pytest.raises(AlgorithmError) as exc_info:
        core.local_sums(
            healthy_df,
            ["age", "does_not_exist"],
            OUTCOME_COL,
            filters=None,
            min_rows=MIN_ROWS,
            min_rows_per_parameter=MIN_ROWS_PER_PARAMETER,
        )
    assert exc_info.value.code == "MISSING_COLUMN"


def test_fault_isolation_non_numeric_column_fails_the_whole_node(broken_df):
    # broken_df has text in 'age' but no missing columns among these -- isolates
    # the NON_NUMERIC path from the MISSING_COLUMN one above.
    with pytest.raises(AlgorithmError) as exc_info:
        core.local_sums(
            broken_df,
            ["age"],
            "num_visits",
            filters=None,
            min_rows=MIN_ROWS,
            min_rows_per_parameter=MIN_ROWS_PER_PARAMETER,
        )
    assert exc_info.value.code == "NON_NUMERIC"


def test_fault_isolation_non_numeric_error_does_not_echo_the_offending_value():
    # HANDOFF.md fix 1a: the researcher could read pandas' own coercion error, which
    # names the cell, in the subtask result.
    sentinel = "J. Jansen 12-03-1961"
    df = pd.DataFrame(
        {"age": [1.0, 2.0, sentinel], "num_visits": [1.0, 2.0, 3.0], OUTCOME_COL: [1.0, 2.0, 3.0]}
    )
    with pytest.raises(AlgorithmError) as exc_info:
        core.local_sums(
            df,
            ["age", "num_visits"],
            OUTCOME_COL,
            filters=None,
            min_rows=MIN_ROWS,
            min_rows_per_parameter=MIN_ROWS_PER_PARAMETER,
        )
    assert sentinel not in exc_info.value.message


def test_fault_isolation_empty_after_filter_raises_whole_node_error(healthy_df):
    with pytest.raises(AlgorithmError) as exc_info:
        _local_sums(healthy_df, filters={"age": {"gte": 10_000}})
    assert exc_info.value.code == "EMPTY_AFTER_FILTER"


# AGENTS.md §10.4: collinear data gives RANK_DEFICIENT; too few rows gives TOO_FEW_OBSERVATIONS.


def test_numerical_edge_cases_collinear_predictors_give_rank_deficient(collinear_df):
    local_results = [
        core.local_sums(
            collinear_df,
            ["age", "age_x2"],
            "time_to_event",
            filters=None,
            min_rows=MIN_ROWS,
            min_rows_per_parameter=1,
        )
    ]
    with pytest.raises(InferenceError) as exc_info:
        core.aggregate_fit(local_results, ["age", "age_x2"])
    assert exc_info.value.code == "RANK_DEFICIENT"


def test_numerical_edge_cases_too_few_rows_gives_too_few_observations(healthy_df):
    # 3 rows, 3 parameters (intercept + 2 predictors): zero residual degrees of freedom.
    shard = healthy_df.iloc[:3]
    local_results = [
        core.local_sums(
            shard, PREDICTOR_COLS, OUTCOME_COL, filters=None, min_rows=1, min_rows_per_parameter=1
        )
    ]
    with pytest.raises(InferenceError) as exc_info:
        core.aggregate_fit(local_results, PREDICTOR_COLS)
    assert exc_info.value.code == "TOO_FEW_OBSERVATIONS"


def test_numerical_edge_cases_canary_unique_value_never_appears_in_output(healthy_df):
    sentinel = -123456.789
    df = healthy_df.copy()
    df.loc[df.index[0], OUTCOME_COL] = sentinel

    fit = _fit_federated([df])

    assert str(sentinel) not in repr(fit)
