"""`v6run` CLI (AGENTS.md §9.4): `v6run init`, `v6run validate study.yaml`,
`v6run run study.yaml --out results/`, `v6run logout <profile>`."""

import argparse
import sys

from v6run.images_lock import load_images_lock
from v6run.init_cmd import run_init, run_logout
from v6run.new_cmd import run_new
from v6run.runstudy import RunnerError, run
from v6run.validate import validate


def _cmd_init(args: argparse.Namespace) -> int:
    return run_init(args.name)


def _cmd_logout(args: argparse.Namespace) -> int:
    return run_logout(args.name)


def _cmd_new(args: argparse.Namespace) -> int:
    return run_new(args.algorithm, args.output, profile=args.profile)


def _cmd_validate(args: argparse.Namespace) -> int:
    result = validate(args.study)
    if result.ok:
        print(f"OK: '{args.study}' is valid.")
        return 0
    print(f"Invalid study file '{args.study}':", file=sys.stderr)
    for problem in result.problems:
        print(f"  - {problem}", file=sys.stderr)
    return 1


def _cmd_run(args: argparse.Namespace) -> int:
    try:
        result = run(args.study, out_dir=args.out, wait_timeout_s=args.wait_timeout, mfa_code=args.mfa_code)
    except RunnerError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    print(f"Results written to {result.out_dir}")
    return 0 if result.envelope.get("status") != "error" else 1


def _cmd_list(_args: argparse.Namespace) -> int:
    lock = load_images_lock()
    if lock is None:
        print(
            "No images.lock is bundled with this runner (no release has happened yet, or "
            "this is a dev/workspace install).",
            file=sys.stderr,
        )
        return 1
    print(f"Images known to this runner ({lock.repo_tag or 'unknown release'}):")
    for name in sorted(lock.images):
        entry = lock.images[name]
        print(f"  {name}  {entry['version']}  {entry['digest']}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="v6run", description="Run studies against MDW's standard algorithms."
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    init_parser = subparsers.add_parser("init", help="Interactively write a server connection profile.")
    init_parser.add_argument("name", nargs="?", default=None, help="Profile name (asked for if omitted).")
    init_parser.set_defaults(func=_cmd_init)

    logout_parser = subparsers.add_parser("logout", help="Remove a profile's stored password.")
    logout_parser.add_argument("name", help="Profile name.")
    logout_parser.set_defaults(func=_cmd_logout)

    new_parser = subparsers.add_parser("new", help="Generate a study file template for an algorithm.")
    new_parser.add_argument("algorithm", help="Algorithm package name, e.g. 'descriptive_statistics'.")
    new_parser.add_argument(
        "-o", "--output", default="study.yaml", help="Path to write the template to (default: study.yaml)."
    )
    new_parser.add_argument(
        "--profile", default="dev", help="Profile name to put in the template (default: dev)."
    )
    new_parser.set_defaults(func=_cmd_new)

    validate_parser = subparsers.add_parser("validate", help="Validate a study file without running it.")
    validate_parser.add_argument("study", help="Path to the study YAML file.")
    validate_parser.set_defaults(func=_cmd_validate)

    run_parser = subparsers.add_parser("run", help="Run a study against its profile's server.")
    run_parser.add_argument("study", help="Path to the study YAML file.")
    run_parser.add_argument("--out", default=None, help="Output directory (default: the study's 'output').")
    run_parser.add_argument(
        "--wait-timeout",
        type=float,
        default=600.0,
        help="Seconds to wait for the task to finish (default: 600).",
    )
    run_parser.add_argument(
        "--mfa-code",
        default=None,
        help=(
            "Two-factor authentication code, if you already have one. Normally unnecessary: "
            "v6run asks for one interactively only if the server requires it."
        ),
    )
    run_parser.set_defaults(func=_cmd_run)

    list_parser = subparsers.add_parser("list", help="List algorithms and versions known to this runner.")
    list_parser.set_defaults(func=_cmd_list)

    return parser


def main(argv: list[str] | None = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)
    sys.exit(args.func(args))


if __name__ == "__main__":
    main()
