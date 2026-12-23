"""Shared run-and-report logic for every script in this folder -- see README.md.

Not meant to be run directly (hence the leading underscore, matching
`dev-network/scripts`' own helper-vs-entrypoint convention). Mirrors
`v6run.cli`'s `validate`/`run` subcommands exactly (AGENTS.md §9.4), so a script
here prints the same thing `v6run validate`/`v6run run` would for the same study.
"""

import sys

from v6run import RunnerError, ServerProfile, UnknownProfileError, run, validate


def run_and_report(study: dict, *, server_profile: ServerProfile) -> int:
    """Validate `study`, run it if valid, and report the outcome like the CLI does.

    `server_profile` comes from `config.yaml` via `_config_loader.py` (see
    README.md) -- this folder connects using its own local config, never
    `v6run init`'s profile file, so it's always required here (unlike
    `v6run.run()`, where it's optional).

    Returns a process exit code: 0 on success, 1 for an invalid study, an unknown
    profile, a runner error (unknown organization, a task that never finishes,
    ...), or an `error` status in the result envelope itself.
    """
    result = validate(study)
    if not result.ok:
        print(f"Invalid study for '{study['algorithm']}':", file=sys.stderr)
        for problem in result.problems:
            print(f"  - {problem}", file=sys.stderr)
        return 1

    try:
        run_result = run(study, out_dir=study["output"], server_profile=server_profile)
    except (RunnerError, UnknownProfileError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    print(f"Results written to {run_result.out_dir}")
    return 0 if run_result.envelope.get("status") != "error" else 1
