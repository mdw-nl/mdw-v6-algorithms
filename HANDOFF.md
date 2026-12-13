# Handoff

Status snapshot and hard-won gotchas for whoever (human or agent) picks this repo up
next. **Read `AGENTS.md` in full first** — it's the actual spec (architecture, privacy
rules, testing, legacy porting notes per algorithm). This file is the supplement: what's
already proven to work, what's still open, and the traps that cost real debugging time
this round so you don't have to re-discover them.

## Where things stand

- **`descriptive_statistics` and `linear_regression` are ported**, both validated
  end-to-end against a *live* 4-node vantage6 network (not just `MockAlgorithmClient`):
  `make smoke IMAGE=<name>` passes against both the `healthy` and `faulty` dev-network
  scenarios for each.
  - `linear_regression` is the first algorithm built on the new shared GLM scaffold
    (`v6core.glm`, `v6core.inference`): gaussian family, identity link, converges in
    one round (an exact closed-form normal-equations solve, not an iterative
    approximation). Fault isolation confirmed live: a node with a non-numeric
    predictor column fails as a **whole node** (`NON_NUMERIC`), unlike
    `descriptive_statistics`'s independent per-column statistics — every column here
    feeds one shared design matrix, so there's no partial result to salvage from one
    bad column. 155 tests total, repo-wide.
- `packages/v6core/` now has nine modules: `envelope`, `provenance`, `coerce`, `spec`,
  `participation`, `params`, `privacy`, `serialization` (from the first session), plus
  **`glm` and `inference`**, added this session. **`v6core.iteration` (the shared
  IRLS convergence-loop driver) is deliberately still not written** — gaussian IRLS
  collapses to a single solve (identity link ⇒ weight 1, working response = y), so
  there's nothing here to exercise a convergence loop against. Its first real consumer
  is `poisson_regression` (next up); don't write it speculatively before that.
- `dev-network/` and `runner/` (`v6run`) are unchanged from the first session (still
  working, still checked against `ideal4omop-poc/real-network`'s real-deployment
  requirements — see that section below, still accurate).
