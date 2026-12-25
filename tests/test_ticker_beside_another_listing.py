"""A request of ``syminfo.ticker`` on a chart that isn't TradingView's market for that ticker.

The host can tell which listing TradingView takes for it (``pro_name`` in the symbol data). On a
chart of another one the chart's own bars aren't those that the script asks for, so the run asks the
engine once, before it registers anything, and stops. Where nobody has told a listing it goes on,
with the converter's warning (tests/test_ticker_without_its_exchange.py).
"""

import pytest

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu


HEAD = '//@version=6\nstrategy("A ticker beside another listing")\n'
QUESTION = "pineforge::source::PineStrategyHost::names_chart_symbol(syminfo_.ticker)"


@pytest.mark.parametrize("lines, call, line", [
    pytest.param('there = request.security(syminfo.ticker, "D", close)\nplot(there)\n',
                 'request.security(syminfo.ticker, "D", ...)', 3, id="written"),
    pytest.param('symbol = syminfo.ticker\nthere = request.security(symbol, "D", close)\nplot(there)\n',
                 'request.security(symbol, "D", ...)', 4, id="a-name"),
    pytest.param('parts = request.security_lower_tf(syminfo.ticker, "1", close)\nplot(parts.size())\n',
                 'request.security_lower_tf(syminfo.ticker, "1", ...)', 3, id="an-array"),
    pytest.param('daily(symbol) => request.security(symbol, "D", close)\n'
                 'own = daily(syminfo.tickerid)\nthere = daily(syminfo.ticker)\nplot(own + there)\n',
                 'request.security(', 3, id="one-of-two-calls"),
    pytest.param('week = request.security(syminfo.ticker, "W", close)\n'
                 'day = request.security(syminfo.ticker, "D", close)\nplot(week + day)\n',
                 'request.security(syminfo.ticker, "W", ...)', 3, id="two-requests"),
    pytest.param('there = request.security(syminfo.tickerid, "D", '
                 'request.security(syminfo.ticker, "W", close))\nplot(there)\n',
                 'request.security(syminfo.ticker, "W", ...)', 3, id="inside-a-request"),
    pytest.param('there = request.security(ticker.heikinashi(syminfo.ticker), "D", close)\n'
                 'plot(there)\n',
                 'request.security(ticker.heikinashi(syminfo.ticker)', 3, id="its-heikin-ashi-candles"),
    # Only the bar tells this timeframe, so the script makes the request while it runs.
    pytest.param('there = request.security(syminfo.ticker, str.tostring(1 + bar_index), close)\n'
                 'plot(there)\n',
                 'request.security(syminfo.ticker, ', 3, id="while-the-script-runs"),
])
def test_the_run_asks_once_before_it_registers_a_request(lines, call, line):
    cpp = transpile(HEAD + lines)
    setup = cpp.split("    void configure_security_evaluators() override {\n")[1].split("\n    }\n")[0]
    asked, stop, cleared = setup.split("\n")[:3]
    assert asked == f"        if (!{QUESTION})"
    function, written = call.partition("(")[0], call.replace('"', '\\"')
    assert stop.startswith(f'            _PF_OTHER_SYMBOL_STOP("{function}", nullptr, "{written}'), stop
    assert f'", {line}, (std::string("This script requests \'") + syminfo_.ticker + ' in stop, stop
    assert cleared == "        security_eval_states_.clear();"
    assert cpp.count(QUESTION) == 1


@pytest.mark.parametrize("lines", [
    pytest.param('there = request.security(syminfo.tickerid, "D", close)\nplot(there)\n', id="the-id"),
    pytest.param('there = request.security("", "D", close)\nplot(there)\n', id="an-empty-text"),
    # The run looks such a symbol up itself, the ticker as well.
    pytest.param('other = input.bool(false, "Other")\n'
                 'there = request.security(other ? "TEST:OTHER" : syminfo.ticker, "D", close)\n'
                 'if there > close\n    strategy.entry("Long", strategy.long)\n',
                 id="beside-another-symbol"),
    pytest.param('daily() => request.security(syminfo.ticker, "D", close)\nplot(close)\n',
                 id="in-a-function-that-nothing-calls"),
    pytest.param('there = request.security(syminfo.tickerid, "D", str.length(syminfo.ticker))\n'
                 'plot(there)\n', id="as-a-value"),
    pytest.param('plot(str.length(syminfo.ticker))\n', id="without-a-request"),
])
def test_no_other_script_asks(lines):
    assert QUESTION not in transpile(HEAD + lines)


STOPPED = (
    "other_symbol_request\nThis script requests 'ABC' without its exchange, and the chart isn't the market "
    "that TradingView takes for it. Write syminfo.tickerid for the chart's own market, or the full id of "
    "the other one.")


@pytest.mark.parametrize("told, expected", [
    pytest.param("", "12", id="nothing"),
    pytest.param('strategy.set_syminfo_string("pro_name", "TEST:ABC");', "12", id="the-chart-itself"),
    pytest.param('strategy.set_syminfo_string("pro_name", "MAIN:ABC");', STOPPED, id="another-listing"),
    pytest.param('strategy.set_symbol_facts("MAIN:ABC", "pro_name", "MAIN:ABC");\n'
                 '    strategy.set_symbol_facts("MAIN:ABC", "canonical", "MAIN:ABC");', STOPPED,
                 id="another-listing-in-the-data-of-a-request"),
])
def test_the_run_stops_on_a_chart_of_another_listing(told, expected):
    cpp = transpile(HEAD + 'there = request.security(syminfo.ticker, "1", close)\n'
                    'if there > 0\n    strategy.entry("Long", strategy.long)\n')
    driver = r'''
#include <iostream>
int main() {
    GeneratedStrategy strategy;
    strategy.set_syminfo_string("tickerid", "TEST:ABC");
    strategy.set_syminfo_string("ticker", "ABC");
    TOLD
    Bar bars[] = {
        Bar{10, 12, 9, 11, 1, 1743465600000LL},
        Bar{11, 14, 10, 13, 1, 1743465660000LL},
        Bar{13, 14, 11, 12, 1, 1743465720000LL},
    };
    strategy.run(bars, 3, "1", "1");
    // The close of the last bar, or what the run stopped with.
    if (strategy.last_error().empty()) std::cout << strategy.there;
    else std::cout << pineforge::run_failure_code_of(strategy) << '\n' << strategy.last_error();
}
'''.replace("TOLD", told)
    assert run_emitted_tu(cpp, driver, opt="-O0", label="ticker_beside_another_listing") == expected
