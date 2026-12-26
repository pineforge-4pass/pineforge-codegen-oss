"""A default reads the names around its function, wherever the call stands.

``LEN`` is 3 in the script, and ``g`` takes it when a call leaves ``n`` out.
The place of the call has a ``LEN`` of its own, 10, or gives ``f`` a 10 for it.
That one must not answer for the default, on the chart or in a request.

``LEN`` is declared with ``const``, because TradingView refuses any other
variable of the script as a default, and a quotient such as ``5 / 2``.
"""

from __future__ import annotations

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.errors import CompileError
from tests import _series_sma_oracle as oracle
from tests._compile import run_emitted_tu

# expectation corrected: LEN = 3 -> const int LEN = 3, and the rows with an input and with half the
# close as a default are out: TradingView refuses them (CE10132).
HEAD = """//@version=6
strategy("Names in defaults")
import example/Lengths/1 as lengths
const int LEN = 3
g(float x, int n = LEN) => x * n
method times(float x, int n = LEN) => x * n
"""
# The library's own LEN is 5.
LIBRARIES = {"example/Lengths/1": """//@version=6
library("Lengths")
LEN = 5
export g(float x, int n = LEN) => x * n
"""}
CLOSES = (3, 6, 9, 15)
THREE_TIMES = (9, 18, 27, 45)


@pytest.mark.parametrize("lines, call, shown", (
    pytest.param("f(float LEN) => g(close) + LEN * 0\n", "f(10)", THREE_TIMES, id="parameter"),
    pytest.param("f(float LEN) => close.times() + LEN * 0\n", "f(10)", THREE_TIMES, id="method"),
    pytest.param("f() =>\n    LEN = 10\n    g(close) + LEN * 0\n", "f()", THREE_TIMES, id="local"),
    pytest.param("f() =>\n    LEN = g(close)\n    LEN + 0\n", "f()", THREE_TIMES,
                 id="local-that-takes-the-value"),
    pytest.param("pair() => [10, 20]\nf() =>\n    [LEN, other] = pair()\n"
                 "    g(close) + (LEN + other) * 0\n", "f()", THREE_TIMES, id="tuple"),
    pytest.param("f() =>\n    total = 0.0\n    for LEN = 10 to 10\n"
                 "        total += g(close) + LEN * 0\n    total\n",
                 "f()", THREE_TIMES, id="loop"),
    pytest.param("f() =>\n    total = 0.0\n    if close > 0\n        LEN = 10\n"
                 "        total := g(close) + LEN * 0\n    total\n",
                 "f()", THREE_TIMES, id="block"),
    pytest.param("w = 0.0\nif close > 0\n    LEN = 10\n    w := g(close) + LEN * 0\n",
                 "w", THREE_TIMES, id="block-of-the-script"),
    pytest.param("w = 0.0\nfor LEN = 10 to 10\n    w := g(close) + LEN * 0\n",
                 "w", THREE_TIMES, id="loop-of-the-script"),
    # The calls write the parameter's name. Twice: three times the close, 10 and 1.
    pytest.param("f(float LEN, int more = 1) => g(close) + LEN + more\n"
                 "method m(float x, float LEN, int more = 1) => g(x) + LEN + more\n",
                 "f(LEN = 10) + close.m(LEN = 10)", (40, 58, 76, 112), id="written-by-name"),
    pytest.param("h() => g(close)\nf(float LEN) => h() + LEN * 0\n", "f(10)", THREE_TIMES,
                 id="through-a-second-function"),
    pytest.param('f(float LEN) => request.security(syminfo.tickerid, "", g(close)) + LEN * 0\n',
                 "f(10)", THREE_TIMES, id="payload"),
    # The average of the last three closes, once there are three.
    pytest.param("mean(float x, simple int n = LEN) => nz(ta.sma(x, n))\n"
                 "f(simple int LEN) => mean(close) + LEN * 0\n", "f(10)", (0, 0, 6, 10),
                 id="length-of-an-average"),
    pytest.param("f(float LEN) => lengths.g(close) + LEN * 0\n", "f(10)", (15, 30, 45, 75),
                 id="library"),
    # A field's default can name a built-in variable only.
    pytest.param("type Kept\n    float price = close\nf(float close) =>\n    kept = Kept.new()\n"
                 "    kept.price + close * 0\n", "f(10)", CLOSES, id="field"),
))
def test_a_default_reads_the_names_around_its_function(lines, call, shown):
    cpp = transpile(
        f'{HEAD}{lines}v = {call}\nr = request.security(syminfo.tickerid, "", {call})\n',
        libraries=LIBRARIES)
    rows = oracle.per_bar_rows(
        run_emitted_tu(cpp, oracle.per_bar_driver(("v", "r"), closes=CLOSES), opt="-O0",
                       label="names in defaults"),
        2, len(CLOSES))
    # On the chart, and in a request for the chart's own timeframe.
    assert rows == [(value, value) for value in shown]


SCRIPT = '//@version=6\nstrategy("No defaults")\n'


# Recorded on TradingView for a variable of a function and for both quotients. The mark ``^`` stands
# in front of the default.
@pytest.mark.parametrize("lines", (
    pytest.param("size = 3\ng(float x, int n = ^size) => x * n\nv = g(close)", id="variable"),
    pytest.param("size = input.int(3)\ng(float x, int n = ^size) => x * n\nv = g(close)",
                 id="input"),
    pytest.param("size = 3\nmethod g(float x, int n = ^size) => x * n\nv = close.g()",
                 id="variable-of-a-method"),
    pytest.param("g(float x, int n = ^5 / 2) => x * n\nv = g(close)", id="quotient"),
    pytest.param("type Part\n    int size = ^5 / 2\npart = Part.new()", id="quotient-of-a-field"),
))
def test_a_default_that_nobody_wrote_out_is_refused(lines):
    before, after = f"{SCRIPT}{lines}\n".split("^")
    with pytest.raises(CompileError) as refused:
        transpile(before + after)
    diagnostic, = refused.value.diagnostics
    above = before.split("\n")
    assert (diagnostic.code, diagnostic.message) == (
        "PF-E2087", "The default value cannot be a function, variable or calculation.")
    assert (diagnostic.location.line, diagnostic.location.col) == (len(above), len(above[-1]) + 1)


# Nothing is recorded for these.
@pytest.mark.parametrize("lines", (
    pytest.param("size = 3\nleftAlone(float x, int n = size) => x * n\nplot(size)",
                 id="a-function-that-nothing-calls"),
    pytest.param("g(float x, int n = 1 + 2) => x * n\nplot(g(close))", id="sum"),
    pytest.param("g(float x, int n = 60 * 1000) => x * n\nplot(g(close))", id="product"),
    pytest.param("type Part\n    int size = 60 * 1000\npart = Part.new()\nplot(part.size)",
                 id="product-of-a-field"),
))
def test_any_other_default_is_taken_as_before(lines):
    assert transpile(f"{SCRIPT}{lines}\n")
