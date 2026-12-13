import numpy as np
import pandas as pd
import pytest
import statsmodels.api as sm

from logistic_regression import core
from v6core import glm
from v6core.envelope import AlgorithmError
from v6core.inference import InferenceError
from v6core.iteration import IterationResult

PREDICTOR_COLS = ["age"]
OUTCOME_COL = "event"
MIN_ROWS = 1
MIN_EVENTS = 1
MIN_EVENTS_PER_PARAMETER = 1


def _shard(df: pd.DataFrame, n: int) -> list[pd.DataFrame]:
    size = -(-len(df) // n)  # ceil division, so n shards always covers every row
    return [df.iloc[i : i + size] for i in range(0, len(df), size)]


def _fit_federated(
    shards: list[pd.DataFrame],
    predictor_cols: list[str] = PREDICTOR_COLS,
    outcome_col: str = OUTCOME_COL,
    outcome_representation: dict | None = None,
    max_iterations: int = 50,
    tolerance: float = 1e-8,
    min_rows: int = MIN_ROWS,
    min_events: int = MIN_EVENTS,
    min_events_per_parameter: int = MIN_EVENTS_PER_PARAMETER,
) -> dict:
    """Drive the IRLS loop by hand over `core.py`'s pure functions -- mirrors what
    `v6core.iteration.run_iteration` does, without any vantage6 involvement, so this
    stays a pure core.py test (AGENTS.md §3.1)."""
    n_params = len(predictor_cols) + 1

    row_stats = [
        core.local_row_stats(
            shard,
            predictor_cols,
            outcome_col,
            outcome_representation,
            None,
            min_rows,
            min_events,
            min_events_per_parameter,
        )
        for shard in shards
    ]
    fixed_sums_total = glm.sum_binomial_fixed_sums([r["fixed_sums"] for r in row_stats])
    initial_logit, _, _ = glm.binomial_null_model(fixed_sums_total)
    beta = np.zeros(n_params, dtype=float)
    beta[0] = initial_logit

    converged = False
    iteration = 0
    diagnostics: dict = {}
    while iteration < max_iterations:
        iteration += 1
        round_results = [
            core.local_glm_round(
                shard, predictor_cols, outcome_col, outcome_representation, beta.tolist(), None
            )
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


def _pooled_logit(df: pd.DataFrame):
    X = sm.add_constant(df[PREDICTOR_COLS].astype(float))
    y = df[OUTCOME_COL].astype(float)
    return sm.GLM(y, X, family=sm.families.Binomial()).fit()


class TestFederatedEqualsPooled:
    """AGENTS.md §10.1: federated must equal pooled, tight tolerances on coefficients and SEs."""

    def test_coefficients_and_se_match_statsmodels_glm(self, healthy_df):
        federated = _fit_federated(_shard(healthy_df, 4))
        pooled = _pooled_logit(healthy_df)

        by_term = {c["term"]: c for c in federated["coefficients"]}
        for term, pooled_estimate, pooled_se in zip(
            ["Intercept", *PREDICTOR_COLS], pooled.params, pooled.bse, strict=True
        ):
            assert by_term[term]["estimate"] == pytest.approx(pooled_estimate, abs=1e-5)
            assert by_term[term]["std_error"] == pytest.approx(pooled_se, abs=1e-5)

        assert federated["fit"]["n_observations"] == len(healthy_df)
        assert federated["fit"]["n_events"] == int(healthy_df[OUTCOME_COL].sum())
        assert federated["fit"]["converged"] is True
        assert federated["fit"]["deviance"] == pytest.approx(pooled.deviance, abs=1e-4)
        assert federated["fit"]["null_deviance"] == pytest.approx(pooled.null_deviance, abs=1e-4)

    def test_exp_fields_are_populated_for_logit(self, healthy_df):
        federated = _fit_federated([healthy_df])
        for c in federated["coefficients"]:
            assert c["exp_estimate"] == pytest.approx(np.exp(c["estimate"]))

    def test_statistic_is_z_not_t(self, healthy_df):
        # Binomial's dispersion is fixed at 1, so df_residual=None is passed to
        # coefficient_table -- a z-statistic path, same as Poisson.
        federated = _fit_federated([healthy_df])
        intercept = next(c for c in federated["coefficients"] if c["term"] == "Intercept")
        assert intercept["statistic"] == pytest.approx(intercept["estimate"] / intercept["std_error"])


class TestOutcomeRepresentation:
    def test_equals_mode_derives_binary_outcome_and_matches_pooled(self, healthy_df):
        df = healthy_df.assign(status=np.where(healthy_df["event"] == 1, "dead", "alive"))
        representation = {"mode": "equals", "positive_value": "dead"}
        federated = _fit_federated(_shard(df, 3), outcome_col="status", outcome_representation=representation)

        pooled_df = df.assign(event_derived=(df["status"] == "dead").astype(float))
        pooled = sm.GLM(
            pooled_df["event_derived"],
            sm.add_constant(pooled_df[PREDICTOR_COLS].astype(float)),
            family=sm.families.Binomial(),
        ).fit()

        by_term = {c["term"]: c for c in federated["coefficients"]}
        for term, pooled_estimate in zip(["Intercept", *PREDICTOR_COLS], pooled.params, strict=True):
            assert by_term[term]["estimate"] == pytest.approx(pooled_estimate, abs=1e-5)


class TestSeparation:
    """AGENTS.md §4's `separation.csv`: `separable_marker` perfectly predicts `event`.

    Defined behavior (not a crash, not a special error code): `eta`/`mu` are clipped
    for numerical safety, so IRLS never diverges to NaN/Inf. The separation *warning*
    is deliberately keyed off fitted probabilities saturating near 0/1
    (`v6core.glm.SEPARATION_MU_THRESHOLD`), not off the (much later-triggered) eta
    clip -- a predictor that perfectly separates the outcome pushes fitted
    probabilities to the extremes within a handful of rounds, well before beta grows
    large enough to actually hit the clip bound (empirically confirmed: beta needs
    ~30 rounds to get there on this fixture, past the default `max_iterations`=25).
    Using the default here (not an inflated override) is the point of this test --
    it's what a researcher who didn't know about separation would actually run.

    There is deliberately no test asserting the warning *doesn't* fire on a strong
    predictor -- there is no summary statistic that cleanly tells quasi-separation
    apart from a legitimately very strong (but finite) one (both saturate fitted
    probabilities near 0/1, just at different rates; confirmed empirically before
    settling on the wording below, not assumed). `core.build_result`'s warning is
    phrased as "check for this", true in both cases, not "this fit is wrong" -- see
    `TestStrongPredictorIsNotMisidentifiedAsUnreliable` below for the case this
    wording is designed to stay honest about.
    """

    # logistic_regression/params.py's real default -- this test's whole point is to
    # check the product's actual default surfaces the warning, not whatever value
    # `_fit_federated`'s own helper signature happens to default to for convenience.
    PRODUCT_DEFAULT_MAX_ITERATIONS = 25

    def test_separation_is_not_a_crash_and_surfaces_a_clear_warning_at_default_settings(self, separation_df):
        federated = _fit_federated(
            [separation_df],
            predictor_cols=["separable_marker"],
            max_iterations=self.PRODUCT_DEFAULT_MAX_ITERATIONS,
        )

        assert any("separat" in w.lower() for w in federated["warnings"])

    def test_separation_warning_fires_well_before_the_eta_clip_is_reached(self, separation_df):
        # At the default max_iterations=25, IRLS hasn't converged yet (beta is still
        # growing) -- the separation warning must still fire from the extreme-mu
        # signal, not depend on reaching the eta-clip-saturated fixed point.
        federated = _fit_federated(
            [separation_df],
            predictor_cols=["separable_marker"],
            max_iterations=self.PRODUCT_DEFAULT_MAX_ITERATIONS,
        )

        assert federated["fit"]["converged"] is False


class TestStrongPredictorIsNotMisidentifiedAsUnreliable:
    """A legitimately strong (but finite, non-separating) predictor also saturates
    fitted probabilities near 0/1 for a large share of rows -- empirically, a
    coefficient of 8 on a N(0, 4) predictor saturates ~85% of rows, well above a
    naive "most rows are extreme" cutoff, yet still converges to the exact
    statsmodels-matching MLE with a normal, finite standard error. There is no
    fraction-of-extreme-rows threshold that avoids firing the separation warning here
    (confirmed by testing one before choosing the wording in `build_result` instead) --
    what must hold regardless of whether the warning fires is that the *fit itself* is
    unaffected: correct coefficients, correct SEs, 'converged': true.
    """

    def test_strong_predictor_still_matches_pooled_regardless_of_the_warning(self):
        rng = np.random.default_rng(0)
        x = rng.normal(0, 4, size=2000)
        y = (rng.uniform(size=2000) < 1.0 / (1.0 + np.exp(-8.0 * x))).astype(float)
        df = pd.DataFrame({"x": x, "event": y})

        federated = _fit_federated([df], predictor_cols=["x"], outcome_col="event", max_iterations=50)
        pooled = sm.GLM(df["event"], sm.add_constant(df[["x"]]), family=sm.families.Binomial()).fit()

        by_term = {c["term"]: c for c in federated["coefficients"]}
        for term, pooled_estimate, pooled_se in zip(
            ["Intercept", "x"], pooled.params, pooled.bse, strict=True
        ):
            assert by_term[term]["estimate"] == pytest.approx(pooled_estimate, abs=1e-4)
            assert by_term[term]["std_error"] == pytest.approx(pooled_se, abs=1e-4)
        assert federated["fit"]["converged"] is True
        # The heuristic warning does fire here (85% of rows are extreme) -- the point
        # of this test is that firing doesn't mean the fit itself is wrong.
        assert any("separat" in w.lower() for w in federated["warnings"])


class TestPrivacy:
    def test_node_below_min_events_per_parameter_releases_zeroed_fixed_sums(self, healthy_df):
        tiny = healthy_df.iloc[:2]
        stats = core.local_row_stats(
            tiny,
            PREDICTOR_COLS,
            OUTCOME_COL,
            None,
            None,
            min_rows=1,
            min_events=1,
            min_events_per_parameter=10,
        )

        assert stats["n"] == 2
        assert stats["fixed_sums"]["y_sum"] == 0.0

    def test_node_above_floors_releases_real_sums(self, healthy_df):
        shard = healthy_df.iloc[:100]
        stats = core.local_row_stats(
            shard,
            PREDICTOR_COLS,
            OUTCOME_COL,
            None,
            None,
            min_rows=5,
            min_events=10,
            min_events_per_parameter=10,
        )

        assert stats["n"] == 100
        assert stats["fixed_sums"]["y_sum"] > 0.0

    def test_few_events_profile_zeroes_sums_below_default_min_events(self, few_events_df):
        # Below v6core.privacy.DEFAULTS.min_events (10): only 2 events in 200 rows.
        stats = core.local_row_stats(
            few_events_df,
            PREDICTOR_COLS,
            OUTCOME_COL,
            None,
            None,
            min_rows=5,
            min_events=10,
            min_events_per_parameter=10,
        )

        assert stats["n_events"] == 2
        assert stats["fixed_sums"]["y_sum"] == 0.0


class TestFaultIsolation:
    def test_missing_column_fails_the_whole_node(self, healthy_df):
        with pytest.raises(AlgorithmError) as exc_info:
            core.local_row_stats(
                healthy_df,
                ["does_not_exist"],
                OUTCOME_COL,
                None,
                None,
                MIN_ROWS,
                MIN_EVENTS,
                MIN_EVENTS_PER_PARAMETER,
            )
        assert exc_info.value.code == "MISSING_COLUMN"

    def test_non_numeric_column_fails_the_whole_node(self, broken_df):
        with pytest.raises(AlgorithmError) as exc_info:
            core.local_row_stats(
                broken_df, ["age"], OUTCOME_COL, None, None, MIN_ROWS, MIN_EVENTS, MIN_EVENTS_PER_PARAMETER
            )
        assert exc_info.value.code == "NON_NUMERIC"

    def test_non_binary_outcome_without_representation_is_non_binary(self):
        df = pd.DataFrame({"age": [1.0, 2.0, 3.0], "event": [0.0, 1.0, 2.0]})
        with pytest.raises(AlgorithmError) as exc_info:
            core.local_row_stats(df, ["age"], "event", None, None, 1, 1, 1)
        assert exc_info.value.code == "NON_BINARY"

    def test_unknown_representation_mode_is_invalid_param(self, healthy_df):
        with pytest.raises(AlgorithmError) as exc_info:
            core.local_row_stats(healthy_df, PREDICTOR_COLS, OUTCOME_COL, {"mode": "bogus"}, None, 1, 1, 1)
        assert exc_info.value.code == "INVALID_PARAM"

    def test_empty_after_filter_raises_whole_node_error(self, healthy_df):
        with pytest.raises(AlgorithmError) as exc_info:
            core.local_row_stats(
                healthy_df,
                PREDICTOR_COLS,
                OUTCOME_COL,
                None,
                {"age": {"gte": 10_000}},
                MIN_ROWS,
                MIN_EVENTS,
                MIN_EVENTS_PER_PARAMETER,
            )
        assert exc_info.value.code == "EMPTY_AFTER_FILTER"


class TestNumericalEdgeCases:
    """AGENTS.md §10.4: collinear data gives RANK_DEFICIENT; too few rows gives TOO_FEW_OBSERVATIONS."""

    def test_collinear_predictors_give_rank_deficient(self, collinear_df):
        with pytest.raises(InferenceError) as exc_info:
            _fit_federated([collinear_df], predictor_cols=["age", "age_x2"])
        assert exc_info.value.code == "RANK_DEFICIENT"

    def test_too_few_rows_gives_too_few_observations(self, healthy_df):
        # 2 rows, 2 parameters (intercept + 1 predictor): zero residual degrees of freedom.
        shard = healthy_df.iloc[:2]
        with pytest.raises(InferenceError) as exc_info:
            _fit_federated([shard], min_rows=1, min_events=1, min_events_per_parameter=1)
        assert exc_info.value.code == "TOO_FEW_OBSERVATIONS"
