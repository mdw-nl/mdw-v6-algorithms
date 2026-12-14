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
- **`cox_regression` is ported, the last item on AGENTS.md §14's legacy-porting
  list — the full list is now closed out.** Unlike every other port this repo has
  done, §14 is explicit here that the method itself must stay unchanged
  (standardization, risk-set guard, inference, AIC, the overall test); only the
  plumbing moves to `v6core`. Validated against `lifelines.CoxPHFitter` on
  synthetic (`datavalgen`) data — not the legacy test's real
  `HEAD-NECK-RADIOMICS-HN1.csv` (AGENTS.md §8 forbids real patient data in this
  repo, even for a regression test) — matching coefficients and standard errors to
  `abs=1e-4` on both a one-covariate and a two-covariate fit. Live against both
  dev-network scenarios (`make smoke IMAGE=cox_regression`): `healthy` (alpha/beta/
  gamma included, `delta` times out) and `faulty` (`alpha` fails `NON_NUMERIC` at
  phase 2 from its broken `age` column, `beta` excluded via `BELOW_MIN_EVENTS`,
  `gamma` included, `delta` times out).
  - Three phases (no binning, unlike `kaplan_meier`): phase 1 learns each
    qualifying node's unique event times/frequencies (withheld below `min_rows`/
    `min_events`/`min_events_per_parameter` — a fix vs. the legacy, which counted
    non-null outcome rows, not actual events); phase 2 collects event-case
    covariate sums for pooled standardization; phase 3 drives Newton-Raphson
    through `v6core.iteration.run_iteration` (one shared global `beta`, like IRLS,
    not ADMM's per-organization consensus state).
  - **New in `v6core`:** `v6core.inference.overall_wald_test` (Cox's overall test
    is Wald, `beta @ information @ beta ~ chi2`, not Poisson/logistic's LR test —
    there's no null-model deviance to compare against) and
    `v6core.survival.apply_cox_risk_set_guard` (hold-and-repeat over exact unique
    event-time aggregates — scalar/vector/matrix triples, no fold-forward needed,
    unlike `kaplan_meier`'s binned-grid guard). Both are small, Cox-specific
    additions to already-existing modules, not new modules.
  - **The risk-set guard stays central-only — a continuation of `kaplan_meier`'s
    decision, not a fresh one.** Same reasoning: every node reports its
    `agg1`/`agg2`/`agg3` at the same globally-shared unique event times from phase
    1, so sums stay exact; a per-node guard would break that shared-index
    invariant.
  - **No rank check before solving, deliberately — this is a real difference from
    the GLM family, not an oversight.** The legacy Cox algorithm has no
    rank-deficiency check (confirmed by reading it directly and by testing a
    collinear fixture against it): a singular Hessian falls back to
    `inference.safe_inverse`'s pseudo-inverse and the fit proceeds with a
    condition-number warning, not `RANK_DEFICIENT`. If you're tempted to add the
    GLM-style rank check here for consistency, don't — it would be a behavior
    change the legacy never had, and §14 asks for the method unchanged.
  - **A mid-iteration `restart_without` drop needs a full two-pass redo here, not
    poisson/logistic's single-recompute fix.** `freq`/`mean`/`std`/`z_sum_std` are
    pooled-across-organizations quantities baked into *every* Newton-Raphson
    round's kwargs, not just the final diagnostics step the way poisson/logistic's
    fixed sums are — and `run_iteration`'s plain `kwargs_fn(state)` signature has
    no visibility into the current organization set mid-loop (unlike ADMM's
    `kwargs_fn(state, per_org_state)`). So `central()` repools phase 1/2's
    already-fetched results over the survivors and calls `run_iteration` a second
    time from scratch, rather than patching the final diagnostics. Only the first
    drop in a run gets this treatment — a second cascading drop on the redo pass
    isn't specially handled, the same non-looping scope poisson/logistic's fix
    has.
  - **Caught by the advisor, not by first-pass testing: the committed correctness
    tests originally used only one covariate.** That's enough to validate the
    Newton-Raphson loop and the scalar standardize/back-transform, but leaves two
    things exercised only in the single-covariate degenerate case: the covariance
    back-transform's off-diagonals (`fisher_std / outer(std, std)` collapses to a
    scalar with one covariate) and the multi-df Wald statistic. Added a second
    `lifelines`-comparison test with two differently-scaled covariates
    (`age`/`num_visits`) and tightened the tolerance from `abs=1e-2` to `abs=1e-4`
    (loose enough to survive the Breslow-vs-Efron tie-handling difference from
    `lifelines`, which shows up as a small log-likelihood gap, not a coefficient
    bug). If you add a multi-covariate algorithm, write the multi-covariate
    equals-pooled check from the start — a one-covariate check can pass while the
    matrix-shaped math underneath is still wrong.
- `packages/v6core/` still has fourteen modules: `envelope`, `provenance`, `coerce`,
  `spec`, `participation`, `params`, `privacy`, `serialization`, `glm`, `inference`,
  `iteration`, `standardize`, and `survival`. `cox_regression` only extended
  `inference`/`survival`, no new module. Still not written: `evaluation`, `split` —
  those wait for a federated-evaluation consumer and a train/validation split
  consumer respectively, same "prove it against a real consumer" rule that's held
  for every module so far.
- 371 tests total, repo-wide (up from 331 after `kaplan_meier`: +40 this session,
  split across `packages/v6core/tests/test_inference.py`/`test_survival.py`
  (the new `overall_wald_test`/`apply_cox_risk_set_guard` coverage) and
  `algorithms/cox_regression/tests/`).
- `dev-network/` and `runner/` (`v6run`) are unchanged from earlier sessions (still
  working, still checked against `ideal4omop-poc/real-network`'s real-deployment
  requirements — see that section below, still accurate).
- **The dev network is currently stopped** (`make net-down` was run at the end of this
  session, after `make smoke IMAGE=cox_regression` passed against both `healthy` and
  `faulty`). Bring it up with `make net-up` (defaults to `healthy`; `SCENARIO=faulty
  make net-up` for the fault-injection one) — or `make net-reset` if `net-up` fails
  with `UNIQUE constraint failed: organization.name` (see **Other known traps** below,
  it's a known one, not a new bug). Prefer `make net-reset` over `make net-up` outright
  when switching scenarios or picking this up cold.
- `ruff format --check` / `ruff check` / `ty check` are all clean repo-wide. Keep them
  that way — `make lint` before every commit.

## Suggested next step

**AGENTS.md §14's legacy-porting list is now fully closed out** — all five items are
done:

1. ~~`v6core.glm` + `linear_regression`~~ **Done.**
2. ~~`v6core.iteration` + `poisson_regression`~~ **Done.**
3. ~~`logistic_regression`, increment 1 (IRLS) and increment 2 (ADMM)~~ **Done, both
   increments.** The legacy `admm_logistic_regression` is now fully absorbed; its
   sibling `logistic_regression` (FedAvg) stays retired, not ported.
4. ~~`v6core.survival` + `kaplan_meier`~~ **Done.**
5. ~~`cox_regression`~~ **Done.** See "Where things stand" above for the two-pass
   redo-on-drop design, the deliberate no-rank-check difference from the GLM family,
   and the `lifelines`-validated regression test (synthetic data, not the legacy
   test's real CSV — AGENTS.md §8 forbids that here).

There's no next algorithm named in AGENTS.md beyond this list. Before picking a new
direction, re-read AGENTS.md in full for anything that assumed the porting list was
still open, and consider these, roughly in order of how directly they follow from
what's already built:

- **Resolve the grimoire test-style conflict** (flagged, not resolved, for two
  sessions running now — see "New gotchas" below). It's cheap and has been deferred
  twice already; every new test file written since makes the eventual cleanup
  larger.
- **`evaluation`/`split` `v6core` modules** — deferred until a real consumer exists.
  If the next piece of work is a federated-evaluation or train/validation-split
  feature for any existing algorithm, that's the real consumer; don't write either
  module speculatively ahead of one.
- **Promote `smoke-affected` from non-blocking to a required check** — see "New
  gotchas": it's wired into `ci.yml` this session but deliberately
  `continue-on-error: true` until a few real PRs confirm GH-hosted runners have
  enough headroom and the ~45-minute timeout budget is realistic. Once proven,
  removing `continue-on-error` (and tightening `timeout-minutes`) is the whole
  promotion. (`make store-json` is no longer on this list — see "New gotchas": the
  UI/algorithm-store route it fed was removed a previous session, not just left
  unimplemented.)
- Anything the user raises directly — this list isn't itself a backlog, just what's
  visible from the repo's current state.

## New gotchas (found this session, on top of the ones below)

- **ALL CI/CD is currently broken repo-wide — not a code issue, an org Actions
  policy setting.** A logistic_regression trigger attempt (commit `e55abc2`) came
  back `startup_failure` with **zero jobs created**, for both `ci.yml` and
  `dev-images.yml` identically. The actual error (confirmed via the run page, not
  guessed): `"The actions actions/checkout@v4 and docker/login-action@v3 are not
  allowed in mdw-nl/mdw-v6-algorithms because all actions must be from a repository
  owned by mdw-nl."` The org's "Actions permissions" setting got switched to the
  restrictive "Allow mdw-nl actions and reusable workflows" option sometime between
  commit `6441472` (08:47, ran fine) and `e55abc2` (09:23) — most likely while the
  org owners were reviewing the user's package-publish permission request (see the
  `dev-images.yml` entry below) and tightened something unrelated. This blocks
  `actions/checkout` itself, so nothing can run at all, not just `dev-images.yml`'s
  publish step. **Fix needs an org admin**: either revert "Actions permissions"
  back to "Allow all actions and reusable workflows", or switch to "Allow mdw-nl,
  and select non-mdw-nl, actions and reusable workflows" and explicitly allowlist
  `actions/checkout@v4`, `astral-sh/setup-uv@v4`, and `docker/login-action@v3` (the
  three third-party actions in use). Don't re-diagnose this as a workflow-file bug
  if it's still happening — check this setting first.
- **`smoke-affected`'s first real run confirmed it works** (`descriptive_statistics`,
  commit `8bc93f1`): build 47s, `healthy` scenario 2m41s, `faulty` scenario 2m42s,
  total job 6m18s against `timeout-minutes: 45` — a GH-hosted `ubuntu-latest` runner
  has plenty of headroom and resolves `ghcr.io/mdw-nl/...` fine. One good run isn't
  "a few runs" yet (the stated bar for removing `continue-on-error`), but it's a
  strong first signal.
- **`dev-images.yml` added this session** (`dev-images-plan`/`dev-images-publish`),
  building and pushing each affected image as `ghcr.io/<org>/<repo>/dev/<name>:
  sha-<short-sha>` on every push to `main` — a new `make push-dev IMAGE=<name>
  REPO=<org>/<repo> TAG=<tag>` Makefile target does the actual `docker tag`/`docker
  push`, same pattern as `push-local`. It's its own workflow file, not a job added
  to `ci.yml`, specifically so the `packages: write` permission it needs is never
  exposed to a `pull_request`-triggered run (which `ci.yml` has, including from
  forks). **First real run found it's blocked on an org permissions gap, not a
  workflow bug — see "Still unimplemented / open" below for the full diagnosis and
  what to do once it's unblocked.** `dev-images-publish` was switched to
  `continue-on-error: true` as a result (temporary, remove once fixed). OCI image
  labels (source commit, version, `v6core` version,
  vantage6 version — AGENTS.md §11's traceability list) were deliberately **not**
  wired in on this pass; `make build` itself wasn't touched since it's the exact
  path `smoke-affected` just proved live, and labels are lower-value on a
  disposable sha-tagged dev image than on a real release — revisit when
  `release.yml` gets built.
- **A recursive `make` call inside a Makefile recipe leaks "Entering directory"/
  "Leaving directory" noise into its stdout, corrupting anything parsing that
  output** — caught locally before it ever reached CI: `make affected-json`'s first
  version (`make affected BASE="$(BASE)" | jq ...`) produced
  `["make[1]: Entering directory ...", "descriptive_statistics", "make[1]: Leaving
  directory ..."]` instead of `["descriptive_statistics"]`. Fixed with
  `$(MAKE) --no-print-directory affected BASE="$(BASE)" | jq ...`. If you add
  another Makefile target that shells out to `make`/`$(MAKE)` recursively and pipes
  its output somewhere that expects clean data, test it locally first the same
  way — this class of bug is invisible until you actually look at the captured
  output, not from reading the recipe.
- **The `HEAD~1` affected-images base was wrong for a multi-commit push — found
  while adding `dev-images.yml`, then fixed in `ci.yml` too for consistency.**
  `build-affected`/`smoke-plan` compute `BASE = github.event.pull_request.base.sha
  || 'HEAD~1'`. That's correct for a `pull_request` event, but `HEAD~1` only diffs
  the single most recent commit — on a `push` event with several commits pushed
  together (like `eeb011b`..`8bc93f1`, three commits in one push), it silently
  misses everything but the last one. The fix is `github.event.before` (the SHA the
  branch pointed to before this push), with a fallback to `HEAD~1` only for the
  all-zeros SHA (a branch's first-ever push). Same fix applied in all three
  affected-images steps now (`build-affected`, `smoke-plan`, `dev-images-plan`) —
  if a fourth one gets added later, reuse `make affected-json`/`make affected`
  with this same BASE logic, don't re-derive a different one.
- **`make smoke` is now wired into `ci.yml` (`smoke-plan`/`smoke-affected`), but
  deliberately non-blocking (`continue-on-error: true`) — don't remove that flag
  without real runs backing it up.** Two things were genuine unknowns when this was
  written, not just theoretical: whether a GH-hosted `ubuntu-latest` runner (2
  vCPU/7GB) has enough headroom to run server + 3 nodes + the algorithm container +
  registry at once, and how long a full cycle actually takes against GH Actions'
  network (this sandbox's DNS can't reach `ghcr.io/mdw-nl/...` at all, so timing
  could never be measured here). `smoke-plan` computes the affected-images list as
  JSON (same `make affected`/`BASE` logic `build-affected` already used, reshaped
  with `jq` for `strategy.matrix` — `make affected` itself wasn't touched);
  `smoke-affected` matrixes one job per affected image (parallel, not sequential —
  a `packages/v6core/` change affects all 6 images, and 6×2-scenario full network
  cycles back-to-back on one runner would make that PR's CI very slow), each job
  looping the `healthy` then `faulty` scenario with `make net-reset SCENARIO=faulty`
  for the switch (not `net-up` — reusing the documented `UNIQUE constraint failed`
  trap below). Everything pushed here goes to the dev network's own throwaway local
  registry, never GHCR — no secrets, no `packages: write`, nothing public. If a few
  real PRs show this is reliable and the `timeout-minutes: 45` budget is realistic,
  **promotion is just deleting `continue-on-error: true`** (and tightening the
  timeout) — not a redesign. If it turns out GH-hosted runners don't have enough
  resources, the fallback is a self-hosted runner, not yet proven necessary.
- **The vantage6 UI and algorithm store were removed from this repo entirely this
  session, user-requested.** Previously §9.4 documented three ways to run an
  algorithm (CLI, Python API, vantage6 UI via a self-hosted algorithm store); the
  user decided this repo only needs the first two. This wasn't a quiet drop of
  something already broken — it's recorded as a deliberate scope decision in
  AGENTS.md §5/§9.4 (plus `dev-network/README.md`'s new "UI / algorithm store:
  deliberately not run" section), precisely so a future session doesn't silently
  resurrect half of it. Concretely: all six `algorithm.json` files deleted (nothing
  consumed them once the store is gone); `make store-json` target removed (it was
  only ever a TODO stub anyway); `dev-network/scripts/devnet.py`'s UI-container and
  algorithm-store orchestration (`_try_start_store`, `link_store_to_server`,
  `store_config_yaml`, the `vantage6-ui` docker-run block, the `UI_PORT`/
  `STORE_PORT`/`UI_IMAGE`/`STORE_IMAGE` constants) all deleted — the dev network now
  only brings up a server, nodes and a local registry. If UI/store support is wanted
  back later, don't resurrect it piecemeal from memory — the pre-removal §9.4/§5
  wording and `devnet.py`'s store orchestration are both still in git history.
- **Resolved this session: grimoire's `testing.md` says "write tests as plain
  functions, not inside classes" (AGENTS.md §0: grimoire wins on conflicts). Every
  `Test*`-grouped test file in the repo (16 files, all of `packages/v6core/tests/`
  and every algorithm's `tests/`) was converted to plain functions, user-requested,
  after two sessions of flagging it without resolving either way.** Mechanical,
  not a rewrite: each method lost `self` and got a `test_<group>_<name>` name
  (`<group>` = the old class name, snake_cased, e.g. `TestFederatedEqualsPooled` ->
  `federated_equals_pooled`); a class docstring became a leading `#`-comment over
  its group of functions, preserving the rationale that was in it (AGENTS.md
  references, "caught by the advisor" notes, etc. all survived, just as comments
  instead of a docstring); the one class-level constant in the repo
  (`TestSeparation.PRODUCT_DEFAULT_MAX_ITERATIONS`) was hoisted to a module-level
  constant. Test count and behavior are unchanged (371 before and after); only
  `ruff format` touched anything beyond the mechanical rename. A few comments and
  one README elsewhere in the repo referenced old class names by backtick
  (`` `TestRestartWithoutFixedSums` ``, `` `TestPrivacy` ``) -- those were updated to
  the new `test_whatever_*` glob form, since the class no longer exists to point at.
  If you ever need to redo a similar repo-wide mechanical rename, the conversion
  script's approach (AST to find each `Test*` class's docstring/constants/methods by
  line range, text-slice and dedent rather than re-serializing via `ast.unparse` --
  which would have discarded every inline comment) is worth reusing; it isn't saved
  anywhere in the repo itself, so re-derive it rather than looking for it.
- **A federated-equals-pooled check needs more than one covariate to mean
  anything, the same way `logistic_regression`'s ADMM KKT check needed more than
  one organization.** `cox_regression`'s first committed version of
  `test_federated_equals_pooled_coefficients_and_se_match_lifelines` used a single
  covariate (`age`) --
  enough to validate the Newton-Raphson loop and the scalar
  standardize/back-transform, but the covariance back-transform
  (`fisher_std / outer(std, std)`) collapses to a 1x1 scalar in that case, and the
  Wald statistic's `df` is always 1. Caught by the advisor, not by first-pass
  testing: a second covariate (`num_visits`, a different scale from `age`) was
  added, which is the minimum needed to exercise the matrix-shaped math at all.
  If a check's whole point is validating a matrix/multi-organization/multi-group
  operation, write the smallest input that actually has more than one of
  whatever's being varied -- a degenerate-case input can pass while the general
  case underneath is still wrong.
- **A centering choice can make an intermediate quantity identically zero by
  construction, and that's not automatically a bug worth chasing.** `cox_regression`'s
  `z_sum_std = (z_sum - count * mean) / std` is exactly 0 every time, because `mean`
  is defined as `z_sum / count` on the same data being centered -- verified
  algebraically, then confirmed empirically (coefficients/SEs still match
  `lifelines` to ~1e-4). The compensating term lives entirely inside the
  likelihood's `agg1`/`agg2`/`agg3` sums over standardized `X`, not in
  `z_sum_std` itself. Ported unchanged from the legacy per §14, not something to
  "simplify away" because it looks suspiciously always-zero.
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
  `logistic_regression`'s `test_restart_without_fixed_sums_*`.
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
  `descriptive_statistics/tests/test_core.py` (`test_privacy_*`) is what catches this
  class of bug; make sure any new per-category statistic has an equivalent canary.
- **`to_jsonsafe()` must check `value is pd.NA or value is pd.NaT` before
  `np.isscalar`/`pd.isna`** — the wrong order lets `pd.NA` slip through unconverted.
- **Superseded this session, no longer a trap:** the algorithm store used to not run
  in the dev network because MDW's `ghcr.io` mirror has no `algorithm-store` image and
  `harbor2.vantage6.ai` is unreachable from this sandbox (DNS failure). That's moot
  now — the UI/algorithm store were removed from the dev network entirely, by
  decision, not because of this environmental gap. See "New gotchas" above.

## Still unimplemented / open

- `smoke-affected`'s promotion from non-blocking to a required CI check — see "New
  gotchas" and AGENTS.md §15. `make smoke` itself is proven (manually, against the
  live dev network, for every released image); what's still open is confirming the
  GitHub Actions matrix job is reliable and timely enough to stop being
  `continue-on-error: true`.
- **`dev-images.yml` is blocked on an org permissions request — don't re-diagnose
  this from scratch, the cause is already confirmed.** Real run
  (`49247498051`, commit `6441472`, `descriptive_statistics`): `dev-images-plan`
  worked, the build succeeded, `docker/login-action` succeeded, every blob layer
  pushed (`docker push` showed `Pushed` for all 10 layers) -- it only failed at the
  very last step, committing the manifest that actually creates the package, with
  `error from registry: denied`. This is the well-known GHCR gotcha where creating
  a **brand-new** package via `GITHUB_TOKEN` needs an org-level package-creation
  permission, separate from (and not fixed by) the repo's own Settings → Actions →
  "Workflow permissions" being Read/write (already confirmed set correctly here --
  that's not the blocker). The user has asked the `mdw-nl` org owners for
  package-publish rights; `dev-images-publish` is `continue-on-error: true` in the
  meantime (added this session) so an unrelated PR touching an algorithm doesn't
  show a red X for this. **Once the org grants permission:** remove
  `continue-on-error: true` from `dev-images-publish`, then re-verify with the same
  throwaway-touch-and-revert trick used for `smoke-affected`/this attempt (one-line
  change under `algorithms/<name>/`, push, watch the run, revert) -- don't skip the
  re-verify just because the workflow logic already looked correct once; the thing
  that was actually unverified (package creation permissions) is exactly what
  changed. `release.yml` (the tag-triggered, semver, immutable-release counterpart)
  is a separate, higher-stakes piece not started yet -- it will hit this exact same
  first-time-package-creation wall for every algorithm's first-ever release, so
  there's no point starting it before this is resolved.
- Secondary/deterministic-noise suppression in `descriptive_statistics` has primitives
  in `v6core.privacy` (`deterministic_pick`, `safe_log`) but isn't wired in — intentional
  for the first version, documented in the algorithm's own README.

## Useful reference material (not part of this repo)

- `/home/dev/source/public/work/v6-infrastructure-sh/algorithms` — the legacy
  algorithms AGENTS.md §14 tracked for porting; all of them (including `coxph/`,
  ported as `cox_regression`) are now done. Its sibling `logistic_regression/`
  (FedAvg) stayed retired, not ported. Kept here as reference for the porting
  rationale, not as a to-do list anymore.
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
