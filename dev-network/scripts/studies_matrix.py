#!/usr/bin/env python3
"""Expand a JSON array of algorithm names into one `{"image": ..., "study": ...}`
entry per matching file under `examples/studies/`, for a GitHub Actions matrix that
parallelizes smoke testing per **study**, not per algorithm.

Why: an algorithm with more than one example study (e.g. `logistic_regression`'s
IRLS and ADMM studies) used to serialize them inside one matrix job -- ADMM alone
needs tens-to-hundreds of convergence rounds, each a real vantage6 task round-trip,
making that one job the long pole (measured: ~20m vs ~6m for a single-study image).
Splitting the matrix to one job per study, not per algorithm, lets them run on
separate runners instead.

Stdlib-only, deliberately: this runs in a fast "plan" job (`ci.yml`'s `smoke-plan`,
`release.yml`'s `release-plan`), before the workspace is necessarily installed --
same reasoning as `release/build_images_lock.py`.

Extracts each study's `algorithm:` field with a plain regex, not a YAML parser:
these are our own small, flat example files, not arbitrary input, so a full parser
isn't needed just to read one top-level scalar field.

Usage: studies_matrix.py '["image_a", "image_b"]'
"""

import json
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
STUDIES_DIR = REPO_ROOT / "examples" / "studies"

_ALGORITHM_RE = re.compile(r"^algorithm:\s*(\S+)\s*$", re.MULTILINE)


def studies_for(images: list[str]) -> list[dict]:
    """One `{"image": <name>, "study": "examples/studies/<file>"}` per example
    study whose `algorithm:` field is in `images` -- sorted by filename, so the
    matrix order is stable across runs."""
    wanted = set(images)
    matrix = []
    for path in sorted(STUDIES_DIR.glob("*.yaml")):
        match = _ALGORITHM_RE.search(path.read_text())
        if match is None:
            continue
        algorithm = match.group(1)
        if algorithm in wanted:
            matrix.append({"image": algorithm, "study": f"examples/studies/{path.name}"})
    return matrix


def main() -> int:
    if len(sys.argv) != 2:
        print(f"Usage: {sys.argv[0]} '<json-array-of-image-names>'", file=sys.stderr)
        return 2
    images = json.loads(sys.argv[1])
    print(json.dumps(studies_for(images)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
