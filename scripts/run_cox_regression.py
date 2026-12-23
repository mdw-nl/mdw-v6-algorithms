"""Run cox_regression as a plain Python script, instead of `v6run run` plus a
study.yaml file.

Edit the constants below, then just run this file:
    uv run python scripts/run_cox_regression.py

Every parameter's exact meaning and every option this file doesn't show lives in
algorithms/cox_regression/README.md -- this file only covers the common case.
Connection details (server, collaboration, credentials) come from
scripts/config.yaml, not `v6run init` -- copy it from config.example.yaml first; see
scripts/README.md for the one-time setup. Also read that algorithm README's
"Privacy" section before using this against a real collaboration: unlike every
other algorithm here, cox_regression shares each node's exact unique event times
and their frequencies (mitigated by min_events/risk_set_min_change, but still a
deliberate, documented exception to "aggregates only").
"""

import sys

from _config_loader import build_server_profile
from _shared import run_and_report

VERSION = "0.1.1"  # a released version of this image -- see runner/v6run/images.lock
ORGANIZATIONS = None  # None = every organization in the collaboration; or e.g. ["alpha", "beta"]

TIME_COL = "time_to_event"  # non-negative numeric time-to-event/censoring duration
EVENT_COL = "event"  # binary (0/1), or derived via EVENT_REPRESENTATION below
EVENT_REPRESENTATION = None
# e.g. {"mode": "presence"} to derive "event occurred" from whether a date column
# is populated; see the README for every mode ("presence", "equals", "isin").
PREDICTOR_COLS = ["age"]  # numeric covariate columns

OUTPUT = "results/cox_regression"

STUDY = {
    "profile": "scripts-config",  # cosmetic only -- connection comes from config.yaml
    "algorithm": "cox_regression",
    "version": VERSION,
    "organizations": ORGANIZATIONS,
    "params": {
        "time_col": TIME_COL,
        "event_col": EVENT_COL,
        "event_representation": EVENT_REPRESENTATION,
        "predictor_cols": PREDICTOR_COLS,
        # Other optional params (filters, min_organizations, min_rows, min_events,
        # min_events_per_parameter, risk_set_min_change, max_held_event_fraction,
        # max_iterations, tolerance, on_node_failure, timeout_s): see
        # algorithms/cox_regression/README.md.
    },
    "output": OUTPUT,
}

if __name__ == "__main__":
    sys.exit(run_and_report(STUDY, server_profile=build_server_profile()))
