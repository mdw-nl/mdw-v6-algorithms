"""Parameter model for `kaplan_meier.central()` (AGENTS.md §9.1).

Single source of truth: this model is what `central()` validates requests against,
what `make store-json` will read to generate `algorithm.json`, and what the runner
validates a study file against before creating a task.
"""

from typing import Any

from pydantic import Field, model_validator

from v6core.coerce import OUTCOME_REPRESENTATION_MODES
from v6core.params import V6Params


class KaplanMeierParams(V6Params):
    """Parameters for the `kaplan_meier` central function."""

    time_col: str = Field(description="Non-negative numeric time-to-event/censoring duration column.")
    event_col: str = Field(
        description="Binary (0/1) event column, or a column 'event_representation' derives to 0/1 "
        "(1 = event observed, 0 = censored)."
    )
    event_representation: dict[str, Any] | None = Field(
        default=None,
        description=(
            "How to derive a 0/1 event indicator from 'event_col' when it isn't already binary: "
            "{'mode': 'presence'} (1 if not null, 0 if null), {'mode': 'equals', "
            "'positive_value': ...} (1 if the value matches, else 0), or {'mode': 'isin', "
            "'positive_values': [...]} (1 if the value is one of these, else 0). Any mode accepts "
            "'invert': true to flip the result. Omit it if 'event_col' is already 0/1."
        ),
    )
    time_resolution: int | None = Field(
        default=None,
        description=(
            "Bin width for the survival curve's time steps, in the same units as 'time_col'. The "
            "curve is always binned (never exact event times, unlike 'cox_regression''s accepted "
            "exception) -- this is what the legacy method called 'step_days'. Omit it for the "
            "recommended default (30)."
        ),
    )
    risk_set_min_change: int = Field(
        default=1,
        ge=1,
        description=(
            "If fewer than this many individuals left the pooled risk set since the last released "
            "time step, that step's at-risk count is held (repeated) instead of releasing a fresh "
            "one, and its events are folded into whichever later step finally releases -- no event "
            "is ever dropped from the curve's total. The default (1) never holds anything. Guards "
            "against a thin step revealing one specific individual's event/censoring status."
        ),
    )
    max_held_event_fraction: float | None = Field(
        default=None,
        ge=0.0,
        le=1.0,
        description=(
            "Aborts the run with an error if the fraction of events folded into a held step by "
            "'risk_set_min_change' exceeds this, instead of silently returning a curve with "
            "degraded time resolution. Omit it for no limit."
        ),
    )
    filters: dict[str, Any] | None = Field(
        default=None,
        description="Row filters applied before computing the curve: equality, isin, or a range.",
    )
    organizations: list[str] | None = Field(
        default=None, description="Organization names to include; omit for every organization."
    )
    min_organizations: int = Field(
        default=1, ge=1, description="Minimum organizations required to report a result."
    )
    min_rows: int | None = Field(
        default=None,
        description="Minimum usable rows per node (after filters); below it, the node is excluded.",
    )
    min_events: int | None = Field(
        default=None,
        description=(
            "Minimum usable events (event_col == 1) per node; below it, the node is excluded. "
            "Omit it for the recommended default (10)."
        ),
    )
    timeout_s: float = Field(
        default=300.0, gt=0, description="Seconds to wait for each node before timing out."
    )

    @model_validator(mode="after")
    def _check_event_representation(self) -> "KaplanMeierParams":
        if self.event_representation is not None:
            mode = self.event_representation.get("mode")
            if mode not in OUTCOME_REPRESENTATION_MODES:
                raise ValueError(
                    f"'event_representation.mode' must be one of {sorted(OUTCOME_REPRESENTATION_MODES)}, "
                    f"got {mode!r}"
                )
            if mode == "equals" and "positive_value" not in self.event_representation:
                raise ValueError("'event_representation' with mode 'equals' requires 'positive_value'")
            if mode == "isin" and "positive_values" not in self.event_representation:
                raise ValueError("'event_representation' with mode 'isin' requires 'positive_values'")
        return self
