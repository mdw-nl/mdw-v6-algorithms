"""Parameter model for `logistic_regression.central()` (AGENTS.md §9.1).

Single source of truth: this model is what `central()` validates requests against,
what `make store-json` will read to generate `algorithm.json`, and what the runner
validates a study file against before creating a task.

`l1_penalty` (default 0) selects the method: `0` is IRLS (increment 1), `> 0` is ADMM
(increment 2, absorbing the legacy `admm_logistic_regression`). The user never
chooses the method directly -- `fit.method` in the output reports which one ran.
`admm_rho`/`admm_relaxation`/`admm_max_iterations`/`admm_abs_tol`/`admm_rel_tol` are
only used when `l1_penalty > 0`; `max_iterations`/`tolerance` are only used when it's
`0` (IRLS and ADMM have genuinely different convergence criteria -- see their own
descriptions).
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
    l1_penalty: float = Field(
        default=0.0,
        ge=0,
        description=(
            "L1 penalty strength. 0 (default) fits by IRLS with no penalty, reporting the usual "
            "standard errors/p-values/CIs. Above 0 fits by ADMM instead (tens-to-hundreds of "
            "rounds, not IRLS's ~5-10): 'std_error'/'p_value'/'ci_lower'/'ci_upper' are then null "
            "(classical standard errors aren't valid for a penalized fit), and so are "
            "'fit.aic'/'fit.overall_test' (the effective degrees of freedom under L1 are "
            "ill-defined) -- 'estimate'/'exp_estimate'/'fit.deviance'/'fit.null_deviance'/"
            "'fit.log_likelihood' are still reported (plain function evaluations, not inferential "
            "statistics). Same scale as the legacy 'lambda_': applied to "
            "`(-2/n) * deviance + l1_penalty * sum(abs(coefficient))` over every non-intercept "
            "coefficient."
        ),
    )
    admm_rho: float = Field(
        default=3.0,
        gt=0,
        description=(
            "ADMM consensus penalty strength (only used when 'l1_penalty' > 0). Leave unset for "
            "the recommended default; raising it tightens consensus agreement across "
            "organizations at the cost of slower per-round progress."
        ),
    )
    admm_relaxation: float = Field(
        default=1.4,
        gt=0,
        description=(
            "ADMM over-relaxation parameter (only used when 'l1_penalty' > 0), typically in "
            "[1.0, 1.8]. Leave unset for the recommended default."
        ),
    )
    admm_max_iterations: int = Field(
        default=1000,
        ge=1,
        description=(
            "Maximum ADMM rounds (only used when 'l1_penalty' > 0). ADMM needs tens-to-hundreds "
            "of rounds to converge, unlike IRLS's 'max_iterations' -- each round costs a vantage6 "
            "task cycle on every node, so this is deliberately a much larger budget."
        ),
    )
    admm_abs_tol: float = Field(
        default=1e-6,
        gt=0,
        description=(
            "ADMM absolute convergence tolerance (only used when 'l1_penalty' > 0), part of "
            "Boyd's primal/dual residual stopping criterion -- unrelated to 'tolerance' (IRLS's "
            "single coefficient-change threshold)."
        ),
    )
    admm_rel_tol: float = Field(
        default=1e-4,
        gt=0,
        description=(
            "ADMM relative convergence tolerance (only used when 'l1_penalty' > 0); see 'admm_abs_tol'."
        ),
    )
    max_iterations: int = Field(
        default=25, ge=1, description="Maximum IRLS iterations (only used when 'l1_penalty' == 0)."
    )
    tolerance: float = Field(
        default=1e-8,
        gt=0,
        description=(
            "IRLS convergence tolerance on the largest coefficient change (only used when 'l1_penalty' == 0)."
        ),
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
