#!/usr/bin/env python3
"""Release tooling: build/push the images a release actually changed, carry forward
everything else, and (re)write `runner/v6run/images.lock` (AGENTS.md §11.1,
HANDOFF.md "current phase" work item 4).

Only ever invoked by `release.yml` (via `make release`), never by a developer --
semver tags are immutable, so this never pushes over one that already exists
(`remote_tag_exists`); it adopts its existing digest instead, which also makes a
release resumable after a partial failure (see `build_and_push`'s docstring).

Deliberately stdlib-only (no third-party imports): this has to run before anything
in the workspace is necessarily installed, and its own logic (reading a few
`pyproject.toml` files, shelling out to `docker`/`git`) doesn't need more than that.

Subcommands:
  plan           -- print the JSON list of algorithm names this release needs to
                     build+push (cheap, no docker needed -- used to build the
                     smoke-test matrix before anything expensive happens).
  algorithms     -- print the JSON list of every algorithm name, release plan or
                     not. Used when `plan` is empty (a runner-only release, e.g.
                     a release with no algorithm version bump): the smoke matrix
                     still has to cover every example study, not none, or it's an
                     empty matrix, which GitHub Actions itself refuses to run.
  build          -- do the real work: build, push, and write the new lock file.
  sync-versions  -- after `build` writes the new images.lock, bring every other
                     place that names a version back in sync with it:
                     scripts/run_*.py's VERSION, examples/studies/*.yaml's
                     version:, and (final releases only) README.md's first
                     install command's tag.
  verify-public  -- confirm a list of images can be pulled with no registry
                     credentials at all (AGENTS.md §11.1: images must be public).
"""

import argparse
import json
import re
import subprocess
import sys
import time
import tomllib
from pathlib import Path

PUSH_RETRY_ATTEMPTS = 3
PUSH_RETRY_DELAY_S = 10

REPO_ROOT = Path(__file__).resolve().parent.parent
ALGORITHMS_DIR = REPO_ROOT / "algorithms"
V6CORE_PYPROJECT = REPO_ROOT / "packages" / "v6core" / "pyproject.toml"
VERSIONS_TOML = REPO_ROOT / "versions.toml"
DEFAULT_LOCK_PATH = REPO_ROOT / "runner" / "v6run" / "images.lock"
SCRIPTS_DIR = REPO_ROOT / "scripts"
EXAMPLES_STUDIES_DIR = REPO_ROOT / "examples" / "studies"
README_PATH = REPO_ROOT / "README.md"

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


