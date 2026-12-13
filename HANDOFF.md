# Handoff

Status snapshot and hard-won gotchas for whoever (human or agent) picks this repo up
next. **Read `AGENTS.md` in full first** — it's the actual spec (architecture, privacy
rules, testing, legacy porting notes per algorithm). This file is the supplement: what's
already proven to work, what's still open, and the traps that cost real debugging time
this round so you don't have to re-discover them.

## Where things stand

- **`kaplan_meier` is ported, the first algorithm on the new `v6core.survival`
  module.** Validated live against both dev-network scenarios (`make smoke
  IMAGE=kaplan_meier`): `healthy` (alpha/beta/gamma included, `delta` the
  node-less org correctly times out rather than hanging) and `faulty` (`alpha`'s
  `broken` profile is fine here -- KM only needs `time_to_event`/`event`, which
  that profile doesn't break; `beta`'s `few_events` profile is correctly excluded
  via the new `BELOW_MIN_EVENTS` floor; `gamma` included; `delta` times out).
  - Two fixed fan-out phases, no `v6core.iteration` loop -- there's no convergence
    to iterate to, just "learn the row/event counts and local max time" then "report
    at-risk/event counts over the shared grid." `v6core.survival` (new module:
    `build_time_grid`, `local_risk_event_counts`, `aggregate_risk_event_counts`,
    `apply_risk_set_guard`, `kaplan_meier_curve`) has no vantage6 imports, same
    purity rule as `v6core.glm`/`v6core.iteration`.
  - **The legacy risk-set guard's "central-only" bug (AGENTS.md §14) was
    deliberately left central-only, by explicit user decision this session, not
    silently preserved.** A per-node version would need each node to
    independently re-time its own small-delta events onto the shared grid every
    node must otherwise report on identically for sums to stay exact (AGENTS.md
    §3.1/§10.1) -- merging bins differently per node breaks that invariant. The
    guard runs once, centrally, on the pooled curve; the per-node half of the
    protection is the ordinary `min_rows`/`min_events` floor (already applied
    before the guard ever runs). If this needs revisiting, it's a design
    discussion, not a quick fix -- read `kaplan_meier/README.md`'s "Privacy"
    section first.
  - `time_resolution` (the legacy `step_days`) is now a first-class
    `v6core.privacy` threshold (default 30, absolute minimum 7), not a bare
    algorithm parameter -- same pattern as `min_rows`/`min_events`/etc.
  - **Caught by the advisor, not by first-pass testing: AGENTS.md §14's "exact
    per-node maximum time" fix needs to happen *node-side*, not just by excluding
    it from the final output/logs.** The first version withheld `max_time` below
    the floors and never logged or released it in the final result -- but still
    returned the *exact* value in the phase-1 envelope that crosses the wire to
    the aggregator, which is itself traceable (AGENTS.md §8: "enforce privacy
    inside the image," not by relying on who gets to see which artifact).
    `local_time_range` now caps it to `time_resolution`
    (`v6core.survival.cap_to_resolution`) before it ever leaves the node -- same
    place `descriptive_statistics` caps `minmax`, which is the precedent that
    should have caught this the first time. If you add a per-node value that's
    only used *internally* (never meant for the final output) to a new algorithm,
    that's not an exemption from the floors/capping rules -- ask "does this cross
    the wire at all," not "does this reach the published result."
  - Deliberately **not** ported: the legacy noise injection (`noise_type`/`snr`/
    `random_seed`) -- it's itself one of the bugs this port fixes (a fresh seed
    was echoed back in the output when unset), and keying noise on a request
    parameter is the opposite of AGENTS.md §8.4's guidance. Also not implemented:
    stratified curves (`group_by`) -- no shipped algorithm uses it yet. Both are
    scoped out, not forgotten; see `kaplan_meier/CHANGELOG.md`.
