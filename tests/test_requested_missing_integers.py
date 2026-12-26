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

import re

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
    pytest.param(
        "count() =>\n    int prev = bar_index[1]\n    prev + 1\n"
        "[n, c] = " + _hourly("[count(), close]") + "float actual = n\n",
        # Missing in the first hour, then 0 + 1.
        "na na na na na na na 1", id="a-sum-that-a-function-gives",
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
    # Both hours take the first arm. Only the second closes below 15,
    # so only its high (22) is present in the pair.
    pytest.param(
        "chosen() =>\n    if close > 0\n        [top, c] = highs(close < 15)\n"
        "        top\n    else\n        5\n"
        "float actual = " + _hourly("chosen()"),
        "na na na na na na na 22", id="unpacked-in-an-if",
    ),
    pytest.param(
        "chosen() =>\n    switch\n        close > 0 =>\n"
        "            [top, c] = highs(close < 15)\n            top + 1\n"
        "        => 5\n"
        "float actual = " + _hourly("chosen()"),
        # Adding one to a missing high still gives na.
        "na na na na na na na 23", id="unpacked-in-a-switch",
    ),
])
def test_a_number_of_a_functions_tuple(body, expected):
    assert _observe(HIGHS + body) == expected


LOCAL = (
    "back() =>\n    int before = bar_index[1]\n    na(before) ? -1.0 : before\n"
    "actual = " + _hourly("back()"))


def test_an_earlier_bar_index_in_a_whole_number():
    assert _observe(LOCAL) == "na na na -1 -1 -1 -1 0"


def test_an_earlier_bar_index_is_kept_in_a_double():
    # The read is a double, and C++ leaves the whole number of a NaN open: the
    # row above would be right on some machines with an ``int`` (quirk 9 in
    # docs/reference/known-codegen-quirks.md).
    assert re.search(
        r"double \w+ = \[&\]\(\)\{ auto _pf_w = "
        r"\(\(\[&\]\(\) -> double \{ auto _pf_bar_back = \(",
        transpile(HEADER + LOCAL))


@pytest.mark.parametrize("lines", [
    pytest.param("    xs = array.from(bar_index[1])\n    xs.get(0)\n", id="out-of-an-array"),
    pytest.param("    int prev = bar_index[1]\n    prev\n", id="a-variable"),
    pytest.param("    int prev = bar_index[1]\n", id="a-declaration"),
    pytest.param(
        '    m = map.new<string, int>()\n    m.put("k", bar_index[1])\n    m.get("k")\n',
        id="out-of-a-map",
    ),
    pytest.param(
        '    m = map.new<string, int>()\n    int held = m.put("k", bar_index[1])\n'
        '    m.get("k")\n', id="out-of-a-map-that-a-declaration-fills",
    ),
    pytest.param(
        "    int prev = bar_index[1]\n    int n = if close < 0\n        5\n"
        "    else\n        prev\n    n\n", id="out-of-an-if-into-a-whole-number",
    ),
])
def test_a_missing_number_that_a_function_hands_back(lines):
    # The first hour has no hour before it, and the one before the second is 0.
    body = "back() =>\n" + lines + "float actual = " + _hourly("back()")
    assert _observe(body) == "na na na na na na na 0"


@pytest.mark.parametrize("asked, expected", [
    pytest.param("float actual = " + _hourly("back()"), "na na na na na na na 0",
                 id="at-the-top"),
    pytest.param("ask(int it) => " + _hourly("it") + "float actual = ask(back())\n",
                 "na na na na na na na 0", id="handed-in"),
    pytest.param("ask() =>\n    it = back()\n    " + _hourly("it") + "float actual = ask()\n",
                 "na na na na na na na 0", id="a-local-of-the-function-that-asks"),
    # The value of an hour stands on its first bar alone.
    pytest.param("float actual = " + _hourly("back()", ", barmerge.gaps_on, barmerge.lookahead_on"),
                 "na na na na 0 na na na", id="with-gaps-and-lookahead"),
    # Without a request: the bar before, on each bar of the chart.
    pytest.param("float actual = back()\n", "na 0 1 2 3 4 5 6", id="on-the-chart"),
])
def test_a_missing_number_in_a_field_of_an_object(asked, expected):
    # A field has 64 bits and the function gives back 32: cut to these, the
    # missing number of the field would be 0.
    assert _observe("type Seen\n    int at\nback() =>\n    Seen s = Seen.new(bar_index[1])\n"
                    "    s.at\n" + asked) == expected


