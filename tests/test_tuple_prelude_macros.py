"""``ta.vwap`` and ``time()`` that stand only in a tuple bring their macro.

The calls pass the symbol's clock through a macro that the generated file
defines only for a script that uses them. The scan for the use did not enter a
tuple literal, so ``[ta.vwap, close]`` as the whole use left the macro
undefined and the generated C++ did not compile.
"""

from __future__ import annotations

import pytest

from pineforge_codegen import transpile
from tests._compile import compile_cpp

HEAD = '//@version=6\nstrategy("tuple macros")\n'
ENTRY = 'if v > c\n    strategy.entry("L", strategy.long)\n'
VWAP = "PF_VWAP_SESSION_ANCHOR_ARGS"
TIME = "PF_PINE_TIME_SESSION_DAY_ARGS"


@pytest.mark.parametrize("macro, body", [
    pytest.param(VWAP, '[v, c] = request.security(syminfo.tickerid, "60", [ta.vwap, close])\n',
                 id="request"),
    pytest.param(VWAP, '[v, c] = request.security(syminfo.tickerid, "60", [ta.vwap, close], '
                       "lookahead=barmerge.lookahead_on)\n", id="request-lookahead"),
    pytest.param(VWAP, '[v, c] = request.security(syminfo.tickerid, "60", [ta.vwap(close), open])\n',
                 id="request-call"),
    # Pine has no tuple inside a tuple: an element can hold the read deeper only
    # in an expression, and a function can return the tuple.
    pytest.param(VWAP, '[v, c] = request.security(syminfo.tickerid, "60", [ta.vwap - open, close])\n',
                 id="request-expression"),
    pytest.param(VWAP, "f() =>\n    [ta.vwap, close]\n[v, c] = f()\n", id="function-result"),
    pytest.param(TIME, '[v, c] = request.security(syminfo.tickerid, "60", [time("D"), close])\n',
                 id="request-time"),
])
def test_a_use_that_stands_only_in_a_tuple_defines_its_macro(macro, body):
    cpp = transpile(HEAD + body + ENTRY)
    assert f" {macro}(syminfo_.timezone, syminfo_.session)" in cpp
    assert f"#define {macro}(tz, sess) , tz, sess\n" in cpp
    compile_cpp(cpp, label="macro of a call in a tuple")
