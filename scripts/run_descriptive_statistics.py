"""Run descriptive_statistics as a plain Python script, instead of `v6run run` plus
a study.yaml file.

Edit the constants below, then just run this file:
    uv run python scripts/run_descriptive_statistics.py

Every parameter's exact meaning and every option this file doesn't show lives in
algorithms/descriptive_statistics/README.md -- this file only covers the common
case. This script uses the SAME profile `v6run init` already wrote; see the repo
README's "Running from Python" and "Security" sections for what that means and
why nothing secret belongs in this file.
"""

import sys

from _shared import run_and_report

PROFILE = "dev"  # name written by `v6run init`; "dev" = the local dev network
VERSION = "0.2.0"  # a released version of this image -- see runner/v6run/images.lock
ORGANIZATIONS = None  # None = every organization in the collaboration; or e.g. ["alpha", "beta"]

# Per-column statistics to compute: {column: {"stats": [...]}}. Each column's own
# "stats" list picks from "counts", "binned_counts", "minmax", "mean", "std",
# "nrows", "nans", "outliers" -- see the README's "ColumnStatsSpec.stats" section.
STATISTICS = {
    "age": {"stats": ["mean", "std", "minmax", "nrows"]},
    "sex": {"stats": ["counts"]},
}

OUTPUT = "results/descriptive_statistics"

STUDY = {
    "profile": PROFILE,
    "algorithm": "descriptive_statistics",
    "version": VERSION,
    "organizations": ORGANIZATIONS,
    "params": {
        "statistics": STATISTICS,
        # Other optional params (filters, min_organizations, min_rows,
        # min_cell_count, max_categories, timeout_s): see
        # algorithms/descriptive_statistics/README.md.
    },
    "output": OUTPUT,
}

if __name__ == "__main__":
    sys.exit(run_and_report(STUDY))
