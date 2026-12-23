"""Run descriptive_statistics as a plain Python script, instead of `v6run run` plus
a study.yaml file.

Edit the constants below, then just run this file:
    uv run python scripts/run_descriptive_statistics.py

Every parameter's exact meaning and every option this file doesn't show lives in
algorithms/descriptive_statistics/README.md -- this file only covers the common
case. Connection details (server, collaboration, credentials) come from
scripts/config.yaml, not `v6run init` -- copy it from config.example.yaml first; see
scripts/README.md for the one-time setup.
"""

import sys

from _config_loader import build_server_profile
from _shared import run_and_report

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
    "profile": "scripts-config",  # cosmetic only -- connection comes from config.yaml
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
    sys.exit(run_and_report(STUDY, server_profile=build_server_profile()))
