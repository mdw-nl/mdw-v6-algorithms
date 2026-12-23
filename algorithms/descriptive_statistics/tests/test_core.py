import numpy as np
import pandas as pd
import pytest

from descriptive_statistics import core
from v6core.envelope import AlgorithmError

MIN_CELL_COUNT = 5
MAX_CATEGORIES = 20


def _spec(stats: list[str], **extra) -> dict:
    return {"stats": stats, "bins": None, "min_cap": None, "max_cap": None, "inliers": None, **extra}


def _run_federated(shards: list[pd.DataFrame], statistics: dict) -> dict:
    """Split `df` into `shards`, run `local_statistics` per shard, aggregate centrally."""
    local_results = [
        core.local_statistics(
            shard, statistics, filters=None, min_cell_count=MIN_CELL_COUNT, max_categories=MAX_CATEGORIES
        )[0]
        for shard in shards
    ]
    columns, warnings = core.aggregate_statistics(local_results, statistics)
    return {"columns": columns, "warnings": warnings}


def _shard(df: pd.DataFrame, n: int) -> list[pd.DataFrame]:
    size = -(-len(df) // n)  # ceil division, so n shards always covers every row
    return [df.iloc[i : i + size] for i in range(0, len(df), size)]


# AGENTS.md §10.1: federated must equal pooled, tight tolerances.


def test_federated_equals_pooled_mean_and_std_match_pooled_exactly(healthy_df):
    statistics = {"age": _spec(["mean", "std", "nrows"])}
    federated = _run_federated(_shard(healthy_df, 4), statistics)["columns"]["age"]

    pooled_mean = healthy_df["age"].mean()
    pooled_std = healthy_df["age"].std(ddof=1)

    assert federated["mean"] == pytest.approx(pooled_mean, abs=1e-9)
    assert federated["std"] == pytest.approx(pooled_std, abs=1e-9)
    assert federated["nrows"] == {"value": len(healthy_df)}


def test_federated_equals_pooled_counts_match_pooled_exactly(healthy_df):
    statistics = {"sex": _spec(["counts"])}
    federated = _run_federated(_shard(healthy_df, 3), statistics)["columns"]["sex"]["counts"]

    pooled_counts = healthy_df["sex"].value_counts()
    for label, count in pooled_counts.items():
        assert federated[str(label)] == {"lower": int(count), "upper": int(count)}


def test_federated_equals_pooled_minmax_matches_pooled_when_capped(healthy_df):
    statistics = {"age": _spec(["minmax"], min_cap=0, max_cap=120)}
    federated = _run_federated(_shard(healthy_df, 5), statistics)["columns"]["age"]

    assert federated["minmax"] == {
        "min": float(healthy_df["age"].min()),
        "max": float(healthy_df["age"].max()),
    }


def test_federated_equals_pooled_binned_counts_match_pooled_histogram(healthy_df):
    bins = [0, 30, 60, 200]
    statistics = {"age": _spec(["binned_counts"], bins=bins)}
    federated = _run_federated(_shard(healthy_df, 4), statistics)["columns"]["age"]["binned_counts"]

    pooled_counts, _ = np.histogram(healthy_df["age"].to_numpy(), bins=bins)
    assert sorted(b["lower"] for b in federated.values()) == sorted(int(c) for c in pooled_counts)


def test_privacy_minmax_without_caps_is_rounded_not_exact(healthy_df):
    statistics = {"age": _spec(["minmax"])}
    federated = _run_federated([healthy_df], statistics)["columns"]["age"]["minmax"]

    exact_min, exact_max = float(healthy_df["age"].min()), float(healthy_df["age"].max())
    assert federated["min"] == core._round_sig(exact_min, core.DEFAULT_MINMAX_SIG_FIGS)
    assert federated["max"] == core._round_sig(exact_max, core.DEFAULT_MINMAX_SIG_FIGS)


def test_privacy_small_count_is_merged_into_other():
    df = pd.DataFrame({"flag": ["A"] * 3 + ["B"] * 20})
    statistics = {"flag": _spec(["counts"])}
    result = _run_federated([df], statistics)["columns"]["flag"]["counts"]

    # Below min_cell_count: never shown under its own label, not even suppressed.
    assert "A" not in result
    assert result["<other>"] == {"lower": 0, "upper": MIN_CELL_COUNT}
    assert result["B"] == {"lower": 20, "upper": 20}


def test_privacy_rare_categories_are_merged_into_other():
    # 25 unique one-off values plus one common one: well past max_categories=20.
    df = pd.DataFrame({"code": [f"rare-{i}" for i in range(25)] + ["common"] * 30})
    statistics = {"code": _spec(["counts"])}
    local_result, errors = core.local_statistics(
        df, statistics, filters=None, min_cell_count=MIN_CELL_COUNT, max_categories=MAX_CATEGORIES
    )

    counts = local_result["columns"]["code"]["counts"]
    assert "common" in counts
    assert "<other>" in counts
    assert all(not label.startswith("rare-") for label in counts)
    assert len(counts) <= MAX_CATEGORIES


def test_privacy_canary_unique_value_never_appears_in_output():
    sentinel = "patient-zxq-9f3e-unique-marker"
    df = pd.DataFrame({"code": ["common"] * 30 + [sentinel]})
    statistics = {"code": _spec(["counts"])}
    local_result, errors = core.local_statistics(
        df, statistics, filters=None, min_cell_count=MIN_CELL_COUNT, max_categories=MAX_CATEGORIES
    )
    columns, warnings = core.aggregate_statistics([local_result], statistics)

    rendered = repr(columns) + repr(warnings) + repr(errors)
    assert sentinel not in rendered


def test_privacy_row_count_is_not_in_the_user_facing_result(healthy_df):
    statistics = {"age": _spec(["mean"])}
    local_result, _ = core.local_statistics(
        healthy_df, statistics, filters=None, min_cell_count=MIN_CELL_COUNT, max_categories=MAX_CATEGORIES
    )
    columns, _ = core.aggregate_statistics([local_result], statistics)

    assert "row_count" not in columns
    assert "row_count" not in columns.get("age", {})


# AGENTS.md §1.3: one failing column or statistic must not fail the whole run.


def test_fault_isolation_missing_column_only_knocks_out_that_column(healthy_df):
    statistics = {"age": _spec(["mean"]), "does_not_exist": _spec(["mean"])}
    result, errors = core.local_statistics(
        healthy_df, statistics, filters=None, min_cell_count=MIN_CELL_COUNT, max_categories=MAX_CATEGORIES
    )

    assert "age" in result["columns"]
    assert "does_not_exist" not in result["columns"]
    assert len(errors) == 1
    assert errors[0].code == "MISSING_COLUMN"
    assert errors[0].scope == "column:does_not_exist"


def test_fault_isolation_non_numeric_column_only_knocks_out_numeric_statistics(broken_df):
    # `age` has text values in `broken_df`; `counts` doesn't need numeric coercion.
    statistics = {"age": _spec(["mean", "counts"])}
    result, errors = core.local_statistics(
        broken_df, statistics, filters=None, min_cell_count=MIN_CELL_COUNT, max_categories=MAX_CATEGORIES
    )

    assert "counts" in result["columns"]["age"]
    assert "mean" not in result["columns"]["age"]
    assert any(e.code == "NON_NUMERIC" and e.scope == "statistic:age.mean" for e in errors)


def test_fault_isolation_empty_after_filter_raises_whole_node_error(healthy_df):
    statistics = {"age": _spec(["mean"])}
    with pytest.raises(AlgorithmError) as exc_info:
        core.local_statistics(
            healthy_df,
            statistics,
            filters={"age": {"gte": 10_000}},
            min_cell_count=MIN_CELL_COUNT,
            max_categories=MAX_CATEGORIES,
        )
    assert exc_info.value.code == "EMPTY_AFTER_FILTER"


# HANDOFF.md fix 3: a count that silently dropped a suppressed/hidden site's
# contribution looked exact or unsuppressed, with status "ok" and no warning.


def test_privacy_ranged_counts_widen_when_a_label_could_be_hiding_in_other_nodes_other_bucket():
    # Three sites with 20, 4 and 4 patients in the same category used to give
    # {"lower": 20, "upper": 20} -- looking exact -- when the true count is 28:
    # the two below-min_cell_count sites' 4 each never appeared under "B" at all,
    # only merged into their own "<other>".
    statistics = {"flag": _spec(["counts"])}
    shards = [
        pd.DataFrame({"flag": ["B"] * 20}),
        pd.DataFrame({"flag": ["B"] * 4}),
        pd.DataFrame({"flag": ["B"] * 4}),
    ]
    result = _run_federated(shards, statistics)["columns"]["flag"]["counts"]

    assert result["B"] == {"lower": 20, "upper": 30}
    true_count = 20 + 4 + 4
    assert result["B"]["lower"] <= true_count <= result["B"]["upper"]


def test_privacy_ranged_counts_true_total_is_always_inside_the_widened_range():
    rng = np.random.default_rng(20261223)
    statistics = {"flag": _spec(["counts"])}
    for _ in range(200):
        n_sites = int(rng.integers(2, 6))
        b_counts = rng.integers(0, 15, size=n_sites)
        # Guarantee at least one site clears min_cell_count, so "B" is always
        # aggregated as its own label rather than being entirely absorbed into
        # "<other>" (which the test couldn't then check "B"'s range against).
        b_counts[0] = rng.integers(MIN_CELL_COUNT, 15)
        true_total = int(b_counts.sum())
        # "filler" always clears min_cell_count on its own, so it never ends up
        # in any site's "<other>" -- keeps "<other>" attributable to "B" alone.
        shards = [
            pd.DataFrame({"flag": ["B"] * int(c) + ["filler"] * (MIN_CELL_COUNT + 10)}) for c in b_counts
        ]
        result = _run_federated(shards, statistics)["columns"]["flag"]["counts"]
        bounds = result["B"]
        assert bounds["lower"] <= true_total <= bounds["upper"]


def test_fault_isolation_suppressed_site_for_mean_std_minmax_is_warned_not_silent():
    # mean/std/minmax report a per-node dict with every field null when suppressed
    # (not the {"value": null, "suppressed": true} shape nrows/nans/outliers use),
    # so a suppressed site used to pass the "statistic present" check and slip
    # through the "missing or suppressed" warning entirely.
    statistics = {"age": _spec(["mean", "std", "minmax"])}
    tiny = pd.DataFrame({"age": [40.0, 41.0]})  # below MIN_CELL_COUNT=5
    healthy = pd.DataFrame({"age": list(range(20, 40))})
    result = _run_federated([healthy, tiny], statistics)

    for statistic in ("mean", "std", "minmax"):
        assert any(f"'{statistic}'" in w and "1 node" in w for w in result["warnings"])
    # The aggregated value itself is unaffected -- only the healthy site
    # contributes, same as before this fix.
    assert result["columns"]["age"]["mean"] == pytest.approx(healthy["age"].mean())


def test_fault_isolation_suppressed_site_for_nrows_adds_suppressed_organizations_not_a_warning():
    # Deliberately the opposite of the mean/std/minmax case above: nrows/nans/
    # outliers get a 'suppressed_organizations' count instead of a warning --
    # zero missing values is also "suppressed", so warning on it would make
    # nearly every clean study 'partial'.
    statistics = {"age": _spec(["nrows"])}
    tiny = pd.DataFrame({"age": [40.0, 41.0]})  # below MIN_CELL_COUNT=5
    healthy = pd.DataFrame({"age": list(range(20, 40))})
    result = _run_federated([healthy, tiny], statistics)

    assert result["columns"]["age"]["nrows"] == {"value": 20, "suppressed_organizations": 1}
    assert not any("nrows" in w for w in result["warnings"])


def test_fault_isolation_aggregate_handles_a_node_missing_a_whole_column(healthy_df):
    statistics = {"age": _spec(["mean"])}
    shards = _shard(healthy_df, 3)
    local_results = [
        core.local_statistics(
            s, statistics, filters=None, min_cell_count=MIN_CELL_COUNT, max_categories=MAX_CATEGORIES
        )[0]
        for s in shards
    ]
    # Simulate one node where the column never made it into its result (e.g. it
    # was suppressed or missing there) -- aggregation must still produce a usable
    # (if partial) answer from the other nodes, with a warning, not a crash.
    del local_results[0]["columns"]["age"]

    columns, warnings = core.aggregate_statistics(local_results, statistics)

    assert columns["age"]["mean"] is not None
    assert any("missing or suppressed on 1 node" in w for w in warnings)
