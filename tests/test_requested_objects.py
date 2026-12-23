"""The objects that a request's own lines make and change are the request's own.

A requested bar starts from what the requested bar before it left, whatever the
script keeps: an object, a list of objects, a map or a matrix. It counts once,
however often it is worked out and however often the chart's bar is calculated.

Recorded on TradingView on 23 December 2026 with an object, a map and a matrix
that a script keeps and that a function of a request changes: in an array of a
lower timeframe (192 of 192 rows), and in a script that calculates again on each
fill, with lookahead and without it (381 of 381 rows). And with two requests of
one function: what an expression changes, it changes wherever its line runs, for
the chart and for each request below it (192 of 192 rows).
"""

from __future__ import annotations

import pytest

from tests.test_requested_loop_state import HOURS as OPEN_HOURS, _request_run
from tests.test_requests_in_functions import HEAD, HOURS, NA, _shown

# The closes in the quarters of two hours.
QUARTERS = (7.0, 3.0, 9.0, 4.0, 10.0, 2.0, 8.0, 6.0)

SUM = """type Sum
    float total = 0.0
    int bars = 0
"""


def _sum_and_count(closes) -> float:
    return sum(closes) + len(closes)


# For each row lines of a script, what a request asks for, and its value when the
# requested bars so far closed at these prices.
ROWS = {
    "an_object": (SUM + """var o = Sum.new()
add() =>
    o.total += close
    o.bars += 1
    o.total + o.bars
""", "add()", _sum_and_count),
    "a_map_and_a_matrix": ("""var byName = map.new<string, float>()
var byPlace = matrix.new<int>(1, 1, 0)
add() =>
    byName.put("a", nz(byName.get("a")) + close)
    byPlace.set(0, 0, byPlace.get(0, 0) + 1)
    byName.get("a") + byPlace.get(0, 0)
""", "add()", _sum_and_count),
    "an_object_that_the_scripts_own_lines_change": (SUM + """var o = Sum.new()
o.total += close
o.bars += 1
""", "o.total + o.bars", _sum_and_count),
    "an_object_that_a_function_keeps": (SUM + """add() =>
    var o = Sum.new()
    o.total += close
    o.bars += 1
    o.total + o.bars
""", "add()", _sum_and_count),
    # Each bar puts its close into the list, sums the prices there and then adds 1
    # to each of them. So the first of n prices has grown n - 1 times, the last not.
    "a_list_of_objects": ("""type Hour
    float price
var hours = array.new<Hour>()
hours.push(Hour.new(close))
s = 0.0
for h in hours
    s += h.price
    h.price += 1.0
""", "s", lambda closes: sum(closes) + len(closes) * (len(closes) - 1) / 2),
    "a_map_and_a_matrix_of_objects": (SUM + """var byName = map.new<string, Sum>()
var byPlace = matrix.new<Sum>(1, 1, Sum.new())
if not byName.contains("a")
    byName.put("a", Sum.new())
one = byName.get("a")
other = byPlace.get(0, 0)
one.total += close
other.bars += 1
""", "one.total + other.bars", _sum_and_count),
    # The list adds 100 for each bar.
    "an_object_that_holds_collections": ("""type Book
    map<string, float> sums
    matrix<int> counts
    array<float> closes
var book = Book.new(map.new<string, float>(), matrix.new<int>(1, 1, 0), array.new<float>())
book.sums.put("a", nz(book.sums.get("a")) + close)
book.counts.set(0, 0, book.counts.get(0, 0) + 1)
book.closes.push(close)
""", 'book.sums.get("a") + book.counts.get(0, 0) + 100 * book.closes.size()',
        lambda closes: _sum_and_count(closes) + 100 * len(closes)),
    # The close and 100 times the one before it, which another object holds.
    "a_chain_of_objects": ("""type Link
    float price
    Link before = na
var Link last = na
last := Link.new(close, last)
""", "last.price + 100 * (na(last.before) ? 0.0 : last.before.price)",
        lambda closes: closes[-1] + 100 * (closes[-2] if len(closes) > 1 else 0)),
}


@pytest.mark.parametrize("name", list(ROWS))
def test_an_open_hour_starts_each_time_from_what_the_hour_before_left(name):
    """A live run works the open hour out again on each of its four chart bars."""
    lines, asked, value = ROWS[name]
    output = _request_run(
        HEAD + lines + f'row = request.security(syminfo.tickerid, "60", {asked}, '
        "lookahead = barmerge.lookahead_on)\nplot(row)\n", "open", f"{name} in an open hour")
    ended = [closes[-1] for closes in OPEN_HOURS]
    assert [float(line.split()[-1]) for line in output.splitlines()] == pytest.approx([
        value([*ended[:hour], close]) for hour, closes in enumerate(OPEN_HOURS)
        for close in closes])


