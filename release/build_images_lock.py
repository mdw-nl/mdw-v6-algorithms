#!/usr/bin/env python3
"""Release tooling: build/push the images a release actually changed, carry forward
everything else, and (re)write `runner/v6run/images.lock` (AGENTS.md §11.1,
HANDOFF.md "current phase" work item 4).

Only ever invoked by `release.yml` (via `make release`), never by a developer --
semver tags are immutable, so pushing one from a laptop is exactly the mistake this
script's `remote_tag_exists` check exists to catch before it can happen.

Deliberately stdlib-only (no third-party imports): this has to run before anything
in the workspace is necessarily installed, and its own logic (reading a few
`pyproject.toml` files, shelling out to `docker`/`git`) doesn't need more than that.

Subcommands:
  plan           -- print the JSON list of algorithm names this release needs to
                     build+push (cheap, no docker needed -- used to build the
                     smoke-test matrix before anything expensive happens).
  build          -- do the real work: build, push, and write the new lock file.
  verify-public  -- confirm a list of images can be pulled with no registry
                     credentials at all (AGENTS.md §11.1: images must be public).
"""

import argparse
import json
import re
import subprocess
import sys
import tomllib
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
ALGORITHMS_DIR = REPO_ROOT / "algorithms"
V6CORE_PYPROJECT = REPO_ROOT / "packages" / "v6core" / "pyproject.toml"
VERSIONS_TOML = REPO_ROOT / "versions.toml"
DEFAULT_LOCK_PATH = REPO_ROOT / "runner" / "v6run" / "images.lock"

LOCK_FORMAT = 1


def _read_toml(path: Path) -> dict:
    with path.open("rb") as f:
        return tomllib.load(f)


def algorithm_names() -> list[str]:
    """Every `algorithms/<name>` directory with its own `pyproject.toml` -- sorted,
    so plan()/build_lock()'s output order never depends on filesystem iteration
    order."""
    return sorted(p.name for p in ALGORITHMS_DIR.iterdir() if p.is_dir() and (p / "pyproject.toml").exists())


def algorithm_version(name: str) -> str:
    return _read_toml(ALGORITHMS_DIR / name / "pyproject.toml")["project"]["version"]


def v6core_version() -> str:
    return _read_toml(V6CORE_PYPROJECT)["project"]["version"]


def vantage6_version() -> str:
    return _read_toml(VERSIONS_TOML)["vantage6"]["version"]


def load_lock(path: Path) -> dict:
    """`{"format": 1, "images": {}}` if `path` doesn't exist yet -- the very first
    release has nothing to carry forward, not an error."""
    if not path.exists():
        return {"format": LOCK_FORMAT, "images": {}}
    data = json.loads(path.read_text())
    if data.get("format") != LOCK_FORMAT:
        raise ValueError(f"{path} has an unsupported images.lock 'format': {data.get('format')!r}")
    return data


def plan(previous_lock: dict) -> list[str]:
    """Algorithm names whose `pyproject.toml` version isn't already the one
    recorded in `previous_lock` -- these are the only ones this release needs to
    build, smoke-test and push. Every other algorithm's existing lock entry is
    carried forward unchanged (same version, same digest, no rebuild)."""
    previous_images = previous_lock.get("images", {})
    needs_release = []
    for name in algorithm_names():
        current_version = algorithm_version(name)
        existing = previous_images.get(name)
        if existing is None or existing.get("version") != current_version:
            needs_release.append(name)
    return needs_release


_DIGEST_RE = re.compile(r"digest:\s*(sha256:[0-9a-f]{64})")


def parse_pushed_digest(push_output: str) -> str:
    """Extract the digest `docker push` prints, e.g. the last line
    'dev: digest: sha256:<64 hex> size: 856' -- confirmed against this session's own
    real `docker push` output against the dev registry, not guessed. Raises
    `ValueError` if none is found: a silently-missing digest would write a broken
    images.lock entry rather than failing loudly."""
    match = _DIGEST_RE.search(push_output)
    if not match:
        raise ValueError(f"Could not find a digest in `docker push` output:\n{push_output}")
    return match.group(1)


def remote_tag_exists(ref: str) -> bool:
    """True if `ref` (a full `repo/name:tag` or `repo/name@sha256:...` reference)
    resolves on the registry -- works for any registry `docker` is logged into (or
    none, for an anonymous/public check), not just GHCR, so this is exercised
    locally against the dev registry (`localhost:5151`) during development.

    `docker buildx imagetools inspect`, not `docker manifest inspect`: confirmed
    live against the dev registry (`localhost:5151`, insecure/HTTP) that
    `manifest inspect` reports "no such manifest" for a tag that demonstrably
    exists (200 and listed via the registry's own `/v2/.../tags/list` API) --
    it doesn't honor the daemon's `insecure-registries` config the way `docker
    push`/`pull`/`build` and `buildx imagetools inspect` all do. Using the
    wrong one here would silently defeat the whole immutability check this
    function exists for.
    """
    result = subprocess.run(
        ["docker", "buildx", "imagetools", "inspect", ref], capture_output=True, text=True
    )
    return result.returncode == 0


