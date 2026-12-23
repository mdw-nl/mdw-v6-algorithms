"""Run poisson_regression as a plain Python script, instead of `v6run run` plus a
study.yaml file.

Edit the constants below, then just run this file:
    uv run python scripts/run_poisson_regression.py

Every parameter's exact meaning and every option this file doesn't show lives in
algorithms/poisson_regression/README.md -- this file only covers the common case.
This script uses the SAME profile `v6run init` already wrote; see the repo
README's "Running from Python" and "Security" sections for what that means and
why nothing secret belongs in this file.
"""

import sys

from _shared import run_and_report

PROFILE = "dev"  # name written by `v6run init`; "dev" = the local dev network
VERSION = "0.1.2"  # a released version of this image -- see runner/v6run/images.lock
ORGANIZATIONS = None  # None = every organization in the collaboration; or e.g. ["alpha", "beta"]

PREDICTOR_COLS = ["age"]  # numeric covariate columns
OUTCOME_COL = "num_visits"  # non-negative, (effectively) integer-valued count outcome
EXPOSURE_COL = None
# e.g. "person_years" -- a strictly-positive numeric offset column, turning the
# model from predicting raw counts into predicting a rate. Omit (None) to model
# raw counts.

OUTPUT = "results/poisson_regression"

STUDY = {
    "profile": PROFILE,
    "algorithm": "poisson_regression",
    "version": VERSION,
    "organizations": ORGANIZATIONS,
    "params": {
        "predictor_cols": PREDICTOR_COLS,
        "outcome_col": OUTCOME_COL,
        "exposure_col": EXPOSURE_COL,
        # Other optional params (filters, min_organizations, min_rows,
        # min_rows_per_parameter, max_iterations, tolerance, on_node_failure,
        # timeout_s): see algorithms/poisson_regression/README.md.
    },
    "output": OUTPUT,
}

if __name__ == "__main__":
    sys.exit(run_and_report(STUDY))
