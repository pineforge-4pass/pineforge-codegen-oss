"""A request gives its prices in the currency it names.

``request.security`` and ``request.security_lower_tf`` take any text as their
``currency``, also one that changes from bar to bar. Each requested bar is
converted from the currency of its own symbol before the expression reads it,
at the rate in effect when that bar opens, so what the expression keeps from
bar to bar counts in that currency too. A bar has no price where the run has no
rate: a read that can reach a trade stops the run, and a value that is only
drawn is ``na`` (``docs/reference/support-contracts.md``, the paragraph on the
``currency`` of a request).

The chart is the one of ``tests/test_currency_conversion_host_rate.py``: four
bars of a symbol in dollars, every price 100, and an account in euros. Row n
comes from a run over the first n bars, so it holds what the last of them
reads. Every price and rate is made up, and each expected value is worked out
beside its test.
"""

from __future__ import annotations

import math

import pytest

from pineforge_codegen import transpile, transpile_full
from pineforge_codegen.errors import CompileError, Level
from tests._own_lines import no_own_lines
from tests.test_currency_conversion_host_rate import (
    _ORDER, _SCALAR, _SERIES, _no_rate, _run, _success,
)


HEAD = '//@version=6\nstrategy("currency")\n'
OWN = 'syminfo.tickerid, "1"'

# PF:OTHER is quoted in euros. Its bars lie on the chart's and close at 10, 20,
# 30 and 40.
OTHER = """
        std::vector<Bar> other = bars;
        std::vector<int64_t> closes;
        for (std::size_t i = 0; i < other.size(); ++i) {
            other[i].open = other[i].high = other[i].low = other[i].close = 10.0 * (i + 1);
            closes.push_back(other[i].timestamp + 60000);
        }
        if (!strategy.set_symbol_facts("PF:OTHER", "currency", "EUR")
            || !strategy.set_symbol_facts("PF:OTHER", "timezone", "UTC")
            || !strategy.set_symbol_facts("PF:OTHER", "session", "24x7")
            || !strategy.set_symbol_feed("PF:OTHER", "1", other.data(), closes.data(), 4))
            return 1;
"""


def _values(body: str, names: str, **options) -> list[list[float]]:
    """What ``names`` hold at the end of each of the four runs."""
    return [_success(row)[0] for row in _run(body, names, **options)]


# ---------------------------------------------------------------------------
# The run has the rate
# ---------------------------------------------------------------------------

def test_both_requests_give_their_prices_in_the_currency():
    # A dollar is half a euro, so 100 dollars are 50 euros.
    body = (f"price = request.security({OWN}, close, currency = currency.EUR)\n"
            f"prices = request.security_lower_tf({OWN}, close, currency = currency.EUR)\n"
            "inner = prices.first()")
    assert _values(body, "price inner", install=_SCALAR) == [[50, 50]] * 4


def test_what_the_expression_keeps_is_in_the_currency():
    # A dollar is a quarter of a euro on the first two bars and four euros on
    # the other two: closes of 25, 25, 400 and 400. ``before`` is the close of
    # the bar before, and the mean of two is 25, (25 + 400) / 2 and 400.
    rows = _values("[price, before, average] = "
                   f"request.security({OWN}, [close, close[1], ta.sma(close, 2)], "
                   'currency = "EUR")', "price before average", install=_SERIES)
    wanted = [[25, math.nan, math.nan], [25, 25, 25], [400, 25, 212.5], [400, 400, 400]]
    for got, want in zip(rows, wanted, strict=True):
        assert got == pytest.approx(want, rel=0, abs=0, nan_ok=True)


def test_the_text_of_the_currency_can_come_from_anywhere():
    # 100 dollars are 50 euros. ``currency.NONE`` names no currency and leaves
    # the price in dollars. ``priceIn`` is given the script's ``unit``, a text.
    # Its own ``unit`` is a number and has nothing to do with it.
    names = "typed called account untouched nested"
    body = f"""unit = input.string("EUR", "Unit")
priceIn(string code, float unit) => request.security({OWN}, close, currency = code) * unit
typed = request.security({OWN}, close, currency = unit)
called = priceIn(unit, 1.0)
account = request.security({OWN}, close, currency = strategy.account_currency)
untouched = request.security({OWN}, close, currency = currency.NONE)
nested = request.security({OWN}, request.security({OWN}, close, currency = "EUR"))"""
    assert _values(body, names, install=_SCALAR) == [[50, 50, 50, 100, 50]] * 4


def test_a_currency_can_change_from_bar_to_bar():
    # The even bars ask for euros and the odd ones for dollars. Each currency
    # adds up every requested bar, asked for or not: 50 for each bar in euros,
    # 100 in dollars.
    body = ('unit = bar_index % 2 == 0 ? "EUR" : "USD"\n'
            f"[price, total] = request.security({OWN}, [close, ta.cum(close)], currency = unit)")
    assert _values(body, "price total", install=_SCALAR) == [
        [50, 50], [100, 200], [50, 150], [100, 400]]


def test_the_candles_that_a_request_chooses_are_in_the_currency():
    # Every price is 100, and so is the open of each candle: 50 euros on either
    # kind of bar. ``turning`` asks for dollars from the third bar on.
    body = ("id = bar_index % 2 == 0 ? ticker.heikinashi(syminfo.tickerid) : syminfo.tickerid\n"
            'price = request.security(id, "1", open, currency = "EUR")\n'
            'turning = request.security(id, "1", open, currency = bar_index < 2 ? "EUR" : "USD")')
    assert _values(body, "price turning", install=_SCALAR) == [
        [50, 50], [50, 50], [50, 100], [50, 100]]


