"""``calc_bars_count``: a request reads only the last bars of its series.

``request.security`` refused the argument by its name, and
``request.security_lower_tf`` took it and read every bar. Recorded on
TradingView for both: the first of the last N requested bars is bar 0 of the
expression, and before it a value is na and an array is empty. The engine cuts
the bars; the script's count is told to it with the request's registration.
"""

import re

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.errors import CompileError
from tests._compile import compile_cpp, run_emitted_tu


HEAD = '//@version=6\nstrategy("last bars of a request")\n'
HOURS = 'request.security(syminfo.tickerid, "60", close, calc_bars_count = {})'
PARTS = 'request.security_lower_tf(syminfo.tickerid, "5", close, {})'
OTHER = ('price = request.security("AAA:YYY", "60", close, calc_bars_count = 4)\n'
         'if price > open\n    strategy.entry("Entry", strategy.long)\n')


def _counts(body: str) -> list[str]:
    """The request and the count of every limit, each after its registration."""
    registered, counts = set(), []
    for line in transpile(HEAD + body).splitlines():
        if match := re.search(r"register_security\w*_eval\((\d+), ", line):
            registered.add(match[1])
        if match := re.fullmatch(
                r" +pineforge::source::PineStrategyHost::limit_security_bars\((\d+), (.*)\);", line):
            assert match[1] in registered, line
            counts.append(f"{match[1]}, {match[2]}")
    return counts


@pytest.mark.parametrize("body, counts", [
    pytest.param("a = " + HOURS.format(4), ["0, 4"], id="number"),
    pytest.param("n = 4\na = " + HOURS.format("n"), ["0, 4"], id="name"),
    pytest.param('n = input.int(4, "Bars")\na = ' + HOURS.format("n"),
                 ['0, get_input_int("Bars", 4)'], id="input"),
    pytest.param("f(n) => " + HOURS.format("n") + "\na = f(4)\nb = f(6)",
                 ["0, 4", "1, 6"], id="helper parameter"),
    pytest.param('f(tf) => request.security(syminfo.tickerid, tf, close, calc_bars_count = 4)\n'
                 'a = f("60")\nb = f("240")', ["0, 4", "1, 4"], id="helper timeframe"),
    pytest.param('a = request.security(syminfo.tickerid, close > open ? "60" : "240", close,'
                 ' calc_bars_count = 4)', ["0, 4", "1, 4"], id="timeframe out of two"),
    pytest.param("a = " + PARTS.format("calc_bars_count = 7"), ["0, 7"], id="array"),
    pytest.param("a = " + PARTS.format("false, syminfo.currency, false, 7"), ["0, 7"],
                 id="array, seventh argument"),
    pytest.param(OTHER, ["0, 4"], id="another symbol"),
    pytest.param('a = request.security(syminfo.tickerid, "60", close)', [], id="no count"),
])
def test_the_registration_tells_the_count(body, counts):
    assert _counts(body + "\n") == counts


def test_a_name_of_a_block_counts_inside_an_expression_too():
    lines = ("n = 2\n", "a = " + HOURS.format("n * 2") + "\n")
    counts = _counts("".join(lines))
    assert len(counts) == 1
    # The same two lines in a block: the name has its value there, not on the script's level. A count
    # that is worked out, as here, isn't recorded.
    assert _counts("if close > open\n" + "".join(f"    {line}" for line in lines)) == counts


def test_a_timeframe_of_each_bar_tells_the_count_to_its_reader():
    # str.tostring(1 + bar_index) has no closed list of values: the request is made on the bar.
    cpp = transpile(HEAD + "a = request.security(syminfo.tickerid, str.tostring(1 + bar_index), close,"
                    " calc_bars_count = 4)\n")
    assert "make_runtime_security_cursor(tf, lookahead, gaps, lower, heikinashi, count)" in cpp
    assert "std::make_unique<_RuntimeSec0>(this, tf, lookahead, gaps, false, false, 4)" in cpp
    compile_cpp(cpp, label="last bars of a timeframe of each bar")


@pytest.mark.parametrize("request_call", [
    HOURS.format("close > open ? 4 : 5"), PARTS.format("calc_bars_count = bar_index"),
])
def test_a_count_of_each_bar_is_refused(request_call):
    # TradingView takes a simple int. The qualifier check names the call and parameter.
    # expectation corrected: "is not a value fixed before the first bar" -> its message,
    # because it checks the arguments of every built-in function now, and it comes first.
    name = request_call.split("(", 1)[0]
    message = f"Cannot call '{name}' with a series argument for simple parameter 'calc_bars_count'."
    with pytest.raises(CompileError, match=re.escape(message)):
        transpile(HEAD + "a = " + request_call + "\n")


SCRIPT = HEAD + """\
hours(int bars) => request.security(syminfo.tickerid, "60", bar_index, calc_bars_count = bars)
few = hours(4)
more = hours(6)
parts = request.security_lower_tf(syminfo.tickerid, "5", bar_index, calc_bars_count = 7)
shown(float v) => na(v) ? "-" : str.tostring(v)
part = parts.size() > 0 ? parts.first() : na
observed = shown(few) + " " + shown(more) + " " + shown(parts.size()) + " " + shown(part)
"""

# Build the 96 chart bars from five-minute bars so the last seven intrabars
# are present in the feed. The day is made up, Tuesday, 22 October 2030, and
# its last chart bar opens at 23:45.
DRIVER = r"""
#include <iostream>
struct Observer : GeneratedStrategy {
    void on_source_bar(const Bar& bar) override {
        GeneratedStrategy::on_source_bar(bar);
        std::cout << observed << '\n';
    }
};
int main() {
    Bar bars[288];
    for (int i = 0; i < 288; ++i) bars[i] = Bar{100.0, 101.0, 99.0, 100.0, 1.0, 1918857600000LL + i * 300000LL};
    Observer strategy;
    strategy.run(bars, 288, "5", "15");
    if (!strategy.last_error().empty()) {
        std::cerr << strategy.last_error();
        return 1;
    }
}
"""

# What the rule above gives, by the opening of the chart bar: both requests of an
# hour, the size and the first element of the array. The larger count holds for
# both hours, so 18:00 is bar 0 of six, and an hour shows with its last chart bar.
# The last seven bars of five minutes begin at 23:25.
SHOWN = {
    1830: "- - 0 -", 1845: "0 0 0 -", 1945: "1 1 0 -", 2045: "2 2 0 -", 2145: "3 3 0 -",
    2245: "4 4 0 -", 2300: "4 4 0 -", 2315: "4 4 1 0", 2330: "4 4 3 1", 2345: "5 5 3 4",
}


def test_a_run_reads_the_last_bars():
    rows = run_emitted_tu(transpile(SCRIPT), DRIVER, opt="-O0", label="last bars of a request").splitlines()
    assert len(rows) == 96
    assert {at: rows[(at // 100 * 60 + at % 100) // 15] for at in SHOWN} == SHOWN
