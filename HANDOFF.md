# Handoff

Status and hard-won gotchas for whoever (human or agent) picks this repo up next.
**Read `AGENTS.md` first**: it is the spec (architecture, privacy rules, testing,
release). This file says what to do now, what is already decided, and which traps cost
real debugging time.

Condensed on 2026-12-23. The full history (every release run, every work item) is in
git: `git show 16207f7:HANDOFF.md`.

## Where things stand

- **`v1.0.0` is released (2026-12-18):** six algorithms plus the `v6run` runner, with
  images on GHCR pinned by digest in `runner/v6run/images.lock`.
- **The algorithm-porting phase and the researcher-runner phase are finished.**
- **Tested on 2026-12-23:**
  - 504 tests and `make lint` pass. Without `make data`, 155 of those tests are skipped
    and the run still looks green.
  - The regressions match statsmodels on public data split over three sites (about
    1e-14), and L1 logistic matches scikit-learn (about 1e-4).
  - All seven example studies ran on a live vantage6 4.14.0 network with **encryption
    and 2FA on**. `v6run init`, the 2FA prompt and the key-mismatch guard all worked.
- **Not tested:** the user's own real collaboration, and the published GHCR images in
  that 2026-12-23 run (they were rebuilt from the Dockerfiles, because GHCR was
  unreachable). The test server ran on Python 3.10, so it did not exercise the base64
  bug under "Known traps".

## Three bugs, fixed and committed -- not yet released

All three were in the released `v1.0.0` images. Fixed on `main` with regression tests
(commits "Fix 1", "Fix 2", "Fix 3"). **Not yet released:** `images.lock` and the
published GHCR images still need an actual release (`make release`) before a real run
picks any of this up -- see "Releasing the fixes" below for what's already done there.

**Until that release ships:** ask node admins to set `share_algorithm_logs: false` in the
node config. That closes the log route (1b), but not the subtask route (1a).

### Fix 1: patient values leak through error messages

**1a. Expected errors quote the data.** When a numeric column contains text, pandas'
message names the cell, and we pass that message on. On the live network the requesting
researcher could read this in the subtask result, using the normal Python client:

```
Column(s) ['age', 'note'] must all be numeric (Unable to parse string "J. Jansen 12-03-1961" at position 2)
```

`v6run`'s own output does not show it. It breaks AGENTS.md §7.1 ("never pass them
through as they are").

| File | Line | Remove |
|---|---|---|
| `packages/v6core/v6core/coerce.py` | 105 | `({exc})` |
| `packages/v6core/v6core/coerce.py` | 116 | `{bad_values[:5]}`; report only how many distinct values there are |
| `algorithms/linear_regression/linear_regression/core.py` | 55 | `({exc})` |
| `algorithms/logistic_regression/logistic_regression/core.py` | 74 | `({exc})` |
| `algorithms/poisson_regression/poisson_regression/core.py` | 55 | `({exc})` |
| `algorithms/kaplan_meier/kaplan_meier/core.py` | 46 | `({exc})` |
| `algorithms/cox_regression/cox_regression/core.py` | 56, 65 | `({exc})` |

**1b. Unexpected errors go to the log in full.** `safe_federated` scrubs the envelope,
but `logger.exception(...)` in `packages/v6core/v6core/envelope.py` writes the traceback
to the container log, including the exception text. vantage6 nodes send that log to the
server unless `share_algorithm_logs` is off (the default is on; seen in the node source,
not observed live). Log only the exception type, function name, and file and line
numbers.

**Tests to add**
- In every algorithm: put a unique text value in a numeric column, run each node
  function, and assert the value appears nowhere in the whole envelope.
- `v6core`: the same for a non-binary outcome column. For 1b, raise an error containing
  a unique value and assert that neither the envelope nor the captured log contains it.

**Results change:** no.

### Fix 2: Cox is wrong when covariates are missing

The three phases use different rows. Phase 1 counts events without looking at the
predictors, phase 2 ignores the time column, and phase 3 ignores the event column. This
breaks AGENTS.md §3.3 ("the same row set is used in every phase").