def test_another_symbol_is_converted_from_its_own_currency():
    # A dollar is half a euro, so 10 to 40 euros are twice as many dollars. The
    # chart's own prices are dollars already.
    body = """price = request.security("PF:OTHER", "1", close, currency = "USD")
prices = request.security_lower_tf("PF:OTHER", "1", close, currency = "USD")
inner = prices.first()
if price + inner > 0
    strategy.entry("Long", strategy.long)"""
    assert _values(body, "price inner", install=_SCALAR + OTHER) == [
        [20, 20], [40, 40], [60, 60], [80, 80]]


def test_an_amount_of_another_symbol_is_converted_to_the_charts_currency():
    # The script names no currency for the account, so it has the chart's
    # dollars. A euro is two dollars: 10 to 40 euros are 20 to 80 dollars.
    body = 'price = request.security("PF:OTHER", "1", strategy.convert_to_account(close))'
    assert _values(body + _ORDER, "price", currency=None, install=OTHER + """
        const int64_t start = bars[0].timestamp;
        const double rate = 2.0;
        strategy_set_currency_rate_series(&strategy, "EUR", "USD", &start, &rate, 1);
""") == [[20], [40], [60], [80]]


# ---------------------------------------------------------------------------
# The run has no rate
# ---------------------------------------------------------------------------

def test_a_currency_without_a_rate_stops_the_run_on_the_bar_that_asks_for_it():
    # 50 euros on the first two bars. The third one asks for yen.
    body = (f"price = request.security({OWN}, close, "
            'currency = bar_index == 2 ? "JPY" : "EUR")') + _ORDER
    rows = _run(body, "price", install=_SCALAR)
    assert [_success(row)[0] for row in rows[:2]] == [[50], [50]]
    for row in rows[2:]:
        _no_rate(row)


@pytest.mark.parametrize("asked, later", [
    pytest.param(f'{OWN}, close, currency = bar_index == 0 ? "JPY" : "EUR"', 50, id="currency"),
    # No symbol of that name exists, so there is nothing to convert.
    pytest.param('bar_index == 0 ? syminfo.tickerid : "PF:GONE", "1", close, currency = "JPY", '
                 "ignore_invalid_symbol = true", math.nan, id="symbol"),
])
def test_a_missing_rate_counts_only_for_the_bars_that_ask_for_it(asked, later):
    # The first bar asks for yen, and nothing reads its price. No later bar does.
    body = (f"price = request.security({asked})\n"
            "if bar_index > 0 and nz(price, 1) > 0\n"
            '    strategy.entry("Long", strategy.long)')
    rows = _values(body, "price", install=_SCALAR + (
        'if (!strategy.set_symbol_facts("PF:GONE", "valid", "false")) return 1;'))
    for got, want in zip(rows, [[math.nan]] + [[later]] * 3, strict=True):
        assert got == pytest.approx(want, rel=0, abs=0, nan_ok=True)


def test_the_past_of_a_price_without_a_rate_stops_the_run():
    # The second bar asks for euros and reads the price of the first one, in yen.
    body = (f"price = request.security({OWN}, close, "
            'currency = bar_index == 0 ? "JPY" : "EUR")\n'
            'if bar_index == 1 and price[1] > 0\n    strategy.entry("Long", strategy.long)')
    first, *others = _run(body, "price[0]", install=_SCALAR)
    assert math.isnan(_success(first)[0][0])
    for row in others:
        _no_rate(row)


def test_an_array_without_a_rate_stops_the_run():
    body = (f'prices = request.security_lower_tf({OWN}, close, currency = "JPY")\n'
            "price = prices.first()") + _ORDER
    for row in _run(body, "price"):
        _no_rate(row)


def test_a_name_without_a_rate_stops_the_run_in_the_expression_of_another_request():
    body = (f'inner = request.security({OWN}, close, currency = "JPY")\n'
            f"price = request.security({OWN}, inner * 2)") + _ORDER
    for row in _run(body, "price"):
        _no_rate(row)


def test_a_price_without_a_rate_that_is_only_drawn_is_na():
    body = f'price = request.security({OWN}, close, currency = "JPY")\nplot(price)'
    assert all(math.isnan(price) for price, in _values(body, "price"))


# ---------------------------------------------------------------------------
# The program
# ---------------------------------------------------------------------------

def test_a_currency_that_is_no_text_is_refused():
    """TradingView refuses a number for a string parameter (CE10123)."""
    with pytest.raises(CompileError) as caught:
        transpile(HEAD + f"plot(request.security({OWN}, close, currency = close))\n")
    assert [d.code for d in caught.value.diagnostics if d.level == Level.ERROR] == ["PF-E2095"]


def test_an_expression_that_needs_the_chart_leaves_the_request_without_data():
    """Only the chart knows whether its bar is new. So the counter beside that
    cannot run on bars that are opened while the script runs, where the request
    can't have lines of its own. The script compiles, a warning names the
    currency, and a read of the value stops the run."""
    with no_own_lines():
        result = transpile_full(HEAD + (
            "count() =>\n    var int n = 0\n    n += 1\n    n\n"
            'price = request.security(syminfo.tickerid, "60", '
            "nz(count() + (barstate.isnew ? 0 : 1)), "
            'currency = close > open ? "EUR" : "USD")') + _ORDER + "\n")
    warning, = (d for d in result["diagnostics"] if d.code == "PF-W1557")
    assert warning.args == {"name": "request.security", "parameter": "currency"}
    assert '_PF_OTHER_SYMBOL_STOP("request.security",' in result["cpp"]
    assert "_runtime_request_" not in result["cpp"]
