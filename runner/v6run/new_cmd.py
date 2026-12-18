"""`v6run new <algorithm>`: generate a study file template (HANDOFF.md "current
phase", 'do' 12) from the same params model `v6run validate`/`v6run run` check a
study against -- there is exactly one source of truth for an algorithm's parameters
(AGENTS.md §9.1), and this command reads it directly rather than hand-maintaining a
second copy of every algorithm's field list.
"""

import importlib.metadata
import types
import typing
from pathlib import Path

import yaml
from pydantic.fields import FieldInfo

from v6run.discovery import ParamsModelNotFoundError, find_params_model
from v6run.images_lock import load_images_lock
from v6run.study import CURRENT_STUDY_FORMAT

#: Covered by the study file's own top-level `organizations` field (AGENTS.md §9.5,
#: `Study.effective_params()`) -- every algorithm's params model also declares it (so
#: `central()` can be called directly, bypassing the runner, with the same field), but
#: a template would otherwise show it twice with two different-looking spellings of
#: the same thing.
_SKIP_PARAM_FIELDS = frozenset({"organizations"})


class NewStudyError(Exception):
    """`v6run new` couldn't generate a template for this algorithm."""


def _placeholder_for(annotation: object) -> str:
    """A type-appropriate empty value for a REQUIRED field with no default -- just
    enough to make the YAML parse and show the expected shape; the researcher still
    has to fill in something meaningful."""
    origin = typing.get_origin(annotation)
    if origin in (typing.Union, types.UnionType):
        non_none = [a for a in typing.get_args(annotation) if a is not type(None)]
        return _placeholder_for(non_none[0]) if non_none else "null"
    if origin in (list, set, tuple, frozenset):
        return "[]"
    if origin is dict:
        return "{}"
    if annotation is bool:
        return "false"
    if annotation in (int, float):
        return "0"
    if annotation is str:
        return '""'
    return "null"


def _default_as_yaml(value: object) -> str:
    dumped = yaml.safe_dump(value, default_flow_style=True)
    return dumped.replace("\n...\n", "").strip()


def _render_param_lines(field_name: str, field: FieldInfo) -> list[str]:
    description = (field.description or "").strip()
    if field.is_required():
        placeholder = _placeholder_for(field.annotation)
        comment = f"  # REQUIRED: {description}" if description else "  # REQUIRED"
        return [f"  {field_name}: {placeholder}{comment}"]

    default_repr = _default_as_yaml(field.default)
    line = f"  # {field_name}: {default_repr}"
    if description:
        line += f"  # {description}"
    return [line]


def render_template(algorithm: str, *, profile: str = "dev") -> str:
    """Raises `NewStudyError` if the algorithm's params model can't be found, or the
    algorithm package isn't installed in this environment at all."""
    try:
        discovered = find_params_model(algorithm)
    except ParamsModelNotFoundError as exc:
        raise NewStudyError(str(exc)) from exc

    # The version this runner's own `images.lock` actually knows how to run --
    # not a filesystem read of `algorithms/<name>/pyproject.toml` (wouldn't exist at
    # all in a standalone `uv tool install`). Falls back to the installed package's
    # own declared version only when there's no lock to consult at all (a dev/
    # workspace install, before any release has happened in this checkout) or the
    # lock doesn't mention this algorithm yet: otherwise a template generated from
    # an install done straight off `main` (ahead of the last release) could name a
    # version `run` then refuses (HANDOFF.md "current phase", work item 5).
    images_lock = load_images_lock()
    if images_lock is not None and algorithm in images_lock.images:
        version = images_lock.images[algorithm]["version"]
    else:
        try:
            version = importlib.metadata.version(algorithm)
        except importlib.metadata.PackageNotFoundError as exc:
            raise NewStudyError(
                f"Algorithm package '{algorithm}' is not installed in this environment."
            ) from exc

    lines = [
        f"study_format: {CURRENT_STUDY_FORMAT}",
        f"profile: {profile}",
        f"algorithm: {algorithm}",
        f"version: {version}",
        "# organizations: []  # optional; omit for every organization",
        f"output: results/{algorithm}",
        "params:",
    ]
    for name, field in discovered.model.model_fields.items():
        if name in _SKIP_PARAM_FIELDS:
            continue
        lines.extend(_render_param_lines(name, field))
    return "\n".join(lines) + "\n"


def run_new(algorithm: str, output: str, *, profile: str = "dev") -> int:
    try:
        content = render_template(algorithm, profile=profile)
    except NewStudyError as exc:
        print(f"Error: {exc}")
        return 1
    Path(output).write_text(content)
    print(f"Wrote template to '{output}'. Fill in every REQUIRED field, then `v6run validate {output}`.")
    return 0
