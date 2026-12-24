"""A request inside another request runs on the bars of the outer one.

``before() => request.security(syminfo.tickerid, "", close[1])`` asked for in
``request.security(syminfo.tickerid, "60", before())`` is the close of the hour
before: the whole expression runs there as on a chart of 60 minutes. It is
recorded on TradingView. The bars here are made up: twelve of 15 minutes from
midnight, and the k-th one closes at k.
"""

import pytest

from pineforge_codegen import transpile_full
from pineforge_codegen.errors import CompileError
from tests._compile import compile_cpp, run_emitted_tu

HEADER = '//@version=6\nstrategy("requests inside requests")\n'
BEFORE = 'before() => request.security(syminfo.tickerid, "", close[1])\n'
STEPS = """steps() =>
    float s = 0.0
    for i = 1 to 3
        s := ta.cum(i)
    s
"""

COUNT = "count(array<float> v) => na(v) ? -1 : array.size(v)\n"

# What each chart bar reads.
TAPE = """
var string tape = ""
tape += (na(v) ? "na" : str.tostring(v)) + " "
if bar_index == 11
    strategy.entry("L", strategy.long, comment = tape)
"""

DRIVER = r'''
#include <iostream>
#include <vector>
int main() {
    GeneratedStrategy strategy;
    std::vector<pineforge::Bar> bars;
    for (int k = 1; k <= 12; ++k) {
        const double close = k;
        bars.push_back({close, close, close, close, 1.0, 1704067200000LL + (k - 1) * 900000LL});
    }
    strategy.run(bars.data(), 12, "15", "15");
    std::cout << strategy.last_error() << strategy.tape;
}
'''


@pytest.mark.parametrize("body, reads", [
    # The hour ends with the chart's fourth, eighth and twelfth bar.
    pytest.param(BEFORE + 'v = request.security(syminfo.tickerid, "60", before())\n',
                 "na na na na na na na 4 4 4 4 8", id="in a function"),
    pytest.param('v = request.security(syminfo.tickerid, "60",'
                 ' request.security(syminfo.tickerid, "", close[1]))\n',
                 "na na na na na na na 4 4 4 4 8", id="written in place"),
    pytest.param(BEFORE + 'v = request.security(syminfo.tickerid, "60", before(),'
                 ' lookahead = barmerge.lookahead_on)\n',
                 "na na na na 4 4 4 4 8 8 8 8", id="with lookahead"),
    # The chart keeps its own b beside it: the close of the chart bar before.
    pytest.param('b = request.security(syminfo.tickerid, timeframe.period, close[1])\n'
                 'v = request.security(syminfo.tickerid, "60", b) * 100 + b\n',
                 "na na na na na na na 407 408 409 410 811", id="in a variable"),
    # Only the chart has a position. None is open, and the first hour has no b.
    pytest.param('b = request.security(syminfo.tickerid, "", close[1])\n'
                 'v = request.security(syminfo.tickerid, "60", nz(b, strategy.position_size))\n',
                 "na na na 0 0 0 0 4 4 4 4 8", id="in a variable beside the position"),
    pytest.param('type Pair\n    float first\n'
                 'p = request.security(syminfo.tickerid, "", Pair.new(close[1]))\n'
                 'v = request.security(syminfo.tickerid, "60", p.first)\n',
                 "na na na na na na na 4 4 4 4 8", id="in a field of an object"),
    # The last hour of the first two, and the hour before it.
    pytest.param(BEFORE + 'last() => request.security(syminfo.tickerid, "60", before())\n'
                 'v = request.security(syminfo.tickerid, "120", last())\n',
                 "na na na na na na na 4 4 4 4 4", id="inside a second one"),
    # The first of the hour's bars times ten, and how many there are.
    pytest.param('parts() =>\n'
                 '    closes = request.security_lower_tf(syminfo.tickerid, "15", close)\n'
                 '    closes.get(0) * 10 + closes.size()\n'
                 'v = request.security(syminfo.tickerid, "60", parts())\n',
                 "na na na 14 14 14 14 54 54 54 54 94", id="an array"),
    pytest.param('closes = request.security_lower_tf(syminfo.tickerid, "15", close)\n'
                 'v = request.security(syminfo.tickerid, "60", closes.get(0) * 10 + closes.size())\n',
                 "na na na 14 14 14 14 54 54 54 54 94", id="an array in a variable"),
    # Each pass starts from the sum that the hour before left: the last adds 3.
    pytest.param(STEPS + 'inner() => request.security(syminfo.tickerid, "", steps())\n'
                 'v = request.security(syminfo.tickerid, "60", inner())\n',
                 "na na na 3 3 3 3 6 6 6 6 9", id="a loop that keeps state"),
])
def test_an_inner_request_reads_the_bars_of_the_outer_one(body, reads):
    cpp = transpile_full(HEADER + body + TAPE)["cpp"]
    assert run_emitted_tu(cpp, DRIVER, opt="-O0", label="request inside a request").split() \
        == reads.split()


