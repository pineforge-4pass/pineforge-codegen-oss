"""A built-in that gives nothing is refused where its value is needed.

``x = strategy.close("L")`` became a number set to a ``void`` call, which no C++
compiler takes, so no release ran such a program. The refusal names the call and
its place. What ran before still translates.
"""

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.errors import CompileError

HEADER = '//@version=6\nstrategy("Calls without a value")\n'


@pytest.mark.parametrize("body, line, col, name", (
    pytest.param('x = strategy.close("L")\n', 3, 5, "strategy.close", id="declaration"),
    pytest.param('var x = strategy.entry("L", strategy.long)\n', 3, 9, "strategy.entry", id="var"),
    pytest.param('x = 0.0\nx := strategy.close_all()\n', 4, 6, "strategy.close_all",
                 id="reassignment"),
    pytest.param('f() =>\n    x = runtime.error("no")\n    x\nf()\n', 4, 9, "runtime.error",
                 id="local"),
    pytest.param('a = array.new<float>(1, 0.0)\nx = array.push(a, close)\n', 4, 5, "array.push",
                 id="array-function"),
    pytest.param('a = array.new<float>(1, 0.0)\nx = a.clear()\n', 4, 5, "a.clear",
                 id="array-method"),
    pytest.param('m = map.new<string, float>()\nx = m.clear()\n', 4, 5, "m.clear", id="map-method"),
    pytest.param('m = matrix.new<float>(1, 1, 0.0)\nx = matrix.fill(m, 1.0)\n', 4, 5,
                 "matrix.fill", id="matrix-function"),
    pytest.param('b = label.new(bar_index, close)\nx = b.delete()\n', 4, 5, "b.delete",
                 id="drawing-method"),
    pytest.param('x = 1 + strategy.cancel_all()\n', 3, 9, "strategy.cancel_all", id="operand"),
    pytest.param('x = nz(log.info("a"))\n', 3, 8, "log.info", id="argument"),
    pytest.param('x = close > open ? strategy.close("L") : 1.0\n', 3, 20, "strategy.close",
                 id="choice"),
))
def test_a_call_without_a_value_is_refused_as_a_value(body, line, col, name):
    with pytest.raises(CompileError) as refused:
        transpile(HEADER + body)
    [error] = [d for d in refused.value.diagnostics if d.code == "PF-E2150"]
    assert (error.location.line, error.location.col) == (line, col)
    assert error.args == {"name": name}


@pytest.mark.parametrize("body", (
    pytest.param('f() =>\n    strategy.close("L")\nx = f()\nplot(x)\n', id="end-of-a-function"),
    pytest.param('switch\n    close > open => strategy.close("A")\n    => strategy.close("B")\n',
                 id="arms"),
    pytest.param('close > open ? strategy.close("A") : strategy.close("B")\n',
                 id="choice-on-a-line"),
    # Its value is the first array.
    pytest.param('a = array.new<float>(1, 0.0)\nb = array.concat(a, a)\nplot(array.size(b))\n',
                 id="concat"),
    pytest.param('method push(array<int> self) => self, 12\n'
                 'a = array.new<int>(1, 0)\nx = a.push()\nplot(x)\n', id="method-of-the-script"),
    pytest.param('p = plot(close)\n', id="plot"),
))
def test_what_ran_before_still_translates(body):
    assert transpile(HEADER + body)
