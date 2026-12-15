import json

import pytest

from v6core.task_input import build_task_input

CASES = [
    ("central", {}),
    ("central", {"a": 1}),
    ("local_glm_sums", {"predictor_cols": ["age", "sex"], "outcome_col": "event"}),
    ("m", {"x": None, "y": True, "z": False}),
    ("m", {"nested": {"a": {"b": [1, 2, 3]}}}),
    ("m", {"floats": [0.1, 1e-10, -3.5, 0.0, 42.0]}),
    ("m", {"unicode": "héllo wörld éè \U0001f600"}),
    ("m", {"list": list(range(50))}),
    ("m", {"single": "x"}),
    ("m", {"a": "a" * 1}),
    ("m", {"a": "a" * 2}),
    ("m", {"a": "a" * 3}),
    ("m", {"a": "a" * 4}),
    ("m", {"a": "a" * 5}),
    ("", {}),
    ("method_with_a_very_long_name_to_shift_alignment_by_quite_a_bit", {"k": "v"}),
]


@pytest.mark.parametrize("method,kwargs", CASES)
def test_length_is_never_divisible_by_three(method, kwargs):
    input_ = build_task_input(method, kwargs)
    length = len(json.dumps(input_).encode("utf-8"))
    assert length % 3 != 0


@pytest.mark.parametrize("method,kwargs", CASES)
def test_method_and_kwargs_are_unchanged(method, kwargs):
    input_ = build_task_input(method, kwargs)
    assert input_["method"] == method
    assert input_["kwargs"] == kwargs


@pytest.mark.parametrize("method,kwargs", CASES)
def test_pad_is_only_ever_at_the_top_level(method, kwargs):
    input_ = build_task_input(method, kwargs)
    assert set(input_) <= {"method", "kwargs", "_pad"}
    assert "_pad" not in input_["kwargs"]

    def _assert_no_pad_key_anywhere(value):
        if isinstance(value, dict):
            assert "_pad" not in value
            for v in value.values():
                _assert_no_pad_key_anywhere(v)
        elif isinstance(value, list):
            for v in value:
                _assert_no_pad_key_anywhere(v)

    _assert_no_pad_key_anywhere(input_["kwargs"])


def test_does_not_mutate_the_input_kwargs_dict():
    kwargs = {"a": 1}
    build_task_input("m", kwargs)
    assert kwargs == {"a": 1}
    assert "_pad" not in kwargs


def test_pad_grows_only_as_much_as_needed():
    # Every length that's already valid (not a multiple of 3) must come back with no
    # padding at all -- a base case that happens to need zero bytes of `_pad`.
    for extra in range(10):
        kwargs = {"a": "a" * extra}
        input_ = build_task_input("m", kwargs)
        base_length = len(json.dumps({"method": "m", "kwargs": kwargs}).encode("utf-8"))
        if base_length % 3 != 0:
            assert "_pad" not in input_
