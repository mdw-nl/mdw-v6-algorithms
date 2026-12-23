"""Run linear_regression as a plain Python script, instead of `v6run run` plus a
study.yaml file.

Edit the constants below, then just run this file:
    uv run python scripts/run_linear_regression.py

Every parameter's exact meaning and every option this file doesn't show lives in
algorithms/linear_regression/README.md -- this file only covers the common case.
Connection details (server, collaboration, credentials) come from
scripts/config.yaml, not `v6run init` -- copy it from config.example.yaml first; see
scripts/README.md for the one-time setup.
"""

import sys

from _config_loader import build_server_profile
from _shared import run_and_report

VERSION = "0.1.1"  # a released version of this image -- see runner/v6run/images.lock
ORGANIZATIONS = None  # None = every organization in the collaboration; or e.g. ["alpha", "beta"]

PREDICTOR_COLS = ["age", "bmi"]  # numeric covariate columns
OUTCOME_COL = "time_to_event"  # numeric, continuous outcome column

OUTPUT = "results/linear_regression"

STUDY = {
    "profile": "scripts-config",  # cosmetic only -- connection comes from config.yaml
    "algorithm": "linear_regression",
    "version": VERSION,
    "organizations": ORGANIZATIONS,
    "params": {
        "predictor_cols": PREDICTOR_COLS,
        "outcome_col": OUTCOME_COL,
        # Other optional params (filters, min_organizations, min_rows,
        # min_rows_per_parameter, timeout_s): see
        # algorithms/linear_regression/README.md.
    },
    "output": OUTPUT,
}

if __name__ == "__main__":
    sys.exit(run_and_report(STUDY, server_profile=build_server_profile()))
