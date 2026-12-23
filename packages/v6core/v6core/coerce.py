"""Column presence and numeric-coercion checks (AGENTS.md §3.2).

Two tiers, by design:
- `require_columns` raises `AlgorithmError` -- use it for columns whose absence makes
  the *whole* request meaningless (e.g. a filter column), so the node fails cleanly
  instead of silently using the wrong rows.
- `check_column_present` / `numeric_series` return a `NodeError | None` instead of
  raising -- use these per-column, so one bad column doesn't take down every other
  column's statistics (AGENTS.md §1.3).
"""

import pandas as pd

from v6core.envelope import AlgorithmError, NodeError

OUTCOME_REPRESENTATION_MODES = frozenset({"presence", "equals", "isin"})


def require_columns(df: pd.DataFrame, columns: list[str], *, scope: str = "node") -> None:
    """Raise `AlgorithmError(MISSING_COLUMN)` if any of `columns` is absent from `df`."""
    missing = [c for c in columns if c not in df.columns]
    if missing:
        raise AlgorithmError(
            "MISSING_COLUMN",
            scope,
            f"Column(s) {missing} not found in dataset; available columns: {list(df.columns)}",
        )


def check_column_present(df: pd.DataFrame, column: str) -> NodeError | None:
    """Per-column presence check that returns an error instead of raising."""
    if column not in df.columns:
        return NodeError(
            "MISSING_COLUMN",
            f"column:{column}",
            f"Column '{column}' not found in dataset; available columns: {list(df.columns)}",
        )
    return None


def numeric_series(df: pd.DataFrame, column: str) -> tuple[pd.Series, NodeError | None]:
    """Coerce `df[column]` to numeric.

    Returns `(series, None)` on success, or `(df[column], NodeError(NON_NUMERIC, ...))`
    if any non-null value fails to convert -- the original column is returned unchanged
    so the caller can decide whether to skip just the statistics that need it to be
    numeric.
    """
    source = df[column]
    converted = pd.to_numeric(source, errors="coerce")
    invalid = source.notna() & converted.isna()
    if invalid.any():
        return source, NodeError(
            "NON_NUMERIC",
            f"column:{column}",
            f"Column '{column}' contains non-numeric values and cannot be used for numeric statistics",
        )
    return converted, None


def derive_binary_outcome(series: pd.Series, representation: dict | None, column_name: str) -> pd.Series:
    """Resolve `series` to a 0.0/1.0 float column (NaN preserved for later `dropna()`),
    either as-is or via an `outcome_representation` dict (AGENTS.md §9.1), e.g. for
    `logistic_regression`'s `outcome_col`:

    - `{"mode": "presence"}`: 1.0 if not null, 0.0 if null.
    - `{"mode": "equals", "positive_value": ...}`: 1.0 if the value matches, else 0.0.
    - `{"mode": "isin", "positive_values": [...]}`: 1.0 if the value is one of these,
      else 0.0.

    Any mode accepts `"invert": true` to flip the result. Raises `AlgorithmError`
    (`INVALID_PARAM` for an unknown mode, `NON_NUMERIC`/`NON_BINARY` for a column that
    still isn't a clean 0/1 column after representation is applied) -- generalizes the
    legacy `admm_logistic_regression._derive_binary` onto this repo's error codes
    (AGENTS.md §14).
    """
    if not representation:
        result = series
    else:
        mode = representation.get("mode")
        if mode == "presence":
            result = series.notna().astype(float)
        elif mode == "equals":
            positive_value = representation["positive_value"]
            result = series.where(series.isna(), (series == positive_value).astype(float))
        elif mode == "isin":
            positive_values = representation["positive_values"]
            result = series.where(series.isna(), series.isin(positive_values).astype(float))
        else:
            raise AlgorithmError(
                "INVALID_PARAM",
                f"column:{column_name}",
                f"Unknown 'outcome_representation' mode {mode!r}; expected one of "
                f"{sorted(OUTCOME_REPRESENTATION_MODES)}",
            )
        if representation.get("invert"):
            result = result.where(result.isna(), 1.0 - result)

    try:
        numeric = pd.to_numeric(result, errors="raise")
    except (ValueError, TypeError) as exc:
        raise AlgorithmError(
            "NON_NUMERIC",
            f"column:{column_name}",
            f"'{column_name}' is not numeric; if it isn't already binary (0/1), derive it "
            "with 'outcome_representation', e.g. {'mode': 'presence'} if the value's presence/"
            "absence indicates the event",
        ) from exc

    non_null = numeric.dropna()
    bad_values = sorted(non_null.loc[~non_null.isin([0.0, 1.0])].unique().tolist())
    if bad_values:
        raise AlgorithmError(
            "NON_BINARY",
            f"column:{column_name}",
            f"'{column_name}' contains {len(bad_values)} distinct non-binary value(s) "
            f"(outcome_representation={representation!r}); derive it to 0/1 first, e.g. "
            "{'mode': 'equals', 'positive_value': ...} or {'mode': 'isin', 'positive_values': [...]}",
        )
    return numeric
