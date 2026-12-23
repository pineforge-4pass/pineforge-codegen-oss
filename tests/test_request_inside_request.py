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


def test_a_variable_read_beside_the_position_stays_on_the_chart_with_a_warning():
    # Only the chart has a position, so all of the call is worked out there.
    result = transpile_full(HEADER + """b = request.security(syminfo.tickerid, "", close[1])
v = request.security(syminfo.tickerid, "60", nz(b, strategy.position_size))
""" + TAPE)
    assert [d.location.line for d in result["diagnostics"] if d.code == "PF-W3016"] == [3]
    compile_cpp(result["cpp"], label="an inner request beside the position")


def test_a_loop_that_keeps_state_is_refused_inside_heikin_ashi_bars():
    source = HEADER + STEPS + """inner() => request.security(syminfo.tickerid, "", steps())
v = request.security(ticker.heikinashi(syminfo.tickerid), "60", inner())
""" + TAPE
    with pytest.raises(CompileError) as refused:
        transpile_full(source)
    assert [(d.code, d.location.line) for d in refused.value.diagnostics] == [("PF-E3030", 6)]


@pytest.mark.parametrize("symbol", ["syminfo.tickerid", "ticker.heikinashi(syminfo.tickerid)"])
def test_an_object_of_the_chart_is_refused_in_another_request(symbol):
    source = HEADER + f"""type Pair
    float first
p = request.security(syminfo.tickerid, "", Pair.new(close[1]))
v = request.security({symbol}, "60", p.first)
""" + TAPE
    with pytest.raises(CompileError) as refused:
        transpile_full(source)
    assert [(d.message, d.location.line) for d in refused.value.diagnostics] == [
        ("the payload reads 'p' on the chart's bar", 6)]
