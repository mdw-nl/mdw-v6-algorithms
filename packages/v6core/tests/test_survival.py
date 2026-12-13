import numpy as np
import pytest

from v6core.survival import (
    SurvivalError,
    aggregate_risk_event_counts,
    apply_cox_risk_set_guard,
    apply_risk_set_guard,
    build_time_grid,
    cap_to_resolution,
    kaplan_meier_curve,
    local_risk_event_counts,
)


def test_cap_to_resolution_rounds_up_to_next_multiple():
    assert cap_to_resolution(85, 30) == 90


def test_cap_to_resolution_exact_multiple_is_unchanged():
    assert cap_to_resolution(90, 30) == 90


def test_cap_to_resolution_zero_is_zero():
    assert cap_to_resolution(0, 30) == 0


def test_build_time_grid_steps_past_max_time():
    assert build_time_grid(80, 30) == [0, 30, 60, 90]


def test_build_time_grid_zero_max_time_is_one_step():
    assert build_time_grid(0, 30) == [0]


def test_build_time_grid_on_a_capped_max_time_still_covers_the_raw_max():
    # The grid built from a privacy-capped max (AGENTS.md §8.1 -- the exact
    # per-node max must never cross the wire) must still cover the raw value it
    # was capped from, for every raw value within that resolution bucket.
    raw_max = 85.0
    capped = cap_to_resolution(raw_max, 30)
    grid = build_time_grid(capped, 30)
    assert grid[-1] + 30 > raw_max


def test_local_risk_event_counts_basic():
    time = np.array([10, 20, 30, 40, 50, 60, 70, 80], dtype=float)
    event = np.array([1, 1, 0, 1, 0, 1, 1, 0])
    counts = local_risk_event_counts(time, event, [0, 30, 60])
    assert counts == {"n_risk": [8, 6, 3], "n_events": [2, 1, 2]}


def test_local_risk_event_counts_last_bucket_extends_by_step_size():
    # Only one explicit grid point: the last bucket must still span [t, t + step)
    # using the grid's own (single) point as the implied step size.
    time = np.array([5.0, 25.0])
    event = np.array([1, 1])
    counts = local_risk_event_counts(time, event, [10])
    assert counts == {"n_risk": [1], "n_events": [0]}


def test_aggregate_risk_event_counts_sums_across_nodes():
    a = {"n_risk": [8, 6, 3], "n_events": [2, 1, 2]}
    b = {"n_risk": [4, 3, 1], "n_events": [1, 0, 1]}
    combined = aggregate_risk_event_counts([a, b])
    assert combined["n_risk"].tolist() == [12, 9, 4]
    assert combined["n_events"].tolist() == [3, 1, 3]


def test_aggregate_risk_event_counts_empty_input():
    combined = aggregate_risk_event_counts([])
    assert combined["n_risk"].tolist() == []
    assert combined["n_events"].tolist() == []


def test_kaplan_meier_curve_shape_and_survival_at_zero():
    time_steps = [0, 30, 60, 90]
    n_risk = np.array([8, 6, 3, 1])
    n_events = np.array([2, 1, 2, 0])
    curve = kaplan_meier_curve(time_steps, n_risk, n_events)
    assert len(curve) == 4
    assert curve[0]["survival"] == 1.0
    for point in curve:
        assert set(point) == {"time", "n_risk", "n_events", "survival", "se", "ci_lower", "ci_upper"}


def test_kaplan_meier_curve_matches_classical_product_limit_reference():
    # Independent exact-time product-limit reference, cross-checking the
    # discrete life-table recursion against a differently-written formula --
    # with step=1 and these integer times, each bucket contains exactly one
    # observed time so the two methods coincide exactly.
    times = [3, 5, 5, 8, 8, 8, 12, 15, 15, 20, 24, 30]
    events = [1, 1, 0, 1, 1, 0, 1, 1, 0, 1, 0, 1]
    time_steps = build_time_grid(max(times), 1)
    counts = local_risk_event_counts(np.asarray(times, dtype=float), np.asarray(events), time_steps)
    curve = kaplan_meier_curve(time_steps, np.asarray(counts["n_risk"]), np.asarray(counts["n_events"]))

    times_arr = np.asarray(times, dtype=float)
    events_arr = np.asarray(events)
    event_times = sorted(set(times_arr[events_arr == 1].tolist()))
    survival, var_sum, idx = 1.0, 0.0, 0
    reference = []
    for point in curve:
        q = point["time"]
        while idx < len(event_times) and event_times[idx] < q:
            t = event_times[idx]
            n = int((times_arr >= t).sum())
            d = int(((times_arr == t) & (events_arr == 1)).sum())
            if n > 0:
                survival *= 1 - d / n
            if n > d > 0:
                var_sum += d / (n * (n - d))
            idx += 1
        se = survival * np.sqrt(var_sum)
        reference.append(
            {
                "survival": survival,
                "ci_lower": max(survival - 1.96 * se, 0.0),
                "ci_upper": min(survival + 1.96 * se, 1.0),
            }
        )

    for point, expected in zip(curve, reference, strict=True):
        assert point["survival"] == pytest.approx(expected["survival"], abs=1e-9)
        assert point["ci_lower"] == pytest.approx(expected["ci_lower"], abs=1e-9)
        assert point["ci_upper"] == pytest.approx(expected["ci_upper"], abs=1e-9)


