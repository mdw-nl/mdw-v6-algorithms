# cox_regression

Federated Cox proportional hazards regression, replacing the legacy `coxph`
algorithm. No intercept: Newton-Raphson on the partial likelihood, over the
*exact* unique event times and their frequencies -- AGENTS.md §8.1's one accepted
exception to this repo's usual binned-release privacy rule (mitigated by
`min_events`/`min_events_per_parameter`, the risk-set guard, and the provenance
guard). Ported from the legacy method unchanged (AGENTS.md §14): the same
standardize-before-iterate-and-back-transform-after numerics, the same risk-set
jump guard, the same Wald overall test. Only the plumbing moves to `v6core`.

Three phases, no binning (unlike `kaplan_meier`, which shares `v6core.survival`'s
risk-set-guard *principle* but not its binned-grid functions): phase 1 learns each
qualifying node's unique event times/frequencies; phase 2 collects event-case
covariate sums for pooled standardization; phase 3 drives Newton-Raphson through
`v6core.iteration.run_iteration` (one shared global `beta`, like IRLS -- not
per-organization consensus state).

## Parameters

See `cox_regression/params.py` (`CoxRegressionParams`) for the single source of
truth -- field descriptions there double as this table.

| Parameter | Type | Default | Notes |
|---|---|---|---|
| `time_col` | `str` | required | Non-negative numeric time-to-event/censoring duration column. |
| `event_col` | `str` | required | Binary (0/1) event column, or a column `event_representation` derives to 0/1. |
| `event_representation` | `dict \| null` | `null` | `{'mode': 'presence'\|'equals'\|'isin', ...}`, optionally with `'invert': true`. |
| `predictor_cols` | `list[str]` | required | Numeric covariate columns. No intercept is fitted. |
| `filters` | `dict \| null` | `null` | Equality, `isin`, or a `{gte,gt,lte,lt}` range, applied before fitting. |
| `organizations` | `list[str] \| null` | `null` (all) | Restrict the fan-out to these organization names. |
| `min_organizations` | `int` | `1` | Quorum, checked after phase 1 and again after any mid-iteration drop. |
| `min_rows` | `int \| null` | privacy default (5) | Per-node floor on usable rows; below it, that node's event-time table is never released. |
| `min_events` | `int \| null` | privacy default (10) | Per-node floor on usable events; below it, that node's event-time table is never released. |
| `min_events_per_parameter` | `int \| null` | privacy default (10) | Minimum usable events per fitted parameter, checked per node -- Cox's partial-likelihood degrees of freedom are bounded by events, not rows, so this (not `min_rows_per_parameter`) is the binding per-node overfitting guard. Replaces the legacy `max_pct_vars_vs_obs` (a pooled-total-only check, AGENTS.md §14's fix: "move the floors to the node"). |
| `risk_set_min_change` | `int` | `1` | If fewer than this many individuals left the pooled risk set since the last released Newton-Raphson snapshot, that snapshot is held (repeated). `1` never holds anything. |
| `max_held_event_fraction` | `float \| null` | `null` (no limit) | Aborts if the fraction of events scored against a held snapshot exceeds this. |
| `max_iterations` | `int` | `10` | Maximum Newton-Raphson iterations. |
| `tolerance` | `float` | `1e-6` | Convergence tolerance on the largest coefficient change. |
| `on_node_failure` | `str` | `"abort"` | `"abort"` stops and reports; `"restart_without"` drops the failing organization and redoes phase 1-3's pooling and fit from scratch over the survivors (see "Method" below for why this needs a full redo, not just a final recompute). |
| `timeout_s` | `float` | `300` | Per-node wait before that node is marked `TIMEOUT`. |

