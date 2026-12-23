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

## Prerequisites

1. **A clone of this repo.** Unlike the CLI (`uv tool install
   "git+https://..."`, no clone needed), these scripts are files you run
   directly — `git clone` the repo and run them from inside it. `scripts/*.py`
   also each depend on their sibling `scripts/_shared.py`, which only resolves
   when both live in the same checkout.
2. Everything in the root README's **Install** section (`uv`, and `v6run`
   installed from this repo).
3. `v6run init` — **done once, exactly as for the CLI.** These scripts use the
   same profile file and OS-keychain-stored password `v6run init` already set up;
   there is nothing new to configure here. See the root README's **Security**
   section before pointing a script at anything other than the local dev network
   — it covers passwords, your organization's encryption key, and 2FA in full,
   and none of it is repeated here.

## Running a script

```bash
uv run python scripts/run_logistic_regression.py
```

Each script's top-of-file constants are the whole study: which profile to use
(the name you gave `v6run init`), which released `version` of the image to run,
which organizations to include, and the algorithm's own parameters (predictor
columns, outcome column, etc.). Edit those, then just run the file — no YAML, no
separate command. A script prints exactly what `v6run validate`/`v6run run`
would for the same study, and writes its results to the `OUTPUT` directory named
at the bottom of the file.

Each script only shows the parameters you're most likely to change; every other
optional parameter (filters, privacy floors, convergence settings, ...) is named
in a comment pointing at that algorithm's own `algorithms/<name>/README.md` —
the single source of truth for what every parameter does, so it's linked here
rather than duplicated.

## `scripts/_shared.py`

Holds the one piece of logic genuinely identical across every script in this
folder (validate, run, report the outcome — mirroring `v6run`'s own CLI output).
It is not meant to be run directly, hence the leading underscore.

## Credentials and encryption keys

Not handled any differently here. There is no second secret-storage mechanism to
set up for this folder — see the root README's **Security** section, which
applies identically whether you run via `v6run run` or a script here.
