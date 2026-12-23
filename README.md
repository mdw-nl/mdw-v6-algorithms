# mdw-v6-algorithms

Standard, federated analyses for vantage6, built once and reused across projects.
One image version works for every project without being rebuilt or edited —
project-specific detail (column names, outcome coding, privacy thresholds) is a
request parameter, never code or node config.

- **descriptive_statistics** — counts, binned counts, min/max, mean, standard
  deviation, row/NaN counts, outlier counts. [README](algorithms/descriptive_statistics/README.md)
- **linear_regression** — ordinary least squares (gaussian family). [README](algorithms/linear_regression/README.md)
- **logistic_regression** — binomial family, IRLS or L1-penalized ADMM. [README](algorithms/logistic_regression/README.md)
- **poisson_regression** — log-linear count/rate regression (IRLS), optional exposure offset. [README](algorithms/poisson_regression/README.md)
- **kaplan_meier** — binned survival curve with Greenwood confidence intervals. [README](algorithms/kaplan_meier/README.md)
- **cox_regression** — Cox proportional hazards (Newton-Raphson on the partial likelihood). [README](algorithms/cox_regression/README.md)

Each algorithm's own README documents its parameters and privacy behaviour in full.
This file covers everything else a researcher needs: installing the runner, setting
up a connection, and running a study.

This repo intentionally has **no UI and no algorithm store** — `v6run` (below) is the
only supported way to run one of these analyses.

## Install