Not implemented in v1, by design: `time_resolution` (AGENTS.md §8.1 mentions an
optional binning parameter for Cox's event times; exact times are the legacy
default and behavior either way, and the binning option itself needs re-deriving
the per-bin risk-set math -- deferred, not implemented now). `cox_regression` is
also the one image in this repo with no final-output rounding exception for a
real-but-binned curve (`kaplan_meier`'s), since it shares exact event times
directly by design.

## Output shape

Follows AGENTS.md §9.3's shared regression result shape, with two Cox-specific
differences: `fit.overall_test.type` is `"Wald"` (not Poisson/logistic's `"LR"` --
there's no intercept-only null model to compare deviance against), and
`fit.df_residual`/`fit.deviance`/`fit.null_deviance` are always `null` (Cox has no
residual-degrees-of-freedom or deviance concept). A top-level `risk_set_guard`
block (same shape as `kaplan_meier`'s) reports how many Newton-Raphson rounds held
a stale snapshot.

```json
"result": {
  "coefficients": [
    {"term": "age", "estimate": -0.0068, "std_error": 0.0049, "statistic": -1.38,
     "p_value": 0.17, "ci_lower": -0.0164, "ci_upper": 0.0029,
     "exp_estimate": 0.993, "exp_ci_lower": 0.984, "exp_ci_upper": 1.003}
  ],
  "fit": {
    "method": "newton_raphson", "n_observations": 500, "n_events": 182,
    "df_residual": null, "converged": true, "iterations": 3,
    "log_likelihood": -949.28, "aic": 1900.57,
    "deviance": null, "null_deviance": null,
    "overall_test": {"type": "Wald", "statistic": 1.90, "df": 1, "p_value": 0.17},
    "model_specific": {"r_squared": null, "dispersion": null}
  },
  "risk_set_guard": {"steps_held": 0, "held_event_fraction": 0.0},
  "evaluation": null
}
```

## Method

All three phases clean the data the same way: `time_col`, `event_col` and every
one of `predictor_cols` are required, and any row missing one of them is dropped,
before that phase computes anything (`core._clean_cox_data`, AGENTS.md §3.3 --
"the same row set is used in every phase of a run"). Earlier, each phase cleaned
only the columns its own computation touched (phase 1 only `[time_col,
event_col]`, phase 2 only `[event_col, *predictor_cols]`, phase 3 only `[time_col,
*predictor_cols]`), the same as the legacy `coxph` -- so a row with a missing
covariate could still count toward phase 1's row/event totals while silently
vanishing from phase 2/3's sums, understating the standard errors and biasing the
coefficients whenever a covariate had missing values (HANDOFF.md fix 2; "Results
change: yes, but only for data with missing values"). One consequence: the
`min_rows`/`min_events`/`min_events_per_parameter` floors below now count complete
rows, so a node can fail a floor it used to pass, and a missing or non-numeric
predictor now fails a node in phase 1 (not phase 2, as before).

- Phase 1 (`get_local_event_times`): each node reports its usable row/event count
  (always truthful, for participation accounting) and its own unique event
  times/frequencies -- withheld entirely below `min_rows`/`min_events`/
  `min_events_per_parameter` (AGENTS.md §14's fix: the legacy check counted
  non-null outcome rows, not actual events, and only centrally after the fact).
  `central()` pools times/frequencies across qualifying nodes into one globally
  shared, sorted grid (`v6core`-adjacent `core.pool_event_times` -- not in
  `v6core` itself, since nothing else shares this exact-time pooling shape).
- Phase 2 (`compute_local_summed_z`): each qualifying node sums its event-case
  covariates. `central()` derives pooled mean/std (`v6core.standardize.
  combine_sums`) and the standardized pooled event-case sum `z_sum_std` the
  Newton-Raphson derivative needs.
- Phase 3 (`compute_local_iteration_round`, looped via `v6core.iteration.
  run_iteration`): each node computes, per unique event time, the exp-weighted
  risk-set aggregates on standardized covariates. `event_col`/`event_representation`
  are only needed here to agree with phase 1/2 on the usable row set -- this
  phase's own computation never reads the event value itself (risk-set membership
  and X are all it needs per time point; event status is captured via `freq` from
  phase 1 and used centrally in `compute_derivatives`). `central()` sums the
  per-node aggregates, applies `v6core.survival.apply_cox_risk_set_guard` once
  (central-only -- see "Privacy" below), computes the partial-likelihood
  derivatives, and updates `beta` by Newton-Raphson (pseudo-inverse fallback on a
  singular Hessian, matching the legacy exactly -- unlike the GLM family, there's
  no rank check before solving, so collinear predictors get a
  poorly-conditioned-but-not-fatal fit with a warning, not `RANK_DEFICIENT`).
- On a mid-iteration `restart_without` drop: `freq`/`mean`/`std`/`z_sum_std` are
  pooled-across-organizations quantities baked into *every* round's shared kwargs
  (unlike `poisson_regression`/`logistic_regression`'s IRLS, whose per-round sums
  don't depend on any such pooled total until the final diagnostics step) --
  `v6core.iteration.run_iteration`'s plain `kwargs_fn(state)` signature has no
  per-round visibility into the current organization set the way ADMM's
  `kwargs_fn(state, per_org_state)` does. So a drop triggers a full redo: phase
  1/2's already-fetched per-organization results are repooled over the survivors,
  and `run_iteration` is called again from scratch over that survivor set, rather
  than patching the final diagnostics the way `poisson_regression` does.
- Back-transform at the end: `beta_raw = beta_std / std` -- no intercept to adjust,
  Cox's one formula difference from every other regression image here.

## Privacy (AGENTS.md §8)

- **Exact unique event times and frequencies are released per node** -- the one
  deliberate exception in this repo (§8.1), mitigated by `min_events`/
  `min_events_per_parameter` (a node below either releases nothing), the
  risk-set guard, and the provenance guard.
- **The risk-set guard runs once, centrally, on the pooled aggregates -- a
  deliberate choice, not an unfixed legacy bug.** Every node reports its
  `agg1`/`agg2`/`agg3` on the same globally-shared unique event times (from phase
  1), so sums stay exact (AGENTS.md §3.1/§10.1); a per-node guard would need each
  node to independently decide which time points to hold, breaking that
  shared-index invariant -- the same reasoning `kaplan_meier`'s risk-set guard
  documents. The per-node `min_rows`/`min_events`/`min_events_per_parameter`
  floor is the per-node half of this protection.
- **No per-row or per-patient covariate value is ever released** -- only
  per-unique-time aggregate sums/matrices, and the coefficients derived from them.

## Testing

- `tests/test_core.py`: federated-equals-pooled against `lifelines.CoxPHFitter`
  on synthetic (datavalgen) data -- not the legacy test's real
  `HEAD-NECK-RADIOMICS-HN1.csv` (forbidden here, AGENTS.md §8) -- the per-node
  floors, fault isolation, and the condition-number warning on collinear
  predictors (not `RANK_DEFICIENT`, see "Method" above for why). Drives `core.py`'s
  pure functions directly (no vantage6 involvement) to keep this a true
  `core.py`-only test. The `missing_values` profile (holes in a predictor, the
  time column and the event column, at non-overlapping rows) is compared against
  a complete-case pooled fit through `statsmodels.duration.hazard_regression.
  PHReg(ties="breslow")`, not `lifelines.CoxPHFitter` -- Cox uses Breslow ties,
  while lifelines defaults to Efron (HANDOFF.md fix 2).
- `tests/test_entrypoints.py`: the same plus participation, quorum, the
  provenance guard, and a regression test for the mid-iteration-drop redo
  (same shape as `poisson_regression`/`logistic_regression`'s
  `test_restart_without_fixed_sums_*`) -- through the vantage6 mock network.
- `make smoke IMAGE=cox_regression` runs `examples/studies/cox_regression.yaml`
  against the dev network (`healthy` and `faulty` scenarios).
