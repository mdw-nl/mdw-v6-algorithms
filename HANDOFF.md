# Handoff

Status snapshot and hard-won gotchas for whoever (human or agent) picks this repo up
next. **Read `AGENTS.md` in full first** — it's the actual spec (architecture, privacy
rules, testing, legacy porting notes per algorithm). This file is the supplement: what's
already proven to work, what's still open, and the traps that cost real debugging time
this round so you don't have to re-discover them.

## Where things stand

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
- **`logistic_regression` is ported, increment 1 of 2 (IRLS only, `l1_penalty == 0`)**,
  also validated live (4 rounds on both `healthy` and `faulty`). The ADMM path
  (`l1_penalty > 0`) is a deliberately separate, later increment -- see "Suggested next
  step" below for why and what it needs. Binomial family added to `v6core.glm`
  (`local_binomial_fixed_sums`/`binomial_null_model`/`local_binomial_sums`/
  `fit_binomial_round`/`binomial_covariance`), reusing `v6core.iteration.run_iteration`
  completely unchanged -- confirms the driver is genuinely family-agnostic, not just
  proven against Poisson by coincidence. New this port:
  - `min_events`/`min_events_per_parameter` (not `min_rows_per_parameter`): the
    events-per-variable (EPV) rule is the statistically correct floor for a binary
    outcome. `v6core.participation.min_events_per_parameter_floor` and a new
    `BELOW_MIN_EVENTS_PER_PARAMETER` node error code mirror the rows-per-parameter
    pattern exactly.
  - `v6core.coerce.derive_binary_outcome` (`outcome_representation`:
    `presence`/`equals`/`isin`, with `invert`) generalizes the legacy ADMM's
    `_derive_binary` -- the first consumer of this standard parameter (AGENTS.md §9.1).
  - (Quasi-)separation (`datavalgen`'s `separation` profile, `separable_marker`
    perfectly predicts `event`) was decided up front, not discovered by a failing
    test: `eta`/`mu` clipping (already in place for numerical stability) makes IRLS
    reach a stable fixed point once every affected row saturates the clip bound,
    rather than diverge. `v6core.glm.local_binomial_sums` counts clipped rows
    (`n_clipped`); `core.build_result` turns a nonzero count into a clear warning. Empirically confirmed by hand (see git history / commit message) before writing the
    test, not guessed at -- worth doing the same for Cox's analogous risk, if it has
    one.
  - 249 tests total, repo-wide.
