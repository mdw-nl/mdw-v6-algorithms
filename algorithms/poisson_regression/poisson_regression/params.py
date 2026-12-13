"""Parameter model for `poisson_regression.central()` (AGENTS.md §9.1).

Single source of truth: this model is what `central()` validates requests against,
what `make store-json` will read to generate `algorithm.json`, and what the runner
validates a study file against before creating a task.
"""

from typing import Any

from pydantic import Field, model_validator

from v6core.iteration import ON_NODE_FAILURE_POLICIES
from v6core.params import V6Params


class PoissonRegressionParams(V6Params):
    """Parameters for the `poisson_regression` central function."""

    predictor_cols: list[str] = Field(min_length=1, description="Numeric covariate columns.")
    outcome_col: str = Field(description="Non-negative, (effectively) integer-valued count outcome column.")
    exposure_col: str | None = Field(
        default=None,
        description=(
            "Optional strictly-positive numeric column (e.g. person-years of follow-up) used as "
            "an offset: log(mu) = log(exposure) + X @ beta instead of log(mu) = X @ beta. Turns the "
            "model from predicting raw counts into predicting a rate (events per unit of "
            "exposure). Omit it to model raw counts (exposure implicitly 1 for every row)."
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
    min_rows_per_parameter: int | None = Field(
        default=None,
        description=(
            "Minimum usable rows per fitted parameter (including the intercept), checked per node: "
            "below it, that node's sums are withheld entirely. Omit it for the recommended default "
            "(10); most studies should leave it there. Lower it only for a federation with several "
            "small sites you still want contributing, down to the absolute minimum (1), accepting "
            "that a node's sums are then computed on fewer rows."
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
    def _check_columns(self) -> "PoissonRegressionParams":
        if len(set(self.predictor_cols)) != len(self.predictor_cols):
            duplicates = sorted({c for c in self.predictor_cols if self.predictor_cols.count(c) > 1})
            raise ValueError(f"'predictor_cols' contains duplicate column name(s): {duplicates}")
        if self.outcome_col in self.predictor_cols:
            raise ValueError(f"'outcome_col' ({self.outcome_col!r}) must not also appear in 'predictor_cols'")
        if self.exposure_col is not None:
            if self.exposure_col in self.predictor_cols:
                raise ValueError(
                    f"'exposure_col' ({self.exposure_col!r}) must not also appear in 'predictor_cols'"
                )
            if self.exposure_col == self.outcome_col:
                raise ValueError(
                    f"'exposure_col' must not be the same column as 'outcome_col' ({self.outcome_col!r})"
                )
        if self.on_node_failure not in ON_NODE_FAILURE_POLICIES:
            raise ValueError(f"'on_node_failure' must be one of {sorted(ON_NODE_FAILURE_POLICIES)}")
        return self