def resolve_existing_digest(ref: str) -> str:
    """The digest an already-published `ref` resolves to, read from the registry."""
    result = subprocess.run(
        ["docker", "buildx", "imagetools", "inspect", ref, "--format", "{{json .Manifest}}"],
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(result.stdout)["digest"]


def _push_with_retries(ref: str) -> str:
    """`docker push`, retrying a few times: a real release run hit `error from
    registry: denied` on one image after several of its layers had already
    uploaded successfully (others in the same run pushed fine) -- consistent with
    a transient registry-side issue (e.g. throttling across several pushes in a
    row), not a permanent one, so a short retry is worth it before giving up."""
    last_output = ""
    for attempt in range(1, PUSH_RETRY_ATTEMPTS + 1):
        push = subprocess.run(["docker", "push", ref], capture_output=True, text=True)
        if push.returncode == 0:
            return parse_pushed_digest(push.stdout)
        last_output = f"{push.stdout}\n{push.stderr}"
        if attempt < PUSH_RETRY_ATTEMPTS:
            print(
                f"'docker push {ref}' failed (attempt {attempt}/{PUSH_RETRY_ATTEMPTS}), "
                f"retrying in {PUSH_RETRY_DELAY_S}s:\n{last_output}"
            )
            time.sleep(PUSH_RETRY_DELAY_S)
    # Not check=True on the subprocess.run calls above: that raises
    # CalledProcessError, whose default traceback shows only the command and exit
    # code, not stdout/stderr -- exactly the output that would show *why* it
    # failed (confirmed: a real release.yml run hit this blind spot directly,
    # losing the actual registry error behind a bare "returned non-zero exit
    # status 1"). Raise with both streams included instead.
    raise RuntimeError(f"'docker push {ref}' failed after {PUSH_RETRY_ATTEMPTS} attempts:\n{last_output}")


def build_and_push(name: str, version: str, repository: str, commit: str) -> str:
    """Builds `algorithms/<name>` with the OCI labels baked in, and pushes it to
    `<repository>/<name>:<version>` -- unless that exact tag is already published,
    in which case it's adopted (its existing digest is read, nothing is rebuilt or
    pushed) rather than refused outright.

    This is deliberately adopt-if-present, not a hard refusal: semver tags are
    immutable (AGENTS.md §11), so this never pushes over an existing tag either
    way -- but a hard refusal here would make a release unrecoverable after a
    *partial* failure (confirmed live: one release run pushed four of six images
    successfully, crashed on a fifth, and -- because the crash happened before
    `images.lock` could be written -- a retry would otherwise try to rebuild all
    six from scratch and immediately refuse on the four that, as of the retry,
    already exist). Adopting lets a retry pick up exactly where the previous
    attempt left off.
    """
    ref = f"{repository}/{name}:{version}"
    if remote_tag_exists(ref):
        print(
            f"'{ref}' already exists on the registry -- not rebuilding or pushing, "
            "reusing its existing digest. If this version was meant to contain "
            "different code, bump the version and release again; this never "
            "overwrites an existing tag."
        )
        return resolve_existing_digest(ref)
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
    return _push_with_retries(ref)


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


_SCRIPT_VERSION_RE = re.compile(r'^VERSION = "[^"]+"', re.MULTILINE)
_STUDY_ALGORITHM_RE = re.compile(r"^algorithm:\s*(\S+)", re.MULTILINE)
_STUDY_VERSION_RE = re.compile(r"^version:\s*\S+", re.MULTILINE)
# Only the first install command (a real, pinned tag) -- the other two mentions
# of this URL in README.md use a literal "<new-version>"/"<old-version>"
# placeholder, not a version, and must never be touched.
_README_INSTALL_RE = re.compile(
    r'(uv tool install "git\+https://github\.com/mdw-nl/mdw-v6-algorithms@)'
    r"v\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?"
    r'(#subdirectory=runner")'
)


def _is_prerelease(repo_tag: str) -> bool:
    """A semver pre-release suffix (-test, -rc.1, ...) lives before any '+' build
    metadata component -- the same split release.yml's bash does for its own
    GitHub-release --prerelease flag, so there's one definition of "final
    release", not two that could drift apart."""
    return "-" in repo_tag.split("+", 1)[0]


def sync_script_versions(lock: dict) -> list[Path]:
    """Rewrite every `scripts/run_<name>.py`'s `VERSION` to match `lock` -- so a
    script on `main` always targets an image that's actually been released, never
    one still mid-bump in an algorithm's own `pyproject.toml` (a developer bumping
    that ahead of a release must never have to also hand-edit scripts/). Returns
    the files actually changed."""
    changed = []
    for script_path in sorted(SCRIPTS_DIR.glob("run_*.py")):
        algorithm = script_path.stem.removeprefix("run_")
        entry = lock["images"].get(algorithm)
        if entry is None:
            continue
        text = script_path.read_text()
        new_text = _SCRIPT_VERSION_RE.sub(f'VERSION = "{entry["version"]}"', text, count=1)
        if new_text != text:
            script_path.write_text(new_text)
            changed.append(script_path)
    return changed


def sync_example_study_versions(lock: dict) -> list[Path]:
    """Rewrite every `examples/studies/*.yaml`'s `version:` to match `lock`, keyed
    by that file's own `algorithm:` field, not its filename --
    `logistic_regression_admm.yaml` is `algorithm: logistic_regression`, a
    parameter variant of the same image, not a separate one. Never touches a
    study's own `image:` dev-registry override."""
    changed = []
    for study_path in sorted(EXAMPLES_STUDIES_DIR.glob("*.yaml")):
        text = study_path.read_text()
        match = _STUDY_ALGORITHM_RE.search(text)
        if match is None:
            continue
        entry = lock["images"].get(match.group(1))
        if entry is None:
            continue
        new_text = _STUDY_VERSION_RE.sub(f"version: {entry['version']}", text, count=1)
        if new_text != text:
            study_path.write_text(new_text)
            changed.append(study_path)
    return changed


def sync_readme_install_version(lock: dict) -> list[Path]:
    """Rewrite README.md's first install command's tag to `lock['repo_tag']` --
    but only for a final release. A pre-release (`-test`, `-rc.1`, ...) is a
    throwaway/verification build, never what a researcher should be told to
    install, so it's left alone."""
    if not lock.get("repo_tag") or _is_prerelease(lock["repo_tag"]):
        return []
    text = README_PATH.read_text()
    new_text, count = _README_INSTALL_RE.subn(rf"\g<1>{lock['repo_tag']}\g<2>", text, count=1)
    if count and new_text != text:
        README_PATH.write_text(new_text)
        return [README_PATH]
    return []


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    plan_parser = sub.add_parser(
        "plan", help="Print the JSON list of algorithms this release needs to build."
    )
    plan_parser.add_argument("--previous-lock", default=str(DEFAULT_LOCK_PATH))

    sub.add_parser("algorithms", help="Print the JSON list of every algorithm name.")

    build_parser = sub.add_parser("build", help="Build, push, and write the new images.lock.")
    build_parser.add_argument("--repository", required=True, help="e.g. ghcr.io/mdw-nl/mdw-v6-algorithms")
    build_parser.add_argument("--repo-tag", required=True, help="e.g. v1.0.0")
    build_parser.add_argument("--previous-lock", default=str(DEFAULT_LOCK_PATH))
    build_parser.add_argument("--output", default=str(DEFAULT_LOCK_PATH))
    build_parser.add_argument("--commit", default=None, help="Defaults to `git rev-parse HEAD`.")

    sync_parser = sub.add_parser(
        "sync-versions",
        help=(
            "Sync scripts/run_*.py, examples/studies/*.yaml, and (final releases "
            "only) README.md's install command, from images.lock."
        ),
    )
    sync_parser.add_argument("--lock", default=str(DEFAULT_LOCK_PATH))

    verify_parser = sub.add_parser("verify-public", help="Confirm images can be pulled with no credentials.")
    verify_parser.add_argument("--lock", default=str(DEFAULT_LOCK_PATH))
    verify_parser.add_argument("--repository", required=True)
    verify_parser.add_argument("--images", required=True, help="JSON array of algorithm names to check")

    args = parser.parse_args(argv)

    if args.command == "plan":
        previous = load_lock(Path(args.previous_lock))
        print(json.dumps(plan(previous)))
        return 0

    if args.command == "algorithms":
        print(json.dumps(algorithm_names()))
        return 0

    if args.command == "build":
        previous = load_lock(Path(args.previous_lock))
        commit = args.commit or _git_head()
        new_lock = build_lock(args.repository, previous, commit, args.repo_tag)
        Path(args.output).write_text(json.dumps(new_lock, indent=2, sort_keys=True) + "\n")
        print(f"Wrote {args.output}")
        return 0

    if args.command == "sync-versions":
        lock = load_lock(Path(args.lock))
        changed = [
            *sync_script_versions(lock),
            *sync_example_study_versions(lock),
            *sync_readme_install_version(lock),
        ]
        for path in changed:
            print(f"Updated {path.relative_to(REPO_ROOT)}")
        if not changed:
            print("Nothing to sync -- scripts/examples/README already match images.lock.")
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