def _array(timeframe, ignore="true", symbol="syminfo.tickerid"):
    timeframe = f'"{timeframe}"' if isinstance(timeframe, int) else timeframe
    return (f"request.security_lower_tf({symbol}, {timeframe}, close,"
            f" ignore_invalid_timeframe = {ignore})")


# Recorded on TradingView: an array of a larger timeframe is na, for which count() gives -1.
@pytest.mark.parametrize("body, reads", [
    # The first hour ends with the fourth bar and has four quarters, but no two hours.
    pytest.param(f"parts() =>\n    a = {_array(120)}\n    b = {_array(15)}\n"
                 "    count(a) * 10 + count(b)\n"
                 'v = request.security(syminfo.tickerid, "60", parts())\n',
                 ["na"] * 3 + ["-6"] * 9, id="inside an hour"),
    # The hour's own timeframe is not larger: the array holds the hour itself.
    pytest.param(f"a = {_array('timeframe.period')}\n"
                 'v = request.security(syminfo.tickerid, "60", count(a))\n',
                 ["na"] * 3 + ["1"] * 9, id="inside an hour, from a variable"),
    pytest.param(f"a = {_array(30)}\nv = count(a)\n", ["-1"] * 12, id="on the chart"),
    pytest.param(f"a = {_array(15)}\nv = count(a)\n", ["1"] * 12, id="the chart's own timeframe"),
    pytest.param(f"ignore = input.bool(true)\na = {_array(30, 'ignore')}\nv = count(a)\n",
                 ["-1"] * 12, id="with an input"),
    pytest.param(f"v = na({_array(30)}) ? -1 : 0\n", ["-1"] * 12, id="without a name"),
    # Nobody handed in bars of this symbol. None are asked for.
    pytest.param('other = "PF:A"\n' f"a = {_array(30, symbol='other')}\nv = count(a)\n",
                 ["-1"] * 12, id="of another symbol"),
    pytest.param('frame = close > 6 ? "30" : "15"\n' f"a = {_array('frame')}\nv = count(a)\n",
                 ["1"] * 6 + ["-1"] * 6, id="a timeframe that changes"),
    pytest.param(f"type Held\n    array<float> closes\ngiven() => {_array(30)}\n"
                 f"both() => [{_array(30)}, close]\nheld = Held.new({_array(30)})\n"
                 "[part, _] = both()\n"
                 "v = count(given()) * 100 + count(held.closes) * 10 + count(part)\n",
                 ["-111"] * 12, id="handed on by a result, a field and a tuple"),
    # The array that is not na has two names and is a row of a matrix.
    pytest.param(f"a = {_array(15)}\nm = matrix.new<float>(0, 1)\nm.add_row(0, a)\n"
                 f"b = a\nb.push(0.0)\nv = m.rows() * 100 + a.size() * 10 + count({_array(30)})\n",
                 ["119"] * 12, id="beside an array with two names"),
    # One cell of 1 with the k-th close: 1 + k, 1 - k and 1 * k.
    pytest.param(f"a = {_array(15)}\nm = matrix.new<float>(1, 1, 1.0)\n"
                 "v = matrix.sum(m, a).get(0, 0) - matrix.diff(m, a).get(0, 0)"
                 " + array.get(matrix.mult(m, a), 0) * 100\n",
                 [str(102 * k) for k in range(1, 13)], id="as the one column beside a matrix"),
])
def test_an_array_of_a_larger_timeframe_is_na_where_the_script_asks_for_that(body, reads):
    cpp = transpile_full(HEADER + COUNT + body + TAPE)["cpp"]
    assert run_emitted_tu(
        cpp, DRIVER, opt="-O0", label="array of a larger timeframe").split() == reads


