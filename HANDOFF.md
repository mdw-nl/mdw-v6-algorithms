# Handoff

Status snapshot and hard-won gotchas for whoever (human or agent) picks this repo up
next. **Read `AGENTS.md` in full first** — it's the actual spec (architecture, privacy
rules, testing, legacy porting notes per algorithm). This file is the supplement: what's
already proven to work, what's still open, and the traps that cost real debugging time
this round so you don't have to re-discover them.

## Current phase: make running a study easy for researchers (start here)

Agreed with the user on 2026-12-17. **This is the current work.** Everything under
"Where things stand" below is the finished algorithm-porting phase, kept for reference.

### Goal and hard constraints

- **Goal:** a researcher runs a study with **one install command, a one-time
  `v6run init`, one study file they fill in, and one `v6run run`**. No cloning this
  repo, no Docker, no `make`, no editing Python, no handling image digests. The only
  things a researcher chooses are their analysis (the study file) and their own login
  details (their profile).
- **No algorithm changes in this phase.** Don't touch `algorithms/*/` code, params or
  output shapes, and don't touch `packages/v6core/` beyond what the runner strictly
  needs. Algorithm gaps found along the way are written down under "Algorithm gaps
  noticed (not for this phase)" below, not fixed.
- **No UI, no algorithm store.** Still the deliberate scope decision recorded in
  AGENTS.md §5/§9.4; the user confirmed it again this session.
- **Audience is small:** MDW internally plus a few researchers we work with directly.
  Choose the simplest thing that works for them over infrastructure for a wide public.
  The "Don't build" list below is a deliberate consequence of that, not an oversight.

### How researchers run algorithms today (the thing we're replacing)

Look at the user's sibling repo **`ideal4omop-poc`** (mdw-nl org; local checkout at
`/home/dev/source/public/work/ideal4omop-poc`), folder **`real-network/`**, for a
real, working example of how the user runs algorithms against a live, encrypted, 2FA
collaboration today:

- `config.py` (committed as `config.example.py`): server URL/port/API path,
  collaboration, initiating org, `PRIVATE_KEY_PATH`, `ORGANIZATIONS`, `DATABASE_LABEL`,
  credentials read from env vars that are `source`d from a file *outside* the repo,
  plus helpers `setup_user_encryption()`, `prompt_mfa_code()` and `pad_input()`.
