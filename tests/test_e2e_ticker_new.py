"""Derived, not measured: ticker.new text and request data requirements."""

import json

import pytest

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu


def _run(body, fields, chart="X:ABC"):
    cpp = transpile('//@version=6\nstrategy("Ticker id")\n' + body)
    driver = r'''
#include <iostream>
struct Sample : GeneratedStrategy {
    Sample() {
        syminfo_.tickerid = CHART_ID;
        syminfo_.ticker = "ABC";
    }
};
int main() {
    Bar bars[] = {
        Bar{10, 12, 9, 11, 1, 1743465600000LL},
        Bar{11, 14, 10, 13, 1, 1743465660000LL},
        Bar{13, 14, 11, 12, 1, 1743465720000LL},
    };
    Sample strategy;
    try {
        strategy.run(bars, 3, "1", "1");
    } catch (const std::exception& error) {
        std::cout << "stopped: " << error.what();
        return 0;
    }
    if (!strategy.last_error().empty()) {
        std::cout << "stopped: " << strategy.last_error();
        return 0;
    }
'''.replace("CHART_ID", json.dumps(chart))
    for field in fields:
        driver += f"    std::cout << strategy.{field} << '\\n';\n"
    return run_emitted_tu(cpp, driver + "}\n", opt="-O0", label="ticker_new").splitlines()


def test_ticker_new_values():
    """Derived, not measured. Compare decoded keys, not their order."""
    rows = _run('''plainId = ticker.new("X", "ABC")
regularId = ticker.new("X", "ABC", session.regular, adjustment.none, backadjustment.off, settlement_as_close.off)
extendedId = ticker.new("X", "ABC", session.extended, adjustment.dividends, backadjustment.on, settlement_as_close.on)
splitId = ticker.new(ticker="ABC", prefix="X", settlement_as_close=settlement_as_close.inherit, adjustment=adjustment.splits, backadjustment=backadjustment.inherit)
''', ["plainId", "regularId", "extendedId", "splitId"])
    assert len(rows) == 4, rows
    assert rows[0] == "X:ABC"
    assert all(row.startswith("=") for row in rows[1:])
    regular, extended, split = [json.loads(row[1:]) for row in rows[1:]]
    assert regular == {"symbol": "X:ABC", "adjustment": "none", "settlement-as-close": False}
    assert regular["settlement-as-close"] is False
    assert extended == {"symbol": "X:ABC", "session": "extended", "adjustment": "dividends",
                        "backadjustment": "default", "settlement-as-close": True}
    assert extended["settlement-as-close"] is True
    assert split == {"symbol": "X:ABC", "adjustment": "splits"}


def test_ticker_new_same_symbol_uses_plain_bars():
    rows = _run('''chartId = ticker.new(syminfo.prefix, syminfo.ticker)
plainValue = request.security(syminfo.tickerid, "1", close)
chartValue = request.security(chartId, "1", close)
namedValue = request.security(symbol=ticker.new("X", "ABC", backadjustment=backadjustment.inherit, settlement_as_close=settlement_as_close.inherit), timeframe="1", expression=close)
var int matches = 0
if not na(plainValue) and plainValue == chartValue and plainValue == namedValue
    matches += 1
matchedBars = matches
if namedValue > 0
    strategy.entry("Long", strategy.long)
''', ["matchedBars", "plainValue"])
    assert rows == ["3", "12"]


@pytest.mark.parametrize("source", [
    "syminfo.tickerid",
    "syminfo.main_tickerid",
    "ticker.standard(syminfo.tickerid)",
    "ticker.new(syminfo.prefix, syminfo.ticker)",
    "heldId",
])
def test_ticker_modify_chart_sources(source):
    cpp = transpile(f'''//@version=6
strategy("Chart source")
heldId = syminfo.tickerid
c = request.security(ticker.modify(tickerid={source}), "60", close)
plot(c)
''')
    # Each id must select the chart evaluator even when the value is only shown.
    assert 'register_security_eval(0, "60", input_tf_, false, false);' in cpp
    assert "_pf_symbol_is_chart(" not in cpp


def test_ticker_modify_chart_parameter():
    cpp = transpile('''//@version=6
strategy("Chart parameter")
readChart(string id) => request.security(ticker.modify(id), "60", close)
c = readChart(syminfo.tickerid)
plot(c)
''')
    assert 'register_security_eval(0, "60", input_tf_, false, false);' in cpp