@pytest.mark.parametrize("body, error", [
    pytest.param(f"a = {_array(30, 'false')}\nv = array.size(a)\n",
                 "must be finer than script timeframe", id="without asking for na"),
    # TradingView stops at the size of an array that is na. An empty one has size 0.
    pytest.param(f"a = {_array(30)}\nv = array.size(a)\n",
                 "Cannot call array methods when id of array is na.", id="the size of na"),
])
def test_an_array_of_a_larger_timeframe_stops_the_run(body, error):
    cpp = transpile_full(HEADER + body + TAPE)["cpp"]
    assert error in run_emitted_tu(cpp, DRIVER, opt="-O0", label="array of a larger timeframe")


def test_arrays_of_a_tuple_stop_the_run_with_a_warning():
    # No recording shows what a request of several arrays gives then.
    result = transpile_full(HEADER + """[a, b] = request.security_lower_tf(syminfo.tickerid, "30",
     [open, close], ignore_invalid_timeframe = true)
v = array.size(a) + array.size(b)
""" + TAPE)
    warning, = (d for d in result["diagnostics"] if d.code == "PF-W1557")
    assert warning.args == {
        "name": "request.security_lower_tf", "parameter": "ignore_invalid_timeframe"}
    assert "must be finer than script timeframe" in run_emitted_tu(
        result["cpp"], DRIVER, opt="-O0", label="tuple of arrays of a larger timeframe")


@pytest.mark.parametrize("body", [
    pytest.param(BEFORE + 'v = request.security(ticker.heikinashi(syminfo.tickerid), "60",'
                 ' before())\n', id="in Heikin-Ashi bars"),
    pytest.param('b = request.security(syminfo.tickerid, "", close[1])\n'
                 'v = request.security("PF:A", "60", b)\n', id="in another symbol"),
    pytest.param('b = request.security("PF:A", timeframe.period, close[1])\n'
                 'v = request.security(syminfo.tickerid, "60", b)\n', id="of another symbol"),
])
def test_an_inner_request_of_other_bars_stays_on_the_chart_with_a_warning(body):
    result = transpile_full(HEADER + body + 'if v > 5\n    strategy.entry("L", strategy.long)\n')
    assert [d.location.line for d in result["diagnostics"] if d.code == "PF-W3016"] == [3]
    assert "_runtime_request_" not in result["cpp"]
    compile_cpp(result["cpp"], label="an inner request on the chart's bars")


def test_a_loop_that_keeps_state_is_refused_inside_heikin_ashi_bars():
    source = HEADER + STEPS + """inner() => request.security(syminfo.tickerid, "", steps())
v = request.security(ticker.heikinashi(syminfo.tickerid), "60", inner())
""" + TAPE
    with pytest.raises(CompileError) as refused:
        transpile_full(source)
    assert [(d.code, d.location.line) for d in refused.value.diagnostics] == [("PF-E3030", 6)]


def test_an_object_of_the_chart_is_refused_inside_heikin_ashi_bars():
    source = HEADER + """type Pair
    float first
p = request.security(syminfo.tickerid, "", Pair.new(close[1]))
v = request.security(ticker.heikinashi(syminfo.tickerid), "60", p.first)
""" + TAPE
    with pytest.raises(CompileError) as refused:
        transpile_full(source)
    assert [(d.message, d.location.line) for d in refused.value.diagnostics] == [
        ("the payload reads 'p' on the chart's bar", 6)]
