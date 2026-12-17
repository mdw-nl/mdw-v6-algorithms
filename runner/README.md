# v6run

The researcher-facing CLI and Python API for running studies against this repo's
algorithms (AGENTS.md §9.4). Replaces the per-algorithm `run_study.py` scripts: write a
study file once, then `v6run validate` it before anything touches a server, or
`v6run run` it for real.

## Installation

Not released yet (no `release.yml`/`images.lock` -- see HANDOFF.md's current phase).
Once a release tag exists, install with **`uv`, not `pip`**: neither `v6core` nor
`v6run` is on PyPI, and `uv tool install` resolves this repo's workspace dependencies
straight out of a git install, which pip can't do:

```bash
uv tool install "git+https://github.com/<org>/<repo>@v<semver>#subdirectory=runner"
```

Inside this repo's own workspace, it's already installed editable via `uv sync` (or
`make setup`).

## CLI

```bash
v6run init                         # once: writes a profile, stores your password
v6run new <algorithm> -o study.yaml
v6run validate study.yaml          # local only -- no server connection
v6run run study.yaml --out results/
v6run logout <profile>             # removes a profile's stored password
v6run list                         # not implemented yet
```

`new` generates a study file template from the algorithm's own params model (the same
one `validate` checks against) -- every required field is shown empty with its
description as a comment, every optional field is commented out with its default.
`version` is pre-filled from the algorithm package actually installed in this
environment (not yet `images.lock` -- that doesn't exist until a release does, see
HANDOFF.md's current phase).

`validate` checks the study file's shape and validates `params` against the
algorithm's params model (found by importing `<algorithm>.params`) -- entirely
offline. `run` does the same validation first, then creates the task, waits for it
(bounded by `--wait-timeout`, default 600s -- it never waits forever, independent of
any `timeout_s` the request itself carries for the algorithm's own node fan-out), and
writes `result.json` (the full envelope), `params.json` (what was actually sent) and a
readable `summary.md` to the output directory. Participation and warnings are also
printed directly to stdout, so a `partial` result is never mistaken for a clean one.

## Python API

```python
from v6run import run, validate

result = validate("study.yaml")
if result.ok:
    run_result = run("study.yaml", out_dir="results/")
    print(run_result.envelope["status"])
```

## Study file

See AGENTS.md §9.5 for the full shape. One field worth calling out: `image` is an
optional override (e.g. `descriptive_statistics:dev`) for running a locally built/
pushed image before the registry and release pipeline exist. Once images are
published, leave it unset -- `algorithm` + `version` resolve the image reference.

## Server profiles

`profile: dev` in a study file resolves to the local dev network (`dev-network/`) by
default: `http://localhost:7601`, api path `/api`, the dev network's well-known fake
`dev_admin` account -- nothing to set up.

Any other profile is written once with **`v6run init`**, which asks for the server
URL/port/API path, collaboration, initiating org, database label, username, an
optional private key path, and where to keep the password -- then writes
`~/.config/v6run/profiles.yaml` (`platformdirs.user_config_dir("v6run")`, `chmod 600`).
**No secret is ever written into that file.** The password itself goes to the OS
keychain by default (`password_storage: keychain`, via the `keyring` package --
refuses a plaintext/"fail" backend), or is asked for on every run
(`password_storage: prompt`). `v6run logout <profile>` removes a stored password.

Every field can still be overridden (or supplied entirely) with an environment
variable `V6RUN_<NAME>_*` (uppercased) -- this still takes priority over the profile
file, so CI, the `dev` profile and automated runs work exactly as before:

| Variable | `dev` default | Notes |
|---|---|---|
| `V6RUN_<NAME>_SERVER_URL` | `http://localhost` | |
| `V6RUN_<NAME>_PORT` | `7601` | |
| `V6RUN_<NAME>_API_PATH` | `/api` | |
| `V6RUN_<NAME>_USERNAME` | `dev_admin` | |
| `V6RUN_<NAME>_PASSWORD` | (dev network's fake password) | Overrides keychain/prompt; the way to automate a non-interactive run. |
| `V6RUN_<NAME>_DATABASE_LABEL` | `default` | Must match what every node in the collaboration registered its dataset under. |
| `V6RUN_<NAME>_PRIVATE_KEY_PATH` | unset (unencrypted) | See **Encryption** below. |
| `V6RUN_<NAME>_COLLABORATION` / `V6RUN_<NAME>_INITIATING_ORG` | unset | A study file may also override either of these directly. |

A profile other than `dev` has no built-in defaults either way -- every required value
must come from the profile file or an explicit env var, so connecting to anything real
is always a visible, explicit step. Credentials never go in a study file or in code
(AGENTS.md §9.5), following grimoire's secrets policy (`company/security.md`): never
put a real key file inside this project directory either, where an editor or
file-watching tool could surface a secret in plaintext the moment it's saved.

### Encryption

A collaboration that enforces end-to-end encryption rejects an unencrypted client
outright ("Your collaboration requires encryption, but input is not encrypted!"). Set
`V6RUN_<NAME>_PRIVATE_KEY_PATH` to your organization's **existing** node encryption
private key -- the same file your node's own `config.yaml` already points at under
`encryption.private_key`. vantage6 encryption keys are per-organization and shared with
the node, so pointing at the existing key means the client's `setup_encryption()` call
finds a match already registered on the server and uploads nothing. **Never point this
at a freshly generated key** -- that would overwrite the organization's registered
public key and break the node's own ability to decrypt tasks until its config is
updated to match. If a run ever logs "uploading public key" or "does not match HQ's
public key," stop and recheck `PRIVATE_KEY_PATH` before running anything else.

Before ever calling the real `setup_encryption()`, the runner fetches the
organization's currently registered public key and checks it against the configured
private key (`v6run.runstudy._verify_registered_key_matches`) -- it refuses to
continue, with no upload possible, if they don't match **or** if the server has no key
registered for the organization yet. If you ever see this error, stop and ask your
node admin for the organization's existing private key; never generate a new one.

This is implemented but not yet exercised against a real encryption-enforcing
collaboration -- the dev network is unencrypted, so only the "no key configured" path
has been tested live.

### Two-factor authentication

No flag needed: `v6run run` tries to log in without a code first, and asks for one
interactively only if the server says this account requires it. Pass
`--mfa-code <code>` instead if you already have one (e.g. scripting a single run
non-interactively).

## Known gaps (first version)

- **No plotting.** `summary.md` is text only: status, participation table, errors,
  warnings, a pointer to `result.json`. No coefficient tables, forest plots, KM
  curves, or ROC/calibration charts yet. AGENTS.md expects these eventually to live
  in the runner, never in an algorithm image -- this is a deliberate gap in this
  first version, not a design decision to skip them permanently.
- **`v6run list`** is a stub.
- No release yet, so no `images.lock` -- the image reference is still built as
  `<algorithm>:<version>` (or the study's `image:` override), not resolved to a
  published digest.
