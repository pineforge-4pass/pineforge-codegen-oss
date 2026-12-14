"""Batch timeframe-token transport for the native admission's canonicalizer.

``python -m pineforge_codegen.timeframe_token_cli`` reads one request on stdin
and writes one result on stdout::

    request: {"version": 1, "values": [<raw JSON value>, ...]}
    result:  {"version": 1, "tokens": [<canonical token or null>, ...]}

The result keeps the request's order and cardinality and ends with one LF.
Each element goes once, in order, to
``request_feed_inventory.canonical_wire_timeframe``, which decides every token:
a value that is no string, or no wire token, gives ``null``, and an empty batch
gives an empty list.

Exit status: 0 for a result (``null`` elements included). 2 for a malformed
request: not UTF-8, not strict JSON, a repeated key, a key other than
``version`` and ``values``, a ``version`` that is not the integer 1, or a
``values`` that is not a list. 1 for any other failure. Both failures write
nothing to stdout and one generic line to stderr, which never echoes the
request.

The transport reads no source, strategy, feed or artifact, runs no code from
its input, converts no number and caps no input size.
"""

import sys

from .request_feed_inventory import canonical_wire_timeframe
from .wire_codecs import (
    PROTOCOL_VERSION as PROTOCOL_VERSION, MalformedTokenRequest, TokenResult,
    decode_token_request, encode_token_result,
)

EXIT_OK = 0
EXIT_INTERNAL = 1
EXIT_MALFORMED = 2
_MALFORMED_MESSAGE = "malformed timeframe token request"
_INTERNAL_MESSAGE = "internal failure in the timeframe token transport"


def _render(raw: bytes) -> bytes:
    """The whole result, as the bytes to write at once."""
    request = decode_token_request(raw)
    # One direct call per value, in order: nothing is deduplicated or reused.
    tokens = [canonical_wire_timeframe(value) for value in request.values]
    return encode_token_result(TokenResult(tokens))


def _refuse(code: int, message: str) -> int:
    sys.stderr.write(message + "\n")
    return code


def main() -> int:
    """Run one request and return the exit status (module docstring)."""
    try:
        output = _render(sys.stdin.buffer.read())
    except MalformedTokenRequest:
        return _refuse(EXIT_MALFORMED, _MALFORMED_MESSAGE)
    except Exception:  # noqa: BLE001 -- every other failure is internal
        return _refuse(EXIT_INTERNAL, _INTERNAL_MESSAGE)
    try:
        sys.stdout.buffer.write(output)
        sys.stdout.buffer.flush()
    except OSError:
        return _refuse(EXIT_INTERNAL, _INTERNAL_MESSAGE)
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