@pytest.mark.parametrize("lines, expected", [
    # ``prev`` is missing in the first hour and 0 in the second.
    pytest.param(
        # The first hour has no close before it either.
        "    nz(close[1], prev)\n", "na na na na na na na 16", id="for-a-missing-price",
    ),
    pytest.param("    float(prev)\n", "na na na na na na na 0", id="made-a-float"),
    pytest.param("    nz(prev + 1, -1)\n", "na na na -1 -1 -1 -1 1", id="in-a-sum"),
    pytest.param(
        "    if close > 0\n        prev\n    else\n        5\n",
        "na na na na na na na 0", id="in-an-arm",
    ),
    pytest.param(
        "    k = 2\n    if close > 0\n        prev + k\n    else\n        5\n",
        "na na na na na na na 2", id="in-a-sum-in-an-arm",
    ),
    pytest.param(
        "    if close > 0\n        int p = bar_index[1]\n        p\n    else\n        5\n",
        "na na na na na na na 0", id="a-variable-of-the-arm",
    ),
    pytest.param(
        "    if close > 0\n        int p = bar_index[1]\n    else\n        close\n",
        "na na na na na na na 0", id="a-declaration-of-the-arm-beside-a-price",
    ),
    pytest.param(
        "    switch\n        close > 0 => prev\n        => 5\n",
        "na na na na na na na 0", id="in-a-switch",
    ),
    pytest.param(
        "    n = switch\n        close > 0 => prev\n        => 5\n    n\n",
        "na na na na na na na 0", id="a-variable-that-a-switch-gives",
    ),
    pytest.param(
        "    switch\n        close > 0 =>\n            k = 2\n            prev + k\n"
        "        => 5\n",
        "na na na na na na na 2", id="in-a-longer-arm-of-a-switch",
    ),
    pytest.param(
        "    switch\n        close > 0 =>\n            k = 2\n            prev + k\n"
        "        => close\n",
        "na na na na na na na 2", id="beside-a-price-in-a-switch",
    ),
    pytest.param(
        "    int next = prev + 1\n    next\n", "na na na na na na na 1",
        id="a-sum-in-a-whole-number",
    ),
    pytest.param(
        "    prev += 1\n    prev\n", "na na na na na na na 1", id="counted-on",
    ),
    pytest.param(
        "    var int last = 5\n    last := prev\n    last\n", "na na na na na na na 0",
        id="in-a-variable-that-keeps-its-value",
    ),
    pytest.param(
        "    close > 0 ? prev : prev + 1\n", "na na na na na na na 0", id="beside-a-sum",
    ),
    # A missing endpoint skips the loop. With prev = 0 we reach the break.
    pytest.param(
        "    visits = 0\n    for i = prev to 2.5\n        visits += 1\n"
        "        break\n    visits\n",
        "na na na 0 0 0 0 1", id="missing-start-with-a-fractional-end",
    ),
    pytest.param(
        "    visits = 0\n    for i = 0.0 to prev\n        visits += 1\n"
        "        break\n    visits\n",
        "na na na 0 0 0 0 1", id="end-of-a-float-loop",
    ),
    pytest.param(
        "    int stride = prev + 1\n    visits = 0\n    for i = 0.0 to 2.5 by stride\n"
        "        visits += 1\n    visits\n",
        # A missing step stops the first advance. A step of one visits 0, 1 and 2.
        "na na na 1 1 1 1 3", id="step-of-a-float-loop",
    ),
])
def test_a_missing_number_that_a_function_works_with(lines, expected):
    body = "back() =>\n    int prev = bar_index[1]\n" + lines
    assert _observe(body + "float actual = " + _hourly("back()")) == expected


def test_a_float_matrix_made_with_a_missing_whole_number():
    assert _observe(
        "int t = bar_index\n"
        "m = matrix.new<float>(1, 1, 0.0)\n"
        "m := matrix.new<float>(1, 1, t[1])\n"
        "actual = m.get(0, 0)\n"
    ) == "na 0 1 2 3 4 5 6"
