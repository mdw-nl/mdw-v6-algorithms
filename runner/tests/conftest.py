from pathlib import Path

import pytest
import yaml

from v6run.images_lock import load_images_lock


def current_descriptive_statistics_version() -> str:
    """The version `images.lock` (this repo's own, bundled) currently resolves
    `descriptive_statistics` to -- read live instead of hard-coded, because
    `release.yml` rewrites `images.lock` after CI has already run with the old
    one, so a hard-coded version here goes stale at the release commit itself
    (HANDOFF.md: "fix the runner test fixture, or main goes red at the release
    commit"). Always present in this repo's checkout: `images.lock` has been
    committed since the v0.0.1-test release.
    """
    lock = load_images_lock()
    assert lock is not None, "runner/v6run/images.lock is missing from this checkout"
    return lock.images["descriptive_statistics"]["version"]


@pytest.fixture
def study_dict() -> dict:
    return {
        "profile": "dev",
        "collaboration": "demo",
        "initiating_org": "alpha",
        "algorithm": "descriptive_statistics",
        "version": current_descriptive_statistics_version(),
        "organizations": ["alpha", "beta"],
        "params": {"statistics": {"age": {"stats": ["mean"]}}},
        "output": "results/descriptive_statistics",
    }


@pytest.fixture
def study_file(tmp_path: Path, study_dict: dict) -> Path:
    path = tmp_path / "study.yaml"
    path.write_text(yaml.safe_dump(study_dict))
    return path