With 30% of one covariate missing (lifelines' `rossi` data), compared with the same
model on the pooled complete rows:

| | Released | Correct |
|---|---|---|
| Patients / events reported | 432 / 114 | 293 / 78 |
| Standard errors | about 16% too small | - |
| Coefficients | off by up to 0.005 in that run | - |
| Warning | none, status `ok` | - |

Confidence intervals are therefore too narrow and p-values too small. Without missing
values the results are correct.

**What to do** (`algorithms/cox_regression/cox_regression/`)
- `core.py`: add one row-cleaning helper that requires time, event and all predictors
  and drops incomplete rows. Use it in `local_event_times`, `local_summed_z` and
  `local_iteration_round`. `logistic_regression`'s `_clean_data` is the pattern.
- `entrypoints.py`: send `predictor_cols` to phase 1 (it replaces `n_params`),
  `time_col` to phase 2, and `event_col` plus `event_representation` to phase 3.
- Rewrite the `core.py` docstring that defends the three different row sets, and the
  "Method" section of the README.
- Add a note to AGENTS.md §14. It says to port `coxph` unchanged and match its output,
  so this is a deliberate exception. The legacy `coxph` used the same phases, so earlier
  results from it on data with missing covariates may have the same problem.

**Expect this**
- 17 tests in `tests/test_core.py` fail only because they pass the old positional
  arguments. `test_entrypoints.py` passes unchanged.
- The floors (`min_rows`, `min_events`, events per parameter) now count complete rows,
  so a site can drop out that used to qualify.
- A missing or non-numeric predictor now fails a site in phase 1, not phase 2.

**Tests to add:** a multi-site, multi-covariate fit with missing values in a predictor,
in the time column and in the event column, compared with the pooled complete-case fit
(coefficients, standard errors, `n_observations`, `n_events`). The generated test
profiles have no such case, which is why this was missed, so add a `missing_values`
profile to `datavalgen/generate_profiles.py`. Compare against statsmodels'
`PHReg(ties="breslow")`: we use Breslow ties, while lifelines uses Efron.

**Results change:** yes, but only for data with missing values.

### Fix 3: descriptive counts can be too low without saying so

When a site falls below `min_cell_count`, its patients disappear from the total and the
result still looks exact. Three sites with 20, 4 and 4 patients in a category gave
`{"lower": 20, "upper": 20}`; the true count is 28. In the same way `nans` gave 40
instead of 48, and `mean`/`std` silently skip a suppressed site. Status was `ok` with no
warnings.

**What to do** (`algorithms/descriptive_statistics/descriptive_statistics/core.py`)
- **`_aggregate_ranged_counts`:** if a site does not report a label but does report
  `"<other>"`, add that site's `"<other>"` upper bound to the label's `upper`. The
  example becomes 20 to 30. This reveals nothing new. In 400 simulated splits the true
  count was always inside the range.
- **`_aggregate_suppressed_count`** (`nrows`, `nans`, `outliers`): add
  `"suppressed_organizations": <n>` next to `value` when sites were left out.
- **`mean`, `std`, `minmax`:** count suppressed sites in the existing "missing or
  suppressed on N node(s)" warning.

**Don't** turn suppressed `nans`/`outliers` into warnings. Zero missing values is also
"suppressed", so nearly every clean study would become `partial`.

**Confirm with the user before release:** the new `suppressed_organizations` field. It
extends the count shape in AGENTS.md §9.2, so update that section and the README too.

**Tests to add:** the example above; a randomised check that the true count is always
inside the range; a suppressed site for `mean`/`std`/`minmax`. No existing test failed
when this behaviour changed, so nothing covers it today.

**Results change:** yes.

### Releasing the fixes

1. **(done)** Fixed the runner test fixture so `main` won't go red at the release commit:
   `runner/tests/conftest.py`/`test_runstudy.py` now read the expected version from
   `load_images_lock()` instead of hard-coding `descriptive_statistics` `0.1.0`.
2. **(done)** Bumped all six images' `pyproject.toml` and `ALGORITHM_VERSION` (and
   `packages/v6core/pyproject.toml`, 0.1.0 to 0.1.1):

   | Image | From | Now | Fixes |
   |---|---|---|---|
   | `linear_regression` | 0.1.0 | 0.1.1 | 1 |
   | `logistic_regression` | 0.2.0 | 0.2.1 | 1 |
   | `poisson_regression` | 0.1.1 | 0.1.2 | 1 |
   | `kaplan_meier` | 0.1.0 | 0.1.1 | 1 |
   | `cox_regression` | 0.1.0 | 0.1.1 | 1, 2 |
   | `descriptive_statistics` | 0.1.0 | 0.2.0 | 1b, 3 (new output field) |