- `packages/v6core/` now has twelve modules: `envelope`, `provenance`, `coerce`,
  `spec`, `participation`, `params`, `privacy`, `serialization`, `glm`, `inference`,
  `iteration` (from earlier sessions), unchanged this session except for the binomial
  additions above. Still not written: `standardize`, `survival`, `evaluation`, `split`
  — `standardize` is next (needed for `logistic_regression`'s ADMM increment), the rest
  wait for `kaplan_meier`/`cox_regression`, same "prove it against a real consumer"
  rule that's held for every module so far.
- `dev-network/` and `runner/` (`v6run`) are unchanged from earlier sessions (still
  working, still checked against `ideal4omop-poc/real-network`'s real-deployment
  requirements — see that section below, still accurate).
- **The dev network is currently stopped** (`make net-down` was run at the end of this
  session). Bring it up with `make net-up` (defaults to `healthy`; `SCENARIO=faulty
  make net-up` for the fault-injection one) — or `make net-reset` if `net-up` fails
  with `UNIQUE constraint failed: organization.name` (see **Other known traps** below,
  it's a known one, not a new bug — it happened again this session too, from the
  previous session's state; `net-reset` fixed it immediately).
- `ruff format --check` / `ruff check` / `ty check` are all clean repo-wide. Keep them
  that way — `make lint` before every commit.

## Suggested next step: `logistic_regression`'s ADMM increment, then survival

AGENTS.md §3.4 and §14 specify what goes where and what to carry over from the legacy
code — don't re-derive that. The order from previous handoffs still holds:

1. ~~`v6core.glm` + `linear_regression`~~ **Done.**
2. ~~`v6core.iteration` + `poisson_regression`~~ **Done.**
3. **`logistic_regression`, increment 1 (IRLS, `l1_penalty == 0`)** ~~**Done this
   session.**~~ Increment 2, the ADMM path (`l1_penalty > 0`, absorbing
   `admm_logistic_regression`), is next. It was deliberately *not* bundled with
   increment 1 -- shipping a selectable-but-unwired `l1_penalty` param now would repeat
   the exact mistake `poisson_regression`'s `on_node_failure="restart_without"` almost
   shipped as (untested until a review caught it). The user still never chooses IRLS
   vs. ADMM directly; `fit.method` reports which ran, decided by whether `l1_penalty >
   0`.
   - **`v6core.standardize`** (new module, not yet written): federated mean/std
     covariate standardization with intercept back-transform. ADMM needs covariates on
     a comparable scale for the L1 penalty to be scale-invariant and for the per-node
     BFGS solve to be numerically stable; IRLS doesn't standardize (relies on
     `v6core.inference.condition_number_warning` instead), so this is ADMM-only. The
     intercept back-transform formula: `beta_raw[1:] = beta_std[1:] / scale`,
     `beta_raw[0] = beta_std[0] - beta_raw[1:] @ mean` -- cross-checked against the
     legacy `coxph`'s covariate standardization (`beta = beta_std / scale_vec`, no
     intercept since Cox has none), and a zero-variance covariate should keep
     `scale=1` (not divide by ~0) the same way `coxph` does
     (`scale.where(s > 1e-8, 1.0)`).
   - **A second driver function in `v6core.iteration`** (not a second module -- same
     "iteration" concept, a different round shape), e.g. `run_admm_iteration`:
     `fan_out`'s existing `per_org_kwargs` parameter is exactly what ADMM needs (each
     organization gets a different `u_i`/`x_prev_i`) and `run_iteration` never uses it
     (every IRLS round sends identical `kwargs` to every org) -- don't force ADMM
     through `run_iteration`'s single-shared-state signature. ADMM's state is richer
     (a global `z` plus per-organization `x_i`/`u_i`), and Boyd's primal/dual residual
     criterion is a two-threshold test, not one delta vs. one tolerance -- let the
     caller's `aggregate_fn` decide `converged` directly (return it as a field) rather
     than make the driver reimplement Boyd's formula generically.
   - **Two risks specific to this increment, flagged in advance so they don't surprise
     whoever picks this up:**
     - The **invariance test and the equals-pooled test are different things.**
       Rescaling a covariate must leave the *unpenalized* (IRLS) path's raw-scale
       coefficients invariant (mirror `coxph`'s `test_standardization.py`). ADMM/L1 is
       deliberately *not* scale-invariant -- its correctness test is
       federated-ADMM-equals-pooled-L1, a different comparison. Don't conflate them in
       one test.
     - **Lock the pooled L1 reference and the `l1_penalty`↔penalty-strength
       parameterization before writing that test.** The legacy ADMM scales the loss by
       `-2/N` and the penalty by `lambda_`; mapping that onto `statsmodels`'
       `fit_regularized(alpha=...)` or sklearn's `C` is fiddly enough that getting it
       wrong looks like a convergence-tolerance bug, not a parameterization mismatch.
       Pin the mapping first, in writing, then write the test.
   - With `l1_penalty > 0`: `std_error`/`p_value`/CIs are `null` with a warning
     ("classical SEs aren't valid for penalised fits") -- `v6core.inference.
     coefficient_table` needs an all-null-but-estimate path for this, its first real
     consumer. `aic`/`overall_test` are `null` too (the effective degrees of freedom
     under L1 are ill-defined) -- but keep `estimate`/`exp_estimate`/`deviance`/
     `null_deviance`/`log_likelihood` (plain function evaluations, not inferential
     statistics they're `null`-ed alongside). The post-convergence raw-scale
     evaluation pass (reusing `v6core.glm.local_binomial_sums` at the final
     back-transformed beta, the same way increment 1 computes final diagnostics) gives
     you an `X'WX` -- don't accidentally compute SE from it anyway.
   - Restart-from-scratch on a mid-run `restart_without` drop costs far more for ADMM
     (tens-to-hundreds of rounds) than IRLS (~5-10) -- it's spec-mandated (§7.3)
     regardless, just don't be surprised by it.
   - `v6core.evaluation` (binned AUC/ROC/calibration from §8.3) replaces the legacy
     ADMM's per-patient prediction collection — needed once `evaluate: true` is
     supported; could ship as a fast-follow if it meaningfully delays the rest.
4. **`v6core.survival` + `kaplan_meier`** — binned risk/event counts, shared
   time-binning and risk-set-guard code the Cox port also needs.
5. **`cox_regression`** last — ported from legacy `coxph` as-is per §8.1's exception,
   needs a regression test against the legacy `coxph` output (only possible once it
   exists to compare against).

Use subagents for genuinely independent pieces (IRLS/ADMM math vs. datavalgen schema
work vs. docs can run in parallel once the params/output shape is locked). Don't
delegate the *design* decisions (which checks move from legacy central-only to
per-node, what the params model looks like, whether ADMM gets its own driver function)
— do those yourself per AGENTS.md §13's checklist, then delegate implementation.
`logistic_regression`'s IRLS increment turned out just as tightly coupled as
`poisson_regression` was (same reason: driver → GLM math → algorithm package, each
depending on the previous one's exact interface) and was faster to do directly than to
coordinate subagents across it. The ADMM increment may genuinely parallelize better
once `v6core.standardize` and the new driver function exist and their interfaces are
locked -- the per-node BFGS math, the z-update math, and the algorithm package's
plumbing are more independent of each other than IRLS's pieces were.

## New gotchas (found this session, on top of the ones below)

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
  (for all three images, both scenarios).
- Secondary/deterministic-noise suppression in `descriptive_statistics` has primitives
  in `v6core.privacy` (`deterministic_pick`, `safe_log`) but isn't wired in — intentional
  for the first version, documented in the algorithm's own README.

## Useful reference material (not part of this repo)

- `/home/dev/source/public/work/v6-infrastructure-sh/algorithms` — the legacy
  algorithms being ported (§14's subject); `admm_logistic_regression/` is the reference
  for the next port (the ADMM increment above) -- its sibling `logistic_regression/`
  (FedAvg) is retired, don't port.
- `/home/dev/source/public/work/v6-infrastructure-sh/algorithms/coxph/
  test_standardization.py` — the invariance-test pattern to mirror for
  `logistic_regression`'s *unpenalized* path once `v6core.standardize` exists (not the
  ADMM/L1 path, which is deliberately not scale-invariant -- see above).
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
