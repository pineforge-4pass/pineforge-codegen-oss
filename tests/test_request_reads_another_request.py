"""A request that reads what another one gives has lines of its own, too.

Whatever a request reads is ordinary code that runs on its bars, and so is a
request: ``before = request.security(syminfo.tickerid, "", close[1])`` is the
close of the quarter before on a chart of 15 minutes and the close of the hour
before in a request of an hour. TradingView's recording of that is in
``tests/test_request_inside_request.py``. The other half of each value below, a
function, a method or a past, was the chart's as soon as such a name stood
beside it.
"""

from __future__ import annotations

import pytest

from pineforge_codegen import transpile, transpile_full
from tests.test_requests_in_functions import HEAD, NA, _shown

# Four hours of a chart of 15 minutes. Each quarter has one price, and the k-th
# closes at k: the hours open at 1, 5, 9 and 13 and close at 4, 8, 12 and 16.
QUARTERS = tuple(float(k) for k in range(1, 17))
BEFORE = 'before = request.security(syminfo.tickerid, "", close[1])\n'
HOURS = 'request.security(syminfo.tickerid, "60", {})\n'
# The value given and the open: 5, 13, 21 and 29 with an hour's close.
BOTH = """both(float v) =>
    float s = 0.0
    for e in array.from(v, open)
        s += e
    s
"""
# With a hundred times the close of the hour before: 0, 400, 800 and 1200 more.
BOTH_AND_BEFORE = (5, 413, 821, 1229)
# The request in the expression of another one. It gives the close of the hour before, and
# so does the past of a matrix. Each is 0 on the first hour.
INNER = 'nz(request.security(syminfo.tickerid, "", close[1]))'
GRID = "grid = matrix.new<float>(1, 1, close)\n"
OF_GRID = "(bar_index > 0 ? (grid[1]).get(0, 0) : 0.0)"
# 0, 4, 8 and 12, with a hundred times the same.
TWO_WAYS = (0, 404, 808, 1212)

