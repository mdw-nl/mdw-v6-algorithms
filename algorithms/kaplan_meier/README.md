# kaplan_meier

Federated Kaplan-Meier survival curve, replacing the legacy `kaplan_meier` algorithm.
No covariates: at-risk/event counts are binned into uniform time steps
(`time_resolution`) at every node, summed centrally, and turned into the product-limit
survival estimate with Greenwood's-formula standard errors and normal-approximation
95% confidence intervals. The curve is always binned -- unlike `cox_regression`'s
accepted exact-event-times exception (AGENTS.md §8.1), there is no option to release
exact times here.

Two fixed fan-out rounds, no `v6core.iteration` convergence loop (there's nothing to
iterate to convergence): phase 1 learns each node's usable row/event count and local
maximum time, so the shared time grid can be sized; phase 2 collects each qualifying
node's at-risk/event counts over that grid.

## Parameters

See `kaplan_meier/params.py` (`KaplanMeierParams`) for the single source of truth --
field descriptions there double as this table.

| Parameter | Type | Default | Notes |
|---|---|---|---|
| `time_col` | `str` | required | Non-negative numeric time-to-event/censoring duration column. |
| `event_col` | `str` | required | Binary (0/1) event column, or a column `event_representation` derives to 0/1. |
| `event_representation` | `dict \| null` | `null` | `{'mode': 'presence'\|'equals'\|'isin', ...}`, optionally with `'invert': true`. Omit if `event_col` is already 0/1. |
| `time_resolution` | `int \| null` | privacy default (30) | Bin width for the curve's time steps, in `time_col`'s units. |
| `risk_set_min_change` | `int` | `1` | If fewer than this many individuals left the pooled risk set since the last released step, that step is held and its events folded forward. `1` never holds anything. |
| `max_held_event_fraction` | `float \| null` | `null` (no limit) | Aborts if the fraction of events folded into a held step exceeds this. |
| `filters` | `dict \| null` | `null` | Equality, `isin`, or a `{gte,gt,lte,lt}` range, applied before computing the curve. |
| `organizations` | `list[str] \| null` | `null` (all) | Restrict the fan-out to these organization names. |
| `min_organizations` | `int` | `1` | Quorum, checked after phase 1 and again after phase 2. |
| `min_rows` | `int \| null` | privacy default (5) | Per-node floor on usable rows; below it, that node is excluded entirely (it doesn't shape the time grid or phase 2). |
| `min_events` | `int \| null` | privacy default (10) | Per-node floor on usable events; below it, that node is excluded entirely. |
| `timeout_s` | `float` | `300` | Per-node wait before that node is marked `TIMEOUT`. |

## Output shape

Not a regression result (AGENTS.md §9.3: "non-regression analyses define their own
shape"):

```json
"result": {
  "time_col": "time_to_event",
  "event_col": "event",
  "time_resolution": 30,
  "n_patients": 480,
  "n_events": 175,
  "risk_set_guard": {"steps_held": 0, "held_event_fraction": 0.0},
  "curve": [
    {"time": 0, "n_risk": 480, "n_events": 12, "survival": 1.0, "se": 0.0,
     "ci_lower": 1.0, "ci_upper": 1.0},
    {"time": 30, "n_risk": 455, "n_events": 9, "survival": 0.975, "se": 0.007,
     "ci_lower": 0.961, "ci_upper": 0.989}
  ]
}
```

No rounding inside the algorithm (AGENTS.md §9.2) -- the runner formats numbers for
display.

## Method

- Phase 1 (`get_time_range`) learns each node's usable row/event count and local
  maximum time. A node's `max_time` is withheld (`null`) below `min_rows`/`min_events`
  -- it would otherwise shape the shared time grid even for a node that doesn't
  qualify to contribute anything else. Otherwise it's rounded up to `time_resolution`
  (`v6core.survival.cap_to_resolution`) *before it ever leaves the node* -- the exact
  value is a single-patient maximum follow-up time (AGENTS.md §8.1), traceable even
  though it only crosses the wire to the aggregator and never reaches the final
  output. AGENTS.md §14's "exact per-node maximum time" fix has to happen here, not
  just by excluding it from the final result/logs.
- `central()` builds the shared grid from the qualifying nodes' maximum (
  `v6core.survival.build_time_grid`), sized by `time_resolution`.
- Phase 2 (`compute_risk_event_counts`) reports each qualifying node's at-risk/event
  counts over that grid (`v6core.survival.local_risk_event_counts`).
- `central()` sums phase 2's counts across nodes (`aggregate_risk_event_counts`),
  applies the risk-set guard once on the pooled curve (`apply_risk_set_guard` --
  see "Privacy" below for why this runs centrally, not per node), then computes the
  product-limit survival curve with Greenwood's SE and 95% CI
  (`kaplan_meier_curve`).

## Privacy (AGENTS.md §8)

- **A node's row/event count is always truthful** (needed for `central()`'s
  participation accounting), **but its `max_time` is withheld below `min_rows`/
  `min_events`, and otherwise capped to `time_resolution` before it ever leaves the
  node** -- not just excluded from the final output. The exact value is a
  single-patient maximum follow-up time; it would still be traceable if it only
  crossed the wire to the aggregator and never appeared in the published result, so
  the cap happens node-side, the same place `descriptive_statistics` rounds/caps
  `minmax`.
- **The risk-set guard runs once, centrally, on the pooled curve -- a deliberate
  choice, not the legacy bug left unfixed.** Two consecutive released at-risk counts
  differing by fewer than `risk_set_min_change` individuals reveals whether one
  specific person had an event or was censored in that narrow window (AGENTS.md
  §8.1's "two releases that differ by one patient"). A correct per-node version would
  need each node to independently re-time its own small-delta events onto the shared
  grid -- but every node reports on one grid so sums stay exact (AGENTS.md §3.1/
  §10.1), and merging bins differently per node would break that. The per-node
  `min_rows`/`min_events` floor (applied before the guard ever runs) is the per-node
  half of this protection; the guard itself protects the one curve that's actually
  released.
- **A missing or non-numeric `time_col`, or an `event_col` that isn't binary (and has
  no usable `event_representation`), fails the whole node** -- there's no meaningful
  partial curve to salvage from a dataset with no usable time/event pair.
- **No per-row or per-patient time/event value is ever released** -- only binned
  at-risk/event counts and the curve derived from them.

## Testing

- `tests/test_core.py`: federated-equals-pooled (the curve is identical whether run
  on one shard or split across several, with and without the risk-set guard active),
  `event_representation` parity, the per-node privacy floors, fault isolation (a
  missing/non-numeric/non-binary column fails the whole node), and the risk-set
  guard's `SurvivalError` propagation. Drives `core.py`'s pure functions directly (no
  vantage6 involvement) to keep this a true `core.py`-only test.
- `tests/test_entrypoints.py`: the same plus participation, quorum, and the
  provenance guard -- through the vantage6 mock network (`MockAlgorithmClient`).
- `packages/v6core/tests/test_survival.py`: the shared building blocks
  (`build_time_grid`, `local_risk_event_counts`, `apply_risk_set_guard`,
  `kaplan_meier_curve`) against hand-worked examples and an independent product-limit
  reference implementation.
- `make smoke IMAGE=kaplan_meier` runs `examples/studies/kaplan_meier.yaml` against
  the dev network (`healthy` and `faulty` scenarios).
