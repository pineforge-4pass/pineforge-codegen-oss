"""A whole number that a request gives is ``na`` where it has no value.

It has none before the first requested value, on a bar that a request with
gaps leaves empty, and where the requested bar itself has none. TradingView
shows ``na`` in each of these places for a part of a requested tuple, as for a
single value.

The chart has four 15-minute bars for each of two hours, and an hour's values
come with its last bar. The hours have ``bar_index`` 0 and 1, high 17 and 22,
close 16 and 14.
"""

from __future__ import annotations

import pytest

from pineforge_codegen import transpile
from tests.test_request_object_payload import _observe, HEADER

PARTS = "[bar_index, bar_index[1], close]"
HIGHS = "highs(bool counts) =>\n    int top = counts ? int(high) : na\n    [top, close]\n"


def _hourly(payload: str, options: str = "") -> str:
    return f'request.security(syminfo.tickerid, "60", {payload}{options})\n'


@pytest.mark.parametrize("body, expected", [
    pytest.param(
        "[n, before, c] = " + _hourly(PARTS) + "float actual = n\n",
        "na na na 0 0 0 0 1", id="before-the-first-requested-value",
    ),
    pytest.param(
        # The first hour has no hour before it.
        "[n, before, c] = " + _hourly(PARTS) + "float actual = before\n",
        "na na na na na na na 0", id="none-on-the-requested-bar",
    ),
    pytest.param(
        "[n, c] = " + _hourly("[bar_index, close]", ", gaps = barmerge.gaps_on")
        + "float actual = n\n",
        "na na na 0 na na na 1", id="gaps",
    ),
    pytest.param(
        "pull() => " + _hourly(PARTS) + "[n, before, c] = pull()\nfloat actual = before\n",
        "na na na na na na na 0", id="given-by-a-function",
    ),
    pytest.param(
        "pull() =>\n    [n, before, c] = " + _hourly(PARTS)
        + "    na(n) ? -1.0 : na(before) ? -2.0 : before\nactual = pull()\n",
        "-1 -1 -1 -2 -2 -2 -2 0", id="read-in-a-function",
    ),
    pytest.param(
        'tf = close > 0 ? "60" : "30"\n'
        "[n, before, c] = request.security(syminfo.tickerid, tf, " + PARTS + ")\n"
        "float actual = na(before) ? -1.0 : before\n",
        "-1 -1 -1 -1 -1 -1 -1 0", id="a-timeframe-chosen-on-each-bar",
    ),
    pytest.param(
        "[n, c] = " + _hourly("[bar_index, close]")
        + "float actual = na(n[1]) ? -1.0 : n[1]\n",
        # One bar of the chart back.
        "-1 -1 -1 -1 0 0 0 0", id="read-one-bar-back",
    ),
])
def test_a_part_of_a_written_tuple(body, expected):
    assert _observe(body) == expected


@pytest.mark.parametrize("body, expected", [
    pytest.param(
        "[top, c] = " + _hourly("highs(close > 15)") + "float actual = top\n",
        # The second hour closes at 14 and gives none.
        "na na na 17 17 17 17 na", id="none-on-the-requested-bar",
    ),
    pytest.param(
        "[top, c] = " + _hourly("highs(close > 15)")
        + "float actual = na(top[1]) ? -1.0 : top[1]\n",
        # One bar of the chart back.
        "-1 -1 -1 -1 17 17 17 17", id="read-one-bar-back",
    ),
    pytest.param(
        "one_back() =>\n    [top, c] = highs(close < 15)\n    na(top[1]) ? top : -1.0\n"
        "actual = " + _hourly("one_back()"),
        # The first hour gives none, and the second reads that one hour back.
        "na na na na na na na 22", id="read-one-requested-bar-back",
    ),
    pytest.param(
        "chosen() =>\n    if close > 15\n        [int(na), close]\n    else\n"
        "        [int(high), close]\n"
        "[top, c] = " + _hourly("chosen()") + "float actual = top\n",
        "na na na na na na na 22", id="in-an-arm",
    ),
])
def test_a_number_of_a_functions_tuple(body, expected):
    assert _observe(HIGHS + body) == expected


LOCAL = (
    "back() =>\n    int before = bar_index[1]\n    na(before) ? -1.0 : before\n"
    "actual = " + _hourly("back()"))


def test_an_earlier_bar_index_in_a_whole_number():
    assert _observe(LOCAL) == "na na na -1 -1 -1 -1 0"


def test_an_earlier_bar_index_is_narrowed_through_na():
    # The read is a double, and C++ leaves the whole number of a NaN open:
    # the row above is right on some machines without this conversion.
    assert ("auto _pf_v = (([&]() -> double { auto _pf_bar_back = ("
            in transpile(HEADER + LOCAL))


def test_a_float_matrix_made_with_a_missing_whole_number():
    assert _observe(
        "int t = bar_index\n"
        "m = matrix.new<float>(1, 1, 0.0)\n"
        "m := matrix.new<float>(1, 1, t[1])\n"
        "actual = m.get(0, 0)\n"
    ) == "na 0 1 2 3 4 5 6"