- One script per algorithm (e.g. `fed_statistics.py`): hard-coded parameters, an
  image pinned by digest that the user has to update by hand ("re-pull and update
  IMAGE_DIGEST"), a hand-rolled `client.task.create()`, and a bare
  `wait_for_results()`.

Every piece of that has a new home:

| `ideal4omop-poc/real-network` | New home |
|---|---|
| `SERVER_URL`, `SERVER_PORT`, `API_PATH` | profile file |
| `COLLABORATION_NAME`, `INITIATING_ORG`, `DATABASE_LABEL` | profile file (a study file may override) |
| `PRIVATE_KEY_PATH` | profile file, **path only** |
| `USERNAME` | profile file |
| `PASSWORD` | OS keychain, or asked every run, or `V6RUN_<NAME>_PASSWORD` |
| `ORGANIZATIONS` | study file (it changes the results, so it belongs with the analysis) |
| `SUPPRESS_KEY` | dropped: the new algorithms don't do request-keyed suppression (AGENTS.md §8.4) |
| `prompt_mfa_code()` | runner, asked only when the server needs a code |
| `setup_user_encryption()` | runner (`_setup_encryption`), plus the new key-mismatch guard |
| `pad_input()` | runner, already done (`v6core.task_input.build_task_input`) |
| per-algorithm script + hard-coded params | study file made by `v6run new` |
| hand-updated `IMAGE_DIGEST` | `images.lock` shipped inside the runner (see below) |
| `wait_for_results()` | already replaced by the runner's bounded wait |

Don't copy that repo's code; it's the "before" picture. Do copy its lessons, which
are already written down under "Runner / real-network gotchas" further below.

### Target researcher experience

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh              # once; Windows has a PowerShell one-liner
uv tool install "git+https://github.com/mdw-nl/mdw-v6-algorithms@v1.0.0#subdirectory=runner"
v6run init                                                   # once: writes the profile, stores the password
v6run new logistic_regression -o study.yaml                  # template with every parameter explained
v6run run study.yaml                                         # asks for a 2FA code if the server wants one
```

Profile, written by `v6run init` (no secrets in it):

```yaml
# ~/.config/v6run/profiles.yaml   (use platformdirs.user_config_dir("v6run"); chmod 600)
myproject:
  server_url: https://<server>
  port: 443
  api_path: /api
  collaboration: <collaboration>
  initiating_org: <org>
  database_label: <label>
  username: <user>
  private_key_path: ~/.config/v6run/keys/<org>.pem   # path only, never the key itself
  password_storage: keychain                          # or: prompt
```

Study file (shareable; contains nothing personal or secret):

```yaml
study_format: 1
profile: myproject
algorithm: logistic_regression
version: 0.2.0
output: results/logreg
params:
  outcome_col: vital_status
  outcome_representation: {mode: equals, positive_value: "dead"}
  predictor_cols: [age, bmi]
```

### Decisions: do this

1. **Install: `uv tool install` straight from a git tag.** No wheel, no PyPI. uv
   downloads the right Python (the runner needs exactly 3.13) and resolves the repo's
   workspace dependencies inside a git install. Researchers need `git` and `uv`. Tell
   them "uv only": plain pip can't install the runner (see "Verified this session").
2. **Bundle the algorithm packages into the runner.** Add all six algorithm packages
   to `runner/pyproject.toml` `dependencies`, with `{ workspace = true }` entries
   under `[tool.uv.sources]`, so a standalone install can validate studies. Tested
   this session: install size stays the same, and `validate` works.
3. **One release for the whole repo.** A repo tag `v<semver>` releases the runner
   plus every image whose version changed. Images keep their own semver
   (`ghcr.io/mdw-nl/mdw-v6-algorithms/<name>:<semver>`). The release produces
   **`images.lock`** inside the runner package (algorithm → version → digest), so a
   given runner version knows exactly which images it was released with.
4. **The runner resolves the image, never the researcher.** The task is created with
   `ghcr.io/mdw-nl/mdw-v6-algorithms/<name>@sha256:<digest>` taken from `images.lock`.
   The study's `image:` override stays, for dev images only
   (`.../dev/<name>:sha-<short-sha>`), with a loud warning that it's unreleased.
   Also fix the current fallback in `runner/v6run/runstudy.py`
   (`f"{study.algorithm}:{study.version}"`), which has no registry prefix and would
   make a real node try to pull from Docker Hub.
5. **Version mismatch fails with a helpful message.** If the study asks for a version
   that isn't the one in this runner's `images.lock`, refuse, and print the exact
   command to run it with the runner release that has it:
   `uvx --from "git+https://github.com/mdw-nl/mdw-v6-algorithms@v<X>#subdirectory=runner" v6run run study.yaml`.
   That guarantees a study is always validated against the parameter rules of the
   image that actually runs.
6. **Updates are announced, never applied silently.** Never rewrite a researcher's
   study file automatically, and never move a study to a newer image on its own.
   Reason: rerunning the same file must give the same numbers, and a major version
   can rename parameters. If a newer runner release exists, say so and print the
   install command. Bumping a study's version is the researcher's explicit choice.
7. **Record everything needed to reproduce a run** in `result.json` and `summary.md`:
   runner version, full image reference with digest, resolved params, `study_format`,
   profile name (never login details) and the vantage6 server version.
8. **Profile file plus `v6run init`.** Interactive. It writes the profile with `0600`
   permissions, stores the password, then (optionally) does a test login, including
   the key check below. Keep the existing `V6RUN_<NAME>_*` env vars working as
   overrides (CI, the `dev` profile, automated runs). Keep "no built-in defaults for a
   non-`dev` profile". Add `v6run logout <profile>` to remove the stored password.
9. **Passwords in the OS keychain** via the `keyring` package: macOS Keychain, Windows
   Credential Manager, Secret Service/KWallet on Linux. Key the entry as service
   `v6run`, username `<profile>:<username>`. **Refuse plaintext or "fail" backends**
   (`keyrings.alt` file backends, `keyring.backends.fail.Keyring`, a chainer with no
   usable backend). On a headless Linux box with no keychain, fall back to asking
   every run, or to `V6RUN_<NAME>_PASSWORD`, never to a file. `password_storage:
   prompt` is offered in `init` as the most secure option.
10. **Key-mismatch guard (the most important safety item).** Verified this session in
    `vantage6-client==4.14.0`, `vantage6/common/client/client_base.py`
    `setup_encryption()`: it **uploads the local public key whenever it doesn't match
    the organization's key on the server, and also when the server has no key at all**.
    For a researcher pointing at the wrong file, that overwrites the organization's
    key and the node can no longer decrypt tasks. Before calling `setup_encryption()`,
    the runner must:
    - fetch `organization/<whoami.organization_id>` and read `public_key`;
    - build `vantage6.common.encryption.RSACryptor(path)` and call
      `verify_public_key(public_key)`;
    - **abort** with a clear error, before any upload can happen, if the key doesn't
      match **or** the server has no public key. The message should say "ask your
      node admin for the organization's existing private key; never generate a new
      one."

    Unit-test it with a fake client (match, mismatch, server-has-no-key, missing file).
    Also warn if the key file is readable by group or others.
11. **Ask for the 2FA code only when needed.** Replace the `--mfa` flag: try to log in
    without a code, and ask for one when the server says it's required. Check the
    exact server response on a real 2FA account, or enable 2FA for a test user on the
    dev network. Don't guess the message text.
12. **`v6run new <algorithm>`** generates a study template from the same params model
    the runner validates with. Required fields are shown empty, each with its
    description as a comment; optional fields are commented out with their defaults.
    The version is pre-filled from `images.lock`. Also implement `v6run list`
    (algorithms and versions from `images.lock`), which is currently a stub.
13. **Study file gets `study_format: 1`**, so the runner can still read old files after
    the format changes. `collaboration` and `initiating_org` move to the profile but
    stay allowed in a study file as overrides.
14. **Release safety:**
    - Turn on GitHub **immutable releases** (repo or org Settings → Releases) before
      the first runner release. Tags and assets are then locked. Create the release as
      a draft, attach everything, then publish (`gh release create` does this), or the
      upload gets rejected.
    - The release workflow **refuses to push an image tag that already exists**. GHCR
      itself allows overwriting tags.
    - **Never delete a released image**, even a buggy one: published results must stay
      reproducible. Say "don't use version X, because …" in the changelog instead.
    - Keep dev images under `dev/<name>` (separate packages), so cleaning up dev
      images can never touch release packages.
    - Released packages must stay **public**; the workflow checks an anonymous pull, as
      AGENTS.md §11.1 already requires.
    - Each image's CHANGELOG entry gets an explicit **"Results change: yes/no"** line.
      Researchers care about that more than about the API.

### Decisions: don't build this (and why)

Small audience, so the cost isn't worth it. Revisit only if one of the triggers below
happens.

- **No wheel and no PyPI package.** Installing from the git tag with uv works.
  *Revisit if* outside researchers can't install `git` or `uv`. Then add a
  self-contained wheel (runner plus `v6core` bundled) as a release asset.
- **No `catalog.json` downloaded at run time, no JSON Schema export, no offline
  catalog cache.** `images.lock` inside the runner plus the bundled params models do
  the same job. *Revisit if* images need to be released much more often than the
  runner.
- **No yanking machinery.** A changelog note is enough for this group.
- **No test matrix of every old image version against every new runner.** A runner
  release only claims to support the images in its own `images.lock`.
- **No automatic digest updates in study files, and no automatic version bumps** (see
  "do" 6).
- **No credentials in study files, ever.** `Study` already has `extra="forbid"`, so a
  `password:` key is rejected; keep it that way.
- **Never generate a new encryption key in the runner**, not even as a convenience
  for a first-time user.
- **No UI or algorithm store** (see above).

### Verified this session (so you don't have to re-check)

- `uv tool install "git+https://github.com/mdw-nl/mdw-v6-algorithms@main#subdirectory=runner"`
  **works**: about 6 seconds, 96 packages, 278 MB. uv resolves `v6core = { workspace =
  true }` inside a git install.
- The same with **plain pip fails**: `No matching distribution found for v6core`.
  Neither `v6core` nor `v6run` exists on PyPI (both returned 404 on 2026-12-17). That's
  also a **name-squatting risk**: if someone registers `v6core` on PyPI, a pip install
  would pull their code. Hence "uv only" in the docs.
- A standalone-installed runner **can't validate any study**: `Could not import
  'logistic_regression.params'`. Importing `<algorithm>.params` runs the package's
  `__init__`, which imports `entrypoints` and with it vantage6-algorithm-tools, pandas
  and scipy. So the whole algorithm package must be installed, not just a params file.
- **Fix tested** (in a scratch copy, not committed): adding the six algorithm packages
  to `runner/pyproject.toml` dependencies plus workspace sources, then `uv tool
  install ./runner`. `v6run validate` passed on the `logistic_regression`,
  `descriptive_statistics` and `cox_regression` example studies; install size was
  unchanged (278 MB, since `v6core` already pulls in pandas/scipy).
- `setup_encryption()` upload behaviour: see "do" 10.
- **Not verified:** which image tags actually exist on GHCR. The user says images are
  released, but this repo has no release tags and no `release.yml`, and ghcr.io wasn't
  reachable from the sandbox. Check the packages page
  (`https://github.com/orgs/mdw-nl/packages?repo_name=mdw-v6-algorithms`) before
  building `images.lock`, and get the real digests from the registry, not from memory.

### Work items, in order

Each is its own PR. Keep `make lint` and `make test` green, and add tests for every
new runner behaviour. The runner has no algorithm logic, so a fake client is enough
for most tests.

**Items 0-7 done this session (2026-12-17), verified with `make lint`/`make
test` equivalents (`ruff format --check`, `ruff check`, `ty check`, `pytest` -- all
run from a `UV_PROJECT_ENVIRONMENT` pointed outside the repo, not `.venv`, to avoid
the shared-sandbox `.venv` trap below -- see "New gotchas" for a real slip-up this
same session, caught immediately). 495 tests pass (up from 371). Committed as a
sequence of small, independently-revertable commits, each kept green.** Item 4
(`release.yml` + `images.lock`) went all the way to a real, successful release:
`v0.0.1-test` is a published GitHub release with `images.lock` attached, a real git
tag, and a commit on `main` -- all six images are on GHCR with verified-anonymous-
pullable real digests. It took four real `workflow_dispatch` runs to get there, each
one surfacing and fixing a genuine bug (see item 4's own notes for the full story).
Item 5 (wire `images.lock` into the runner) is also done and verified as deep as
possible without a second real release: a study with no `image:` override resolved
to the real `v0.0.1-test` digest and actually ran against the live dev network, its
nodes pulling the real public GHCR image over the internet for the first time.
Only item 8 remains -- the first *real* release, as opposed to this throwaway
`-test` one. **Start at item 8 below**: it has agent steps a–c first (including a
real blocker: `release.yml` can't yet do a runner-only release), then user-only
step d, then agent step e. Also did an unplanned but requested CI improvement: smoke testing now
splits per example study, not per algorithm (see "New gotchas").

0. ~~Update AGENTS.md~~ **Done.** §9.4/§9.5/§11/§11.1 now describe uv-only install,
   the profile file, `study_format`, and the one-repo-tag release design.
1. ~~Runner depends on the algorithm packages~~ **Done**
   (`runner/pyproject.toml` dependencies + `[tool.uv.sources]`). Re-verified end to
   end this session, not just in a scratch copy: a real standalone `uv tool install
   ./runner` (redirected `UV_TOOL_DIR`, nothing from the workspace on `PATH`)
   successfully validated `logistic_regression_admm`/`cox_regression`/`kaplan_meier`
   example studies, 308 MB installed.
2. ~~Profile file, `v6run init`, keychain, `logout`, 2FA only when needed~~ **Done.**
   New `v6run/profiles.py` (profile file + env-var overrides, unchanged precedence
   and the `dev` zero-setup defaults), `v6run/keychain.py` (keyring wrapper, refuses
   a plaintext/"fail" backend), `v6run/init_cmd.py` (`v6run init`/`v6run logout`,
   with an optional test-login reusing `runstudy`'s own auth/encryption-guard/lookup
   helpers). 2FA: confirmed the *exact* server behaviour by reading
   `vantage6-server/vantage6/server/resource/token.py` directly (local checkout at
   `/home/dev/source/public/work/vantage6`), not guessed -- missing code: HTTP 200,
   `{"msg": "Please include your two-factor authentication code"}`, which
   `ClientBase.authenticate` turns into a plain `Exception` with that exact text (no
   `access_token` in the body); wrong code: HTTP 401, generic
   `AuthenticationException`; 2FA enabled but never set up: HTTP 200 with `qr_uri`,
   silently returns `False`/no token, no exception at all -- `_authenticate` in
   `runstudy.py` handles all three. `--mfa` flag removed; `--mfa-code` added for a
   pre-supplied code.
3. ~~Key-mismatch guard~~ **Done**
   (`runstudy._verify_registered_key_matches`, called from `_setup_encryption` before
   the real `client.setup_encryption()`), confirmed against
   `vantage6-common/vantage6/common/client/client_base.py` directly. Unit-tested
   with real RSA keypairs (match / mismatch / server-has-no-key), plus a group/
   other-readable-key-file warning.
   - **New finding, not in AGENTS.md/HANDOFF before this session:**
     `vantage6.common.encryption.RSACryptor` is a **process-wide singleton**
     (`vantage6.common.Singleton`, confirmed by reading `vantage6/common/__init__.py`
     -- `Singleton.__call__` returns the cached instance for a class, ignoring
     constructor args, after the first call). A second `RSACryptor(other_path)` in
     the same process silently keeps the *first* call's key -- a real hazard for the
     Python API (AGENTS.md §9.4: a notebook or script calling `run()` more than once
     for a different profile/organization in one process would silently verify
     against the wrong key the second time). Worked around in `runstudy._fresh_cryptor`
     (resets `Singleton._instances` before every `RSACryptor(...)` construction the
     runner does) -- caught by a test that builds two different keys in one pytest
     process, not by reasoning about it. If any new code constructs an `RSACryptor`
     directly instead of through `_fresh_cryptor`, it will reintroduce this bug
     silently; there's no type-level guard against it.
   - `runner/README.md` patched for accuracy (profile file, no `--mfa`, key guard) --
     **not** the full rewrite work item 7 asks for; that's still open.

4. ~~**Release workflow** (`release.yml`) and `images.lock`~~ **Done, and now
   verified end to end against the real registry: `v0.0.1-test` is a real,
   published, non-draft GitHub release** (https://github.com/mdw-nl/mdw-v6-algorithms/releases/tag/v0.0.1-test),
   **with `images.lock` attached as an asset, a real `v0.0.1-test` git tag, and a
   commit on `main` ("Release v0.0.1-test: update images.lock") carrying it.** All
   six images are on GHCR with real digests recorded in the lock (confirmed by
   fetching it directly: `curl -s https://raw.githubusercontent.com/mdw-nl/
   mdw-v6-algorithms/v0.0.1-test/runner/v6run/images.lock`), and `publish`'s own
   `verify-public` step passed, confirming anonymous pulls work. It took four real
   `workflow_dispatch` runs to get here (semver-regex bug → swallowed-error bug →
   partial-failure deadlock bug, each one a genuine finding fixed along the way,
   see below) -- the fifth run, with every fix in place, went green across all 11
   jobs (`validate-version`, `release-plan`, `lint-and-test`, all 7 `smoke` jobs,
   `publish`). **The "brand-new GHCR package" 403 theory never had to be
   invoked** -- every package pushed fine once the real errors were visible and
   the retry/resume logic was in place, so whatever `logistic_regression` hit on
   run 3 really was transient. This is the first real confirmation that the
   whole pipeline -- plan → smoke → build → push → lock → commit → tag → release
   -- works for real, not just against the local dev registry.
   - **Caught on the user's first real `workflow_dispatch` run (`version:
     0.0.1-test`), the one thing a local dry run against the dev registry
     structurally couldn't catch: `validate-version`'s semver regex rejected its
     own suggested throwaway-version convention.** The regex required a strict
     `X.Y.Z` with no suffix, but a `-test`/`-rc` suffix is exactly what marks a
     throwaway release as one rather than looking like a real release -- a real,
     if obvious in hindsight, gap in the "verified live against the dev registry"
     testing this session did, since that testing never exercised the GitHub
     Actions workflow YAML itself, only the script it calls. Fixed: the regex now
     accepts an optional semver pre-release (`-test`, `-rc.1`, ...) and/or
     build-metadata (`+...`) suffix. Also removed an unused `astral-sh/setup-uv@v4`
     step from the `publish` job, found while re-auditing the whole file after this
     failure -- nothing in that job actually needs `uv` (plain `python3`/`docker`/
     `git`/`gh` throughout).
   - **Second real run: `validate-version`/`release-plan`/`lint-and-test`/all six
     `smoke` jobs all passed live. `publish` failed at the first `docker push`**
     (`ghcr.io/mdw-nl/mdw-v6-algorithms/cox_regression:0.1.0`). **The real registry
     error was still unknown** -- `build_and_push` used
     `subprocess.run(..., check=True, capture_output=True)` for the push, and
     `CalledProcessError`'s default traceback shows only the exit code, not the
     captured stdout/stderr that would have had the actual reason. **Fixed**: no
     longer `check=True`; the function checks the return code itself and raises
     with both streams included.
   - **Third real run, with that fix: the real error was finally visible, and it
     disproved the "brand-new GHCR package" theory.** `cox_regression`,
     `descriptive_statistics`, `kaplan_meier` and `linear_regression` all pushed
     successfully this time (including `cox_regression`, the one that failed last
     time -- so it was never a permanent per-package block). Only
     `logistic_regression` failed, with `error from registry: denied` **after
     several layers had already uploaded successfully** -- a different shape than a
     plain "package doesn't exist yet" 403, more consistent with a transient
     registry-side issue (e.g. throttling across several pushes in a row within one
     job) than a permanent one. Root cause still not fully confirmed; `poisson_regression`
     was never reached (script stops at the first failure).
     - **A second, more serious bug surfaced by this exact failure pattern: partial
       success within one run leaves the registry and `images.lock` out of sync,
       and the *next* run would deadlock on it.** Because the crash happens before
       `images.lock` can be written, a retry starts from an empty previous lock and
       tries to rebuild all six images again -- including the four that, as of the
       retry, now genuinely exist on the registry. The original "refuse if the tag
       already exists" immutability check would then refuse those four too,
       permanently, since `images.lock` never gets a chance to record them as done.
       **Fixed**: `build_and_push` now *adopts* an already-published tag (reads its
       existing digest via `docker buildx imagetools inspect`, prints a warning,
       does not rebuild or push) instead of refusing outright -- still never
       overwrites a tag either way, but now a retry after a partial failure can
       resume instead of deadlocking.
     - **Also added**: a short retry-with-backoff (3 attempts, 10s apart) around
       `docker push` itself, in case the `logistic_regression` failure really was
       transient/rate-limiting -- a reasonable mitigation given the evidence, not a
       confirmed fix for a known root cause.
   - **Resolved: the fourth real run (`workflow_dispatch`, same `0.0.1-test`)
     went green end to end** -- all six images pushed cleanly, no "denied" error
     at all this time. Whatever `logistic_regression` hit on run 3 didn't
     recur, consistent with it having been transient rather than a systemic GHCR
     restriction -- the retry-with-backoff and adopt-on-resume logic were in
     place for this run but weren't actually needed to reach success (no retries
     were triggered; everything pushed on the first attempt). If a future
     release run does hit the same "denied after some layers pushed" shape, the
     retry logic should now paper over a one-off transient failure
     automatically; if it still fails after 3 attempts, that *would* be real
     evidence of something systemic worth investigating (e.g. GHCR throttling
     many pushes from one workflow run/token in quick succession).
   - **Trigger: manual `workflow_dispatch` with a `version` input, not a push-based
     auto-trigger.** Decided this session, a simplification from the original plan
     above -- auto-triggering off "a version bump merged to main" needs a
     versioning policy (bump *which* file? root `pyproject.toml`? the runner's?) this
     repo doesn't have and the session judged not worth inventing speculatively. A
     researcher-facing release is a deliberate act anyway; manual dispatch is the
     simpler, equally-correct choice. Revisit only if manual dispatch proves to be
     real friction.
   - **Branch protection, checked live:** `GET /repos/mdw-nl/mdw-v6-algorithms/
     rules/branches/main` (public, no auth) returned `[]` -- no active rulesets on
     `main`, so `release.yml` commits `images.lock` directly to `main` and tags that
     commit, rather than the PR-after-merge fallback this item originally flagged as
     an open question. This reflects GitHub's unified rulesets API; if main is
     protected some other way this check doesn't see, the first real release run
     will fail clearly at the `git push origin HEAD:main` step, not silently.
   - **New `release/build_images_lock.py`** (stdlib-only -- no third-party imports,
     deliberately, since it has to run before anything in the workspace is
     necessarily installed): `plan` (cheap, no docker, reads every
     `algorithms/*/pyproject.toml` version and diffs against the previous
     `images.lock` -- used to build the smoke-test matrix before anything expensive
     runs), `build` (the real work: builds+pushes only the algorithms whose version
     changed, carries every other one forward unchanged, writes the new lock), and
     `verify-public` (confirms a list of images pull with zero credentials). New
     Makefile targets `release-plan`/`release` wrap it; `release.yml` calls those,
     never duplicating the logic in YAML (AGENTS.md §11.1).
   - **images.lock schema:** `{"format": 1, "repo_tag": "v1.0.0", "commit": "<sha>",
     "images": {"<name>": {"version": "...", "digest": "sha256:..."}}}`, one entry
     per algorithm, always all six -- not a diff. Lives at `runner/v6run/images.lock`
     (inside the runner package, per the original plan, so a standalone install
     ships it) -- not yet consumed by the runner itself; that's item 5.
   - **Immutability guard, verified live against the dev registry (not just
     unit-tested):** before building+pushing, `remote_tag_exists()` checks whether
     the target tag already exists and refuses if so. **Real finding along the
     way:** `docker manifest inspect` does not honor the Docker daemon's
     `insecure-registries` config -- it reported a tag that demonstrably existed
     (200 + listed via the registry's own `/v2/.../tags/list`) as "no such
     manifest" against `localhost:5151`, which would have silently defeated this
     exact check. Confirmed and fixed by switching to `docker buildx imagetools
     inspect`, which does respect it (confirmed correct on both the
     exists-already-exists and does-not-exist cases, live). If you ever touch this
     function again, don't switch back to `manifest inspect` without re-confirming
     this against whatever registry is actually in play.
   - **OCI image labels** (AGENTS.md §11: source commit, image version, `v6core`
     version, vantage6 version) added to all six Dockerfiles as `ARG`s defaulting to
     `"unknown"` (harmless for `make build`/`make push-dev`'s disposable dev
     images, which don't pass them -- labels were already deliberately deferred to
     release time, not dev time, per an earlier session's "New gotchas" entry) and
     set only for real by `release/build_images_lock.py`'s `build_and_push`.
     Verified live with a real `docker build --build-arg ... && docker inspect
     --format '{{json .Config.Labels}}'` -- labels came through correctly.
   - **Resolved: the "brand-new package" 403 theory turned out not to apply to
     release (non-`dev/`) packages at all.** All six were pushed for the first
     time ever by `v0.0.1-test`'s release run with zero manual bootstrap --
     `GITHUB_TOKEN` alone was sufficient. The one transient "denied" error seen
     along the way (see item 4's own notes above) wasn't this.
   - **Not done:** the "Fix the image fallback" bullet from the original plan
     (`runstudy.py`'s `f"{study.algorithm}:{study.version}"` image reference, no
     registry prefix) is runner-side code, moved to item 5 below where it belongs --
     this item only had to produce `images.lock`, not consume it.
5. ~~**Use `images.lock` in the runner**~~ **Done, and verified against the real
   release, not just a fake lock -- the deepest check this session did.** New
   `v6run/images_lock.py`: `load_images_lock()` reads the bundled package-data
   file via `importlib.resources` (confirmed live: a real `uv tool install` from
   the `v0.0.1-test` tag has `images.lock` at `site-packages/v6run/images.lock`
   with zero extra packaging config -- `hatchling` just includes every file under
   `packages = ["v6run"]`, not only `.py`); `resolve_image_reference()` builds the
   exact `ghcr.io/.../<name>@sha256:<digest>` reference or raises a clear
   `ImagesLockError` on an unknown algorithm or version mismatch;
   `check_for_newer_release()` is a best-effort (never-raising, 2s-timeout) check
   against GitHub's public releases API, printed as a one-line notice after a
   successful run, never blocking one.
   - `runstudy.py`'s old fallback (`f"{study.algorithm}:{study.version}"`, no
     registry prefix, would have made a real node try to pull from Docker Hub) is
     gone: no `image:` override now resolves through `images_lock`, refusing
     with `RunnerError` if no lock is bundled at all (dev/workspace install) or
     the study's version isn't the one in it. An `image:` override still works
     exactly as before, now with a printed "unreleased image override" warning
     (HANDOFF "do" 4's loud-warning ask).
   - **Found and fixed a real, pre-existing bug along the way**: `params.json`
     was writing `study.params` (raw, pre-merge), not the resolved kwargs that
     actually got sent to the node -- the two differ whenever a study sets the
     top-level `organizations` field (AGENTS.md §9.5), so a reproducibility file
     could silently omit the one field that changed what was actually run. Now
     writes the resolved kwargs (`study.effective_params()`).
   - New `run_info.json` (alongside `result.json`/`params.json`/`summary.md`):
     runner version (from the bundled lock's `repo_tag`), the resolved image
     reference, `study_format`, the profile name (never login details), and the
     vantage6 server version (`client.util.get_server_version()` -- confirmed a
     real, working vantage6-client API, not guessed).
   - `v6run list` reads the bundled lock and prints every algorithm's version +
     digest, sorted by name; a clear message (not a stub) when none is bundled.
   - **Verified live, as deep as this gets without a second real release:** a
     study with no `image:` override, naming `descriptive_statistics` version
     `0.1.0`, resolved to the exact real digest from the `v0.0.1-test` release's
     `images.lock`, and a real task created with that reference actually ran
     against the live dev network -- the dev nodes pulled the real, public GHCR
     image over the internet for the first time (not the local dev registry),
     and it completed (`PARTIAL`, `delta` timing out as designed, same as every
     other smoke run). `run_info.json`'s contents were inspected directly and
     matched expectations exactly (real runner version, real digest-pinned
     image, real server version). `v6run list` printed all six algorithms with
     real digests.
   - **Correction (2026-12-18):** this paragraph originally said all of this was
     checked "against the real installed `v0.0.1-test` tag". That can't be right:
     `v0.0.1-test`'s release commit (`dcc3594`) only adds `images.lock` itself --
     `runner/v6run/images_lock.py` (the code `v6run list`/`resolve_image_reference`
     need) didn't exist until the later `dd8f3cb` ("Wire images.lock into the
     runner"), confirmed directly from `git log -- runner/v6run/images_lock.py`
     against the tag's commit. This was almost certainly an install from `main`
     (which had both the new code and, by then, the same `images.lock` data the
     `v0.0.1-test` release had written) -- not literally the `v0.0.1-test` git tag.
     The digests and behaviour checked were still real; only "which ref was
     installed" was misstated.
6. ~~**`v6run new`**~~ **Done** ("do" 12; `study_format`, "do" 13, was already done as
   part of item 2). New `v6run/new_cmd.py`: reads the algorithm's own params model
   (`v6run.discovery.find_params_model` -- the same one `validate` uses, so there's no
   second copy of any algorithm's field list to drift out of sync), renders required
   fields empty with their description as a `# REQUIRED: ...` comment and optional
   fields commented out with their default, and skips `organizations` in the `params:`
   block (the study file's own top-level `organizations` already covers it --
   `min_organizations`, a different, algorithm-level field, is unaffected). `version`
   is pre-filled from `importlib.metadata.version(algorithm)` -- the installed
   package's own declared version, not a filesystem read of
   `algorithms/<name>/pyproject.toml` (wouldn't exist in a standalone `uv tool
   install`) and not `images.lock` (doesn't exist until item 4/5 land; swap this for
   the authoritative source once it does). `examples/studies/*.yaml` updated to the
   new shape: `study_format: 1` added, `collaboration`/`initiating_org` dropped now
   that the `dev` profile defaults them (`mdw-dev`/`alpha`, matching
   `dev-network/README.md` -- new `_DEV_DEFAULTS` entries in `profiles.py`).
7. ~~**Rewrite `README.md`**~~ **Done.** Follows the outline below: what this is +
   algorithm list (stale "not yet ported" table gone), install (uv, upgrade, `uvx`
   for an older release), `v6run init`, running a study field-by-field, a full
   Security section, versions/reproducibility (framed as the intended model pending
   item 4/5's release pipeline, not claimed as already built -- caught by the
   advisor, not first-pass writing: an earlier draft claimed the runner already
   records an image digest and prints a version-mismatch install command, neither of
   which exists yet), node admins, troubleshooting, and a short "For developers"
   pointer. `runner/README.md` is now a short pointer to it (Python API usage and
   the env-var override table stay there, since those are developer/CI-facing, not
   researcher-facing). Along the way, found and fixed a real pre-existing bug: the
   `allowed_algorithms` YAML snippet in this file and AGENTS.md used a double-quoted
   string with a single backslash (`"^ghcr\.io/..."`), which is **invalid YAML**
   (confirmed with PyYAML: "found unknown escape character") -- fixed to
   single-quoted (`'^ghcr\.io/...'`) everywhere it appeared; never caught before
   because none of these three files are ever actually parsed as YAML.
8. **First real release.** Not done yet. Steps a–c are agent work; d is the user's;
   e is agent work again after the user has run the release. Do them in this order.

   **Already done for this item** (commit `1545e3b`, 2026-12-18):
   - `release.yml` refuses to run unless dispatched from `main`
     (`if: github.ref == 'refs/heads/main'` on `validate-version`).
   - `v6run validate` checks the study's version against `images.lock`, the same
     check `run` makes.
   - `v6run new` takes the version from `images.lock`, falling back to the installed
     package only when there's no lock.
   - `run_info.json` records `runner_commit` (from `direct_url.json`) next to
     `runner_version`.

   Not recorded here before, so recorded now.

   **Why the first release isn't just "run release.yml":**
   - **`v0.0.1-test` must never be given to researchers.** It was tagged *before* item
     5, so its runner doesn't read `images.lock` and still has the old
     `f"{algorithm}:{version}"` fallback, which makes a node pull from Docker Hub.
     Earlier notes in item 5 say `v6run list` was checked "against the real installed
     `v0.0.1-test` tag"; that can't be right, since the tag has no
     `runner/v6run/images_lock.py`. It was almost certainly an install from `main`.
   - **The blocker:** the first real release is runner-only. Every algorithm version
     already matches `images.lock`, so `make release-plan` returns `[]` (checked
     2026-12-18). `release.yml`'s `release-plan` job then stops with "nothing to
     release". Don't work around this by bumping an algorithm version without a code
     change. That publishes a fake new image version, the rebuild may pull newer
     dependencies and shift results, and the new runner would refuse every study
     written for the old version. Fix the workflow instead (step a).

   **a.** ~~Allow a release with no changed images~~ **Done.**
   - **`release-plan`:** the empty-plan `exit 1` is gone; an empty plan now just
     prints that this is a runner-only release and carries on.
   - **`smoke`:** when the plan is empty, the `studies` step now runs
     `release/build_images_lock.py algorithms` (new subcommand, prints every
     algorithm name -- `plan`'s sibling, not a variant of it) instead of the empty
     `images` list, so `make studies-json` expands to every example study, not
     none -- this is also what sidesteps GitHub's empty-matrix failure ("Matrix
     vector … does not contain any values"). **Went with the simplest option**, not
     the "test against already-released digests" alternative this item originally
     floated: every example study already pins its own `image:` override to the
     locally-built dev image (confirmed: `examples/studies/*.yaml` all set
     `image: localhost:5151/<name>:dev`), so CI smoke testing has never actually
     exercised `images.lock` resolution at all, release or not -- that's a
     pre-existing, separate gap, not something to paper over by inventing a new
     "smoke without the override" code path just for the empty-plan case. The
     `images.lock` resolution path a runner-only release actually needs to prove
     out is covered by step e below instead, against a real clean install.
   - **`publish`:** unchanged, as expected -- `build_lock` already carried forward
     every entry correctly, and `verify-public` with an empty `--images '[]'`
     already prints "All 0 image(s) pullable anonymously." and exits 0.
   - **Tests:** `release/tests/test_build_images_lock.py::
     test_build_lock_with_an_empty_plan_is_a_runner_only_release` -- every existing
     entry carried forward unchanged, `build_and_push` never called, new
     `repo_tag`/`commit` written.

   **b.** ~~Mark pre-release versions as pre-releases~~ **Done.** `gh release create`
   now adds `--prerelease --latest=false` whenever the tag's pre-release component
   (everything before a `+`, stripped first) contains a `-`. Build metadata (after
   the `+`) is allowed its own hyphens by semver (`1.0.0+build-7` is a plain,
   non-pre-release version, and `validate-version`'s own regex admits it) -- a bare
   `*-*` check on the whole tag would have misfired on one of those. **Not yet
   verified against a real `gh` CLI** (none available in this sandbox): confirm
   `--latest=false` is accepted (`gh release create --help | grep latest`) before
   ever cutting a `-rc`/`-test` tag. It won't trigger on a plain `X.Y.Z` tag like
   the first real release's, so this doesn't block item 8d/8e.

   **c.** ~~Small doc fixes~~ **Done.** AGENTS.md §11.1's `release.yml` row now
   describes the pre-release-suffix regex, the runner-only-release case, and the
   `--prerelease --latest=false` flag; §11 has a new rule spelling out that a
   `v6core`/`docker/` change only reaches a published image once that image's own
   version is bumped (release-plan has no other way to know it's affected); item 5
   above now has a correction note instead of the wrong `v0.0.1-test` claim.

   Steps a-c: `make lint`/`make test` green, committed 2026-12-18 (see git log).
   **Not yet exercised live** -- `make release-plan` returning `[]` today means
   the first real release (step d) is also the first live run of the `studies`
   step's empty-plan branch and `build_lock`'s empty-plan path; watch the
   `release-plan`/`studies` step output when it runs. **Stop here: step d is the
   user's.**

   **d.** ~~The user does these~~ **Done, 2026-12-18.** `v1.0.0` released from `main`
   at `6f81e82` (step a-c's commit) by the user. The release commit `4bd057a`
   ("Release v1.0.0: update images.lock") carries `images.lock` with `commit:
   6f81e82...` and `repo_tag: v1.0.0`, same six digests as `v0.0.1-test`
   (unchanged, as expected for a runner-only release) -- this, plus `publish`
   needing `smoke` to pass first, implies step a's empty-plan path (the
   `release-plan`/`studies` steps' new branches, and `build_lock`'s carry-forward)
   ran correctly end to end; the workflow's own run logs weren't inspected
   directly (no `gh`/network access from this agent's sandbox). Tag and release
   are both at `4bd057a`.

   **e.** ~~After the release~~ **Done, 2026-12-18.** Installed exactly as a
   researcher would, in an isolated `UV_TOOL_DIR`/`UV_TOOL_BIN_DIR` under `/tmp`
   with nothing from the workspace on `PATH`:
   `uv tool install "git+https://github.com/mdw-nl/mdw-v6-algorithms@v1.0.0#subdirectory=runner"`
   (resolved to commit `4bd057a0c6f98b1a7582eb0b0cd4b5d1979865fe`, the tag's commit,
   as expected -- this VM has no SSH key for `origin`, so this used the public
   `https://github.com/...` URL, same as any researcher without push access).
   - `v6run list` printed `v1.0.0` and the real six digests from the committed
     `images.lock`, matching it exactly.
   - `v6run new <algorithm>` for all six wrote the lock's own version for each
     (`cox_regression`/`descriptive_statistics`/`kaplan_meier`/`linear_regression`
     0.1.0, `logistic_regression` 0.2.0, `poisson_regression` 0.1.1), not the
     installed package's own declared version -- confirms work item 5's fix.
   - All **seven** example studies (`make net-up`, then each study with its
     `image:` override stripped, run through the isolated `v6run`) ran against the
     real dev network, **with no `image:` override**, so every node resolved and
     pulled its algorithm straight from `ghcr.io` over the internet (not the local
     dev registry) -- confirmed from each node's own log line, e.g. `Retrieving
     latest image: 'ghcr.io/mdw-nl/mdw-v6-algorithms/cox_regression@sha256:3a1f...'`.
     All seven finished `PARTIAL` (`delta` failing with `TIMEOUT`, by design --
     it's registered with no node, same as every other smoke run in this repo).
     `logistic_regression_admm` took noticeably longer than the other six
     (several multiples of their runtime -- no exact figure recorded, since the
     dev network's containers were already torn down by the time this was
     written up), consistent with this item's own CI-timing note above; the
     other six each finished within a couple of minutes. Every `run_info.json`
     had `"runner_version":
     "v1.0.0"`, `"runner_commit": "4bd057a0c6f98b1a7582eb0b0cd4b5d1979865fe"`, and
     its algorithm's real digest-pinned `ghcr.io` image reference -- exactly the
     three fields work items a-c (this session's pre-release fixes) added or
     changed. `make net-down` afterward to clean up.
   - README.md's primary install command now reads `@v1.0.0` instead of the old
     `@v<semver>` placeholder (the no-release-tag-yet callout that used to sit
     below it is gone, since a tag now exists); the generic `@v<newer-semver>`/
     `@v<older-semver>` upgrade/downgrade examples are deliberately left as
     patterns, not pinned to `v1.0.0`.
   - **Not done here, by design: the user's own real, encrypted, 2FA
     collaboration.** That's still the final check, run by the user, not by an
     agent -- it's the first time the key-mismatch guard, the encryption setup and
     the 2FA prompts meet a real server (all three are built from vantage6's
     source and unit-tested, but never run live).

   **Everything in HANDOFF.md's "current phase" an agent can verify is now done**
   (work items 0-8, steps a-e). The phase itself isn't closed yet: the user's own
   real, encrypted, 2FA collaboration above is the one check nothing here
   substitutes for, and is still open.

### README rewrite (work item 7): what it must cover

Write it for the researcher first. Short sections, real commands, no internal design
history (that stays in AGENTS.md and here). Suggested outline:

1. **What this is** in three sentences, and the **list of algorithms**. Fix the stale
   table: it still says `kaplan_meier` and `cox_regression` are "not yet ported".
   Give each algorithm one line on what it does and link its README for parameters.
2. **Install:** uv (macOS/Linux and Windows commands), the `uv tool install` line,
   how to upgrade, how to run an older release once with `uvx`, and "use uv, not pip,
   and why".
3. **One-time setup: `v6run init`**: what it asks, where the profile lives on each
   OS, and what's in it (and what isn't).
4. **Running a study:** `v6run new`, the study file explained field by field,
   `validate`, `run`, and what's in the results folder (including how to read
   `partial` and the participation table).
5. **Security: passwords, keys and 2FA.** The most important section; write it
   carefully and plainly:
   - **What is stored where:** the profile has no secrets; the password goes in the
     OS keychain (or is asked every run); the private key stays a file the profile
     only points to; nothing secret ever goes in a study file or a results folder.
   - **Never put credentials, keys or env files inside a project or repository
     folder.** Include the reason from the `ideal4omop-poc` incident: editor and agent
     file watchers can expose a file's content the moment it's saved, whatever the
     permissions. Use `~/.config/v6run/` (or the OS equivalent `init` prints).
   - **Keychain:** what it protects against (files being copied, shared, committed or
     backed up) and what it doesn't (malware running as you). Recommend
     `password_storage: prompt` on shared machines; explain the
     `V6RUN_<NAME>_PASSWORD` env var for automation (set it from a `chmod 600` file
     outside any project folder, never type it into shell history).
   - **The private key, step by step:**
     - why every researcher needs their organisation's *existing* key (vantage6 4.x
       keys belong to the organisation);
     - get it from your node admin over a secure channel, never by plain email or chat;
     - store it in `~/.config/v6run/keys/`, then `chmod 600` (the Windows equivalent
       with `icacls`);
     - **never generate a new key**;
     - what the key-mismatch error means and what to do (stop, ask your node admin);
     - what to do if a laptop is lost (tell the node admin; the organisation's key
       may need rotating, which also means updating the node).
   - **2FA:** strongly recommended for every researcher account; the runner asks
     for the code when needed.
   - **Logging out and removing credentials:** `v6run logout`, deleting the key file.
   - **What results contain:** aggregates only, by design (link AGENTS.md §8), but
     treat results folders as project data anyway.
6. **Versions and reproducibility:** semver per image, what "Results change" in a
   changelog means, why the runner never upgrades a study silently, how to rerun an
   old study exactly, and that released images are never deleted.
7. **For node admins:** the one setting needed (`allowed_algorithms:
   ['^ghcr\.io/mdw-nl/mdw-v6-algorithms/.*']` -- single-quoted; the double-quoted
   form in this bullet before this session was invalid YAML, see AGENTS.md §11.1),
   only if the node restricts images, attaching the dataset under the agreed
   database label, and how to hand the organisation key to researchers safely.
8. **Troubleshooting:** missing columns or non-numeric columns (error codes),
   `partial` results, timeouts from organisations with no running node, the
   key-mismatch error, a wrong version for this runner, 2FA problems.
9. **For developers:** a short pointer to AGENTS.md, this file, `make` targets and
   the dev network.

Use only placeholders (`https://<server>`, `<org>`) in examples: the repo is public, so
no real server URLs, organisation or collaboration names (AGENTS.md §11.1).

### Algorithm gaps noticed (not for this phase)

From comparing the user's `fed_statistics.py` with `descriptive_statistics`. Record
only; don't build these now:

- **No `quantiles` statistic.** The user's current script uses it.
- **No secondary suppression.** Primitives exist in `v6core.privacy`, but it's not
  wired in; see "Still unimplemented / open".
- **No date handling.** Date columns only support `nrows`/`nans`/`counts`, the same
  as in the old algorithm.
- **No categorical predictors in the regressions** (AGENTS.md §3.3 categorical
  encoding isn't built).

## Where things stand (algorithm-porting phase, finished)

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

**Superseded: follow "Current phase" at the top of this file**, starting with its
work item 0. What follows is kept as the record of the finished porting phase.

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

- **`evaluation`/`split` `v6core` modules** — deferred until a real consumer exists.
  If the next piece of work is a federated-evaluation or train/validation-split
  feature for any existing algorithm, that's the real consumer; don't write either
  module speculatively ahead of one.
- Anything the user raises directly — this list isn't itself a backlog, just what's
  visible from the repo's current state.

## New gotchas (found this session, on top of the ones below)

- **A test pinned to `images.lock`'s exact `repo_tag`/versions fails at the
  release commit itself, permanently.** `release.yml`'s `publish` job rewrites
  `runner/v6run/images.lock` and commits it (`4bd057a`, "Release v1.0.0: update
  images.lock") *after* `lint-and-test` already ran against the pre-release tree
  -- so that commit, which the release tag points at, never has its own tests
  run against its own `images.lock`. `test_load_images_lock_against_the_real_
  bundled_file` (`runner/tests/test_images_lock.py`) used to assert the exact
  `repo_tag` (`"v0.0.1-test"`) and `logistic_regression`'s exact version
  (`"0.2.0"`) -- both went stale the moment `v1.0.0` landed, main briefly having
  a commit with a known-failing test. Fixed forward by making the assertions
  structural (regex-shaped `repo_tag`/version, not a pinned value) -- this
  test's own docstring already said it's there to confirm the bundled file
  *parses with this exact schema*, not to pin a specific release's content.
  **Don't re-pin this (or any future test like it) to an exact `images.lock`
  value** -- it will fail at every release's own commit, not just this one.
- **Smoke testing is now split per example study, not per algorithm, in both
  `ci.yml` and `release.yml`.** `logistic_regression`'s smoke job used to run
  *both* its example studies (IRLS, then ADMM) sequentially inside one matrix job
  -- measured at ~20m vs ~6m for a single-study image, because ADMM alone needs
  tens-to-hundreds of convergence rounds, each a real vantage6 task round-trip.
  New `dev-network/scripts/studies_matrix.py` (stdlib-only, regex-reads each
  example study's `algorithm:` field rather than using a YAML parser, so it stays
  usable in a fast "plan" job with nothing installed yet) expands a JSON array of
  algorithm names into one `{"image", "study"}` entry per matching example study;
  `make studies-json IMAGES='[...]'` wraps it. Both workflows' smoke matrices now
  use `matrix.include: ${{ fromJSON(...outputs.studies) }}` instead of a plain
  per-algorithm array, and `make smoke IMAGE=<name> [STUDY=<path>]` /
  `dev-network/scripts/smoke.py <algorithm> [study-path]` both grew an optional
  second argument to run just one study (omit it for the original "every matching
  study" behaviour a developer's `make smoke IMAGE=<name>` still wants). Verified
  live: `make smoke IMAGE=logistic_regression
  STUDY=examples/studies/logistic_regression_admm.yaml` against the dev network
  ran only the ADMM study, not both. Tradeoff: this rebuilds+pushes the same
  algorithm's dev image once per extra study inside a job (cheap, no behaviour
  risk) in exchange for running them on separate runners.

- **Actions permissions were briefly broken repo-wide this session by a
  *repo-level* (not org-level) GitHub setting — fixed, but worth remembering the
  diagnosis if it recurs.** A `startup_failure` with **zero jobs created** hit
  both `ci.yml` and `dev-images.yml` identically: `"The actions
  actions/checkout@v4 and docker/login-action@v3 are not allowed in
  mdw-nl/mdw-v6-algorithms because all actions must be from a repository owned by
  mdw-nl."` This repo's own Settings → Actions → General → "Actions permissions"
  had been switched to the restrictive "Allow mdw-nl actions and reusable
  workflows" option. Initially assumed to be an *org*-wide policy (it arrived
  around the same time as an org package-publish permissions review), but
  `ideal4omop-poc` publishing packages fine in the same org ruled that out —
  Actions permissions is configurable per-repo underneath whatever the org allows,
  and only this repo's setting was restrictive. **If this recurs, check the repo's
  own Actions permissions first, not the org's**, and compare against a sibling
  repo that still works.
- **`dev-images.yml` added this session** (`dev-images-plan`/`dev-images-publish`),
  building and pushing each affected image as `ghcr.io/<org>/<repo>/dev/<name>:
  sha-<short-sha>` on every push to `main` — a new `make push-dev IMAGE=<name>
  REPO=<org>/<repo> TAG=<tag>` Makefile target does the actual `docker tag`/`docker
  push`, same pattern as `push-local`. It's its own workflow file, not a job added
  to `ci.yml`, specifically so the `packages: write` permission it needs is never
  exposed to a `pull_request`-triggered run (which `ci.yml` has, including from
  forks). Two separate issues blocked the first real runs (both now fixed, the
  first is the Actions-permissions entry above): a GHCR "denied" error at the
  final manifest-write step when `GITHUB_TOKEN` creates a **brand-new** package
  for the first time — resolved by the user manually pushing
  `descriptive_statistics`'s package once from their own credentials.
  **Not yet confirmed whether every other algorithm's package needs that same
  one-time manual push** — see "Still unimplemented / open". OCI image labels
  (source commit, version, `v6core` version, vantage6 version — AGENTS.md §11's
  traceability list) were deliberately **not** wired in; lower value on a
  disposable dev tag than on a real release — revisit when `release.yml` gets
  built.
  **Deliberately left fully automatic, no approval gate, user-confirmed**: pushing
  directly to `main` repeatedly for throwaway test commits this session made the
  auto-publish-on-every-push behavior feel noisier than intended, prompting the
  question of whether to add a GitHub Environment approval gate. Decided against
  it — these are `dev/<name>:sha-...` tags, never used in a published study
  (low blast radius by design), the actually sensitive gated path is `release.yml`
  (not built yet), and once real work moves to feature branches + PRs, "push to
  main" naturally means "one merged, reviewed PR," not "every commit" — the noise
  was this session's direct-to-main testing pattern, not the workflow's design.
  Don't re-propose a gate here without the user raising it again.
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
- **`smoke-affected` (`ci.yml`) is wired in and promoted to a required check this
  session** — a GitHub Actions matrix, one job per affected image (same `make
  affected-json` pattern as `dev-images-plan`), each looping `make smoke` over the
  `healthy` and `faulty` scenarios in turn (`make net-reset SCENARIO=faulty` for
  the switch, not `net-up` — reusing the documented `UNIQUE constraint failed`
  trap below). Everything pushed here goes to the dev network's own throwaway
  local registry, never GHCR — no secrets, no `packages: write` involved at all.
  One real design trap, confirmed on a live run, not theoretical: **an empty
  matrix doesn't skip cleanly** — GitHub Actions fails the whole workflow run with
  `"Matrix vector 'image' does not contain any values"` rather than running zero
  job instances, so `smoke-affected`/`dev-images-publish` both need
  `if: needs.<plan-job>.outputs.images != '[]'` as a load-bearing guard, not a
  redundant one. Promoted off `continue-on-error: true` after three clean real
  runs against `descriptive_statistics` (~6m18s/image); `timeout-minutes` tightened
  45 → 25 accordingly. **`logistic_regression`'s first real run (commit `f70cbd1`)
  then confirmed 25 was too tight for a heavier image**: two studies per scenario
  (IRLS + ADMM) took ~20m16s total — not 2x `descriptive_statistics`'s time but
  ~3.7x (likely ADMM's extra convergence rounds), leaving only ~19% margin against
  25 minutes. Bumped to `timeout-minutes: 35` for safety headroom against ordinary
  runner variance, not because it actually timed out. Other algorithms (iterative
  GLM/survival, several polling rounds) are still unmeasured — if one of those
  comes close to 35, raise the budget again the same way.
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
anything other than the dev network, check these. (The current phase changes some of
the mechanics below: profile file instead of env vars only, 2FA asked when needed
instead of `--mfa`, plus a hard key-mismatch guard. See "Current phase" at the top.
The underlying lessons stay true.)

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
- **Server 500s on task creation whenever the encrypted input's length is a multiple
  of 3** — a real upstream bug, filed and root-caused precisely: it's a Python
  stdlib `base64` behaviour change (3.13.13+/3.14.4+ decode non-alphabet characters
  like `$`/`=` instead of stopping at the first padding), hitting vantage6's
  `_check_input_encryption` the moment a server image's Python is new enough — which
  is why this only showed up starting at 4.16.0 (base image bump to
  `python:3.13-slim-bookworm`, vantage6 PR #2772), not earlier 4.x versions on Python
  3.10. A per-part `validate=True` decode fix is in progress upstream, not shipped
  yet. Confirmed on our real network (`average` works with a 79-byte input, 500s with
  an 84-byte one). Every task-creation call site now builds its input through
  `v6core.task_input.build_task_input` instead of a bare `{"method", "kwargs"}` dict —
  the same padding trick `ideal4omop-poc/real-network/config.example.py`'s
  `pad_input()` uses. See AGENTS.md §7.5 for the full mechanism and exactly how/when
  to remove the workaround (once the upstream per-part decode fix ships). Don't
  hand-roll a new `task.create()` call site without it.
- **Superseded this session, no longer a trap:** the algorithm store used to not run
  in the dev network because MDW's `ghcr.io` mirror has no `algorithm-store` image and
  `harbor2.vantage6.ai` is unreachable from this sandbox (DNS failure). That's moot
  now — the UI/algorithm store were removed from the dev network entirely, by
  decision, not because of this environmental gap. See "New gotchas" above.

## Still unimplemented / open

- **Confirmed: the GHCR "denied" issue is per-algorithm, not a one-time fix —
  `logistic_regression`'s first `dev-images-publish` run (commit `f70cbd1`) hit
  the exact same brand-new-package-creation 403 `descriptive_statistics` did.**
  Every other algorithm's *first-ever* dev-image push will need the same one-time
  manual `docker push` from an authenticated admin before `dev-images-publish` can
  create that package — not a workflow bug each time, just an expected one-time
  step per algorithm, not yet done for anything but `descriptive_statistics`.
  `release.yml` (the tag-triggered, semver, immutable-release counterpart) is a
  separate, higher-stakes piece, now done (item 4) with a different shape from
  AGENTS.md §11.1's original design: one repo tag plus `images.lock`, not
  per-image tags. **Resolved: the same 403 did *not* hit the first push of each
  release package** -- `v0.0.1-test`'s real release run pushed all six for the
  first time ever with zero manual bootstrap. Whatever caused the one-time
  `dev/<name>` 403 above apparently doesn't apply to the release-package path
  the same way (or GHCR's behaviour around this has changed since); don't assume
  a fresh `dev/<name>` package will skip the bootstrap step just because the
  release path didn't need it.
- ~~Researcher-facing runner work~~ **Done** (profile file, keychain, key-mismatch
  guard, `images.lock`, `v6run new`/`list`, README rewrite) -- see "Current phase"
  at the top for the full story. Only item 8 (the first real release) remains.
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
- `/home/dev/source/public/work/ideal4omop-poc/real-network` — **how the user runs
  algorithms today** (`config.example.py` plus one script per algorithm, e.g.
  `fed_statistics.py`); the "before" picture for the current phase, mapped item by
  item in "Current phase" at the top. Real (non-demo) vantage6
  deployment scripts; read its README before assuming `v6run` works unmodified against
  any real collaboration — it's where the encryption/MFA/credentials findings in the
  section above came from, and it also has porting-relevant notes for `kaplan_meier`/
  `cox_regression` (a real schema with no numeric time-to-event column, and a
  `{"mode": "presence"}` trick for deriving a binary outcome from a date column).
