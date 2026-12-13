"""Parameter model for `cox_regression.central()` (AGENTS.md §9.1).

Single source of truth: this model is what `central()` validates requests against,
what `make store-json` will read to generate `algorithm.json`, and what the runner
validates a study file against before creating a task.
"""

from typing import Any

from pydantic import Field, model_validator

from v6core.coerce import OUTCOME_REPRESENTATION_MODES
from v6core.iteration import ON_NODE_FAILURE_POLICIES
from v6core.params import V6Params


class CoxRegressionParams(V6Params):
    """Parameters for the `cox_regression` central function."""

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
    predictor_cols: list[str] = Field(min_length=1, description="Numeric covariate columns.")
    filters: dict[str, Any] | None = Field(
        default=None, description="Row filters applied before fitting: equality, isin, or a range."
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
    min_events_per_parameter: int | None = Field(
        default=None,
        description=(
            "Minimum usable events per fitted parameter, checked per node: below it, that node's "
            "event-time table is withheld entirely. Cox's partial-likelihood degrees of freedom "
            "are bounded by events, not rows, so this (not 'min_rows_per_parameter') is the "
            "binding per-node overfitting guard. Omit it for the recommended default (10)."
        ),
    )
    risk_set_min_change: int = Field(
        default=1,
        ge=1,
        description=(
            "If fewer than this many individuals left the pooled risk set since the last released "
            "Newton-Raphson snapshot, that snapshot is held (repeated) instead of releasing a fresh "
            "one. The default (1) never holds anything. Guards against a thin release revealing "
            "one specific individual's exact covariate vector."
        ),
    )
    max_held_event_fraction: float | None = Field(
        default=None,
        ge=0.0,
        le=1.0,
        description=(
            "Aborts the run with an error if the fraction of events scored against a risk-set "
            "snapshot held by 'risk_set_min_change' exceeds this, instead of silently returning a "
            "degraded fit. Omit it for no limit."
        ),
    )
    max_iterations: int = Field(default=10, ge=1, description="Maximum Newton-Raphson iterations.")
    tolerance: float = Field(
        default=1e-6, gt=0, description="Convergence tolerance on the largest coefficient change."
    )
    on_node_failure: str = Field(
        default="abort",
        description=(
            "What to do if a qualifying organization fails mid-iteration: 'abort' (default) stops "
            "and reports, because continuing would silently change the estimand; 'restart_without' "
            "drops that organization and restarts the iteration from scratch without it."
        ),
    )
    timeout_s: float = Field(
        default=300.0, gt=0, description="Seconds to wait for each node before timing out."
    )

    @model_validator(mode="after")
    def _check_columns(self) -> "CoxRegressionParams":
        if len(set(self.predictor_cols)) != len(self.predictor_cols):
            duplicates = sorted({c for c in self.predictor_cols if self.predictor_cols.count(c) > 1})
            raise ValueError(f"'predictor_cols' contains duplicate column name(s): {duplicates}")
        if self.event_col in self.predictor_cols:
            raise ValueError(f"'event_col' ({self.event_col!r}) must not also appear in 'predictor_cols'")
        if self.time_col in self.predictor_cols:
            raise ValueError(f"'time_col' ({self.time_col!r}) must not also appear in 'predictor_cols'")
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
        if self.on_node_failure not in ON_NODE_FAILURE_POLICIES:
            raise ValueError(f"'on_node_failure' must be one of {sorted(ON_NODE_FAILURE_POLICIES)}")
        return self