3. **(done)** Changelogs: each image has a new entry with a "Results change: yes/no"
   line and a "don't use version X, because ..." note for the old one.
4. **(done)** `version:` updated in `examples/studies/*.yaml`. Done by hand for this
   release; `release.yml`'s `sync-versions` step now does this automatically for
   every future one (see item 7) -- never hand-bump it again.
5. `make data && make lint && make test`, then `make smoke` on `healthy` and `faulty`.
   `make lint`/`make test` confirmed green; `make smoke` (needs the dev network) not
   yet run.
6. Still open: check that GitHub's **immutable releases** setting is on (Settings,
   Releases; AGENTS.md §11.1) -- nothing records that it was ever switched on. Then the
   user runs `release.yml` from `main` (for example `1.1.0`).
   - If it fails halfway, just run it again. Image tags that already exist are reused, not
     rebuilt.
   - The same rule means a **forgotten version bump ships the old image without an
     error**. Run `make release-plan` first and check it lists exactly the
     algorithms you actually bumped -- that was all six for `1.1.0`, but
     `make release-plan` only ever lists whatever changed since the last
     release, never a fixed set. For `1.2.0` (runner/release-tooling only, no
     algorithm version bump) it should be empty -- a normal runner-only release
     (AGENTS.md §11.1), not an error.
7. **No longer a manual step.** `release.yml` now runs
   `release/build_images_lock.py sync-versions` right after writing `images.lock`,
   in the same commit: it updates every `scripts/run_*.py`'s `VERSION`, every
   `examples/studies/*.yaml`'s `version:`, and -- final releases only, never a
   `-test`/`-rc` pre-release -- the tag in README.md's first install command.
   Still worth doing by hand once after a release: install the new tag cleanly and
   run one study without an `image:` override, to confirm the synced versions
   actually work end to end.
8. Tell researchers to upgrade and to change `version` in their study files. Tell node
   admins too: the recommended `allowed_algorithms` pattern still allows the old images.

## After that

**Small problems found on 2026-12-23**
- `v6run new` overwrites an existing study file (`runner/v6run/new_cmd.py`, `run_new`).
- A private key path starting with `~` fails, although the README recommends
  `~/.config/v6run/keys/`. Add `.expanduser()` in `runstudy._setup_encryption`.
- A YAML typo or an unknown profile gives a traceback. `validate` doesn't catch
  `yaml.YAMLError`, and `cli._cmd_run` doesn't catch `UnknownProfileError`.
- `v6run new` writes `profile: dev`, even right after `v6run init myproject`.
- `summary.md` and the terminal don't show the results, only a pointer to `result.json`.
- Kaplan-Meier: `time_resolution` can't go below 7 whatever the time unit, so data in
  months or years gives a very coarse curve. Negative times are dropped silently.
- Very large predictor values (timestamps, `yyyymmdd`) are rejected as `RANK_DEFICIENT`,
  because `check_rank` runs on unstandardised data.
- Cox uses Breslow ties. Document it, because R and lifelines default to Efron.
- Excluded rows are not reported anywhere, although AGENTS.md §3.3 says they always are.
- `make test` should fail, not skip, when the generated data is missing.

**Features, in suggested order** (see also `ideas.md`)
1. Different column names per hospital, in `v6core.spec`, before filters.
2. Categorical predictors: levels agreed across sites plus a reference level
   (AGENTS.md §3.3).
3. Log-rank test and curves per group in `kaplan_meier`.
4. Quantiles (only possible as an estimate, so a documented exception), L2 penalty,
   negative binomial, ordinal logistic.

**Also open**
- The run on the user's own real collaboration.
- Secondary suppression in `descriptive_statistics`: the building blocks are in
  `v6core.privacy`, but not wired in.