- **`descriptive_statistics`, `linear_regression` and `poisson_regression` are
  ported**, all validated end-to-end against a *live* 4-node vantage6 network (not
  just `MockAlgorithmClient`): `make smoke IMAGE=<name>` passes against both the
  `healthy` and `faulty` dev-network scenarios for each.
  - `linear_regression` is the first algorithm built on the shared GLM scaffold
    (`v6core.glm`, `v6core.inference`): gaussian family, identity link, converges in
    one round (an exact closed-form normal-equations solve, not an iterative
    approximation).
  - `poisson_regression` is the second, and the first to genuinely iterate: it's what
    `v6core.iteration` (the shared IRLS convergence-loop driver) was built against.
    Validated live through a real multi-round IRLS loop across 3 nodes (4 rounds on
    `healthy`, 3 on `faulty`) -- not just a single-round solve. Exercises the
    `exposure_col` offset path and `v6core.inference`'s z-statistic/`exp_fields=True`
    branch, both dormant in `linear_regression`.
  - A real bug was caught in review *after* `poisson_regression` first shipped: when
    `on_node_failure="restart_without"` dropped an organization mid-iteration,
    `central()` recomputed participation but not the pooled fixed sums, so the
    null-model deviance (and the LR test/AIC built on it) were computed over a
    different row set than the fitted deviance -- silently wrong, not an error. Fixed
    in a follow-up commit, with a regression test. `logistic_regression` (below) has
    the same fix from the start.
  - Fault isolation confirmed live for both: a node with a non-numeric predictor
    column fails as a **whole node** (`NON_NUMERIC`), unlike
    `descriptive_statistics`'s independent per-column statistics — every column feeds
    one shared design matrix, so there's no partial result to salvage from one bad
    column.
- **`logistic_regression` is fully ported, both increments.** Increment 1 (IRLS,
  `l1_penalty == 0`) shipped in 0.1.0, validated live (4 rounds on both `healthy` and
  `faulty`). Increment 2 (ADMM, `l1_penalty > 0`, absorbing the legacy
  `admm_logistic_regression`) shipped in 0.2.0 this session, also validated live
  against both scenarios (`healthy`: 3 real nodes included, ADMM converges normally;
  `faulty`: only `gamma` survives node-level failures and ADMM still converges and
  reports on that single surviving organization). Binomial family added to
  `v6core.glm` (`local_binomial_fixed_sums`/`binomial_null_model`/
  `local_binomial_sums`/`fit_binomial_round`/`binomial_covariance`/
  `binomial_admm_x_update`), reusing `v6core.iteration.run_iteration` unchanged for
  IRLS -- confirms the driver is genuinely family-agnostic, not just proven against
  Poisson by coincidence.
  - Increment 1 new-this-port: `min_events`/`min_events_per_parameter` (not
    `min_rows_per_parameter`): the events-per-variable (EPV) rule is the
    statistically correct floor for a binary outcome. `v6core.participation.
    min_events_per_parameter_floor` and a new `BELOW_MIN_EVENTS_PER_PARAMETER` node
    error code mirror the rows-per-parameter pattern exactly.
    `v6core.coerce.derive_binary_outcome` (`outcome_representation`:
    `presence`/`equals`/`isin`, with `invert`) generalizes the legacy ADMM's
    `_derive_binary`. (Quasi-)separation (`datavalgen`'s `separation` profile,
    `separable_marker` perfectly predicts `event`): `eta`/`mu` clipping makes IRLS
    reach a stable fixed point once every affected row saturates the clip bound,
    rather than diverge; `v6core.glm.local_binomial_sums` counts clipped rows
    (`n_clipped`), `core.build_result` turns a nonzero count into a warning
    ("check for separation", not "this fit is wrong" -- confirmed by a three-point
    coefficient sweep, there's no clean statistic that separates quasi-separation
    from a legitimately strong real predictor).
  - Increment 2 (ADMM) new this session:
    - **`v6core.standardize`** (new module): federated mean/std covariate
      standardization (`local_sums`/`combine_sums`) with coefficient back-transform
      (`unstandardize_coefficients`) -- mirrors the legacy `coxph`'s pattern exactly
      (zero-variance columns floor `scale=1`, not divide-by-~0).
    - **`v6core.iteration.run_admm_iteration`**, a second driver alongside
      `run_iteration`, built on `fan_out`'s existing (previously unused)
      per-organization-kwargs support -- every organization needs its own dual
      variable `u_i` and previous iterate `x_i` each round, which doesn't fit
      `run_iteration`'s single-shared-state signature. Consensus math
      (`soft_threshold`/`admm_z_update`/`admm_dual_update`/`admm_residuals`, Boyd et
      al. 2011 §3.3) lives there too, family-agnostic like the rest of
      `v6core.iteration`.
    - **`v6core.glm.binomial_admm_x_update`**: the one family-specific ADMM piece,
      each organization's local penalized fit solved by BFGS
      (`scipy.optimize.minimize`) on a fully vectorized objective/gradient.
    - **`v6core.inference.coefficient_table`'s `penalized` branch**: reports only
      `estimate`/`exp_estimate`, leaves everything else `null` -- its first real
      consumer.
    - Standardization mean/std are recomputed every round from whichever
      organizations are still live in `per_org_state` (derived inside `kwargs_fn`,
      called fresh each round) -- a mid-fit `restart_without` drop is handled with
      *no* special-casing, unlike the evaluation pass's fixed sums, which needed the
      same explicit recompute-on-drop fix `poisson_regression` needed for IRLS.
    - Verified against the pooled solution's KKT stationarity conditions rather than
      an external L1 solver (sklearn isn't a dependency here, and its liblinear
      solver has its own intercept-penalization quirks). **Caught by the advisor,
      not by first-pass testing: the first version of this check ran on a single
      organization, where ADMM's consensus machinery degenerates** (`z` just tracks
      the one local `x`, `u` stays near 0) and can't catch a bug in the
      cross-organization `n_total` scaling or mean/std combine. Fixed by running it
      across a 3-organization shard instead -- still passed, confirming consensus is
      genuinely correct, not trivially correct. If you add a similar
      equals-pooled-style check for `cox_regression`, shard it from the start.
  - 286 tests total, repo-wide (up from 249 after increment 1).
