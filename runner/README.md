# v6run

The researcher-facing CLI and Python API for running studies against this repo's
algorithms (AGENTS.md §9.4). **See the repo's top-level [`README.md`](../README.md)
for the full guide** — install, `v6run init`, writing and running a study, security
(passwords/keys/2FA), versions and reproducibility, node-admin setup, and
troubleshooting. This file only covers what's specific to developing *this package*
(the env-var override table CI and the dev network depend on, the Python API, and
known first-version gaps) — it isn't a second copy of that guide.

Inside this repo's own workspace, `v6run` is already installed editable via
`uv sync` (or `make setup`).

## Python API

```python
from v6run import run, validate

result = validate("study.yaml")
if result.ok:
    run_result = run("study.yaml", out_dir="results/")
    print(run_result.envelope["status"])
```

`validate()`/`run()` also accept a study as an already-loaded `dict` (same shape as
the YAML file, same `extra="forbid"` guarantee against a stray credential key) --
no file needed at all:

```python
from v6run import run, validate

study = {
    "profile": "myproject",
    "algorithm": "logistic_regression",
    "version": "0.2.1",
    "params": {"predictor_cols": ["age", "bmi"], "outcome_col": "vital_status"},
    "output": "results/logreg",
}

result = validate(study)
if result.ok:
    run_result = run(study, out_dir="results/logreg")
```

This is what `scripts/*.py` (top-level `scripts/` folder, one file per algorithm --
see its own README) uses: the study lives as plain Python constants in the script
itself, instead of a separate YAML file.

Calling `run()` more than once in one process (e.g. a notebook) for a *different*
profile/organization each time is fine, with one caveat: `vantage6.common.encryption.
RSACryptor` is a process-wide singleton upstream that silently ignores constructor
args after the first call (AGENTS.md §7.5-adjacent finding, worked around in
`v6run.runstudy._fresh_cryptor`) — the runner already resets it before every use, so
this is only worth knowing if you construct an `RSACryptor` directly elsewhere.

## Env var overrides (profile file alternative)

Every profile field can be set or overridden with an environment variable
`V6RUN_<PROFILE>_*` (uppercased profile name) — this always takes priority over the
profile file `v6run init` writes, so CI, the `dev` profile and automated runs don't
need a profile file at all:

| Variable | `dev` default | Notes |
|---|---|---|
| `V6RUN_<NAME>_SERVER_URL` | `http://localhost` | |
| `V6RUN_<NAME>_PORT` | `7601` | |
| `V6RUN_<NAME>_API_PATH` | `/api` | |
| `V6RUN_<NAME>_USERNAME` | `dev_admin` | |
| `V6RUN_<NAME>_PASSWORD` | (dev network's fake password) | Overrides keychain/prompt; the way to automate a non-interactive run. |
| `V6RUN_<NAME>_DATABASE_LABEL` | `default` | Must match what every node in the collaboration registered its dataset under. |
| `V6RUN_<NAME>_PRIVATE_KEY_PATH` | unset (unencrypted) | See the root README's **Security** section. |
| `V6RUN_<NAME>_COLLABORATION` / `V6RUN_<NAME>_INITIATING_ORG` | `mdw-dev` / `alpha` | A study file may also override either of these directly. |

A profile other than `dev` has no built-in defaults either way — every required
value must come from the profile file or an explicit env var, so connecting to
anything real is always a visible, explicit step.

## Known gaps (first version)

- **No plotting.** `summary.md` is text only: status, participation table, errors,
  warnings, a pointer to `result.json`. No coefficient tables, forest plots, KM
  curves, or ROC/calibration charts yet. AGENTS.md expects these eventually to live
  in the runner, never in an algorithm image — this is a deliberate gap in this
  first version, not a design decision to skip them permanently.
- **`v6run new`'s `version:`** is still pre-filled from the installed algorithm
  package's own version, not `images.lock` — these usually agree, but
  `images.lock` is the authoritative source once a release exists; worth
  switching this over too.
