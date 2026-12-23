# Changelog

All notable changes to `kaplan_meier` are documented here. Versioning is per-image
semver (AGENTS.md §11): a breaking change to params or output shape is a major bump.

## 0.1.1 - 2026-12-23

Bumps `v6core` to 0.1.1 to pick up two patient-privacy fixes found before this
image's first real-collaboration run (HANDOFF.md fix 1).

### Fixed
- The `NON_NUMERIC` error raised when `time_col` fails numeric coercion, and the
  `NON_NUMERIC`/`NON_BINARY` errors raised when deriving `event_col`, no longer
  quote the offending cell or value(s) -- readable by the requesting researcher
  in the subtask result. `NON_BINARY` now reports a distinct-value count instead
  of the values themselves.
- An unexpected node-side exception is now logged (server-side) with only the
  exception type, function name and file/line -- not the full exception text and
  traceback, which a node forwards to the vantage6 server unless
  `share_algorithm_logs: false` is set.

**Results change:** no.

**Don't use 0.1.0** -- a non-numeric `time_col` or `event_col` can leak raw cell
values through the error message, and an unexpected error writes its full text
to the node's log.

## 0.1.0 - 2026-12-13

Initial release, porting the legacy `kaplan_meier` onto `v6core` -- the first
algorithm on the new `v6core.survival` module (binned risk/event counts, the
risk-set guard, shared with `cox_regression`'s future risk-set-guard needs,
though not its exact-time binning).

### Added
- Federated Kaplan-Meier survival curve over `time_col`/`event_col` (with
  `event_representation`), binned by `time_resolution`, with Greenwood's-formula
  standard errors and 95% confidence intervals.
- `min_events`, enforced per node alongside `min_rows` (the legacy method had no
  event floor at all).
- `v6core.survival`: `build_time_grid`, `local_risk_event_counts`,
  `aggregate_risk_event_counts`, `apply_risk_set_guard`, `kaplan_meier_curve`.
- `v6core.privacy`: `time_resolution` promoted to a first-class privacy threshold
  (default 30, absolute minimum 7), replacing the legacy `step_days`.

### Fixed (vs. the legacy algorithm, AGENTS.md §14)
- The exact per-node maximum follow-up time is no longer logged, released in the
  final output, **or transmitted to the aggregator at all** -- it's rounded up to
  `time_resolution` node-side (`v6core.survival.cap_to_resolution`) before it ever
  leaves the node, the same place `descriptive_statistics` caps `minmax`. Only the
  capped value is used internally to size the shared time grid.
- Uses the standard envelope, parameter names and privacy threshold model
  (AGENTS.md §7.1, §9.1, §8.4) instead of raising `ValueError`/returning ad hoc
  `{"error": ...}`.
- A bare `client.wait_for_results()` is replaced by `v6core.orchestration.fan_out`'s
  explicit `timeout_s` deadline -- an organization with no node running no longer
  hangs the whole run.

### Not included
- The legacy `noise_type`/`snr`/`random_seed` noise injection: it's itself one of
  the bugs this port fixes (a fresh seed was generated and echoed back in the
  output when unset), and the mechanism -- keying noise on a request parameter --
  is the opposite of AGENTS.md §8.4's guidance ("deterministic noise keyed on a
  hash of the node's own dataset, never a key from the request"). Left out for now,
  same as `descriptive_statistics` left its own noise primitives unwired.
- Stratified curves (`group_by`): no shipped algorithm implements it yet, and the
  legacy method had no stratified-curve support either.