- Date columns only support `nrows`, `nans` and `counts`.
- `v6core.evaluation` and `v6core.split`: write them only when an algorithm needs them.
- The repo is pinned to vantage6 4.14.0, while 5.2.0 is on PyPI. Moving has not been
  investigated.
- `v6core-compat.yml` (nightly tests of every image against the newest `v6core`) is
  described in AGENTS.md §11 and §11.1 but does not exist. Build it or remove the text.
- `gh release create --latest=false` for `-rc`/`-test` tags was never checked against a
  real `gh`.

## Decisions already made (don't reopen without the user)

**Goal:** a researcher needs one install command, one `v6run init`, one study file and
one `v6run run`. No cloning, Docker, `make` or Python. The audience is small (MDW and a
few direct collaborators), so choose the simplest thing that works.

### Runner decisions

Code comments cite these as `HANDOFF.md "current phase", 'do' N`, so **keep the
numbers**. The "work items" they mention (4: release workflow, 5: `images.lock` in the
runner, 8: first release) are all done.

1. Install with `uv tool install` from a git tag, never `pip`. `v6core` and `v6run` are
   not on PyPI, so if someone else registers those names, `pip` would run their code.
2. The runner bundles all six algorithm packages, so it can validate offline.
3. One repo tag `v<semver>` releases the runner plus every image whose version changed.
   Images keep their own semver.
4. The runner resolves the image digest from `images.lock`. A study's `image:` override
   is for dev images only and prints a warning.
5. A version that isn't in `images.lock` is refused with a helpful message.
6. Updates are announced, never applied. Never rewrite a study file.
7. Every run records the runner version and commit, image digest, resolved params,
   profile name and server version.
8. Profile file plus `v6run init`. `V6RUN_<NAME>_*` environment variables override it.
   Only the `dev` profile has built-in defaults.
9. Passwords go in the OS keychain; plaintext backends are refused. Fallback: ask every
   run.
10. **Key-mismatch guard, the most important safety item.** vantage6's
    `setup_encryption()` uploads the local public key when it doesn't match the server's
    or when the server has none, which would break the organisation's node. The runner
    checks first and aborts. Never remove this, and never generate a key.
11. Ask for a 2FA code only when the server asks for one.
12. `v6run new` generates the template from the params model.
13. Study files carry `study_format: 1`.
14. Released image tags are never overwritten or deleted. Release packages stay public.
    Dev images live under `dev/<name>`.

### Not building

- No UI or algorithm store. Both were removed on purpose.
- No PyPI package or wheel, unless outside researchers can't install `git` or `uv`.
- No runtime catalog, version-yanking machinery, or old-images test matrix.
- No credentials in study files.
- No approval gate on `dev-images.yml`.

### Algorithm decisions

- **The risk-set guard is central-only** for Kaplan-Meier and Cox. A per-node version
  would break the shared time grid that keeps the sums exact.
- **Cox has no rank check.** Collinear predictors give a warning, not `RANK_DEFICIENT`.
- **Cox shares exact event times**, the one accepted privacy exception (AGENTS.md §8.1).
- **Kaplan-Meier has no added noise and no curves per group.** The legacy noise was left
  out on purpose: its seed came back in the output. Curves per group are just not built
  yet.
- **pandas, not polars**, despite grimoire. Tests are plain functions, not classes.
- **No real patient data in this repo**, not even for a regression test.

## Known traps

### Writing algorithms

- **Recompute pooled totals after a drop.** With `on_node_failure="restart_without"`,
  anything summed in phase 1 (fixed sums, null deviance, `n_events`) must be recomputed
  over the remaining sites. `poisson_regression` shipped without this once. Cox needs a
  full second pass, and handles only the first drop that way. Write that test immediately
  for a new iterative algorithm.
- **Below a privacy floor, a site zeroes or withholds its sums inside the node** but still
  returns its true row and event counts. Central needs those to explain the exclusion, and
  they never go in the output. For a binary outcome the floor counts events, not rows.
- **Ask "does this leave the node?", not "is this in the final result?"** Subtask results
  are readable too. Kaplan-Meier's maximum time is rounded inside the node for this
  reason, and fix 1 is the same mistake.
- **Test with more than one covariate and more than one site.** With one of either, the
  matrix and consensus maths can be wrong and still pass.
