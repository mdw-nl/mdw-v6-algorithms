"""Run logistic_regression as a plain Python script, instead of `v6run run` plus a
study.yaml file.

Edit the constants below, then just run this file:
    uv run python scripts/run_logistic_regression.py

Every parameter's exact meaning and every option this file doesn't show lives in
algorithms/logistic_regression/README.md -- this file only covers the common
case. Connection details (server, collaboration, credentials) come from
scripts/config.yaml, not `v6run init` -- copy it from config.example.yaml first; see
scripts/README.md for the one-time setup.
"""

import sys

from _config_loader import build_server_profile
from _shared import run_and_report

VERSION = "0.2.1"  # a released version of this image -- see runner/v6run/images.lock
ORGANIZATIONS = None  # None = every organization in the collaboration; or e.g. ["alpha", "beta"]

PREDICTOR_COLS = ["age", "bmi"]  # numeric covariate columns
OUTCOME_COL = "vital_status"  # binary (0/1), or derived via OUTCOME_REPRESENTATION below
OUTCOME_REPRESENTATION = None
# e.g. {"mode": "equals", "positive_value": "dead"} to derive 0/1 from a non-binary
# column; see the README for every mode ("presence", "equals", "isin").

# 0 (default) fits by IRLS, with the usual standard errors/p-values/CIs. Above 0
# fits by ADMM (L1-penalized) instead -- see the README for what that changes
# about the output, and ADMM_MAX_ITERATIONS below (only used when this is > 0).
L1_PENALTY = 0.0
ADMM_MAX_ITERATIONS = 1000

OUTPUT = "results/logistic_regression"

STUDY = {
    "profile": "scripts-config",  # cosmetic only -- connection comes from config.yaml
    "algorithm": "logistic_regression",
    "version": VERSION,
    "organizations": ORGANIZATIONS,
    "params": {
        "predictor_cols": PREDICTOR_COLS,
        "outcome_col": OUTCOME_COL,
        "outcome_representation": OUTCOME_REPRESENTATION,
        "l1_penalty": L1_PENALTY,
        "admm_max_iterations": ADMM_MAX_ITERATIONS,
        # Other optional params (filters, min_organizations, min_rows, min_events,
        # min_events_per_parameter, admm_rho, admm_relaxation, admm_abs_tol,
        # admm_rel_tol, max_iterations, tolerance, on_node_failure, timeout_s):
        # see algorithms/logistic_regression/README.md.
    },
    "output": OUTPUT,
}

if __name__ == "__main__":
    sys.exit(run_and_report(STUDY, server_profile=build_server_profile()))
