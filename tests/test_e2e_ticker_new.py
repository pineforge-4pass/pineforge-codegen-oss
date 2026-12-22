"""Derived, not measured: ticker.new text and request data requirements."""

import json

import pytest

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu


def _run(body, fields):
    cpp = transpile('//@version=6\nstrategy("Ticker id")\n' + body)
    driver = r'''
#include <iostream>
struct Sample : GeneratedStrategy {
    Sample() {
        syminfo_.tickerid = "X:ABC";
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
'''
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
''', ["matchedBars", "plainValue"])
    assert rows == ["3", "12"]


@pytest.mark.parametrize(("arguments", "key"), [
    ('"Y", "DEF"', "symbol"),
    ('"X", "ABC", session.regular', "session"),
    ('"X", "ABC", session.extended', "session"),
    ('"X", "ABC", adjustment=adjustment.none', "adjustment"),
    ('"X", "ABC", adjustment=adjustment.dividends', "adjustment"),
    ('"X", "ABC", adjustment=adjustment.splits', "adjustment"),
    ('"X", "ABC", backadjustment=backadjustment.off', "backadjustment"),
    ('"X", "ABC", backadjustment=backadjustment.on', "backadjustment"),
    ('"X", "ABC", settlement_as_close=settlement_as_close.off', "settlement-as-close"),
    ('"X", "ABC", settlement_as_close=settlement_as_close.on', "settlement-as-close"),
])
def test_ticker_new_missing_data_names_key(arguments, key):
    rows = _run(f'''requestedId = ticker.new({arguments})
requestedValue = request.security(requestedId, "1", close)
plot(requestedValue)
''', ["requestedValue"])
    assert rows and rows[0].startswith("stopped: "), rows
    assert f"request.security: no data for ticker.new {key}" in rows[0]