def test_kaplan_meier_curve_survival_is_monotonically_non_increasing():
    rng = np.random.default_rng(2)
    time = rng.integers(1, 200, size=40).astype(float)
    event = rng.integers(0, 2, size=40)
    time_steps = build_time_grid(float(time.max()), 10)
    counts = local_risk_event_counts(time, event, time_steps)
    curve = kaplan_meier_curve(time_steps, np.asarray(counts["n_risk"]), np.asarray(counts["n_events"]))
    survival = [point["survival"] for point in curve]
    assert all(a >= b for a, b in zip(survival, survival[1:], strict=False))


def test_kaplan_meier_curve_ci_bounds_are_clamped_to_valid_probability_range():
    rng = np.random.default_rng(4)
    time = rng.integers(1, 100, size=60).astype(float)
    event = rng.integers(0, 2, size=60)
    time_steps = build_time_grid(float(time.max()), 5)
    counts = local_risk_event_counts(time, event, time_steps)
    curve = kaplan_meier_curve(time_steps, np.asarray(counts["n_risk"]), np.asarray(counts["n_events"]))
    for point in curve:
        assert 0.0 <= point["ci_lower"] <= point["survival"] <= point["ci_upper"] <= 1.0


class TestApplyRiskSetGuard:
    def test_default_min_change_of_one_never_holds(self):
        n_risk = np.array([10, 9, 7, 4])
        n_events = np.array([1, 2, 3, 4])
        out_risk, out_events, stats = apply_risk_set_guard(
            n_risk, n_events, min_change=1, max_held_event_fraction=None
        )
        assert stats["steps_held"] == 0
        np.testing.assert_array_equal(out_risk, n_risk)
        np.testing.assert_array_equal(out_events, n_events)

    def test_single_departure_is_held_and_its_events_fold_forward(self):
        # 10 -> 9 at-risk is exactly one departure; min_change=2 must hold step 1
        # at step 0's n_risk, and fold its 2 events into step 2 (which clears the
        # threshold on its own: 10 -> 7 is 3 departures since the last release, so
        # step 2 releases fresh and absorbs step 1's carried events).
        n_risk = np.array([10, 9, 7, 4])
        n_events = np.array([1, 2, 3, 4])
        out_risk, out_events, stats = apply_risk_set_guard(
            n_risk, n_events, min_change=2, max_held_event_fraction=None
        )
        assert stats["steps_held"] == 1
        assert out_risk.tolist() == [10, 10, 7, 4]
        assert out_events.tolist() == [1, 0, 5, 4]
        assert out_events.sum() == n_events.sum()

    def test_total_events_are_conserved_regardless_of_holding_pattern(self):
        rng = np.random.default_rng(0)
        n_risk = np.sort(rng.integers(1, 100, size=20))[::-1]
        n_events = rng.integers(0, 5, size=20)
        for min_change in (1, 2, 3, 5, 10, 50):
            _, out_events, _ = apply_risk_set_guard(n_risk, n_events, min_change, None)
            assert out_events.sum() == n_events.sum()

    def test_held_periods_accumulate_against_the_last_true_release(self):
        n_risk = np.array([10, 9, 8, 7])
        n_events = np.array([1, 1, 1, 1])
        out_risk, out_events, stats = apply_risk_set_guard(
            n_risk, n_events, min_change=2, max_held_event_fraction=None
        )
        # step1: 10->9, 1 departed since release@0 -> held
        # step2: 10->8, 2 departed since release@0 -> released fresh
        # step3: 8->7, 1 departed since release@2 -> held
        assert out_risk.tolist() == [10, 10, 8, 8]
        assert out_events.sum() == 4
        assert stats["steps_held"] == 2

    def test_zero_time_steps_is_a_no_op(self):
        empty = np.zeros(0, dtype=int)
        _, _, stats = apply_risk_set_guard(empty, empty, 5, None)
        assert stats["steps_held"] == 0

    def test_pending_events_at_the_end_fold_into_the_last_step(self):
        n_risk = np.array([10, 10, 10, 10])
        n_events = np.array([1, 1, 1, 1])
        _, out_events, stats = apply_risk_set_guard(
            n_risk, n_events, min_change=5, max_held_event_fraction=None
        )
        assert stats["steps_held"] == 3
        assert out_events.sum() == 4
        assert out_events.tolist() == [1, 0, 0, 3]

    def test_max_held_event_fraction_raises_when_guard_holds_too_much(self):
        n_risk = np.array([30, 29, 28, 27, 26])
        n_events = np.array([1, 1, 1, 1, 1])
        with pytest.raises(SurvivalError, match="max_held_event_fraction"):
            apply_risk_set_guard(n_risk, n_events, min_change=25, max_held_event_fraction=0.1)

    def test_max_held_event_fraction_none_never_raises(self):
        n_risk = np.array([30, 29, 28, 27, 26])
        n_events = np.array([1, 1, 1, 1, 1])
        apply_risk_set_guard(n_risk, n_events, min_change=25, max_held_event_fraction=None)