- `packages/v6core/` now has fourteen modules: `envelope`, `provenance`, `coerce`,
  `spec`, `participation`, `params`, `privacy`, `serialization`, `glm`, `inference`,
  `iteration`, `standardize`, and **`survival`** (new this session). Still not
  written: `evaluation`, `split` — those wait for a federated-evaluation consumer
  and `cox_regression`'s train/validation split needs, respectively, same "prove it
  against a real consumer" rule that's held for every module so far.
- 331 tests total, repo-wide (up from 286 after `logistic_regression`'s ADMM
  increment: +22 `packages/v6core/tests/test_survival.py`, +23
  `algorithms/kaplan_meier/tests/`).
- `dev-network/` and `runner/` (`v6run`) are unchanged from earlier sessions (still
  working, still checked against `ideal4omop-poc/real-network`'s real-deployment
  requirements — see that section below, still accurate).
- **The dev network is currently stopped** (`make net-down` was run at the end of this
  session, after `make smoke IMAGE=kaplan_meier` passed against both `healthy` and
  `faulty`). Bring it up with `make net-up` (defaults to `healthy`; `SCENARIO=faulty
  make net-up` for the fault-injection one) — or `make net-reset` if `net-up` fails
  with `UNIQUE constraint failed: organization.name` (see **Other known traps** below,
  it's a known one, not a new bug). Prefer `make net-reset` over `make net-up` outright
  when switching scenarios or picking this up cold.
- `ruff format --check` / `ruff check` / `ty check` are all clean repo-wide. Keep them
  that way — `make lint` before every commit.

## Suggested next step: `cox_regression`

AGENTS.md §3.4 and §14 specify what goes where and what to carry over from the legacy
code — don't re-derive that. The order from previous handoffs still holds:

1. ~~`v6core.glm` + `linear_regression`~~ **Done.**
2. ~~`v6core.iteration` + `poisson_regression`~~ **Done.**
3. ~~`logistic_regression`, increment 1 (IRLS) and increment 2 (ADMM)~~ **Done, both
   increments.** See "Where things stand" above for what each one added. The legacy
   `admm_logistic_regression` is now fully absorbed; its sibling `logistic_regression`
   (FedAvg) stays retired, don't port it.
4. ~~`v6core.survival` + `kaplan_meier`~~ **Done.** See "Where things stand" above,
   especially the risk-set-guard design decision (central-only, deliberately) before
   you touch Cox's own risk-set jump guard — read it as a design discussion, not a
   precedent to blindly copy; Cox's exact-event-times shape may or may not hit the
   same per-node-aggregation tension.
5. **`cox_regression`** last — ported from legacy `coxph` as-is per §8.1's exception,
   needs a regression test against the legacy `coxph` output (only possible once it
   exists to compare against). `coxph`'s `test_standardization.py` invariance-test
   pattern now has two precedents to mirror: `logistic_regression`'s IRLS path
   (rescaling a covariate must leave raw-scale coefficients invariant, not just a
   post-hoc check — `v6core.standardize` already exists for this) — don't confuse it
   with an ADMM/L1-style equals-pooled check if Cox ever grows a penalized variant;
   those are different properties (see the KKT-sharding gotcha below for why pooled
   checks need more than one organization to mean anything).

Use subagents for genuinely independent pieces (survival math vs. datavalgen schema
work vs. docs can run in parallel once the params/output shape is locked). Don't
delegate the *design* decisions (which checks move from legacy central-only to
per-node, what the params model looks like, what a new driver function's interface
looks like) — do those yourself per AGENTS.md §13's checklist, then delegate
implementation. Both `logistic_regression` increments turned out tightly coupled
end-to-end (driver → GLM math → algorithm package, each depending on the previous
one's exact interface) and were faster to do directly than to coordinate subagents
across; expect the same for `kaplan_meier`/`cox_regression`'s core survival math, but
the surrounding plumbing (params model, docs, example studies) parallelizes fine once
that interface is locked.

## New gotchas (found this session, on top of the ones below)

- **Flagging, not resolving: grimoire's `testing.md` says "write tests as plain
  functions, not inside classes," but every existing test file in this repo (11 of
  21 before this session) groups related tests in `Test*` classes.** AGENTS.md §0
  says grimoire wins on conflicts and to flag them so this file can be fixed --
  this one hasn't been resolved either way yet. `kaplan_meier`'s and
  `v6core/tests/test_survival.py`'s new tests matched the repo's existing
  mixed convention this session (plain functions for standalone cases, a class
  only to group a cohesive sub-topic, mirroring `test_glm.py`/`test_coerce.py`)
  rather than picking a side unilaterally. Resolve this with the user before the
  next algorithm's tests, one way or the other, instead of letting it drift
  further.
- **A privacy threshold's `resolve_threshold(name, requested)` is already generic
  by field name** (`v6core/privacy.py`'s `PrivacyThresholds` dataclass + `getattr`)
  **-- adding a new one (`time_resolution`, this session) needs zero changes to
  `resolve_threshold` itself**, only a new dataclass field + `ABSOLUTE_MINIMUMS`
  entry. Don't go looking for a signature to extend if you add another threshold
  later (e.g. something Cox-specific); there isn't one.
- **A dropped-organization recompute bug is easy to introduce and easy to miss**:
  anything derived from a pooled "phase 1" total (fixed sums, null deviance, `n_events`)
  must be recomputed over the *surviving* organizations if `on_node_failure=
  "restart_without"` drops one mid-iteration -- not left at its pre-drop value.
  `poisson_regression` shipped without this (caught in review, fixed after), so this
  pattern is now a checklist item, not just a suggestion: if you add any phase-1 pooled
  total to a new iterative algorithm, write the "drop mid-iteration, assert the total
  matches the surviving-only reference, assert it does *not* match the full-set
  reference" test immediately, the same shape as both `poisson_regression`'s and
  `logistic_regression`'s `TestRestartWithoutFixedSums`.
- **For a genuinely new numerical edge case (like binomial's quasi-separation), run the
  actual numbers by hand before writing the test or deciding the warning text -- and
  then keep checking after the first version looks plausible.** This one took three
  passes, each caught by testing a *specific counter-scenario*, not by more reasoning:
  (1) a clipped-`eta`-based count that was plausible but silently never fired within
  the default `max_iterations` (caught by tracing the actual round-by-round numbers);
  (2) a fitted-probability-based count with an unconditional "coefficients are not
  reliable" message, which false-positived on a legitimately strong (coefficient=8),
  correctly-converged, statsmodels-matching predictor (caught by constructing that
  exact counter-example, not by inspecting the first fixture harder). The final
  version: a low floor (1%) purely to screen trivial tail noise, and wording that says
  "check for separation" rather than "this fit is wrong" -- because **there is no
  summary statistic that cleanly separates quasi-separation from a very strong real
  effect**, confirmed by a three-point sweep (coefficients 1.5/8/∞-equivalent gave
  23%/85%/100% of rows "extreme", no clean gap anywhere). Don't try to find a cleaner
  discriminator later without a counter-example disproving whatever threshold you pick
  first -- a condition-number-based signal looked tempting (true separation: cond
  ~7000; the strong-but-real case: cond ~22) but is an unverified threshold guess on a
  different axis, not a solved problem; a reasonable thing to investigate for Cox's
  equivalent risk (near-tied event times) if it comes up, but don't assume it
  generalizes without the same sweep-and-counter-example treatment.
- **A `RoundOutcome`/`IterationResult` dataclass can carry non-JSON-safe values (a raw
  `np.ndarray` in `diagnostics`, for instance) without issue** -- `v6core.iteration`
  never serializes them; they stay in-process between rounds and are only unpacked by
  the algorithm's own `build_result`-style function at the end. Don't feel compelled to
  `.tolist()` everything that goes into `diagnostics`; only the `kwargs_fn` output
  (which crosses the wire to a node) needs to be JSON-safe.
- **`v6core.glm.local_poisson_sums`/`local_binomial_sums`'s `beta` parameter is typed
  `np.ndarray | list[float]`, not just `np.ndarray`** -- deliberately: the node-side
  function receives it as a plain list (decoded from the task's JSON input), while
  `v6core` unit tests pass a real array directly. `ty` catches this if you narrow the
  type back to `np.ndarray` only; don't.
- **`v6core.inference.coefficient_table`'s `np.exp()` calls can overflow to `inf`** on
  a poorly conditioned fit (large `se` inflates `ci_upper`) -- not a bug (`inf` ->
  `null` downstream via `to_jsonsafe`), but noisy (`RuntimeWarning: overflow
  encountered in exp` on every such test run). Wrapped in `np.errstate(over="ignore")`
  this session; keep that if you touch this function.
- Still true from earlier sessions, carried forward: multiple algorithms sharing test
  file names (`test_core.py`, `test_entrypoints.py`) needed
  `addopts = "--import-mode=importlib"` in the root `pyproject.toml`; this is repo-wide
  and already in place, so a new algorithm's tests don't need anything special.
- Still open from earlier sessions: the grimoire/AGENTS.md pandas-vs-polars conflict
  (AGENTS.md §0 says flag conflicts, not silently resolve them) -- pandas kept, user
  confirmed. Don't revisit without the user raising it again.
- **The node-level privacy floor for sufficient statistics is stricter than
  `descriptive_statistics`'s pattern, and now has three real consumers confirming the
  pattern holds.** AGENTS.md §8.1 says a node should only release a statistic computed
  on too few rows "when the node passes min_rows and rows/events-per-parameter floors"
  — `linear_regression`/`poisson_regression` zero their sums
  (`X'X`/`X'y`/`y'y` or `X'WX`/`X'Wz`/fixed sums) node-side below `min_rows` and
  `min_rows_per_parameter`; `logistic_regression` does the same below `min_rows`,
  `min_events` *and* `min_events_per_parameter` (events, not rows, is the right unit
  for a binary outcome's per-parameter floor -- see `v6core.participation.
  min_events_per_parameter_floor`). All three still truthfully report the raw
  row/event count itself (used only for participation accounting, never in the
  output).
- **The "give a recommendation, or fall back to a sensible default" pattern (from the
  user's `min_rows_per_parameter` feedback last session) applies per-threshold, not
  per-algorithm** — `logistic_regression`'s `min_events_per_parameter` got the same
  explanatory-text treatment in `params.py` as `poisson_regression`'s
  `min_rows_per_parameter` did, not just a copy of the default value. Do the same for
  whatever threshold `kaplan_meier`/`cox_regression` introduce next
  (`risk_set_min_change`, `max_held_event_fraction`).

## Runner / real-network gotchas (from comparing against `ideal4omop-poc/real-network`)

A real vantage6 deployment has requirements the dev network doesn't, because the dev
network is deliberately unencrypted and has no 2FA. If you're about to point `v6run` at
anything other than the dev network, check these:

- **Encryption is implemented but never exercised against a real encrypted
  collaboration.** `v6run.runstudy._setup_encryption` reuses `profile.private_key_path`
  (the organization's *existing* node key) if configured, otherwise connects
  unencrypted. If a real collaboration enforces encryption and you see "uploading
  public key" or "does not match HQ's public key" in the logs on first connect, **stop
  immediately** — it means the configured key doesn't match what the server already has
  registered, and letting it proceed would overwrite the organization's registered key
  and break the node's own ability to decrypt tasks. Never point `private_key_path` at a
  freshly generated key for this reason.
- **MFA is implemented (`v6run run --mfa`) but likewise unverified against a real
  2FA-enabled account.**
- A non-`dev` profile has **no built-in defaults** — every `V6RUN_<NAME>_*` env var is
  required and the error message says exactly which one is missing. This is deliberate:
  don't add defaults for a profile that isn't `dev`, even for convenience.
- **Never put real credentials in any file inside this repo**, not even temporarily to
  test something — this isn't just the usual "secrets don't belong in git" rule. The
  `ideal4omop-poc` sibling project had a real incident: a file-watching feature
  surfaced a plaintext password to an agent the moment it was saved, completely
  independent of any `Read`/`Edit` permission rule on that path. Source real credentials
  from a file **outside** this checkout (`chmod 600`, `source`d before running `v6run`).
- The `Study.organizations` top-level field only reaches the algorithm via
  `Study.effective_params()` — if you add a new code path that reads `study.params`
  directly (instead of calling `effective_params()`), you will silently reintroduce the
  bug this session just fixed (a study meant to restrict the fan-out running against
  everyone instead). `validate()` and `run()` both already go through it; keep doing
  that.

## Other known traps (discovered the hard way in earlier sessions)

- **Never call `client.result.get(id)`** (the single-result endpoint) — it 500s on
  vantage6 4.14.0-rc8's node-lite image (`proxy_results() got an unexpected keyword
  argument 'id'`, a real upstream bug, confirmed by reading the node's own logs). Always
  use the listing endpoint, `client.result.from_task(task_id)`, and match envelopes to
  organizations via each envelope's own `organization_id` field. `v6core.orchestration`
  already does this — don't bypass it with a direct client call in a new algorithm.
- **Never call `client.wait_for_results()`** (node side) or rely on an unbounded wait
  (runner side) — both hang forever if an organization in the collaboration has no node
  running. `fan_out()` and `v6run.runstudy._wait_for_task` both poll against an explicit
  deadline instead; reuse them, don't reinvent.
- **`MockAlgorithmClient.Task.create`'s return-type annotation is wrong** in
  `vantage6-algorithm-tools==4.14.0` (`-> int` when it's really a dict), which breaks
  structural (`Protocol`) typing against the mock client specifically. `v6core._typing`
  has an `AnyAlgorithmClient = AlgorithmClientLike | MockAlgorithmClient` union to work
  around it — use that union in new code that needs to accept either client, don't
  re-derive a narrower Protocol that the mock client fails to satisfy.
- **`dev-network/scripts/devnet.py`'s `reset` must wipe local vantage6 state**, not just
  stop containers — `v6 server start` bind-mounts the server's SQLite DB from
  `~/.local/share/vantage6/server/<name>` on the *host*, which survives `docker down`.
  Switching scenarios (or even just re-running `net-up` after a previous session left
  state around, as happened again this session) without wiping it hits
  `UNIQUE constraint failed: organization.name` on reimport. `_remove_local_vantage6_state()`
  already handles this; call `cmd_reset` (`make net-reset`), don't hand-roll a `down` +
  `up` and don't debug the SQLite error directly — it's always this.
- **`push_image.sh` takes `IMAGE_NAME` and `TAG` as two separate positional args**, not
  a single `name:tag` string — `push_image.sh descriptive_statistics dev`, not
  `push_image.sh descriptive_statistics:dev`.
- **Privacy: merge both below-threshold *and* overflow-past-`max_categories` categories
  into `"<other>"`.** An earlier version of `_compute_counts` only merged overflow, which
  meant a category below `min_cell_count` was still shown under its own label with a
  suppressed range — itself a label-disclosure bug. The canary test in
  `descriptive_statistics/tests/test_core.py` (`TestPrivacy`) is what catches this class
  of bug; make sure any new per-category statistic has an equivalent canary.
- **`to_jsonsafe()` must check `value is pd.NA or value is pd.NaT` before
  `np.isscalar`/`pd.isna`** — the wrong order lets `pd.NA` slip through unconverted.
- The algorithm store isn't running in the dev network — MDW's `ghcr.io` mirror has no
  `algorithm-store` image, and `harbor2.vantage6.ai` is unreachable from this sandbox
  (DNS failure). This is an environmental gap, not a code bug; `dev-network/README.md`
  documents it. `make smoke` and everything else work fine without it.

## Still unimplemented / open

- `make store-json` (auto-generating `algorithm.json` from a params model) is a stub —
  every image's `algorithm.json` is hand-written. Worth automating now that three
  algorithms exist to generalize the pattern from (verified last session: vantage6's
  `AlgorithmArgumentType` enum, in `vantage6.common.enum`, is the authoritative list of
  valid `"type"` values for hand-written JSON too — `column`/`column_list` among them).
- Docker-in-CI for `make smoke` (standing up the full multi-container dev network
  inside a GitHub Actions job) is tracked but not investigated — see AGENTS.md §15.
  `make smoke` has only ever been run manually against the live dev network so far
  (for all four images, both scenarios — `logistic_regression`'s run now covers both
  its example studies, IRLS and ADMM, per push).
- Secondary/deterministic-noise suppression in `descriptive_statistics` has primitives
  in `v6core.privacy` (`deterministic_pick`, `safe_log`) but isn't wired in — intentional
  for the first version, documented in the algorithm's own README.

## Useful reference material (not part of this repo)

- `/home/dev/source/public/work/v6-infrastructure-sh/algorithms` — the legacy
  algorithms being ported (§14's subject); `admm_logistic_regression/` was the
  reference for `logistic_regression`'s ADMM increment (now done) -- its sibling
  `logistic_regression/` (FedAvg) is retired, don't port. `coxph/` is next.
- `/home/dev/source/public/work/v6-infrastructure-sh/algorithms/coxph/
  test_standardization.py` — the invariance-test pattern already mirrored for
  `logistic_regression`'s IRLS path (`v6core.standardize` exists now); check it again
  for `cox_regression` itself, since Cox has no intercept to back-transform around.
- `/home/dev/source/public/work/v6-glm` — MDW's existing GLM prior art (a different
  architecture: `statsmodels`/`formulaic`-based, one `glm()` entrypoint behind a
  `family` string param, not the one-image-per-analysis model this repo uses) — useful
  for cross-checking IRLS math and convergence-criterion choices, not for copying its
  structure.
- `v6-cox-ph`, `v6-kaplan-meier`, `v6-descriptive-statistics` — other MDW repos with
  relevant prior art for the corresponding analysis.
- `/home/dev/source/public/work/datavalgen` and `datavalgen-model-example` — the
  synthetic-data generation library this repo's `datavalgen/schemas/` plugs into.
- `/home/dev/source/public/work/ideal4omop-poc/real-network` — real (non-demo) vantage6
  deployment scripts; read its README before assuming `v6run` works unmodified against
  any real collaboration — it's where the encryption/MFA/credentials findings in the
  section above came from, and it also has porting-relevant notes for `kaplan_meier`/
  `cox_regression` (a real schema with no numeric time-to-event column, and a
  `{"mode": "presence"}` trick for deriving a binary outcome from a date column).
