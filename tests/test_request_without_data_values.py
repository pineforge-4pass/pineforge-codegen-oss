"""A request without data can give several values at once.

No run has bars for ``"PF:GONE" + syminfo.ticker``. Taking the values of such a
request into names is no read: the run stops, with the request named, where one
of them is read. Until then each name has the type of its value, at the top of
the script and in a block of it.
"""

from __future__ import annotations

import pytest

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu
from tests._series_sma_oracle import column, per_bar_driver, per_bar_rows

HEADER = '//@version=6\nstrategy("Values of a request without data")\n'
SYMBOL = '"PF:GONE" + syminfo.ticker'
STOP = "no data is pinned for this request, and its value was read"
CLOSES = (1.0, 2.0, 4.0, 8.0)

# The first call can look up a series, but none is supplied here. The
# currency conversion in the second has no series to look up, so the
# converter supplies a missing value that must still stop the run on a read.
FINANCIAL = 'request.financial(syminfo.tickerid, "TOTAL_REVENUE", "FQ")'
EARNINGS = "request.earnings(syminfo.tickerid, earnings.actual, currency = syminfo.currency)"

# Bars 0 to 2 read nothing of the request, so ``seen`` is ten closes there.
READ_ON_BAR_3 = {
    "financial_in_a_choice": f"""
factor = bar_index >= 3 ? {FINANCIAL} : 1
float seen = close * 10.0 * factor
""",
    "missing_value_in_a_choice": f"""
factor = bar_index < 3 ? 1 : {EARNINGS}
float seen = close * 10.0 * factor
""",
    "if_value": f"""
float seen = if bar_index >= 3
    {EARNINGS}
else
    close * 10.0
""",
    "switch_value": f"""
float seen = switch bar_index
    3 => {EARNINGS}
    => close * 10.0
""",
    "tuple_element": f"""
[amount, factor] = if bar_index >= 3
    [{EARNINGS}, 1.0]
else
    [close, 10.0]
float seen = amount * factor
""",
    "argument": f"""
twice(float amount) => amount * 2.0
float seen = bar_index >= 3 ? twice({EARNINGS}) : close * 10.0
""",
    "financial_equality": f"""
float seen = bar_index >= 3 and {FINANCIAL} == 5 ? 0.0 : close * 10.0
""",
    # Pine forbids comparing a literal na. Neither operand here is one.
    "left_of_equality": f"""
float seen = bar_index >= 3 and {EARNINGS} == 5 ? 0.0 : close * 10.0
""",
    "right_of_equality": f"""
float seen = bar_index >= 3 and 5 == {EARNINGS} ? 0.0 : close * 10.0
""",
    "each_into_a_parameter_of_its_type": f"""
measure(float price, int opened, string name, bool up) =>
    nz(price) + nz(opened) + str.length(name) + (up ? 1 : 0)
[price, opened, name, up] = request.security({SYMBOL}, "60", [close, time, syminfo.ticker, close > open])
float seen = close * 10.0
if bar_index >= 3
    seen := measure(price, opened, name, up)
""",
    "in_a_block": f"""
float seen = close * 10.0
if bar_index >= 1
    [price, opened, name] = request.security({SYMBOL}, "60", [close, time, syminfo.ticker])
    if bar_index >= 3
        seen := nz(price) + nz(opened) + str.length(name)
""",
    "a_function_in_a_loop": f"""
facts() =>
    var int first = time
    [close, syminfo.prefix, first]
float seen = close * 10.0
for i = 0 to 1
    [price, prefix, opened] = request.security({SYMBOL}, "60", facts())
    if bar_index >= 3
        seen := nz(price) + str.length(prefix) + nz(opened)
""",
    "an_indicator_in_a_block": f"""
float seen = close * 10.0
if bar_index >= 1
    [fast, slow, rest] = request.security({SYMBOL}, "60", ta.macd(close, 2, 3, 2))
    if bar_index >= 3
        seen := nz(fast) + nz(slow) + nz(rest)
""",
    # A name that is written again: the run stops where the request stands.
    "a_name_written_again": f"""
float seen = close * 10.0
if bar_index >= 3
    [price, name] = request.security({SYMBOL}, "60", [close, syminfo.ticker])
    price := nz(price, 1.0)
    seen := price
""",
    # The other request runs on the chart's own bars.
    "in_the_expression_of_another_request": f"""
price = request.security({SYMBOL}, "60", close)
float seen = request.security(syminfo.tickerid, timeframe.period, bar_index >= 3 ? price : close * 10.0)
""",
    # ``int(close / volume)`` is infinite on a bar without a volume, so the
    # choice is kept as a number with decimals. Each bar here has a volume of 1.
    "beside_a_number_that_can_be_infinite": f"""
amount = request.security({SYMBOL}, "60", int(close))
whole = bar_index >= 3 ? amount : int(close / volume)
float seen = 10.0 * whole
""",
    "itself_beside_such_a_number": f"""
pick() => bar_index < 3 ? int(close / volume) : request.security({SYMBOL}, "60", int(close))
float seen = 10.0 * pick()
""",
    "beside_such_a_number_in_another_request": f"""
amount = request.security({SYMBOL}, "60", int(close))
chart = syminfo.tickerid
whole = request.security(chart, timeframe.period, bar_index >= 3 ? amount : int(close / volume))
float seen = 10.0 * whole
""",
}
ORDER = 'if seen < 0.0\n    strategy.entry("L", strategy.long)\n'


def _seen(cpp: str, closes) -> list[float]:
    output = run_emitted_tu(cpp, per_bar_driver(("seen",), closes=closes), opt="-O1")
    return column(per_bar_rows(output, 1, len(closes)))


@pytest.mark.parametrize("shape", READ_ON_BAR_3)
def test_the_run_goes_on_until_a_value_is_read(shape):
    cpp = transpile(HEADER + READ_ON_BAR_3[shape] + ORDER)
    assert "unsupported tuple assignment" not in cpp
    assert _seen(cpp, CLOSES[:3]) == [10.0, 20.0, 40.0]
    with pytest.raises(AssertionError, match=STOP):
        _seen(cpp, CLOSES)


def test_values_for_an_alert_alone_never_stop_the_run():
    cpp = transpile(HEADER + f"""
[price, name] = request.security({SYMBOL}, "60", [close, syminfo.ticker])
float seen = close * 10.0
if bar_index >= 1
    alert(name + " " + str.tostring(price))
    [other, prefix] = request.security({SYMBOL}, "60", [close, syminfo.prefix])
    alert(prefix + " " + str.tostring(other))
""" + ORDER)
    assert STOP not in cpp and "unsupported tuple assignment" not in cpp
    assert _seen(cpp, CLOSES) == [10.0, 20.0, 40.0, 80.0]
