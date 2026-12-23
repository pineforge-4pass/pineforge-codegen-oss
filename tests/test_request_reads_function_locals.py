"""The expression of a request reads a variable of the function that holds it.

``f() =>`` / ``twice = close * 2`` / ``request.security(..., "60", twice)``
asks for ``close * 2`` on the 60-minute bars. The function that computes a
request's expression is not ``f``, so the generated C++ has to work ``twice``
out there, by the lines of ``f`` above the request. The counter of a loop has no
one value for the request and is refused at its place.
"""

import pytest

from pineforge_codegen import CompileError, transpile
from tests._compile import run_emitted_tu
from tests.test_empty_symbol_request import DRIVER
from tests.test_security_series_timeframe import requested_body


HEADER = '//@version=6\nstrategy("variables of a function")\n'


def _ask(expression: str, timeframe: str = "15") -> str:
    return f'request.security(syminfo.tickerid, "{timeframe}", {expression})\n'


# The driver's three 15-minute bars start at midnight. They open at 100, 101
# and 102 and close at 101, 102 and 103; it prints ``observed`` after the last.
@pytest.mark.parametrize("body, expected", [
    # 103 * 2.
    pytest.param("f() =>\n    twice = close * 2\n    " + _ask("twice")
                 + "observed = f()\n", "206", id="value"),
    # 102 + 103. Pine takes a method only when its body reads the first parameter.
    pytest.param("method raised(float price) =>\n    both = price + close\n    " + _ask("both")
                 + "observed = open.raised()\n", "205", id="in a method"),
    # 102 * 2 + 1: each variable stands for what it holds.
    pytest.param("f() =>\n    twice = open * 2\n    more = twice + 1\n    " + _ask("more")
                 + "observed = f()\n", "205", id="through another variable"),
    # The argument is the open: 102 + 1.
    pytest.param("f(price) =>\n    more = price + 1\n    " + _ask("more")
                 + "observed = f(open)\n", "103", id="reads a parameter"),
    # 103 * 2 - 102 * 2.
    pytest.param("f() =>\n    twice = close * 2\n    step = twice - twice[1]\n    " + _ask("step")
                 + "observed = f()\n", "2", id="reads an earlier value"),
    # The three bars fill one bar of 45 minutes: the count is 1 there and 3 on
    # the chart. TradingView counts the requested bars; its recording is
    # replayed in test_e2e_security_bar_index.py.
    pytest.param("f() =>\n    count = bar_index + 1\n    " + _ask("count", "45")
                 + "observed = f()\n", "1", id="counts the requested bars"),
    # Every bar closes 1 above its open: (1 + 2) * 10. The function that asks
    # twice is asked for as well.
    pytest.param("f() =>\n    gain = " + _ask("close - open") + "    more = " + _ask("gain + 2")
                 + "    more * 10\nobserved = " + _ask("f()"), "30", id="holds a request"),
    # 103 * 2 + 1.
    pytest.param("f() =>\n    twice = close * 2\n    twice := twice + 1\n    " + _ask("twice")
                 + "observed = f()\n", "207", id="written again"),
    # 103 * 2.
    pytest.param("pair() => [close * 2, open]\nf() =>\n    [twice, first] = pair()\n    "
                 + _ask("twice") + "observed = f()\n", "206", id="element of a tuple"),
    # The highest close, 103, and the 1 of ``g`` after three more: 103 + 4. Each
    # function keeps a ``top`` of its own.
    pytest.param("f() =>\n    var float top = 0.0\n    top := math.max(top, close)\n    "
                 + _ask("top") + "g() =>\n    var float top = 1.0\n    top += 1\n    top\n"
                 "observed = f() + g()\n", "107", id="kept by two functions"),
])
def test_a_request_reads_a_variable_of_its_function(body, expected):
    out = run_emitted_tu(transpile(HEADER + body), DRIVER.replace("SETUP", ""), opt="-O0",
                         label="variable of the requesting function")
    assert out.strip() == expected


def test_chart_history_in_the_choice_does_not_supply_the_requested_value():
    cpp = transpile(HEADER + """reading() =>
    int shift = bar_index % 11
    span = shift > shift[1] ? "180" : "300"
    request.security(syminfo.tickerid, span, shift + 2)
value = reading()
if value > 8
    strategy.entry("Long", strategy.long)
""")
    # Only the choice reads the chart's history. Each expression counts
    # its own bars, as if it had been written directly in the request.
    for site in (0, 1):
        body = requested_body(cpp, site)
        assert f"_sec{site}_bar_index_" in body and "shift" not in body


def test_chosen_timeframe_counts_requested_bars_inside_a_function():
    source = HEADER + """reading(string span) =>
    int shift = bar_index % 11
    request.security(syminfo.tickerid, span, shift + 2)
span = volume > volume[1] ? "180" : "300"
value = reading(span)
if value > 8
    strategy.entry("Long", strategy.long)
"""
    # Volume rises and falls on alternate bars. Run long enough for both
    # requested bar counts to wrap around at eleven.
    driver = r"""
#include <iostream>
struct Chart : GeneratedStrategy {
    void on_source_bar(const pineforge::Bar& bar) override {
        GeneratedStrategy::on_source_bar(bar);
        std::cout << span << ' ' << value << '\n';
    }
};
int main() {
    Chart strategy;
    pineforge::Bar bars[240];
    for (int i = 0; i < 240; ++i)
        bars[i] = {100, 102, 99, 101, 10.0 + i % 2, 1704067200000LL + i * 900000LL};
    strategy.run(bars, 240, "15", "15");
    if (!strategy.last_error().empty()) throw std::runtime_error(strategy.last_error());
}
"""
    def rows(script):
        out = run_emitted_tu(transpile(script), driver, opt="-O0", label="chosen timeframe")
        result = [line.split() for line in out.splitlines()]
        assert len(result) == 240, f"NOT COMPARED: expected 240 chart bars, got {len(result)}"
        return result

    actual = rows(source)
    expected = rows(source.replace("shift + 2", "bar_index % 11 + 2"))
    assert [span for span, _ in expected] == ["300", "180"] * 120
    assert len({value for _, value in expected}) > 2
    assert actual == expected


# A variable of the script with the counter's name does not stand for it.
@pytest.mark.parametrize("above", ["", "i = 2\n", "i = input.int(2)\n"])
@pytest.mark.parametrize("expression", ["close * i", "close[i]"])
def test_the_counter_of_a_loop_is_refused_at_its_place(above, expression):
    with pytest.raises(CompileError) as refused:
        transpile(HEADER + above + "observed = 0.0\nfor i = 1 to 3\n    observed += "
                  + _ask(expression))
    [found] = refused.value.diagnostics
    assert (found.message, found.location.line) == (
        "the payload reads 'i' on the chart's bar", 5 + above.count("\n"))


def test_a_parameter_without_a_value_is_refused_beside_a_variable_of_its_name():
    with pytest.raises(CompileError) as refused:
        transpile(HEADER + "k = 2\nasked(int k) => " + _ask("close[k]")
                  + "observed = 0.0\nfor n = 0 to 2\n    observed += asked(n)\n")
    [found] = refused.value.diagnostics
    assert found.location.line == 4
    assert found.message.startswith(
        "PineForge cannot evaluate the argument for parameter 'k' of 'asked' on the requested bars")
