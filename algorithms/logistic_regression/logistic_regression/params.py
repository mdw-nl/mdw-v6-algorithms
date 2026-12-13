"""Parameter model for `logistic_regression.central()` (AGENTS.md §9.1).

Single source of truth: this model is what `central()` validates requests against,
what `make store-json` will read to generate `algorithm.json`, and what the runner
validates a study file against before creating a task.

Increment 1 only: the `l1_penalty == 0` (IRLS) path. `l1_penalty`/`admm_rho`/
`admm_relaxation` are added once the ADMM path lands (AGENTS.md §3.4) -- shipping them
now, unwired, would repeat exactly the "selectable but untested" mistake
`poisson_regression`'s `on_node_failure="restart_without"` almost shipped as.
"""

from typing import Any

from pydantic import Field, model_validator

from v6core.coerce import OUTCOME_REPRESENTATION_MODES
from v6core.iteration import ON_NODE_FAILURE_POLICIES
from v6core.params import V6Params


class LogisticRegressionParams(V6Params):
    """Parameters for the `logistic_regression` central function."""

    predictor_cols: list[str] = Field(min_length=1, description="Numeric covariate columns.")
    outcome_col: str = Field(
        description="Binary (0/1) outcome column, or a column 'outcome_representation' derives to 0/1."
    )
    outcome_representation: dict[str, Any] | None = Field(
        default=None,
        description=(
            "How to derive a 0/1 outcome from 'outcome_col' when it isn't already binary: "
            "{'mode': 'presence'} (1 if not null, 0 if null), {'mode': 'equals', "
            "'positive_value': ...} (1 if the value matches, else 0), or {'mode': 'isin', "
            "'positive_values': [...]} (1 if the value is one of these, else 0). Any mode accepts "
            "'invert': true to flip the result. Omit it if 'outcome_col' is already 0/1."
        ),
    )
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
            "Minimum usable events (outcome_col == 1) per node; below it, the node is excluded. "
            "Omit it for the recommended default (10)."
        ),
    )
    min_events_per_parameter: int | None = Field(
        default=None,
        description=(
            "Minimum usable events per fitted parameter (including the intercept), checked per "
            "node: below it, that node's sums are withheld entirely. This is the classic "
            "events-per-variable (EPV) rule for a binary outcome -- the binding guard for logistic "
            "regression, not 'min_rows_per_parameter' (rows can be plentiful while events are "
            "scarce). Omit it for the recommended default (10); most studies should leave it there. "
            "Lower it only for a federation with several small sites you still want contributing, "
            "down to the absolute minimum (1), accepting that a node's sums are then computed on "
            "fewer events."
        ),
    )
    max_iterations: int = Field(default=25, ge=1, description="Maximum IRLS iterations.")
    tolerance: float = Field(
        default=1e-8, gt=0, description="IRLS convergence tolerance on the largest coefficient change."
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
    def _check_columns(self) -> "LogisticRegressionParams":
        if len(set(self.predictor_cols)) != len(self.predictor_cols):
            duplicates = sorted({c for c in self.predictor_cols if self.predictor_cols.count(c) > 1})
            raise ValueError(f"'predictor_cols' contains duplicate column name(s): {duplicates}")
        if self.outcome_col in self.predictor_cols:
            raise ValueError(f"'outcome_col' ({self.outcome_col!r}) must not also appear in 'predictor_cols'")
        if self.outcome_representation is not None:
            mode = self.outcome_representation.get("mode")
            if mode not in OUTCOME_REPRESENTATION_MODES:
                raise ValueError(
                    f"'outcome_representation.mode' must be one of {sorted(OUTCOME_REPRESENTATION_MODES)}, "
                    f"got {mode!r}"
                )
            if mode == "equals" and "positive_value" not in self.outcome_representation:
                raise ValueError("'outcome_representation' with mode 'equals' requires 'positive_value'")
            if mode == "isin" and "positive_values" not in self.outcome_representation:
                raise ValueError("'outcome_representation' with mode 'isin' requires 'positive_values'")
        if self.on_node_failure not in ON_NODE_FAILURE_POLICIES:
            raise ValueError(f"'on_node_failure' must be one of {sorted(ON_NODE_FAILURE_POLICIES)}")
        return self