def build_and_push(name: str, version: str, repository: str, commit: str) -> str:
    """Builds `algorithms/<name>` with the OCI labels baked in, pushes it to
    `<repository>/<name>:<version>`, and returns the pushed digest.

    Refuses to proceed if that exact tag is already published remotely (semver tags
    are immutable, AGENTS.md §11) -- proceeding would silently overwrite a release.
    """
    ref = f"{repository}/{name}:{version}"
    if remote_tag_exists(ref):
        raise RuntimeError(
            f"'{ref}' already exists on the registry -- refusing to overwrite an immutable "
            "release tag. If this version was never meant to be released, bump it again."
        )
    subprocess.run(
        [
            "docker",
            "build",
            "-f",
            str(ALGORITHMS_DIR / name / "Dockerfile"),
            "-t",
            ref,
            "--build-arg",
            f"SOURCE_COMMIT={commit}",
            "--build-arg",
            f"IMAGE_VERSION={version}",
            "--build-arg",
            f"V6CORE_VERSION={v6core_version()}",
            "--build-arg",
            f"VANTAGE6_VERSION={vantage6_version()}",
            str(REPO_ROOT),
        ],
        check=True,
    )
    push = subprocess.run(["docker", "push", ref], capture_output=True, text=True)
    # Not check=True: that raises CalledProcessError, whose default traceback shows
    # only the command and exit code, not stdout/stderr -- exactly the output that
    # would have shown *why* the push failed (confirmed: a real release.yml run hit
    # this blind spot directly, losing the actual registry error behind a bare
    # "returned non-zero exit status 1"). Print both before raising instead.
    if push.returncode != 0:
        raise RuntimeError(
            f"'docker push {ref}' failed (exit {push.returncode}):\n{push.stdout}\n{push.stderr}"
        )
    return parse_pushed_digest(push.stdout)


def build_lock(repository: str, previous_lock: dict, commit: str, repo_tag: str) -> dict:
    """The full new lock: every algorithm gets an entry, either carried forward
    unchanged or freshly built+pushed by this release."""
    previous_images = previous_lock.get("images", {})
    to_release = set(plan(previous_lock))
    images = dict(previous_images)
    for name in algorithm_names():
        version = algorithm_version(name)
        if name in to_release:
            digest = build_and_push(name, version, repository, commit)
            images[name] = {"version": version, "digest": digest}
        else:
            # Not in this release's plan -- `images[name]` must already exist (plan()
            # only skips a name when the previous lock already has its current
            # version) and must agree with what's on disk right now. A mismatch here
            # means the previous lock is stale, not something to silently paper over.
            assert name in images, f"'{name}' has no previous images.lock entry and wasn't released."
            assert images[name]["version"] == version, (
                f"'{name}' is not in this release's plan, but its images.lock entry "
                f"({images[name]['version']}) disagrees with its current pyproject.toml "
                f"version ({version}) -- the previous lock is stale."
            )
    return {"format": LOCK_FORMAT, "repo_tag": repo_tag, "commit": commit, "images": images}


def _git_head() -> str:
    return subprocess.run(
        ["git", "rev-parse", "HEAD"], check=True, capture_output=True, text=True
    ).stdout.strip()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    plan_parser = sub.add_parser(
        "plan", help="Print the JSON list of algorithms this release needs to build."
    )
    plan_parser.add_argument("--previous-lock", default=str(DEFAULT_LOCK_PATH))

    build_parser = sub.add_parser("build", help="Build, push, and write the new images.lock.")
    build_parser.add_argument("--repository", required=True, help="e.g. ghcr.io/mdw-nl/mdw-v6-algorithms")
    build_parser.add_argument("--repo-tag", required=True, help="e.g. v1.0.0")
    build_parser.add_argument("--previous-lock", default=str(DEFAULT_LOCK_PATH))
    build_parser.add_argument("--output", default=str(DEFAULT_LOCK_PATH))
    build_parser.add_argument("--commit", default=None, help="Defaults to `git rev-parse HEAD`.")

    verify_parser = sub.add_parser("verify-public", help="Confirm images can be pulled with no credentials.")
    verify_parser.add_argument("--lock", default=str(DEFAULT_LOCK_PATH))
    verify_parser.add_argument("--repository", required=True)
    verify_parser.add_argument("--images", required=True, help="JSON array of algorithm names to check")

    args = parser.parse_args(argv)

    if args.command == "plan":
        previous = load_lock(Path(args.previous_lock))
        print(json.dumps(plan(previous)))
        return 0

    if args.command == "build":
        previous = load_lock(Path(args.previous_lock))
        commit = args.commit or _git_head()
        new_lock = build_lock(args.repository, previous, commit, args.repo_tag)
        Path(args.output).write_text(json.dumps(new_lock, indent=2, sort_keys=True) + "\n")
        print(f"Wrote {args.output}")
        return 0

    if args.command == "verify-public":
        lock = load_lock(Path(args.lock))
        names = json.loads(args.images)
        unreachable = []
        for name in names:
            entry = lock["images"][name]
            ref = f"{args.repository}/{name}@{entry['digest']}"
            if not remote_tag_exists(ref):
                unreachable.append(ref)
        if unreachable:
            print(f"Not pullable anonymously: {unreachable}", file=sys.stderr)
            return 1
        print(f"All {len(names)} image(s) pullable anonymously.")
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())
