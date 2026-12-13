"""Parameter model for `linear_regression.central()` (AGENTS.md §9.1).

Single source of truth: this model is what `central()` validates requests against,
what `make store-json` will read to generate `algorithm.json`, and what the runner
validates a study file against before creating a task.
"""

from typing import Any

from pydantic import Field, model_validator

from v6core.params import V6Params


class LinearRegressionParams(V6Params):
    """Parameters for the `linear_regression` central function."""

    predictor_cols: list[str] = Field(min_length=1, description="Numeric covariate columns.")
    outcome_col: str = Field(description="Numeric, continuous outcome column.")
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
            "below it, that node's design-matrix sums are never released (they're computed on too "
            "few rows to share safely). Omit it to use the repo-wide default (10); most studies "
            "should leave it at the default. Only lower it if your federation includes several "
            "small sites you still want contributing -- down to the absolute minimum (1) -- and "
            "accept that a node's sums are then computed on fewer rows, which is a real (if small) "
            "increase in how closely those sums could in principle be tied back to few patients. "
            "The fit itself always refuses to proceed (TOO_FEW_OBSERVATIONS) if the pooled total "
            "across every included node would leave zero or negative residual degrees of freedom, "
            "regardless of this setting."
        ),
    )
    timeout_s: float = Field(
        default=300.0, gt=0, description="Seconds to wait for each node before timing out."
    )

    @model_validator(mode="after")
    def _check_columns(self) -> "LinearRegressionParams":
        if len(set(self.predictor_cols)) != len(self.predictor_cols):
            # pandas silently multiplies columns out (not just duplicates them) when a
            # frame that already has a repeated label is indexed with that same label
            # again, so a duplicate name here would otherwise surface many steps later
            # as a confusing dimension/rank mismatch instead of a clear error naming
            # the actual mistake.
            duplicates = sorted({c for c in self.predictor_cols if self.predictor_cols.count(c) > 1})
            raise ValueError(f"'predictor_cols' contains duplicate column name(s): {duplicates}")
        if self.outcome_col in self.predictor_cols:
            raise ValueError(f"'outcome_col' ({self.outcome_col!r}) must not also appear in 'predictor_cols'")
        return self