@pytest.mark.parametrize("name", list(ROWS))
def test_a_bar_of_a_lower_timeframe_counts_once(name):
    lines, asked, value = ROWS[name]
    names = [f"quarter{place}" for place in range(4)]
    bars = _shown(
        lines + f'row = request.security_lower_tf(syminfo.tickerid, "15", {asked})\n'
        + "".join(f"{variable} = row.get({place})\n" for place, variable in enumerate(names)),
        names, QUARTERS, parts=1, chart="60")
    assert bars == [
        pytest.approx([value(QUARTERS[:4 * hour + place + 1]) for place in range(4)])
        for hour in range(2)]


# Each chart bar has a fill at its open.
CALCULATED_AGAIN = """//@version=6
strategy("Objects of a request", calc_on_order_fills = true, calc_on_every_history_tick = true)
strategy.order("o", bar_index % 2 == 0 ? strategy.long : strategy.short)
place = bar_index
"""


@pytest.mark.parametrize("name", list(ROWS))
def test_a_chart_bar_that_is_calculated_again_adds_nothing(name):
    lines, asked, value = ROWS[name]
    call = f'request.security(syminfo.tickerid, "60", {asked}'
    calculations = _shown(
        lines + f"off = {call})\non = {call}, lookahead = barmerge.lookahead_on)\n",
        ["place", "off", "on"], HOURS, parts=4, chart="15", head=CALCULATED_AGAIN)
    last = {int(place): values for place, *values in calculations}
    assert len(calculations) > len(last) == 20
    # The second request stands below the first one. Where the expression itself adds to
    # what the script keeps, it runs that of the first one as well: twice as much an hour.
    # expectation corrected: once an hour in both -> twice in the second, because that is
    # what TradingView does (recorded; the test of the lines that both run is below).
    twice = 2 if name in ("an_object", "a_map_and_a_matrix") else 1
    # An hour shows its value from its last quarter on, and with lookahead from
    # its first one on.
    assert last == {place: pytest.approx([
        value(HOURS[:(place + 1) // 4]) if place > 2 else NA,
        twice * value(HOURS[:place // 4 + 1])], nan_ok=True) for place in range(20)}


# The scripts that were recorded: each function adds 1 to something that the
# script keeps, and the script never calls it outside its requests.
COUNTS = """type Box
    int count = 0
var Box box = Box.new()
var Box ahead = Box.new()
var Box own = Box.new()
var map<string, int> held = map.new<string, int>()
var matrix<int> grid = matrix.new<int>(1, 1, 0)
own.count += 1
ofObject() =>
    box.count += 1
    box.count
ofAhead() =>
    ahead.count += 1
    ahead.count
ofMap() =>
    held.put("n", nz(held.get("n")) + 1)
    held.get("n")
ofMatrix() =>
    grid.set(0, 0, grid.get(0, 0) + 1)
    grid.get(0, 0)
"""
COUNTED = ("bar_index + 1", "ofObject()", "ofMap()", "ofMatrix()")


def test_three_finer_bars_in_each_bar_of_the_chart_count_three_times():
    names = [f"last{place}" for place in range(4)]
    bars = _shown(
        COUNTS + "".join(
            f'finer{place} = request.security_lower_tf(syminfo.tickerid, "15", {asked})\n'
            f"last{place} = finer{place}.last()\n" for place, asked in enumerate(COUNTED))
        + "elements = finer0.size()\nchart = box.count\n",
        ["elements", *names, "chart"], HOURS, parts=3, chart="45")
    # The chart works ofObject() out once a bar.
    assert bars == [[3, *[3 * bar] * 4, bar] for bar in range(1, 6)]


def test_a_requests_expression_runs_wherever_its_line_runs():
    # Recorded on TradingView, 192 of 192 bars. A request runs the lines above its call,
    # and the expressions in them: ``off`` runs that of ``on`` ahead of its own, so its
    # object counts two an hour. The chart runs both, two a bar. ``both`` has the line
    # that adds 10 and its own function that adds 1.
    asked = ("ofObject()", "ofMap()", "ofMatrix()", "ofBoth()")
    names = ("counted", "mapped", "placed", "eleven")
    bars = _shown(
        COUNTS + "var Box both = Box.new()\nboth.count += 10\n"
        "ofBoth() =>\n    both.count += 1\n    both.count\n" + "".join(
            f'{name} = request.security(syminfo.tickerid, "60", {call}, '
            "lookahead = barmerge.lookahead_on)\n" for name, call in zip(names, asked))
        + 'off = nz(request.security(syminfo.tickerid, "60", ofObject()), -1)\nchart = box.count\n',
        [*names, "off", "chart"], HOURS, parts=4, chart="15")
    assert bars == [
        [*[(bar - 1) // 4 + 1] * 3, 11 * ((bar - 1) // 4 + 1), 2 * (bar // 4) if bar > 3 else -1,
         2 * bar] for bar in range(1, 21)]


FILLS = """var a = array.new<float>()
adds() =>
    a.push(close)
    a.size()
"""
STAYS = "var q = array.new<int>(50, 7)\n"

# For each row lines of a script, what each of its requests asks for, what the chart
# reads behind them, and its value on the chart's bar 1, 2, 3 and so on with this close.
LEFT_ON_THE_CHART = {
    # Two of the four are gone: 10 * 2 + 2.
    "a_list_of_each_bar": (
        "q = array.from(1, 2, 3, 4)\n", ["10 * q.pop() + q.pop()"], "10 * q.size() + q.last()",
        lambda bar, close: 22),
    "a_list_that_stays": (STAYS, ["q.pop()"], "q.size()", lambda bar, close: 50 - bar),
    "a_list_that_two_requests_take_from": (
        STAYS, ["q.pop()", "q.pop()"], "q.size()", lambda bar, close: 50 - 2 * bar),
    "a_list_that_a_function_takes_from": (
        STAYS + "taken() => q.pop()\n", ["taken()"], "q.size()", lambda bar, close: 50 - bar),
    "a_list_that_a_function_fills": (
        FILLS, ["adds()"], "100 * a.size() + a.last()", lambda bar, close: 100 * bar + close),
    "an_object": (COUNTS, ["ofObject()"], "box.count", lambda bar, close: bar),
    "a_map": (COUNTS, ["ofMap()"], 'nz(held.get("n"))', lambda bar, close: bar),
}

# A way to ask, the parts of 15 minutes in each bar of the chart, and its timeframe.
ASKED = {
    "an_hour": ('request.security(syminfo.tickerid, "60", {})', 4, "15"),
    "the_charts_own_bars": ("request.security(syminfo.tickerid, timeframe.period, {})", 4, "15"),
    "finer_bars": ('request.security_lower_tf(syminfo.tickerid, "15", {})', 3, "45"),
}


@pytest.mark.parametrize("way", list(ASKED))
@pytest.mark.parametrize("name", list(LEFT_ON_THE_CHART))
def test_the_chart_works_an_expression_out_once_a_bar_on_what_it_keeps(name, way):
    lines, asked, read, value = LEFT_ON_THE_CHART[name]
    request, parts, chart = ASKED[way]
    bars = _shown(
        lines + "".join(f"asked{place} = {request.format(expression)}\n"
                        for place, expression in enumerate(asked)) + f"left = {read}\n",
        ["left"], HOURS, parts=parts, chart=chart)
    # Four bars of the chart have an hour's close, or one.
    closes = [close for close in HOURS for _part in range(4 if chart == "15" else 1)]
    assert bars == [[value(bar, close)] for bar, close in enumerate(closes, 1)]


@pytest.mark.parametrize("way", ["an_hour", "the_charts_own_bars"])
def test_an_order_reads_the_charts_own_list_behind_a_request(way):
    # Each bar adds one value to the chart's list. A bar without a position orders one more
    # than the list holds, and the next bar closes it: 2, 4, 6 and so on.
    request, parts, chart = ASKED[way]
    bars = _shown(FILLS + f"asked = {request.format('adds()')}\n" + """held = strategy.position_size
if held == 0
    strategy.entry("L", strategy.long, qty = a.size() + 1)
else
    strategy.close_all()
""", ["held"], HOURS, parts=parts, chart=chart)
    assert bars == [[0 if bar % 2 else bar] for bar in range(1, 21)]


def test_an_hour_counts_once_where_each_chart_bar_has_a_fill():
    names = [f"count{place}" for place in range(4)]
    calculations = _shown(
        COUNTS + "".join(
            f'{name} = nz(request.security(syminfo.tickerid, "60", {asked}), -1)\n'
            for name, asked in zip(names, COUNTED))
        + 'on = request.security(syminfo.tickerid, "60", ofAhead(), '
        "lookahead = barmerge.lookahead_on)\nmine = own.count\n",
        ["place", *names, "on", "mine"], HOURS, parts=4, chart="15",
        head=CALCULATED_AGAIN.replace(", calc_on_every_history_tick = true", ""))
    last = {int(place): values for place, *values in calculations}
    assert len(calculations) > len(last) == 20
    # The first hour is there from the fourth bar on, with lookahead from the
    # first one on. The script's own line counts the bars of the chart.
    assert last == {bar - 1: [*[bar // 4 if bar > 3 else -1] * 4, (bar - 1) // 4 + 1, bar]
                    for bar in range(1, 21)}


def test_the_chart_has_a_map_and_a_matrix_of_its_own_from_a_request():
    # As with a list (tests/test_array_names.py), the chart has one of each for
    # a whole hour, with what it writes there. The request goes on with its own:
    # 7, 7 + 3, 10 + 9, 19 + 4 and 23 + 10.
    bars = _shown("""var byName = map.new<string, float>()
var byPlace = matrix.new<float>(1, 1, 0.0)
byName.put("a", nz(byName.get("a")) + close)
byPlace.set(0, 0, byPlace.get(0, 0) + close)
[ofName, ofPlace] = request.security(syminfo.tickerid, "60", [byName, byPlace])
p = 0.0
q = 0.0
if bar_index >= 3
    p := ofName.get("a")
    q := ofPlace.get(0, 0)
    ofName.put("a", -1.0)
    ofPlace.set(0, 0, -1.0)
""", ["p", "q"], HOURS, parts=4, chart="15")
    sums = (7, 10, 19, 23, 33)
    assert bars[3:] == [[sums[place // 4] if place % 4 == 3 else -1] * 2 for place in range(3, 20)]