def test_ticker_new_without_a_prefix_is_the_ticker():
    # docs/reference/conventions.md: an ID without a colon has an empty prefix,
    # and an empty prefix writes none.
    rows = _run('''chartId = ticker.new(syminfo.prefix, syminfo.ticker)
plainValue = request.security(syminfo.tickerid, "1", close)
namedValue = request.security(ticker.new("", "ABC"), "1", close)
var int matches = 0
if not na(plainValue) and plainValue == namedValue
    matches += 1
matchedBars = matches
if namedValue > 0
    strategy.entry("Long", strategy.long)
''', ["chartId", "matchedBars"], chart="ABC")
    assert rows == ["ABC", "3"]


def test_ticker_standard_is_the_symbol_without_data_settings():
    # docs/reference/conventions.md: the symbol that the settings hold.
    rows = _run('''builtId = ticker.standard(ticker.new("X", "ABC", session.extended))
chartId = ticker.standard(syminfo.tickerid)
plainId = ticker.standard("X:ABC")
ownId = ticker.standard()
''', ["builtId", "chartId", "plainId", "ownId"], chart='={"session":"extended","symbol":"X:ABC"}')
    assert rows == ["X:ABC"] * 4


def test_a_changed_ticker_has_a_text_of_its_own():
    # TradingView's texts, recorded on 23 December 2026, with an invented name.
    rows = _run('''ha = ticker.heikinashi(syminfo.tickerid)
extended = ticker.new(syminfo.prefix, syminfo.ticker, session.extended)
haExtended = ticker.heikinashi(extended)
plainOfHa = ticker.standard(ha)
plainOfBoth = ticker.standard(haExtended)
nameOfHa = syminfo.ticker(ha)
same = ha == syminfo.tickerid
holds = str.contains(ha, syminfo.tickerid)
letters = str.length(ha)
''', ["ha", "extended", "haExtended", "plainOfHa", "plainOfBoth", "nameOfHa",
      "same", "holds", "letters"])
    heikinashi = '"type":"BarSetHeikenAshi@tv-basicstudies-60!"}'
    assert rows == [
        '={"inputs":{},"symbol":"X:ABC",' + heikinashi,
        '={"session":"extended","symbol":"X:ABC"}',
        '={"inputs":{},"symbol":{"session":"extended","symbol":"X:ABC"},' + heikinashi,
        "X:ABC", "X:ABC", "ABC", "0", "1", "77"]


# docs/reference/support-contracts.md, "Requests of other symbols": the run was
# given no bars for these, the chart's own pair with a data setting included.
@pytest.mark.parametrize("arguments", [
    '"Y", "DEF"',
    '"X", "ABC", session.regular',
    '"X", "ABC", session.extended',
    '"X", "ABC", adjustment=adjustment.none',
    '"X", "ABC", adjustment=adjustment.dividends',
    '"X", "ABC", adjustment=adjustment.splits',
    '"X", "ABC", backadjustment=backadjustment.off',
    '"X", "ABC", backadjustment=backadjustment.on',
    '"X", "ABC", settlement_as_close=settlement_as_close.off',
    '"X", "ABC", settlement_as_close=settlement_as_close.on',
    "syminfo.prefix, syminfo.ticker, session.extended",
])
def test_ticker_new_without_data_stops_the_run_where_its_value_is_read(arguments):
    rows = _run(f'''requestedId = ticker.new({arguments})
requestedValue = request.security(requestedId, "1", close)
if requestedValue > 0
    strategy.entry("Long", strategy.long)
''', ["requestedValue"])
    assert rows and rows[0].startswith("stopped: "), rows
    assert ('request.security(requestedId, "1", ...) at line 4: no data is pinned for this '
            "request, and its value was read") in rows[0]


@pytest.mark.parametrize("arguments", ['"Y", "DEF"', '"X", "ABC", session.extended'])
@pytest.mark.parametrize("reader", [
    pytest.param("plot(requestedValue)\n", id="only-drawn"),
    pytest.param("if bar_index > 5 and requestedValue > 0\n"
                 '    strategy.entry("Long", strategy.long)\n', id="order-that-never-comes"),
])
def test_ticker_new_without_data_is_na_until_an_order_reads_it(arguments, reader):
    rows = _run(f'''requestedId = ticker.new({arguments})
requestedValue = request.security(requestedId, "1", close)
''' + reader, ["requestedValue"])
    assert rows == ["nan"]