- **Test on messy data too.** Clean synthetic profiles hid fixes 2 and 3.
- **Separation can't be told apart from a very strong predictor.** The warning says
  "check for this" on purpose. Don't tune it without a counter-example.
- Rare categories *and* overflow beyond `max_categories` both go into `"<other>"`.
  Showing a rare label at all is already a leak.
- In `to_jsonsafe()`, check `pd.NA`/`pd.NaT` before `np.isscalar`/`pd.isna`.
- Cox's `z_sum_std` is always 0 by construction. That is not a bug.
- `beta` reaches a node as a plain list (it crossed the wire as JSON), so keep the
  `np.ndarray | list[float]` types. Only `kwargs_fn` output has to be JSON-safe;
  `diagnostics` stays in the process.

### vantage6

- **Never call `client.result.get(id)`** from an algorithm: it returns a 500 on 4.14
  nodes. Use `client.result.from_task()` and match on `organization_id`.
- **Never use `wait_for_results()`.** It hangs forever if an organisation has no node.
  Use `fan_out()` or the runner's `_wait_for_task`.
- **Always build task input with `v6core.task_input.build_task_input`.** Servers on newer
  Python versions return a 500 when the encrypted input length is a multiple of 3
  (AGENTS.md §7.5).
- **`RSACryptor` is a process-wide singleton.** A second key path in the same process is
  silently ignored. Use `runstudy._fresh_cryptor`.
- `MockAlgorithmClient.Task.create` has a wrong return annotation. Use
  `v6core._typing.AnyAlgorithmClient`.
- Server 4.14.0 from PyPI returns 500s on Python 3.13 (`'RuleCollection' object has no
  attribute 'v_glo'`). Run it on 3.10.

### Dev network and CI

- **Switching scenarios:** use `make net-reset SCENARIO=...`, not `net-up`. Otherwise you
  get `UNIQUE constraint failed: organization.name` from old server state.
- `delta` never has a node, so it always times out and smoke runs end as `partial`. That
  is by design.
- `push_image.sh` takes name and tag as two separate arguments.
- **Never pin a test to exact `images.lock` contents.** The release rewrites that file
  after the tests have run.
- **An empty GitHub Actions matrix fails the whole run.** Keep the `!= '[]'` guards.
- **For changed images on a push, compare with `github.event.before`**, not `HEAD~1`,
  which misses all but the last commit.
- Smoke tests are split per example study. Measured: about 6 minutes for a single-study
  image, about 20 for logistic with ADMM. The timeout is 35 minutes.
- Recursive `make` calls need `--no-print-directory` if their output is parsed.
- Use `docker buildx imagetools inspect`, not `docker manifest inspect`, to check for an
  existing tag. The latter ignores insecure registries.
- If every workflow fails with zero jobs, check this repo's own Actions permissions
  first, not the organisation's.
- The first push of a new `dev/<name>` package may need one manual `docker push` by an
  admin. Release packages did not need this.
- In YAML, write the `allowed_algorithms` pattern in single quotes. In double quotes,
  `\.` is invalid.
- If several machines or sandboxes share this checkout, point `UV_PROJECT_ENVIRONMENT`
  outside the repo, so they don't overwrite each other's `.venv`.
- `v0.0.1-test` must never be given to researchers. Its runner ignores `images.lock`.

### Credentials

- Never put credentials, keys or env files in this checkout, not even briefly. Editors
  and agents can read a file the moment it is saved. Keep them in `~/.config/v6run/`,
  with `chmod 600`.
- The repo is public: use placeholders for server, organisation and collaboration names.
- In the runner, use `study.effective_params()`, never `study.params`. Otherwise the
  `organizations` restriction is silently lost.

## Reference material (outside this repo)

Paths are on the user's machine, under `/home/dev/source/public/work/`:

- `ideal4omop-poc/real-network`: how the user ran algorithms before `v6run`, against a
  real encrypted 2FA collaboration.
- `v6-infrastructure-sh/algorithms`: the legacy algorithms, including `coxph`.
- `v6-glm`: earlier MDW GLM work, useful for cross-checking the maths.
- `datavalgen` and `datavalgen-model-example`: the synthetic-data library.