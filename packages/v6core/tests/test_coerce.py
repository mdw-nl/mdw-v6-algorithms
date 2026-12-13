import pandas as pd
import pytest

from v6core.coerce import check_column_present, derive_binary_outcome, numeric_series, require_columns
from v6core.envelope import AlgorithmError


def test_require_columns_passes_when_present():
    df = pd.DataFrame({"age": [1, 2]})
    require_columns(df, ["age"])  # no raise


def test_require_columns_raises_missing_column():
    df = pd.DataFrame({"age": [1, 2]})
    with pytest.raises(AlgorithmError) as exc_info:
        require_columns(df, ["age", "weight"], scope="node")
    assert exc_info.value.code == "MISSING_COLUMN"
    assert exc_info.value.scope == "node"
    assert "weight" in exc_info.value.message


def test_check_column_present_returns_scoped_error():
    df = pd.DataFrame({"age": [1, 2]})
    error = check_column_present(df, "missing")
    assert error is not None
    assert error.code == "MISSING_COLUMN"
    assert error.scope == "column:missing"


def test_check_column_present_returns_none_when_ok():
    df = pd.DataFrame({"age": [1, 2]})
    assert check_column_present(df, "age") is None


def test_numeric_series_coerces_clean_numbers():
    df = pd.DataFrame({"age": ["1", "2", "3"]})
    series, error = numeric_series(df, "age")
    assert error is None
    assert series.tolist() == [1.0, 2.0, 3.0]


def test_numeric_series_flags_non_numeric_values():
    df = pd.DataFrame({"age": ["1", "oops", "3"]})
    series, error = numeric_series(df, "age")
    assert error is not None
    assert error.code == "NON_NUMERIC"
    assert error.scope == "column:age"


def test_numeric_series_ignores_existing_nan():
    df = pd.DataFrame({"age": ["1", None, "3"]})
    series, error = numeric_series(df, "age")
    assert error is None


class TestDeriveBinaryOutcome:
    def test_no_representation_passes_through_already_binary_column(self):
        series = pd.Series([0, 1, 1, 0])
        result = derive_binary_outcome(series, None, "event")
        assert result.tolist() == [0.0, 1.0, 1.0, 0.0]

    def test_no_representation_raises_non_binary_for_non_binary_values(self):
        series = pd.Series([0, 1, 2])
        with pytest.raises(AlgorithmError) as exc_info:
            derive_binary_outcome(series, None, "event")
        assert exc_info.value.code == "NON_BINARY"
        assert exc_info.value.scope == "column:event"

    def test_no_representation_raises_non_numeric_for_non_numeric_values(self):
        series = pd.Series(["a", "b"])
        with pytest.raises(AlgorithmError) as exc_info:
            derive_binary_outcome(series, None, "event")
        assert exc_info.value.code == "NON_NUMERIC"

    def test_presence_mode_derives_from_null_vs_not_null(self):
        series = pd.Series(["2020-01-01", None, "2021-06-01"])
        result = derive_binary_outcome(series, {"mode": "presence"}, "death_date")
        assert result.tolist() == [1.0, 0.0, 1.0]

    def test_equals_mode_derives_from_a_single_positive_value(self):
        series = pd.Series(["dead", "alive", "dead"])
        result = derive_binary_outcome(series, {"mode": "equals", "positive_value": "dead"}, "status")
        assert result.tolist() == [1.0, 0.0, 1.0]

    def test_isin_mode_derives_from_a_set_of_positive_values(self):
        series = pd.Series(["I", "II", "III", "IV"])
        representation = {"mode": "isin", "positive_values": ["III", "IV"]}
        result = derive_binary_outcome(series, representation, "stage")
        assert result.tolist() == [0.0, 0.0, 1.0, 1.0]

    def test_invert_flips_the_result(self):
        series = pd.Series(["dead", "alive"])
        representation = {"mode": "equals", "positive_value": "dead", "invert": True}
        result = derive_binary_outcome(series, representation, "status")
        assert result.tolist() == [0.0, 1.0]

    def test_unknown_mode_raises_invalid_param(self):
        with pytest.raises(AlgorithmError) as exc_info:
            derive_binary_outcome(pd.Series([1, 0]), {"mode": "bogus"}, "event")
        assert exc_info.value.code == "INVALID_PARAM"

    def test_nan_is_preserved_through_representation_for_later_dropna(self):
        series = pd.Series(["dead", None, "alive"])
        result = derive_binary_outcome(series, {"mode": "equals", "positive_value": "dead"}, "status")
        assert result.isna().tolist() == [False, True, False]
