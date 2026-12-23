# Running an algorithm from a plain Python script

An alternative to `v6run run study.yaml` (see the repo's top-level
[`README.md`](../README.md), "Running a study"): one independently-executable
`.py` file per algorithm, with the study held as plain Python constants instead
of a separate YAML file. Prefer this over the CLI when you want to parameterize
a run programmatically (a sweep over several `PREDICTOR_COLS`, calling it from a
notebook, wiring it into another pipeline) rather than running it once by hand.

Both ways validate against the exact same parameter rules before a task is ever
created, and produce the exact same `result.json`/`params.json`/`run_info.json`/
`summary.md` in the output directory — this folder is a different way to *invoke*
`v6run`, not a different implementation of it.

**This folder does not use `v6run init`.** Connection details (server,
collaboration, credentials, encryption key) come from a `config.yaml` you fill
in right here instead — deliberately separate from the CLI's profile/keychain
system, the same pattern as `ideal4omop-poc`'s `real-network/` folder. If you'd
rather reuse a profile `v6run init` already wrote, use `v6run run` directly
instead of this folder.

## Before you can run anything

### 1. Clone this repo

Unlike the CLI (`uv tool install "git+https://..."`, no clone needed), these
scripts are files you run directly — `git clone` the repo and run them from
inside it. Every `scripts/run_*.py` also depends on its siblings
`scripts/_shared.py`, `scripts/_config_loader.py` and `scripts/config.yaml`,
which only resolve when all four live in the same checkout.

### 2. Install

Everything in the root README's **Install** section (`uv`, and `v6run` installed
from this repo) — `v6run` itself is still a dependency (it's what actually talks
to the server), just not its CLI/profile setup.

### 3. Create `config.yaml` from the template

```bash
cp scripts/config.example.yaml scripts/config.yaml
```

Edit `scripts/config.yaml` and fill in the non-secret values:

```yaml
server_url: "https://vantage6.example.org"
collaboration_name: "my-collaboration"
initiating_org: "my-org"  # the org whose node creates each task
private_key_path: "/home/you/.local/share/vantage6/node/privkey_MYORG.pem"
database_label: "default"  # must match what your node registered
```

`private_key_path` must point at your organization's *existing* node private
key (the vantage6 **node's** own key, a different file from this
`scripts/config.yaml`) — see **Encryption** below for why. Leave it `null` if
your collaboration doesn't enforce encryption.

**Username/password do NOT go in this file** — see **Credentials** below; this
is not optional.

`scripts/config.yaml` is in `.gitignore` — git will never see it, so there is no
"remember not to commit this" step to get wrong.

### 4. Set credentials as environment variables, from a file OUTSIDE this repo

Create a file your shell can `source`, somewhere outside this checkout entirely
— e.g. `~/.mdw-v6-credentials.env`:

```bash
export MDW_V6_USERNAME="your-username"
export MDW_V6_PASSWORD="your-password"
```

Lock it down and load it before running anything here:

```bash
chmod 600 ~/.mdw-v6-credentials.env
source ~/.mdw-v6-credentials.env
```

Run `python3 scripts/check_config.py` afterward to confirm everything's set —
it never prints the actual values, just whether each one is present.

## Credentials and why they live outside this folder

Username/password are read from environment variables
(`_config_loader.py`'s `_require_env`), never written as literals in
`config.yaml` itself. `config.yaml` lives inside the project directory, which
an editor, IDE extension or coding-agent file watcher can surface the
plaintext of the moment it's saved, independent of any file permission — the
only reliable fix is to keep secrets out of every file in the project
directory, full stop. Set them from a file *outside* this checkout entirely
(above), never inside it.

**Two-factor authentication** needs no setup here: every script calls
`v6run.run()` under the hood, which already tries to log in without a code
first and only prompts interactively if the server says your account needs one
— press Enter with no input if your account doesn't have 2FA enabled.

## Encryption: reuse the node's key, don't generate a new one

If your collaboration requires end-to-end encryption, point `private_key_path`
(in `scripts/config.yaml`) at **the same private key file your vantage6
node's own config already uses** (that's a *different* YAML file, the node's
own `config.yaml`, under `encryption.private_key`) — not a new one. vantage6
encryption keys are per-**organization**, shared by the node and every user
client in that organization. Generating a *different* key here would
overwrite your organization's registered public key and break your node's own
ability to decrypt tasks until its config is updated to match.

`v6run.run()` already guards against this automatically (the same check
`v6run run` uses): before ever uploading anything, it compares
`private_key_path` against what the server has registered for your
organization, and refuses to proceed — rather than silently overwriting it —
if they don't match, or if the organization has no key registered at all. If
you see that error, stop and ask your node admin for the organization's
existing key; don't retry with a new one.

## Running a script

```bash
uv run python scripts/run_logistic_regression.py
```

Each script's top-of-file constants are the whole study: which released
`version` of the image to run, which organizations to include, and the
algorithm's own parameters (predictor columns, outcome column, etc.) — plus
whatever `scripts/config.yaml` supplies for the connection. Edit those, then
just run the file — no separate study file, no separate command. A script
prints exactly what `v6run validate`/`v6run run` would for the same study, and
writes its results to the `OUTPUT` directory named at the bottom of the file.

Each script only shows the parameters you're most likely to change; every other
optional parameter (filters, privacy floors, convergence settings, ...) is named
in a comment pointing at that algorithm's own `algorithms/<name>/README.md` —
the single source of truth for what every parameter does, so it's linked here
rather than duplicated.

## `scripts/_shared.py` and `scripts/_config_loader.py`

Hold the logic genuinely identical across every script in this folder: `_shared.py`
validates, runs, and reports the outcome (mirroring `v6run`'s own CLI output);
`_config_loader.py` reads `config.yaml` and builds the `ServerProfile` every
script connects with. Neither is meant to be run directly, hence the leading
underscore.

## What results contain

Every algorithm in this repo releases aggregates by design, with one documented
exception (`cox_regression` shares each node's exact unique event times and
their frequencies) — see the root README's **Security** section, "What results
contain", and each algorithm's own README "Privacy" section. Treat a results
folder as project data regardless.
