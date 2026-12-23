# Changelog

All notable changes to `descriptive_statistics` are documented here. Versioning is
per-image semver (AGENTS.md §11): a breaking change to params or output shape is a
major bump.

## 0.2.0 - 2026-12-23

Bumps `v6core` to 0.1.1. Bugs found before this image's first
real-collaboration run (HANDOFF.md fixes 1b and 3).

### Added
- `"suppressed_organizations": <n>` next to `"value"` in `nrows`/`nans`/
  `outliers`, whenever at least one qualifying node's own count was suppressed
  (below `min_cell_count`) -- omitted when none were. See the README and
  AGENTS.md §9.2.

### Fixed
- **Counts could be too low with no sign anything was left out, status staying
  `"ok"`.** A node that doesn't report a `counts`/`binned_counts` label at all
  may still be hiding it below its own `min_cell_count`, merged into that node's
  own `"<other>"`. `"<other>"`'s upper bound is now added to the label's `upper`
  in that case (never `lower`) -- three sites with 20/4/4 patients in a category
  used to give `{"lower": 20, "upper": 20}` for a true count of 28; now
  `{"lower": 20, "upper": 30}`. Reveals nothing new, only widens an existing
  range.
- A suppressed site for `mean`/`std`/`minmax` is now counted in the existing
  "missing or suppressed on N node(s)" warning -- it used to report a dict with
  every field `null`, which slipped past that warning entirely (unlike
  `nrows`/`nans`/`outliers`'s standard suppressed-count shape). Deliberately
  **not** extended to `nans`/`outliers`: zero missing values or zero outliers is
  itself "suppressed" below `min_cell_count`, so warning on it would make nearly
  every clean study come back `"partial"`.
- An unexpected node-side exception is now logged (server-side) with only the
  exception type, function name and file/line -- not the full exception text and
  traceback, which a node forwards to the vantage6 server unless
  `share_algorithm_logs: false` is set.

**Results change:** yes -- `counts`/`binned_counts` upper bounds can be wider
than before when another node hid the same label below its own threshold.

**Don't use 0.1.0** -- a count can be understated with no warning when a
contributing site was itself suppressed, and a ranged count can look exact when
the true total is meaningfully higher.

## 0.1.0 - 2026-11-21

Initial release, porting the legacy `fed_statistics` and `average` onto `v6core`.

### Added
- `counts`, `binned_counts`, `minmax`, `mean`, `std`, `nrows`, `nans`, `outliers`
  statistics over arbitrary columns, with `filters` and `inliers`.

### Fixed (vs. the legacy algorithms, AGENTS.md §14)
- `minmax` is now always capped or rounded, never released at raw precision.
- Row count is no longer exposed in the output (used internally for `min_rows` only).
- Rare/small categories are merged into `"<other>"` instead of shown with a suppressed
  count under their own label (a label-only disclosure the legacy suppression missed).
- One bad column (missing, or non-numeric for a statistic that needs it) only drops
  that column/statistic; it no longer fails the whole node.
- Uses the standard envelope, parameter names and privacy threshold model (AGENTS.md
  §7.1, §9.1, §8.4) instead of raising `ValueError`/returning ad hoc `{"error": ...}`.

### Not included
- Quantiles (see README: no exact pooled-equivalent method exists yet).
- Secondary/deterministic-noise suppression (the primitives exist in
  `v6core.privacy`, not wired into this image).
