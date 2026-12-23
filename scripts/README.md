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
collaboration, credentials, encryption key) come from a `config.py` you fill in
right here instead — deliberately separate from the CLI's profile/keychain
system, the same pattern as `ideal4omop-poc`'s `real-network/` folder. If you'd
rather reuse a profile `v6run init` already wrote, use `v6run run` directly
instead of this folder.

## Before you can run anything

### 1. Clone this repo

Unlike the CLI (`uv tool install "git+https://..."`, no clone needed), these
scripts are files you run directly — `git clone` the repo and run them from
inside it. Every `scripts/run_*.py` also depends on its sibling
`scripts/_shared.py` and `scripts/config.py`, which only resolve when all three
live in the same checkout.

### 2. Install

Everything in the root README's **Install** section (`uv`, and `v6run` installed
from this repo) — `v6run` itself is still a dependency (it's what actually talks
to the server), just not its CLI/profile setup.

### 3. Create `config.py` from the template

```bash
cp scripts/config.example.py scripts/config.py
```

Edit `scripts/config.py` and fill in the non-secret values:

```python
SERVER_URL = "https://vantage6.example.org"
COLLABORATION_NAME = "my-collaboration"
INITIATING_ORG = "my-org"  # the org whose node creates each task
PRIVATE_KEY_PATH = "/home/you/.local/share/vantage6/node/privkey_MYORG.pem"
DATABASE_LABEL = "default"  # must match what your node registered
```

`PRIVATE_KEY_PATH` must point at your organization's *existing* node private
key — see **Encryption** below for why. Leave it `None` if your collaboration
doesn't enforce encryption.

**`USERNAME`/`PASSWORD` do NOT go in this file** — see **Credentials** below;
this is not optional.

`scripts/config.py` is in `.gitignore` — git will never see it, so there is no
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

`USERNAME`/`PASSWORD` are read from environment variables (`config.py`'s
`_require_env`), never written as literals in `config.py` itself. `config.py`
lives inside the project directory, which an editor, IDE extension or
coding-agent file watcher can surface the plaintext of the moment it's saved,
independent of any file permission — the only reliable fix is to keep secrets
out of every file in the project directory, full stop. Set them from a file
*outside* this checkout entirely (above), never inside it.

**Two-factor authentication** needs no setup here: every script calls
`v6run.run()` under the hood, which already tries to log in without a code
first and only prompts interactively if the server says your account needs one
— press Enter with no input if your account doesn't have 2FA enabled.

## Encryption: reuse the node's key, don't generate a new one

If your collaboration requires end-to-end encryption, point `PRIVATE_KEY_PATH`
at **the same private key file your node's own `config.yaml` already uses**
(under `encryption.private_key`) — not a new one. vantage6 encryption keys are
per-**organization**, shared by the node and every user client in that
organization. Generating a *different* key here would overwrite your
organization's registered public key and break your node's own ability to
decrypt tasks until its config is updated to match.

`v6run.run()` already guards against this automatically (the same check
`v6run run` uses): before ever uploading anything, it compares `PRIVATE_KEY_PATH`
against what the server has registered for your organization, and refuses to
proceed — rather than silently overwriting it — if they don't match, or if the
organization has no key registered at all. If you see that error, stop and ask
your node admin for the organization's existing key; don't retry with a new one.

## Running a script

```bash
uv run python scripts/run_logistic_regression.py
```

Each script's top-of-file constants are the whole study: which released
`version` of the image to run, which organizations to include, and the
algorithm's own parameters (predictor columns, outcome column, etc.) — plus
whatever `scripts/config.py` supplies for the connection. Edit those, then just
run the file — no YAML, no separate command. A script prints exactly what
`v6run validate`/`v6run run` would for the same study, and writes its results to
the `OUTPUT` directory named at the bottom of the file.

Each script only shows the parameters you're most likely to change; every other
optional parameter (filters, privacy floors, convergence settings, ...) is named
in a comment pointing at that algorithm's own `algorithms/<name>/README.md` —
the single source of truth for what every parameter does, so it's linked here
rather than duplicated.

## `scripts/_shared.py`

Holds the one piece of logic genuinely identical across every script in this
folder (validate, run, report the outcome — mirroring `v6run`'s own CLI output).
It is not meant to be run directly, hence the leading underscore.

## What results contain

Every algorithm in this repo releases aggregates by design, with one documented
exception (`cox_regression` shares each node's exact unique event times and
their frequencies) — see the root README's **Security** section, "What results
contain", and each algorithm's own README "Privacy" section. Treat a results
folder as project data regardless.