def _cox_fixture(at_risk_counts: list[int]) -> tuple:
    n = len(at_risk_counts)
    agg1 = np.arange(1, n + 1, dtype=float) * 10.0  # arbitrary, distinguishable values
    agg2 = agg1.reshape(n, 1) * 2.0
    agg3 = agg1.reshape(n, 1, 1) * 3.0
    return np.asarray(at_risk_counts, dtype=float), agg1, agg2, agg3


class TestApplyCoxRiskSetGuard:
    def test_default_min_change_of_one_never_holds(self):
        at_risk_counts, agg1, agg2, agg3 = _cox_fixture([10, 9, 7, 4])
        freq = np.array([1, 1, 1, 1])
        out1, out2, out3, stats = apply_cox_risk_set_guard(
            agg1, agg2, agg3, at_risk_counts, freq, min_change=1, max_held_event_fraction=None
        )
        assert stats["steps_held"] == 0
        np.testing.assert_array_equal(out1, agg1)
        np.testing.assert_array_equal(out2, agg2)
        np.testing.assert_array_equal(out3, agg3)

    def test_single_departure_is_held(self):
        # 10 -> 9 at-risk is exactly one departure; min_change=2 must hold step 1 at
        # step 0's snapshot. 10 -> 7 (3 departures since the last release) clears the
        # threshold at step 2, which releases fresh again.
        at_risk_counts, agg1, agg2, agg3 = _cox_fixture([10, 9, 7, 4])
        freq = np.array([1, 1, 1, 1])
        out1, out2, out3, stats = apply_cox_risk_set_guard(
            agg1, agg2, agg3, at_risk_counts, freq, min_change=2, max_held_event_fraction=None
        )
        assert stats["steps_held"] == 1
        assert out1.tolist() == [agg1[0], agg1[0], agg1[2], agg1[3]]
        np.testing.assert_array_equal(out2[1], out2[0])
        np.testing.assert_array_equal(out3[1], out3[0])

    def test_held_periods_accumulate_against_the_last_true_release(self):
        at_risk_counts, agg1, agg2, agg3 = _cox_fixture([10, 9, 8, 7])
        freq = np.array([1, 1, 1, 1])
        _, _, _, stats = apply_cox_risk_set_guard(
            agg1, agg2, agg3, at_risk_counts, freq, min_change=2, max_held_event_fraction=None
        )
        # step1: 10->9, 1 departed since release@0 -> held
        # step2: 10->8, 2 departed since release@0 -> released fresh
        # step3: 8->7, 1 departed since release@2 -> held
        assert stats["steps_held"] == 2

    def test_zero_time_steps_is_a_no_op(self):
        empty = np.zeros(0)
        empty_vec = np.zeros((0, 1))
        empty_mat = np.zeros((0, 1, 1))
        _, _, _, stats = apply_cox_risk_set_guard(
            empty, empty_vec, empty_mat, empty, empty, min_change=5, max_held_event_fraction=None
        )
        assert stats["steps_held"] == 0

    def test_max_held_event_fraction_raises_when_guard_holds_too_much(self):
        at_risk_counts, agg1, agg2, agg3 = _cox_fixture([30, 29, 28, 27, 26])
        freq = np.array([1, 1, 1, 1, 1])
        with pytest.raises(SurvivalError, match="max_held_event_fraction"):
            apply_cox_risk_set_guard(
                agg1, agg2, agg3, at_risk_counts, freq, min_change=25, max_held_event_fraction=0.1
            )

    def test_max_held_event_fraction_none_never_raises(self):
        at_risk_counts, agg1, agg2, agg3 = _cox_fixture([30, 29, 28, 27, 26])
        freq = np.array([1, 1, 1, 1, 1])
        apply_cox_risk_set_guard(
            agg1, agg2, agg3, at_risk_counts, freq, min_change=25, max_held_event_fraction=None
        )