# For each row a script and what its variables show at the end of each hour.
ROWS = {
    # The chart's own is the close of the quarter before.
    "a_function_in_a_built_in_call": (
        BEFORE + BOTH + "p = " + HOURS.format("nz(both(close)) + 100 * nz(before)")
        + "r = before\n",
        {"p": BOTH_AND_BEFORE, "r": (3, 7, 11, 15)}),
    # The script was refused.
    "a_function_by_itself": (
        BEFORE + BOTH + "p = " + HOURS.format("both(close) + 100 * nz(before)"),
        {"p": BOTH_AND_BEFORE}),
    "a_method": (
        BEFORE + "method " + BOTH + "p = " + HOURS.format("close.both() + 100 * nz(before)"),
        {"p": BOTH_AND_BEFORE}),
    # Three times the close.
    "a_function_beside_the_first_bar": (
        BEFORE + "twice() => close * 2\np = " + HOURS.format(
            "nz(twice()) + nz(close, barstate.isfirst ? 1.0 : 0.0) + 100 * nz(before)"),
        {"p": (12, 424, 836, 1248)}),
    # 1 on the first hour, then the close of the hour before.
    "the_past_of_a_tuples_name": (
        BEFORE + "pair() => [close, open]\n[a, b] = pair()\np = " + HOURS.format(
            "nz(a[1], barstate.isfirst ? 1.0 : 0.0) + 100 * nz(before)"),
        {"p": (1, 404, 808, 1212)}),
    # Every hour closes 3 above its open.
    "the_past_of_a_variable": (
        BEFORE + "moved = close - open\np = " + HOURS.format(
            "nz(moved[1], barstate.isfirst ? 1.0 : 0.0) + 100 * nz(before)"),
        {"p": (1, 403, 803, 1203)}),
    # The close of two hours before.
    "the_past_of_an_argument": (
        BEFORE + "f(v) => " + HOURS.format("nz(v[1]) + 100 * nz(before)") + "p = f(close[1])\n",
        {"p": (0, 400, 804, 1208)}),
    # The parameter hides a variable of the script, whose past the chart reads.
    "the_past_of_an_argument_named_like_a_variable": (
        BEFORE + "src = close\nq = src[3]\nf(src) => "
        + HOURS.format("nz(src[1]) + 100 * nz(before)") + "p = f(src)\n",
        {"p": (0, 404, 808, 1212), "q": (1, 5, 9, 13)}),
    "given_by_a_function": (
        'earlier() => request.security(syminfo.tickerid, "", close[1])\nbefore = earlier()\n'
        + BOTH + "p = " + HOURS.format("nz(both(close)) + 100 * nz(before)") + "r = before\n",
        {"p": BOTH_AND_BEFORE, "r": (3, 7, 11, 15)}),
    # Ten thousand times the close of two hours before as well.
    "two_names_of_a_tuple": (
        '[x, y] = request.security(syminfo.tickerid, "", [close[1], close[2]])\n' + BOTH
        + "p = " + HOURS.format("nz(both(close)) + 100 * nz(x) + 10000 * nz(y)"),
        {"p": (5, 413, 40821, 81229)}),
    # The hour has four quarters, and the first closes at 1, 5, 9 and 13.
    "an_array_of_a_finer_timeframe": (
        'quarters = request.security_lower_tf(syminfo.tickerid, "15", close)\n' + BOTH
        + "p = " + HOURS.format("nz(both(close)) + 100 * quarters.size() + 1000 * quarters.first()"),
        {"p": (1405, 5413, 9421, 13429)}),
    # 0, 4, 8 and 12 added up.
    "a_list_that_gets_the_value": (
        BEFORE + "var list = array.new<float>()\nlist.push(nz(before))\np = "
        + HOURS.format("list.sum()"),
        {"p": (0, 4, 12, 24)}),
    # 8 and 12 are above 5.
    "a_condition_that_reads_the_value": (
        BEFORE + "var int n = 0\nif nz(before) > 5.0\n    n += 1\np = " + HOURS.format("n"),
        {"p": (0, 0, 1, 2)}),
    # The last half hours open at 3, 7, 11 and 15, and the halves before them
    # close at 2, 6, 10 and 14.
    "two_requests_that_read_one": (
        BEFORE + BOTH + "p = " + HOURS.format("nz(both(close)) + 100 * nz(before)")
        + "q = " + HOURS.replace('"60"', '"30"').format("nz(both(close)) + 100 * nz(before)"),
        {"p": BOTH_AND_BEFORE, "q": (207, 615, 1023, 1431)}),
    # Two hours open at 1 and 9 and close at 8 and 16: 9 and 25, and a thousand
    # times what their last hour gives.
    "one_that_has_lines_itself": (
        BEFORE + BOTH + "hourly = " + HOURS.format("nz(both(close)) + 100 * nz(before)")
        + "p = " + HOURS.replace('"60"', '"120"').format("nz(both(close)) + 1000 * hourly"),
        {"p": (NA, 413009, 413009, 1229025)}),
    # A sum that the function keeps: 100 on the first hour, then the 4, 8 and 12 that the hour
    # before closed at. The first bar was the chart's.
    "a_sum_in_a_function_that_asks_for_both": (
        "asks() =>\n    " + BEFORE + "    var float total = 0.0\n"
        "    total += barstate.isfirst ? 100.0 : before\n    " + HOURS.format("total")
        + "p = asks()\n",
        {"p": (100, 104, 112, 124)}),
    # The last half of an hour closes with it, the one before that at 6, 10 and 14.
    "a_sum_in_a_function_with_the_timeframe_from_its_call": (
        "asks(string frame) =>\n    " + BEFORE.replace('""', "frame")
        + "    var float total = 0.0\n    total += barstate.isfirst ? 100.0 : before\n    "
        + HOURS.format("total") + 'p = asks("30")\n',
        {"p": (100, 106, 116, 130)}),
    # The scripts from here on were refused.
    "the_past_of_a_matrix_beside_it": (
        GRID + "p = " + HOURS.format(f"{OF_GRID} + 100 * {INNER}"), {"p": TWO_WAYS}),
    "the_past_of_a_matrix_in_a_function_that_asks_for_both": (
        GRID + "asks() =>\n    " + BEFORE + "    "
        + HOURS.format(f"{OF_GRID} + 100 * nz(before)") + "p = asks()\n", {"p": TWO_WAYS}),
    # The hour's close, and a hundred times the one before.
    "the_past_of_a_map_that_it_reads": (
        'held = map.new<string, float>()\nheld.put("k", close)\np = ' + HOURS.format(
            'close + 100 * request.security(syminfo.tickerid, "", '
            'bar_index > 0 ? (held[1]).get("k") : 0.0)'),
        {"p": (4, 408, 812, 1216)}),
    "a_tuple_that_it_gives": (
        GRID + f'pair() => request.security(syminfo.tickerid, "", [close[1], {OF_GRID}])\n'
        + "[p, q] = " + HOURS.format("pair()"),
        {"p": (NA, 4, 8, 12), "q": (0, 4, 8, 12)}),
    # The average of two hours' closes is none, 6, 10 and 14: 1, 6, 10 and 14 rounds.
    "a_loop_that_ends_at_an_average": (
        "rounds() =>\n    float s = 0.0\n    for i = 1 to int(nz(ta.sma(close, 2), 1))\n"
        "        s += 1\n    s\np = " + HOURS.format(f"rounds() + 100 * {INNER}"),
        {"p": (1, 406, 810, 1214)}),
    # Once and twice the close of the hour before.
    "a_loop_that_makes_it": (
        f"thrice() =>\n    float s = 0.0\n    for i = 1 to 2\n        s += i * {INNER}\n    s\np = "
        + HOURS.format("thrice()"),
        {"p": (0, 12, 24, 36)}),
    # Two hours show what their last hour gives.
    "three_in_one_another": (
        GRID + "p = " + HOURS.replace('"60"', '"120"').format(
            HOURS.strip().format(f"{OF_GRID} + 100 * {INNER}")),
        {"p": (NA, 404, 404, 1212)}),
    # The hours of Heikin-Ashi bars close at 2.5, 6.5, 10.5 and 14.5.
    "both_on_heikin_ashi_bars": (
        GRID + "p = " + HOURS.replace("syminfo.tickerid", "ticker.heikinashi(syminfo.tickerid)")
        .format(f"{OF_GRID} + 100 * {INNER}"),
        {"p": (0, 252.5, 656.5, 1060.5)}),
    # The inner request reads a ``var`` that only a line below it writes: 1.5 for good.
    "a_line_below_it": (
        "var float held = 1.5\np = " + HOURS.format(
            'request.security(syminfo.tickerid, "", held) + 100 * close') + "held := close\n",
        {"p": (401.5, 801.5, 1201.5, 1601.5)}),
    "a_line_below_the_call_of_its_function": (
        'var float held = 1.5\nasks() => request.security(syminfo.tickerid, "", held)\np = '
        + HOURS.format("asks() + 100 * close") + "held := close\n",
        {"p": (401.5, 801.5, 1201.5, 1601.5)}),
    # The second and the fourth hour have no value of their own and keep the one before.
    "a_kept_value_in_it": (
        "p = " + HOURS.format('request.security(syminfo.tickerid, "", '
                              "fixnan(close % 8 == 0 ? na : close)) + 100 * close"),
        {"p": (404, 804, 1212, 1612)}),
}


