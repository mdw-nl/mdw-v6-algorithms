import numpy as np
import pandas as pd
import pytest
import statsmodels.api as sm

from poisson_regression import core
from v6core import glm
from v6core.envelope import AlgorithmError
from v6core.inference import InferenceError
from v6core.iteration import IterationResult

PREDICTOR_COLS = ["age"]
OUTCOME_COL = "num_visits"
EXPOSURE_COL = "person_years"
MIN_ROWS = 1
MIN_ROWS_PER_PARAMETER = 1


def _shard(df: pd.DataFrame, n: int) -> list[pd.DataFrame]:
    size = -(-len(df) // n)  # ceil division, so n shards always covers every row
    return [df.iloc[i : i + size] for i in range(0, len(df), size)]


def _fit_federated(
    shards: list[pd.DataFrame],
    predictor_cols: list[str] = PREDICTOR_COLS,
    outcome_col: str = OUTCOME_COL,
    exposure_col: str | None = None,
    max_iterations: int = 50,
    tolerance: float = 1e-10,
    min_rows: int = MIN_ROWS,
    min_rows_per_parameter: int = MIN_ROWS_PER_PARAMETER,
) -> dict:
    """Drive the IRLS loop by hand over `core.py`'s pure functions -- mirrors what
    `v6core.iteration.run_iteration` does, without any vantage6 involvement, so this
    stays a pure core.py test (AGENTS.md §3.1)."""
    n_params = len(predictor_cols) + 1

    row_stats = [
        core.local_row_stats(
            shard, predictor_cols, outcome_col, exposure_col, None, min_rows, min_rows_per_parameter
        )
        for shard in shards
    ]
    fixed_sums_total = glm.sum_poisson_fixed_sums(row_stats)
    initial_log_rate, _, _ = glm.poisson_null_model(fixed_sums_total)
    beta = np.zeros(n_params, dtype=float)
    beta[0] = initial_log_rate

    converged = False
    iteration = 0
    diagnostics: dict = {}
    while iteration < max_iterations:
        iteration += 1
        round_results = [
            core.local_glm_round(shard, predictor_cols, outcome_col, exposure_col, beta.tolist(), None)
            for shard in shards
        ]
        outcome = core.aggregate_round(beta, round_results, n_params)
        beta = outcome.state
        diagnostics = outcome.diagnostics
        if outcome.delta <= tolerance:
            converged = True
            break

    iteration_result = IterationResult(
        state=beta,
        converged=converged,
        iterations=iteration,
        organizations=list(range(len(shards))),
        dropped={},
        diagnostics=diagnostics,
    )
    return core.build_result(iteration_result, fixed_sums_total, predictor_cols)


def _pooled_poisson(df: pd.DataFrame, exposure_col: str | None = None):
    X = sm.add_constant(df[PREDICTOR_COLS].astype(float))
    y = df[OUTCOME_COL].astype(float)
    offset = np.log(df[exposure_col].astype(float)) if exposure_col else None
    return sm.GLM(y, X, family=sm.families.Poisson(), offset=offset).fit()


# AGENTS.md §10.1: federated must equal pooled, tight tolerances on coefficients and SEs.


def test_federated_equals_pooled_coefficients_and_se_match_statsmodels_glm(healthy_df):
    federated = _fit_federated(_shard(healthy_df, 4))
    pooled = _pooled_poisson(healthy_df)

    by_term = {c["term"]: c for c in federated["coefficients"]}
    for term, pooled_estimate, pooled_se in zip(
        ["Intercept", *PREDICTOR_COLS], pooled.params, pooled.bse, strict=True
    ):
        assert by_term[term]["estimate"] == pytest.approx(pooled_estimate, abs=1e-5)
        assert by_term[term]["std_error"] == pytest.approx(pooled_se, abs=1e-5)

    assert federated["fit"]["n_observations"] == len(healthy_df)
    assert federated["fit"]["converged"] is True
    assert federated["fit"]["deviance"] == pytest.approx(pooled.deviance, abs=1e-4)
    assert federated["fit"]["null_deviance"] == pytest.approx(pooled.null_deviance, abs=1e-4)


def test_federated_equals_pooled_offset_path_matches_statsmodels_glm_with_offset(healthy_df):
    federated = _fit_federated(_shard(healthy_df, 3), exposure_col=EXPOSURE_COL)
    pooled = _pooled_poisson(healthy_df, exposure_col=EXPOSURE_COL)

    by_term = {c["term"]: c for c in federated["coefficients"]}
    for term, pooled_estimate in zip(["Intercept", *PREDICTOR_COLS], pooled.params, strict=True):
        assert by_term[term]["estimate"] == pytest.approx(pooled_estimate, abs=1e-5)


def test_federated_equals_pooled_exp_fields_are_populated_for_poisson(healthy_df):
    federated = _fit_federated([healthy_df])
    for c in federated["coefficients"]:
        assert c["exp_estimate"] == pytest.approx(np.exp(c["estimate"]))


def test_federated_equals_pooled_statistic_is_z_not_t(healthy_df):
    # Unlike linear_regression's finite-sample t, Poisson's dispersion is fixed at
    # 1, so df_residual=None is passed to coefficient_table -- a z-statistic path.
    federated = _fit_federated([healthy_df])
    intercept = next(c for c in federated["coefficients"] if c["term"] == "Intercept")
    assert intercept["statistic"] == pytest.approx(intercept["estimate"] / intercept["std_error"])


def test_privacy_node_below_min_rows_per_parameter_releases_zeroed_fixed_sums(healthy_df):
    tiny = healthy_df.iloc[:2]
    stats = core.local_row_stats(
        tiny, PREDICTOR_COLS, OUTCOME_COL, None, None, min_rows=5, min_rows_per_parameter=10
    )

    assert stats["n"] == 2
    assert stats["y_sum"] == 0.0


def test_privacy_node_above_floors_releases_real_sums(healthy_df):
    shard = healthy_df.iloc[:40]
    stats = core.local_row_stats(
        shard, PREDICTOR_COLS, OUTCOME_COL, None, None, min_rows=5, min_rows_per_parameter=10
    )

    assert stats["n"] == 40
    assert stats["y_sum"] > 0.0


def test_fault_isolation_missing_column_fails_the_whole_node(healthy_df):
    with pytest.raises(AlgorithmError) as exc_info:
        core.local_row_stats(
            healthy_df, ["does_not_exist"], OUTCOME_COL, None, None, MIN_ROWS, MIN_ROWS_PER_PARAMETER
        )
    assert exc_info.value.code == "MISSING_COLUMN"


def test_fault_isolation_non_numeric_column_fails_the_whole_node(broken_df):
    with pytest.raises(AlgorithmError) as exc_info:
        core.local_row_stats(broken_df, ["age"], OUTCOME_COL, None, None, MIN_ROWS, MIN_ROWS_PER_PARAMETER)
    assert exc_info.value.code == "NON_NUMERIC"


def test_fault_isolation_non_numeric_error_does_not_echo_the_offending_value():
    # HANDOFF.md fix 1a: the researcher could read pandas' own coercion error, which
    # names the cell, in the subtask result.
    sentinel = "J. Jansen 12-03-1961"
    df = pd.DataFrame({"age": [1.0, 2.0, sentinel], OUTCOME_COL: [1.0, 2.0, 3.0]})
    with pytest.raises(AlgorithmError) as exc_info:
        core.local_row_stats(df, ["age"], OUTCOME_COL, None, None, MIN_ROWS, MIN_ROWS_PER_PARAMETER)
    assert sentinel not in exc_info.value.message


def test_fault_isolation_negative_count_outcome_is_invalid_value():
    df = pd.DataFrame({"age": [1.0, 2.0, 3.0], "num_visits": [1.0, -2.0, 3.0]})
    with pytest.raises(AlgorithmError) as exc_info:
        core.local_row_stats(df, ["age"], "num_visits", None, None, 1, 1)
    assert exc_info.value.code == "INVALID_VALUE"


def test_fault_isolation_non_integer_count_outcome_is_invalid_value():
    df = pd.DataFrame({"age": [1.0, 2.0, 3.0], "num_visits": [1.0, 2.5, 3.0]})
    with pytest.raises(AlgorithmError) as exc_info:
        core.local_row_stats(df, ["age"], "num_visits", None, None, 1, 1)
    assert exc_info.value.code == "INVALID_VALUE"


def test_fault_isolation_non_positive_exposure_is_invalid_value():
    df = pd.DataFrame({"age": [1.0, 2.0, 3.0], "num_visits": [1.0, 2.0, 3.0], "py": [1.0, 0.0, 2.0]})
    with pytest.raises(AlgorithmError) as exc_info:
        core.local_row_stats(df, ["age"], "num_visits", "py", None, 1, 1)
    assert exc_info.value.code == "INVALID_VALUE"


def test_fault_isolation_empty_after_filter_raises_whole_node_error(healthy_df):
    with pytest.raises(AlgorithmError) as exc_info:
        core.local_row_stats(
            healthy_df,
            PREDICTOR_COLS,
            OUTCOME_COL,
            None,
            {"age": {"gte": 10_000}},
            MIN_ROWS,
            MIN_ROWS_PER_PARAMETER,
        )
    assert exc_info.value.code == "EMPTY_AFTER_FILTER"


# AGENTS.md §10.4: collinear data gives RANK_DEFICIENT; too few rows gives TOO_FEW_OBSERVATIONS.


def test_numerical_edge_cases_collinear_predictors_give_rank_deficient(collinear_df):
    with pytest.raises(InferenceError) as exc_info:
        _fit_federated([collinear_df], predictor_cols=["age", "age_x2"])
    assert exc_info.value.code == "RANK_DEFICIENT"


def test_numerical_edge_cases_too_few_rows_gives_too_few_observations(healthy_df):
    # 2 rows, 2 parameters (intercept + 1 predictor): zero residual degrees of freedom.
    shard = healthy_df.iloc[:2]
    with pytest.raises(InferenceError) as exc_info:
        _fit_federated([shard], min_rows=1, min_rows_per_parameter=1)
    assert exc_info.value.code == "TOO_FEW_OBSERVATIONS"
