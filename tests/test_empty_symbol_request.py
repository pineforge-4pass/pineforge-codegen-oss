"""An empty symbol string is the chart's own symbol, as on TradingView.

``request.security`` and ``request.security_lower_tf`` take it as the literal
``""``, as a constant that holds it or as an input that starts empty. A request
whose symbol only the run finds to be the chart's reads the chart as well.
"""

import pytest

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu
from tests.test_table_receiver_types import HEADER


CHART = "syminfo.tickerid"
# As wide as CHART, so both spellings leave every later token where it was.
EMPTY = '""'.ljust(len(CHART))

# Three 15-minute bars of PF:CHART from midnight; the last one closes at 103.
DRIVER = r'''
#include <iostream>
struct Chart : GeneratedStrategy {
    Chart() {
        syminfo_.tickerid = "PF:CHART";
        syminfo_.ticker = "CHART";
    }
};
int main() {
    Chart strategy;
    SETUP
    pineforge::Bar bars[] = {
        {100.0, 104.0, 99.0, 101.0, 10.0, 1743465600000LL},
        {101.0, 105.0, 98.0, 102.0, 11.0, 1743466500000LL},
        {102.0, 106.0, 97.0, 103.0, 12.0, 1743467400000LL},
    };
    try {
        strategy.run(bars, 3, "15", "15");
    } catch (const std::exception& error) {
        std::cout << "stopped: " << error.what();
        return 0;
    }
    if (!strategy.last_error().empty()) {
        std::cout << "stopped: " << strategy.last_error();
        return 0;
    }
    std::cout << strategy.observed << '\n';
}
'''

# The requested value places an order, so it has to come from real bars.
TRADE = 'if observed > 0\n    strategy.entry("L", strategy.long)\n'
INPUT = 's = input.symbol("", "Symbol")\nobserved = request.security(s, "15", close)\n'


def _code(body: str, symbol: str) -> list[str]:
    cpp = transpile(HEADER + body.replace("SYM", symbol))
    # The receipts the strategy returns spell the symbol as the script does.
    return [line for line in cpp.splitlines() if "checked_settings::receipt(" not in line]


def _run(body: str, setup: str = "") -> str:
    return run_emitted_tu(transpile(HEADER + body), DRIVER.replace("SETUP", setup),
                          opt="-O0", label="empty symbol").strip()


@pytest.mark.parametrize("body", [
    pytest.param('observed = request.security(SYM, "D", close)\n', id="security"),
    pytest.param('parts = request.security_lower_tf(SYM, "1", close)\n'
                 'observed = parts.size()\n', id="lower timeframe"),
    pytest.param('f() => request.security(SYM, "D", close)\nobserved = f()\n',
                 id="in a function"),
    pytest.param('f() =>\n    parts = request.security_lower_tf(SYM, "1", close)\n'
                 '    parts.size()\nobserved = f()\n', id="lower timeframe in a function"),
    pytest.param('observed = request.security(SYM, "D", request.security(SYM, "D", close))\n',
                 id="in a request"),
])
def test_an_empty_symbol_converts_as_the_chart_symbol(body):
    assert _code(body + TRADE, EMPTY) == _code(body + TRADE, CHART)


@pytest.mark.parametrize("body", [
    pytest.param('observed = request.security("", "15", close)\n', id="literal"),
    pytest.param('blank = ""\nobserved = request.security(blank, "15", close)\n',
                 id="constant"),
    pytest.param('f() => request.security("", "15", close)\nobserved = f()\n',
                 id="in a function"),
    pytest.param('f(s) => request.security(s, "15", close)\nobserved = f("")\n',
                 id="helper parameter"),
    pytest.param(INPUT, id="input"),
])
def test_an_empty_symbol_reads_the_chart(body):
    # The request asks for the chart's own 15 minutes: the last bar's close.
    assert _run(body + TRADE) == "103"


@pytest.mark.parametrize("before, symbol", [
    pytest.param('s = input.symbol("", "Symbol")\n', "s", id="input that starts empty"),
    pytest.param('other = input.bool(false, "Other")\n',
                 'other ? "PF:OTHER" : syminfo.tickerid', id="choice"),
    pytest.param("", '"PF:CHART"', id="ticker id"),
])
def test_a_symbol_the_run_finds_to_be_the_chart_counts_the_requested_bars(before, symbol):
    # The three bars fill one bar of 45 minutes: the count is 1 there and 3 on
    # the chart. TradingView counts the requested bars; its recording is
    # replayed in test_e2e_security_bar_index.py.
    body = f'{before}observed = request.security({symbol}, "45", bar_index + 1)\n'
    assert _run(body + TRADE) == "1"


def test_another_symbol_counts_its_own_bars():
    # PF:OTHER has one bar, in the chart's third quarter hour: its count is 1,
    # the chart's is 3.
    out = _run('observed = request.security("PF:OTHER", "15", bar_index + 1)\n' + TRADE, r'''
    const pineforge::Bar other[] = {{50.0, 52.0, 49.0, 51.0, 10.0, 1743467400000LL}};
    const std::int64_t closes[] = {1743468300000LL};
    strategy.set_symbol_feed("PF:OTHER", "15", other, closes, 1);''')
    assert out == "1"


def test_an_average_over_an_input_that_starts_empty_starts_with_a_mean():
    # Closes 101, 102 and 103 and a length of 2, so a new close weighs 2/3.
    # TradingView starts a requested average with the mean of the first values;
    # its recording is replayed in test_e2e_security_helper_loops.py. That mean
    # is 101.5, and 101.5 + (103 - 101.5) * 2 / 3 = 102.5.
    body = ('s = input.symbol("", "Symbol")\n'
            'observed = request.security(s, "15", ta.ema(close, 2))\n')
    assert _run(body + TRADE) == "102.5"


def test_an_input_set_to_another_symbol_does_not_read_the_chart():
    # No data is installed for PF:OTHER, so reading its value stops the run.
    out = _run(INPUT + TRADE, 'strategy.set_input("Symbol", "PF:OTHER");')
    assert out.startswith("stopped:")


@pytest.mark.parametrize("default, may_be_empty", [('""', True), ('"PF:A"', False)])
def test_only_a_symbol_that_can_be_empty_is_looked_at_again(default, may_be_empty):
    cpp = transpile(HEADER + INPUT.replace('""', default) + TRADE)
    assert ("if (_pf_symbol.empty()) _pf_symbol = syminfo_.tickerid;" in cpp) == may_be_empty
