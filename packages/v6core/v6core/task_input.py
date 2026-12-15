"""Workaround for a vantage6 server bug that 500s on certain input lengths.

See AGENTS.md's "Known upstream bugs" section (§7.5) for the full root cause. In
short: vantage6 server 4.2.0-4.16.0's `_check_input_encryption`
(`vantage6/server/resource/task.py`) runs a single `base64.b64decode()` over the whole
`b64(key)$b64(iv)$b64(ciphertext)` encrypted string. Python's lenient decoder tolerates
the `$` separators and the padding in the middle, but with 4096-bit organization keys
the overall character count is invalid base64 exactly when the ciphertext length is a
multiple of 3 -- and AES-CTR preserves length, so that's exactly when
`len(json.dumps(input_).encode())` is a multiple of 3. The resulting `binascii.Error`
isn't caught server-side (only `UnicodeDecodeError` is), so the request 500s. Only
encrypted collaborations with no blob store configured hit this (ours does).

`build_task_input` dodges it by growing a top-level `_pad` key, one character at a
time, until the serialized length is no longer a multiple of 3.
"""

import json


def build_task_input(method: str, kwargs: dict) -> dict:
    """Build vantage6 task input `{"method": ..., "kwargs": ...}`, padded to avoid the
    server bug above.

    `_pad` is always a top-level sibling of `method`/`kwargs`, never inside `kwargs`:
    `wrap_algorithm` (vantage6-algorithm-tools 4.14.0, `wrap.py`) only reads `method`,
    `args` and `kwargs`, so an extra top-level key is silently ignored. Putting it
    inside `kwargs` instead would reach the algorithm function as a real keyword
    argument -- breaking every algorithm, since our param models use `extra="forbid"`.
    """
    input_ = {"method": method, "kwargs": kwargs}
    pad = ""
    while _serialized_length(input_) % 3 == 0:
        pad += "x"
        input_ = {"method": method, "kwargs": kwargs, "_pad": pad}
    return input_


def _serialized_length(input_: dict) -> int:
    # Must match exactly how vantage6 serializes task input before encrypting it
    # (`json.dumps(input_).encode()`, default `json.dumps` settings) -- AES-CTR
    # preserves length, so this is the ciphertext length the server's buggy check
    # actually runs against.
    return len(json.dumps(input_).encode("utf-8"))