- **The dev network is currently stopped** (`make net-down` was run at the end of this
  session). Bring it up with `make net-up` (defaults to `healthy`; `SCENARIO=faulty
  make net-up` for the fault-injection one) — or `make net-reset` if `net-up` fails
  with `UNIQUE constraint failed: organization.name` (see **Other known traps** below,
  it's a known one, not a new bug).
- `ruff format --check` / `ruff check` / `ty check` are all clean repo-wide. Keep them
  that way — `make lint` before every commit.

## Suggested next step: `poisson_regression`, then `logistic_regression`, then survival

AGENTS.md §3.4 and §14 specify what goes where and what to carry over from the legacy
code — don't re-derive that. The order from the previous handoff still holds, now with
one step done:

1. ~~`v6core.glm` + `linear_regression`~~ **Done this session.**
2. **`poisson_regression`** next — second GLM family, exercises:
   - **genuine IRLS iteration** (Poisson's log link means weights/working-response
     depend on the current beta) — this is where `v6core.iteration` finally gets a
     real consumer. Build the convergence loop (`max_iterations`, `tolerance`, NaN/Inf
     ⇒ `NUMERICAL_FAILURE`, non-convergence warning) *now*, against this algorithm,
     not in the abstract.
   - the `exposure_col` offset path (`log(mu) = log(exposure) + X @ beta`)
   - `v6core.inference.coefficient_table`'s **z-statistic path** (`df_residual=None`)
     and `exp_fields=True` — both exist in `inference.py` already but are only
     exercised by `linear_regression`'s t-statistic/identity-link path so far; Poisson
     is what proves the other branch isn't dead code.
   - `v6core.glm` needs a `local_poisson_sums`/`fit_poisson`-shaped pair analogous to
     the gaussian one, *plus* the iteration driver wrapping the round-trip (fan out one
     round, aggregate, check convergence, repeat) — the legacy
     `v6-infrastructure-sh/algorithms/poisson_regression/poisson_regression.py` is the
     reference for the math (IRLS weights/working response, null-model deviance in
     closed form, dispersion estimate); don't re-derive it from scratch.
3. **`logistic_regression`** last of the GLM family — absorbs `admm_logistic_regression`
   as the `l1_penalty > 0` path (§3.4). Hardest of the three: the ADMM z-update, "no
   classical SEs under an L1 penalty" warning, and `v6core.evaluation` replacing the
   legacy per-patient prediction collection.
4. **`v6core.survival` + `kaplan_meier`** — binned risk/event counts, shared
   time-binning and risk-set-guard code the Cox port also needs.
5. **`cox_regression`** last — ported from legacy `coxph` as-is per §8.1's exception,
   needs a regression test against the legacy `coxph` output (only possible once it
   exists to compare against).

Use subagents for genuinely independent pieces (the IRLS math vs. datavalgen schema
updates vs. test-data work can usually run in parallel). Don't delegate the *design*
decisions (which checks move from legacy central-only to per-node, what the params
model looks like, the module boundary between `v6core.glm`/`v6core.iteration`/
`v6core.inference`) — do those yourself per AGENTS.md §13's checklist, then delegate
implementation.

## New gotchas (found this session, on top of the ones below)

- **Multiple algorithms sharing test file names (`test_core.py`, `test_entrypoints.py`)
  break pytest's default "prepend" import mode** once more than one algorithm exists —
  `pytest` raises `import file mismatch` because two same-named modules with no
  `__init__.py` collide. Fixed by adding `addopts = "--import-mode=importlib"` to the
  root `pyproject.toml`'s `[tool.pytest.ini_options]`. Every future algorithm's
  `tests/` dir can keep using the same file names; don't rename them or add
  `__init__.py` files to work around this per-algorithm — the import-mode fix is
  repo-wide and already in place.
- **A grimoire/AGENTS.md conflict worth flagging explicitly** (AGENTS.md §0 says
  grimoire wins and to flag conflicts, not silently resolve them): grimoire's
  `coding/python.md` says "Use Polars for DataFrame operations, not pandas", but this
  repo is pandas throughout (`@data(1)` hands a federated function a pandas
  `DataFrame` — that's the vantage6 node boundary, not a choice this repo made) and
  switching would be a repo-wide rewrite, not an incremental one. Flagged to the user
  this session; pandas was kept pending an explicit decision. Don't silently "fix"
  this by introducing polars into one new module — raise it again if it resurfaces.
- **The node-level privacy floor for sufficient statistics is stricter than
  `descriptive_statistics`'s pattern.** AGENTS.md §8.1 says a node should only release
  a statistic computed on too few rows "when the node passes min_rows and
  rows/events-per-parameter floors" — for `linear_regression` this means
  `compute_local_sums` itself zeroes `X'X`/`X'y`/`y'y` (while still truthfully
  reporting its row count, used only for participation accounting) when the node's own
  row count doesn't clear *both* `min_rows` and `min_rows_per_parameter`
  (`v6core.participation.min_rows_per_parameter_floor`). This is a real node-level
  enforcement, not just central-side post-hoc exclusion like
  `descriptive_statistics`'s `min_rows` floor — do the same for any future
  sum/matrix-shaped federated statistic (Poisson's `X'WX`/`X'Wz` included).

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
  both images' `algorithm.json` are hand-written. Worth automating now that two
  algorithms exist to generalize the pattern from (verified this session: vantage6's
  `AlgorithmArgumentType` enum, in `vantage6.common.enum`, is the authoritative list of
  valid `"type"` values for hand-written JSON too — `column`/`column_list` among them,
  used by `linear_regression/algorithm.json`).
- Docker-in-CI for `make smoke` (standing up the full multi-container dev network
  inside a GitHub Actions job) is tracked but not investigated — see AGENTS.md §15.
  `make smoke` has only ever been run manually against the live dev network so far
  (for both images, both scenarios).
- Secondary/deterministic-noise suppression in `descriptive_statistics` has primitives
  in `v6core.privacy` (`deterministic_pick`, `safe_log`) but isn't wired in — intentional
  for the first version, documented in the algorithm's own README.

## Useful reference material (not part of this repo)

- `/home/dev/source/public/work/v6-infrastructure-sh/algorithms` — the legacy
  algorithms being ported (§14's subject); `poisson_regression/poisson_regression.py`
  is the reference for the next port.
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