@pytest.mark.parametrize("name", list(ROWS))
def test_the_other_request_is_asked_on_the_requested_bars(name):
    source, expected = ROWS[name]
    bars = _shown(source, list(expected), QUARTERS, parts=1, chart="15")
    shown = dict(zip(expected, map(list, zip(*bars[3::4]))))
    assert shown == {variable: pytest.approx(list(values), nan_ok=True)
                     for variable, values in expected.items()}


@pytest.mark.parametrize("name", list(ROWS))
def test_nothing_stays_on_the_chart(name):
    diagnostics = transpile_full(HEAD + ROWS[name][0])["diagnostics"]
    assert not [d.message for d in diagnostics if str(d.code).startswith("PF-W30")]


def test_an_hour_that_is_known_ahead_asks_with_its_first_quarter():
    # With lookahead the chart has an hour's value from the first quarter on.
    source = BEFORE + BOTH + "p = " + HOURS.replace(
        ", {}", ", {}, lookahead = barmerge.lookahead_on").format(
            "nz(both(close)) + 100 * nz(before)")
    bars = _shown(source, ["p"], QUARTERS, parts=1, chart="15")
    assert [p for p, in bars] == [value for value in BOTH_AND_BEFORE for _quarter in range(4)]


@pytest.mark.parametrize("asked", ["before * 2 + close", f"{INNER} * 2 + close"],
                         ids=["in_a_variable", "in_the_expression"])
def test_a_request_that_needs_no_lines_keeps_its_expression(asked):
    cpp = transpile(HEAD + BEFORE + "plot(" + HOURS.format(asked).strip() + ")\n")
    assert "_pf_requested_lines_" not in cpp and "_pf_in_request_" not in cpp