You need **`uv`** (not `pip` — neither `v6core` nor `v6run`, the two packages behind
the runner, are published to PyPI; `uv tool install` can resolve them straight out of
a git install, which `pip` can't):

```bash
# macOS / Linux
curl -LsSf https://astral.sh/uv/install.sh | sh
```

```powershell
# Windows
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

Then install `v6run`, pinned to a release tag (never a branch, for a real study —
see **Versions and reproducibility** below):

```bash
uv tool install "git+https://github.com/mdw-nl/mdw-v6-algorithms@v1.0.0#subdirectory=runner"
```

This also needs `git` (uv shells out to it to fetch the tag). To move to a newer
release later, reinstall with the new tag and `--force`:

```bash
uv tool install --force "git+https://github.com/mdw-nl/mdw-v6-algorithms@v<newer-semver>#subdirectory=runner"
```

To run one study against an *older* release without changing your normal install, use
`uvx` instead (runs it once, in a throwaway environment):

```bash
uvx --from "git+https://github.com/mdw-nl/mdw-v6-algorithms@v<older-semver>#subdirectory=runner" v6run run study.yaml
```

## One-time setup: `v6run init`

Run this once per server/collaboration you work with:

```bash
v6run init
```

It asks for the server URL/port, the collaboration name, your organization's name,
the database label your project agreed on, your username, and (only if the
collaboration enforces encryption) the path to your organization's private key — see
**Security** below before answering that one. It then asks where to keep your
password (OS keychain, recommended, or ask every run) and optionally does a test
login.

This writes a **profile file** with no secret in it — `~/.config/v6run/profiles.yaml`
on Linux, `~/Library/Application Support/v6run/profiles.yaml` on macOS,
`%LOCALAPPDATA%\v6run\v6run\profiles.yaml` on Windows (`v6run init` prints the exact
path). A study file (below) just names a profile by its short name; every connection
detail lives here, once, not copy-pasted into every study.

## Running a study

Generate a template for the algorithm you want, from its own parameter list (so it's
never out of date):

```bash
v6run new logistic_regression -o study.yaml
```

Every **required** field is shown empty with its description as a comment; every
**optional** one is commented out, showing its default. Fill in the required fields,
and uncomment/adjust any optional one you need to change. A filled-in study file
looks like:

```yaml
study_format: 1
profile: myproject              # written by `v6run init`
algorithm: logistic_regression
version: 0.2.1                  # a released version of this image, never "latest"
# organizations: [alpha, beta]  # optional; omit for every organization in the collaboration
output: results/logreg
params:
  predictor_cols: [age, bmi]
  outcome_col: vital_status
  outcome_representation: {mode: equals, positive_value: "dead"}
```

- `study_format`, `profile`, `algorithm`, `version` and `output` are fixed fields,
  the same shape for every algorithm. `params` is specific to the algorithm named —
  see its own README for every field's meaning.
- `collaboration`/`initiating_org` normally come from the profile; set either here
  only if this study should target a different collaboration/org than the profile's
  default.
- Nothing secret belongs in a study file — `v6run` rejects an unrecognized field
  (including an accidental `password:`), so there's no silent way to smuggle one in.
  A study file is safe to commit, share or attach to a paper.

Then:

```bash
v6run validate study.yaml      # offline: checks the shape and every parameter
v6run run study.yaml --out results/logreg
```

`run` validates again, logs in (asking for a two-factor code only if your account
needs one), creates the task, and waits for it — bounded by `--wait-timeout`
(default 600s), so it never hangs forever even if an organization's node is down.

The output directory gets:

- **`result.json`** — the full result envelope: every org's participation, warnings,
  errors, and the result itself.
- **`params.json`** — exactly what was sent, for the record.
- **`summary.md`** — a readable version of the same thing.

`v6run run` also prints participation and warnings directly to the terminal, because
a **`partial`** result (some organizations excluded, or failed) must never look like
a clean one at a glance. Check the participation table in `summary.md`/`result.json`
for *why* each organization was included or excluded before trusting a result —
common reasons are a missing column, too few rows/events to meet the agreed privacy
floor, or no node running for that organization at all.

## Running from Python

Prefer a plain Python script to the CLI command above? `scripts/` has one
independently-executable `.py` file per algorithm — edit its top-of-file
constants (profile, version, organizations, parameters), then just run it:

```bash
uv run python scripts/run_logistic_regression.py
```

It validates and runs the exact same way `v6run run` does (same params model,
same output files), just without a separate study.yaml file. Credentials and
keys are set up exactly once via `v6run init`, the same as above — see
**Security** below; nothing new to configure for this folder. See
[`scripts/README.md`](scripts/README.md) for the full explanation.

## Security: passwords, keys and 2FA

Read this section before pointing `v6run` at anything other than the local dev
network.

**What's stored where:** the profile file (above) has no secret in it at all. Your
password goes to the OS keychain (macOS Keychain, Windows Credential Manager, Secret
Service/KWallet on Linux) — or, if you chose `password_storage: prompt`, is asked
every run instead and never stored. Your organization's private key stays wherever
you put the file; the profile only records its path. Nothing secret ever goes in a
study file or a results folder.

**Never put credentials, keys or env files inside a project or repository folder** —
not even temporarily "just to test something". This isn't the usual "secrets don't
belong in git" reminder: an editor, IDE extension or coding-agent file watcher can
surface a file's plaintext content the moment it's saved, completely independent of
any read/write permission on that path (a real incident, not a hypothetical). Keep
credentials and keys under `~/.config/v6run/` (or whatever path `v6run init` prints
for your OS) — outside every project directory, always.

**The OS keychain** protects a stored password from being copied, committed, shared
or backed up along with your files — it does **not** protect against malware already
running as you. On a shared or managed machine, prefer `password_storage: prompt`
during `v6run init`. For a fully automated/non-interactive run, set
`V6RUN_<PROFILE>_PASSWORD` (uppercased profile name) from a `chmod 600` file outside
any project folder, sourced into your shell before running `v6run` — never typed
directly into a command (it would land in your shell history).

**Your organization's private key, step by step:**

1. vantage6 encryption keys belong to the **organization**, not to you personally —
   every member of your organization, and its node, share the same key. You need
   your organization's **existing** key, never a freshly generated one.
2. Get it from your node admin over a secure channel — never by plain email or chat.
3. Save it under `~/.config/v6run/keys/` (or the OS equivalent), then restrict its
   permissions: `chmod 600 <file>` on macOS/Linux, `icacls <file> /inheritance:r
   /grant:r "%USERNAME%":F` on Windows.
4. Point `v6run init`'s private-key prompt at that path. **Never generate a new
   key** — vantage6 lets a client upload a new public key the moment it doesn't
   match what the server has on file, and `v6run` would normally do exactly that
   silently. To prevent this, it checks the organization's registered key
   *before* connecting for real, and refuses to continue if it doesn't match, or if
   the organization has no key registered at all — in either case, **stop and ask
   your node admin for the organization's existing key**; don't retry with a new one.
5. **If a laptop with this key on it is lost or stolen**, tell your node admin
   immediately — the organization's key may need rotating, which also means
   updating the node's own configuration to match.

**Two-factor authentication** is strongly recommended for every researcher account.
Nothing to configure on the `v6run` side: it tries to log in without a code first,
and asks for one interactively only if the server says your account requires it.

**Logging out:** `v6run logout <profile>` removes a stored password from the
keychain (the profile file itself stays, so you can log back in). Delete the key
file yourself if you're done with a project for good.

**What results contain:** every algorithm in this repo releases aggregates by design
— row-level data never leaves a node, with one documented, deliberate exception:
`cox_regression` shares each node's exact unique event times and their frequencies
(mitigated by a minimum-events floor and a risk-set guard; see its own README,
"Privacy", for why). Every other algorithm's own README has a "Privacy" section too.
Treat a results folder as project data regardless: it can carry model coefficients,
per-site counts and other numbers specific to your collaboration.

## Versions and reproducibility

Every image has its own semantic version — a breaking change to its parameters or
output shape is a major bump, recorded in that image's `CHANGELOG.md` alongside an
explicit **"Results change: yes/no"** line, the thing researchers care about more
than the API. A study file always names a specific version, never `latest`.

**The runner never upgrades a study file on its own** — not its image version, not
its parameters. It resolves `algorithm`/`version` to an exact, digest-pinned image
(`ghcr.io/.../<name>@sha256:...`) from its own bundled `images.lock`, records that
resolved reference (plus the runner version, the exact commit it was installed from,
`study_format` and your profile name) in `run_info.json` alongside the results — so
two runs of the same study file, same version, are verifiably the same image. If a
study names a version this runner's `images.lock` doesn't have (an older study, or
a typo), `run` refuses with a clear error rather than guessing; check
[the releases page](https://github.com/mdw-nl/mdw-v6-algorithms/releases)
for the runner release that was current when that version was in use. Bumping
`version` in a study file is always your own, explicit choice — a major version can
rename parameters, and a released image is **never deleted**, even once a later
version supersedes it, so an old study can always be rerun exactly as first run by
installing the runner release that matches its `version` (the "run it once with
`uvx`" command above). If a newer runner release exists, `run` prints a one-line
notice after a successful run (a quick, best-effort check — it never blocks a run
if GitHub isn't reachable).

## For node admins

The only vantage6 node setting this repo needs is allowing its images, if your node
restricts which images may run:

```yaml
allowed_algorithms: ['^ghcr\.io/mdw-nl/mdw-v6-algorithms/.*']
```

Every image is public on GHCR, so no registry credentials are needed in the node
config to pull one. Attach your dataset under whatever `database_label` your project
agreed on (the default is `default`) — it must match what every researcher's study
file sends. When handing your organization's private key to a researcher, use a
secure channel (never plain email/chat) and make clear it's the organization's
**existing** key, shared with the node — see **Security** above for what happens if
a client ever connects with a different one.

## Troubleshooting

- **A column is "missing" or "non-numeric" for one organization.** Its node is
  correctly excluding itself (`MISSING_COLUMN`/`NON_NUMERIC`/`NON_BINARY` in
  `result.json`'s `errors`) rather than crashing or silently miscounting — check that
  organization's dataset against the study's `predictor_cols`/`outcome_col`.
- **Result status is `partial`.** Read the participation table first: an excluded
  organization's `reason` says why (below a row/event floor, a bad column, a
  deliberate `organizations` restriction). A `partial` result is still a real,
  correctly-computed result over fewer organizations — not a broken one.
- **A run times out** (`--wait-timeout`, default 600s). Usually means an
  organization in the collaboration has no node currently running. Either wait and
  retry, or set `organizations` in the study file to exclude it.
- **"This organization has no public key registered" / "does not match this
  organization's public key"** — stop. See **Security** above; don't retry with a
  different key without talking to your node admin first.
- **"`<algorithm>` doesn't know about ... at all" / "only knows version ..., but
  the study asks for ..."** — `run` refuses before ever creating a task: the
  study's `version` isn't the one in this runner's own `images.lock`. Check the
  image's own `CHANGELOG.md` in this repo for its released versions, or
  [the releases page](https://github.com/mdw-nl/mdw-v6-algorithms/releases) for
  the runner release that has the version your study names.
- **Two-factor problems.** `v6run` only asks for a code when the server says your
  account needs one. If it doesn't ask but your account has 2FA enabled, your
  account may not have finished 2FA setup yet (log in through another vantage6
  client once to complete that, then retry).

## For developers

Adding or changing an algorithm, working on `v6core` or the runner itself, or
standing up the dev network: see [`AGENTS.md`](AGENTS.MD) (architecture, privacy
rules, testing, release process) and [`HANDOFF.md`](HANDOFF.md) (current status,
in-progress work, gotchas already found). Quick start:

```bash
make setup                                   # install everything (uv sync)
make data                                    # generate the synthetic test datasets
make test                                    # unit + mock-network tests
make net-up                                  # bring up the local dev network (SCENARIO=healthy by default)
make push-local IMAGE=descriptive_statistics # build and push an image to the dev network's registry
uv run v6run run examples/studies/descriptive_statistics.yaml
make smoke IMAGE=descriptive_statistics      # push-local, then run that image's example studies and check the envelopes
make net-down
```

Repository layout:

```
packages/v6core/     # shared building blocks every algorithm is built on
algorithms/<name>/   # one image per analysis: core.py (pure) + entrypoints.py (vantage6 shell)
runner/              # v6run: the CLI/Python API researchers use to run a study
scripts/             # one plain Python script per algorithm -- an alternative to the CLI
dev-network/         # local vantage6 network for testing images end to end
datavalgen/          # synthetic test-data schemas and generated profiles
examples/studies/    # example study files, all runnable against the dev network
docker/              # the shared base image every algorithm image builds from
```
