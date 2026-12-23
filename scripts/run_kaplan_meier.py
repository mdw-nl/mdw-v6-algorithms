"""Run kaplan_meier as a plain Python script, instead of `v6run run` plus a
study.yaml file.

Edit the constants below, then just run this file:
    uv run python scripts/run_kaplan_meier.py

Every parameter's exact meaning and every option this file doesn't show lives in
algorithms/kaplan_meier/README.md -- this file only covers the common case.
Connection details (server, collaboration, credentials) come from
scripts/config.yaml, not `v6run init` -- copy it from config.example.yaml first; see
scripts/README.md for the one-time setup.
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

TIME_RESOLUTION = 30  # bin width for the curve's time steps, in TIME_COL's own units

OUTPUT = "results/kaplan_meier"

STUDY = {
    "profile": "scripts-config",  # cosmetic only -- connection comes from config.yaml
    "algorithm": "kaplan_meier",
    "version": VERSION,
    "organizations": ORGANIZATIONS,
    "params": {
        "time_col": TIME_COL,
        "event_col": EVENT_COL,
        "event_representation": EVENT_REPRESENTATION,
        "time_resolution": TIME_RESOLUTION,
        # Other optional params (filters, min_organizations, min_rows, min_events,
        # risk_set_min_change, max_held_event_fraction, timeout_s): see
        # algorithms/kaplan_meier/README.md.
    },
    "output": OUTPUT,
}

if __name__ == "__main__":
    sys.exit(run_and_report(STUDY, server_profile=build_server_profile()))
