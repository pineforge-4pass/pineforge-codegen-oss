"""Requests that keep their expression, for the tests of what they do then.

A request whose expression the evaluator can't work out gets lines of its own, which run
on the requested bars (``pineforge_codegen/codegen/requested_run.py``). One whose lines
can't run there keeps its expression, and warns or is refused.
"""

from unittest import mock

from pineforge_codegen.codegen import CodeGen


def no_own_lines():
    """While this holds, the lines of no request can run on the requested bars."""
    return mock.patch.object(CodeGen, "_requested_run", lambda _codegen, _request: None)
