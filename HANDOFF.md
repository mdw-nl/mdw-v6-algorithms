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
    `v6core.iteration` (the shared IRLS convergence-loop driver, added this session)
    was built against. Validated live through a real multi-round IRLS loop across 3
    nodes (4 rounds on `healthy`, 3 on `faulty`) -- not just a single-round solve.
    Exercises the `exposure_col` offset path and `v6core.inference`'s z-statistic/
    `exp_fields=True` branch, both dormant in `linear_regression`.
  - Fault isolation confirmed live for both: a node with a non-numeric predictor
    column fails as a **whole node** (`NON_NUMERIC`), unlike
    `descriptive_statistics`'s independent per-column statistics — every column feeds
    one shared design matrix, so there's no partial result to salvage from one bad
    column. 198 tests total, repo-wide.
- `packages/v6core/` now has eleven modules: `envelope`, `provenance`, `coerce`,
  `spec`, `participation`, `params`, `privacy`, `serialization` (from the first
  session), `glm`, `inference` (added for `linear_regression`), and **`iteration`**
  (added this session, for `poisson_regression`). Still not written: `standardize`,
  `survival`, `evaluation`, `split` — wait for `logistic_regression`/`kaplan_meier`/
  `cox_regression` to need them, same "prove it against a real consumer" rule that's
  held for every module so far.
- `dev-network/` and `runner/` (`v6run`) are unchanged from the first session (still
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

## Suggested next step: `logistic_regression`, then survival

AGENTS.md §3.4 and §14 specify what goes where and what to carry over from the legacy
code — don't re-derive that. The order from previous handoffs still holds, now with
two of five steps done:

1. ~~`v6core.glm` + `linear_regression`~~ **Done.**
2. ~~`v6core.iteration` + `poisson_regression`~~ **Done this session.**
3. **`logistic_regression`** next — last of the GLM family, and the hardest:
   - absorbs `admm_logistic_regression` as the `l1_penalty > 0` path (§3.4). The user
     never chooses IRLS vs. ADMM; the method used is reported in `fit.method`. IRLS
     (`l1_penalty == 0`, the default) reuses `v6core.iteration.run_iteration` the same
     way `poisson_regression` does, just with the binomial family's weights/working
     response instead of Poisson's — that path should be comparatively quick now that
     the scaffold exists.
   - the ADMM path is new ground: Boyd primal/dual convergence criterion, the L1
     z-update, tens-to-hundreds of rounds (not IRLS's ~5-10) — decide whether
     `v6core.iteration.run_iteration` genuinely fits ADMM's different round structure
     or whether ADMM needs its own driver in `v6core.iteration` (a second function, not
     a second module — the convergence-loop *shape* AGENTS.md §3.2 describes is one
     concept, "iteration", even if IRLS and ADMM check convergence differently).
   - with `l1_penalty > 0`: `std_error`/`p_value`/CIs are `null` with a warning
     ("classical SEs aren't valid for penalised fits") — `v6core.inference.
     coefficient_table` will need an all-null-but-estimate path for this, its first
     real consumer.
   - `v6core.evaluation` (binned AUC/ROC/calibration from §8.3) replaces the legacy
     ADMM's per-patient prediction collection — needed once `evaluate: true` is
     supported; could ship as a fast-follow if it meaningfully delays the rest.
4. **`v6core.survival` + `kaplan_meier`** — binned risk/event counts, shared
   time-binning and risk-set-guard code the Cox port also needs.
5. **`cox_regression`** last — ported from legacy `coxph` as-is per §8.1's exception,
   needs a regression test against the legacy `coxph` output (only possible once it
   exists to compare against).

Use subagents for genuinely independent pieces (IRLS math vs. datavalgen schema work
vs. docs can run in parallel once the params/output shape is locked). Don't delegate
the *design* decisions (which checks move from legacy central-only to per-node, what
the params model looks like, whether ADMM shares `run_iteration` or gets its own
function) — do those yourself per AGENTS.md §13's checklist, then delegate
implementation. This session's poisson_regression work turned out tightly coupled
enough (iteration driver → GLM math → algorithm package, each depending on the
previous one's exact interface) that it was faster to do directly than to coordinate
subagents across it — that may not hold for `logistic_regression`'s IRLS path (which
mostly swaps in different per-round math against the *same* `v6core.iteration`
interface) even if it still holds for the ADMM path.

## New gotchas (found this session, on top of the ones below)

- **A `RoundOutcome`/`IterationResult` dataclass can carry non-JSON-safe values (a raw
  `np.ndarray` in `diagnostics`, for instance) without issue** -- `v6core.iteration`
  never serializes them; they stay in-process between rounds and are only unpacked by
  the algorithm's own `build_result`-style function at the end. Don't feel compelled to
  `.tolist()` everything that goes into `diagnostics`; only the `kwargs_fn` output
  (which crosses the wire to a node) needs to be JSON-safe.
- **`v6core.glm.local_poisson_sums`'s `beta` parameter is typed `np.ndarray | list[float]`,
  not just `np.ndarray`** -- deliberately: the node-side function receives it as a
  plain list (decoded from the task's JSON input), while `v6core` unit tests pass a
  real array directly. `ty` catches this if you narrow the type back to `np.ndarray`
  only; don't.
- Still true from last session, carried forward: multiple algorithms sharing test file
  names (`test_core.py`, `test_entrypoints.py`) needed
  `addopts = "--import-mode=importlib"` in the root `pyproject.toml`; this is repo-wide
  and already in place, so a third/fourth algorithm's tests don't need anything special.
- Still open from last session: the grimoire/AGENTS.md pandas-vs-polars conflict
  (AGENTS.md §0 says flag conflicts, not silently resolve them) -- pandas kept, user
  confirmed. Don't revisit without the user raising it again.
- **The node-level privacy floor for sufficient statistics is stricter than
  `descriptive_statistics`'s pattern, and now has two real consumers confirming the
  pattern holds.** AGENTS.md §8.1 says a node should only release a statistic computed
  on too few rows "when the node passes min_rows and rows/events-per-parameter floors"
  — both `linear_regression` and `poisson_regression` zero their sums
  (`X'X`/`X'y`/`y'y` or `X'WX`/`X'Wz`/fixed sums) node-side when the node's own row
  count doesn't clear *both* `min_rows` and `min_rows_per_parameter`
  (`v6core.participation.min_rows_per_parameter_floor`), while still truthfully
  reporting the row count itself (used only for participation accounting, never in the
  output). Do the same for `logistic_regression`'s per-round sums.
- **The user asked, reasonably, whether `min_rows_per_parameter` should require
  explicit input or fall back to a sensible default.** It already falls back (like
  every other privacy threshold here) — the gap was that the field description didn't
  *say* when/how far it's reasonable to override it. Fixed by adding that guidance
  directly in each algorithm's `params.py` (and from there into `README.md` and
  `algorithm.json`, since `params.py` is the single source of truth, AGENTS.md §9.1).
  Do the same for `logistic_regression`'s equivalent threshold — don't just copy the
  default, copy the explanatory text too.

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
  algorithms being ported (§14's subject); `admm_logistic_regression/` and
  `logistic_regression/` (the FedAvg one, retired, don't port) are the reference for
  the next port.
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
