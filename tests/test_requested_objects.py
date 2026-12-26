"""The objects that a request's own lines make and change are the request's own.

A requested bar starts from what the requested bar before it left, whatever the
script keeps: an object, a list of objects, a map or a matrix. It counts once,
however often it is worked out and however often the chart's bar is calculated.

Recorded on TradingView on 23 December 2026 with an object, a map and a matrix
that a script keeps and that a function of a request changes: in an array of a
lower timeframe (192 of 192 rows), and in a script that calculates again on each
fill, with lookahead and without it (381 of 381 rows). And with two requests of
one function: what an expression changes, it changes wherever its line runs, for
the chart and for each request below it (192 of 192 rows). What stands in one line,
in one function, in a block or in a loop was recorded on 24 December 2026, with 192
of 192 rows for each script.
"""

from __future__ import annotations

import pytest

from pineforge_codegen import transpile, transpile_full
from pineforge_codegen.errors import CompileError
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
    "a_map_by_a_second_name": ("""var byName = map.new<string, float>()
other = byName
other.put("a", nz(other.get("a")) + close)
""", 'byName.get("a")', sum),
    # The script changes both through other names, which it has from an object.
    "a_map_and_a_matrix_under_other_names": ("""type Book
    map<string, float> sums
    matrix<int> counts
var byName = map.new<string, float>()
var byPlace = matrix.new<int>(1, 1, 0)
var book = Book.new(byName, byPlace)
sums = book.sums
counts = book.counts
sums.put("a", nz(sums.get("a")) + close)
counts.set(0, 0, counts.get(0, 0) + 1)
""", 'byName.get("a") + byPlace.get(0, 0)', _sum_and_count),
    # Each bar makes the list, and fills it through a name that it has from an object.
    "a_list_under_another_name": ("""type Book
    array<float> prices
held = array.new<float>()
book = Book.new(held)
taken = book.prices
taken.push(close)
""", "held.last()", lambda closes: closes[-1]),
    # The script changes it through the copy of an object out of a list.
    "a_map_of_an_object_in_a_list": ("""type Book
    map<string, float> sums
var byName = map.new<string, float>()
var shelf = array.from(Book.new(byName))
first = shelf.first()
sums = first.copy().sums
sums.put("a", nz(sums.get("a")) + close)
""", 'byName.get("a")', sum),
    # Every other bar copies the object. Until that bar ends both hold one list, so the copy has
    # its close too; the close of the next bar is only in the list of the original.
    "a_copy_of_an_object_with_a_list": ("""type Book
    array<float> closes
var one = Book.new(array.new<float>())
var Book two = na
if bar_index % 2 == 0
    two := one.copy()
one.closes.push(close)
""", "one.closes.sum() + 100 * two.closes.sum()",
        lambda closes: sum(closes) + 100 * sum(closes[:(len(closes) - 1) // 2 * 2 + 1])),
    # One list under four names: two variables, and the field of an object and of its copy.
    "a_list_of_a_copied_object_under_another_name": ("""type Book
    array<float> prices
held = array.new<float>()
book = Book.new(held)
other = book.copy()
taken = other.prices
taken.push(close)
""", "held.last() + 100 * book.prices.size()", lambda closes: closes[-1] + 100),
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


@pytest.mark.parametrize("timeframe", ['"60"', 'str.tostring(60 + 0 * bar_index)'],
                         ids=["an hour", "an hour that only the run knows"])
def test_a_bar_that_is_calculated_again_changes_a_requested_object_once(timeframe):
    # The chart adds 1 to the object of the last hour on each of its four bars. What a
    # calculation has added goes back before the next one.
    calculations = _shown(
        "type Row\n    float price\n    int bars = 0\n"
        f"Row last = request.security(syminfo.tickerid, {timeframe}, Row.new(close))\n"
        "if not na(last)\n    last.bars += 1\nseen = na(last) ? -1 : last.bars\n",
        ["place", "seen"], HOURS, parts=4, chart="15", head=CALCULATED_AGAIN)
    last = {int(place): seen for place, seen in calculations}
    assert len(calculations) > len(last) == 20
    assert last == {place: (place + 1) % 4 + 1 if place > 2 else -1 for place in range(20)}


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


def test_every_pass_of_a_loop_has_the_one_value_of_the_requested_bar():
    # Recorded on TradingView on 24 December 2026, 192 of 192 bars. A request in a loop works its
    # expression out once an hour. The chart, and a request below the loop, run it in each pass:
    # two a bar. So both passes get the last number of the list, and the chart's own list loses two.
    bars = _shown(COUNTS + """int first = 0
int second = 0
for i = 0 to 1
    int got = request.security(syminfo.tickerid, "60", ofObject(), lookahead = barmerge.lookahead_on)
    if i == 0
        first := got
    else
        second := got
int below = request.security(syminfo.tickerid, "60", box.count, lookahead = barmerge.lookahead_on)
chart = box.count
list = array.from(1, 2, 3, 4)
int p = 0
int q = 0
for i = 0 to 1
    int taken = request.security(syminfo.tickerid, "60", list.pop(), lookahead = barmerge.lookahead_on)
    if i == 0
        p := taken
    else
        q := taken
left = list.size()
""", ["first", "second", "below", "chart", "p", "q", "left"], HOURS, parts=4, chart="15")
    hours = [(bar - 1) // 4 + 1 for bar in range(1, 21)]
    assert bars == [[hour, hour, 2 * hour, 2 * bar, 4, 4, 2] for bar, hour in enumerate(hours, 1)]


# For each row the lines around a request ``@`` that takes the last of the nine numbers in a list
# of each bar, and how many the chart has left.
# expectation corrected: 9 -> 7 over a list and with a condition, because on TradingView the chart
# works the expression out in each pass of such a loop, too (recorded on 24 December 2026: of four
# numbers both passes get the last one, and the chart has two left on every bar).
LOOPS = {
    "counting_down": ("for turn = 2 to 1\n    asked := @\n", 7),
    "in_another_loop": ("for turn = 1 to 2\n    for again = 1 to 3\n        asked := @\n", 3),
    "in_a_function": (
        "asks() =>\n    float got = na\n    for turn = 1 to 2\n        got := @\n    got\n"
        "asked := asks()\n", 7),
    "around_a_function": ("asks() => @\nfor turn = 1 to 2\n    asked := asks()\n", 7),
    "over_a_list": ("for turn in array.from(1, 2)\n    asked := @\n", 7),
    "over_a_list_in_a_function": (
        "asks() =>\n    float got = na\n    for turn in array.from(1, 2)\n        got := @\n"
        "    got\nasked := asks()\n", 7),
    "over_a_list_around_a_function": (
        "asks() => @\nfor turn in array.from(1, 2)\n    asked := asks()\n", 7),
    "with_a_condition": ("turn = 0\nwhile turn < 2\n    turn += 1\n    asked := @\n", 7),
}


@pytest.mark.parametrize("name", list(LOOPS))
def test_a_request_in_a_loop_takes_from_the_list_of_its_own_bar(name):
    lines, left = LOOPS[name]
    bars = _shown(
        "kept = array.new<int>(8, 0)\nkept.push(bar_index)\nfloat asked = na\n"
        + lines.replace("@", HOUR.format("kept.pop()"))
        + "number = nz(asked, -1)\nleft = kept.size()\n",
        ["number", "left"], HOURS, parts=4, chart="15")
    # The hours have the numbers 0 to 4, and each one shows it from its last quarter on.
    assert bars == [[(bar + 1) // 4 - 1, left] for bar in range(20)]


@pytest.mark.parametrize("name", ["over_a_list", "with_a_condition"])
def test_a_request_below_a_loop_runs_its_passes_on_its_own_bars(name):
    # As below the counted loop above: each pass has taken one of the nine out there, too.
    bars = _shown(
        "kept = array.new<int>(9, 0)\nfloat asked = na\n"
        + LOOPS[name][0].replace("@", HOUR.format("kept.pop()"))
        + f"below = nz({HOUR.format('kept.size()')}, -1)\n", ["below"], HOURS, parts=4, chart="15")
    assert bars == [[7 if bar > 2 else -1] for bar in range(20)]


FILLS = """var a = array.new<float>()
adds() =>
    a.push(close)
    a.size()
"""
STAYS = "var q = array.new<int>(50, 7)\n"

OF = "of(string on) => nz(request.security(syminfo.tickerid, on, ofObject()), -1)\n"
WITH_MORE = (
    "withMore(string on, float more) =>\n"
    "    more + nz(request.security(syminfo.tickerid, on, ofObject()), -1)\n")
HOURLY = 'hourly() => nz(request.security(syminfo.tickerid, "60", adds()), -1)\n'
HALVES = 'halves() => nz(request.security(syminfo.tickerid, "30", adds()), -1)\n'
# One line that makes two calls ``@1`` and ``@2``, whose requests count in one object or one
# list. For each row lines of the script, the calls in the order in which they run, the
# quarters in a bar of the second one's request, the lines around them, what these show for the
# two counts, and the chart's own count.
IN_ONE_LINE = {
    "in_a_comparison": (
        COUNTS + OF, 'of("60")', 'of("30")', 2, "shown = 0\nif 5 * @1 > @2\n    shown := 1\n",
        lambda one, two: int(5 * one > two), "box.count"),
    "in_a_difference": (
        COUNTS + OF, 'of("60")', 'of("30")', 2, "shown = 100 * @1 - @2\n",
        lambda one, two: 100 * one - two, "box.count"),
    "as_two_arguments": (
        COUNTS + OF, 'of("60")', 'of("30")', 2, "shown = math.max(5 * @1, @2)\n",
        lambda one, two: max(5 * one, two), "box.count"),
    "with_one_timeframe": (
        COUNTS + OF, 'of("60")', 'of("60")', 4, "shown = 100 * @1 + @2\n",
        lambda one, two: 100 * one + two, "box.count"),
    "of_two_functions": (
        FILLS + HOURLY + HALVES, "hourly()", "halves()", 2, "shown = 100 * @1 + @2\n",
        lambda one, two: 100 * one + two, "a.size()"),
    "one_given_to_the_other": (
        COUNTS + WITH_MORE, 'withMore("60", 0)', 'withMore("30", 100 * @1)', 2, "shown = @2\n",
        lambda one, two: 100 * one + two, "box.count"),
}


def _counted(bar: int, quarters: int, times: int = 1) -> int:
    """The count of a request with so many quarters in a bar, on this bar of the chart."""
    return times * (bar // quarters) if bar >= quarters else -1


@pytest.mark.parametrize("written", ["in_one_line", "on_two_lines"])
@pytest.mark.parametrize("name", list(IN_ONE_LINE))
def test_a_call_sees_the_lines_above_and_no_other_call_of_its_line(name, written):
    # On two lines the second request runs the call above it, too, so it counts twice in each of
    # its bars. In one line it counts as if it stood there alone. The chart counts twice a bar.
    # expectation corrected: twice -> once in one line, because TradingView does so (recorded on
    # 24 December 2026 with two calls of one function, for one timeframe and for two, and with
    # calls of two functions, 192 of 192 bars each).
    lines, first, second, quarters, around, value, count = IN_ONE_LINE[name]
    times = 1
    if written == "on_two_lines":
        lines += f"one = {first}\ntwo = {second.replace('@1', 'one')}\n"
        first, second, times = "one", "two", 2
    bars = _shown(
        lines + around.replace("@2", second).replace("@1", first) + f"chart = {count}\n",
        ["shown", "chart"], HOURS, parts=4, chart="15")
    assert bars == [[value(_counted(bar, 4), _counted(bar, quarters, times)), 2 * bar]
                    for bar in range(1, 21)]


# expectation corrected: 3 -> 4 for the second call in one line, because of the same recording.
@pytest.mark.parametrize("line, second", [
    ('shown = 10 * of("60") + of("30")\n', 4),
    ('one = of("60")\ntwo = of("30")\nshown = 10 * one + two\n', 3),
], ids=["in_one_line", "on_two_lines"])
def test_two_calls_take_from_the_list_as_the_lines_above_have_left_it(line, second):
    # The first call takes the 4 out of the list of its own bar.
    bars = _shown(
        "kept = array.from(1, 2, 3, 4)\n"
        "of(string on) => nz(request.security(syminfo.tickerid, on, kept.pop()), -1)\n"
        + line + "left = kept.size()\n", ["shown", "left"], HOURS, parts=4, chart="15")
    assert bars == [[(40 if bar > 3 else -10) + (second if bar > 1 else -1), 2]
                    for bar in range(1, 21)]


def test_an_order_takes_what_two_calls_in_its_line_give():
    # expectation corrected: twice -> once an hour's half, because of the same recording.
    bars = _shown(
        COUNTS + OF + 'strategy.order("o", strategy.long, 10 + of("60") + of("30"))\n'
        "owned = strategy.position_size\n", ["owned"], HOURS, parts=4, chart="15")
    asked = [10 + _counted(bar, 4) + _counted(bar, 2) for bar in range(1, 21)]
    # Each bar's order is filled on the next one.
    assert bars == [[sum(asked[:bar])] for bar in range(20)]


# The chart reads that object in the line, too, or does something else there. The requests don't
# see it. For each row the lines, and what they show for the two counts on the chart's bar 1, 2, 3
# and so on, whose own count grows by two a bar.
# expectation corrected: refused (PF-E3126) -> these numbers, because of the same recording: no
# call has to stand on a line of its own.
BESIDE_THE_CHARTS_OWN = {
    "ahead_of_the_object": (
        'shown = of("60") + of("30") + box.count\n', lambda bar, one, two: one + two + 2 * bar),
    # The first call has counted there already, the second one not yet.
    "around_the_object_by_another_name": (
        'other = box\nshown = of("60") + other.count + of("30")\n',
        lambda bar, one, two: one + 2 * bar - 1 + two),
    "one_given_to_the_other_behind_the_object": (
        WITH_MORE + 'shown = box.count + withMore("30", withMore("60", 0))\n',
        lambda bar, one, two: 2 * bar - 2 + one + two),
    "behind_an_order": (
        'orders() =>\n    strategy.order("o", strategy.long)\n    1\n'
        'shown = orders() + of("60") + of("30")\n', lambda bar, one, two: 1 + one + two),
}


@pytest.mark.parametrize("name", list(BESIDE_THE_CHARTS_OWN))
def test_two_calls_in_one_line_can_stand_beside_what_the_chart_does_there(name):
    lines, value = BESIDE_THE_CHARTS_OWN[name]
    bars = _shown(COUNTS + OF + lines, ["shown"], HOURS, parts=4, chart="15")
    assert bars == [[value(bar, _counted(bar, 4), _counted(bar, 2))] for bar in range(1, 21)]


# Two such calls in one line where a bar can pass one of them by, or the line. A request counts on
# each of its bars all the same, and the chart where it comes to the call. For each row the lines,
# and what they show and the chart counts on its bar 1, 2, 3 and so on, of which so many so far
# have closed above 5.
# expectation corrected: refused (PF-E3126) -> these numbers, because it is recorded now when
# TradingView works them out (the tests of a request that a bar passes by, below).
PASSED_BY_IN_ONE_LINE = {
    "behind_and": (
        'shown = of("60") > 0 and of("30") > 0 ? 1 : 0\n',
        lambda bar, high: [int(bar > 3), bar + max(bar - 3, 0)]),
    "in_two_arms": (
        'shown = close > 5 ? of("60") : of("30")\n',
        lambda bar, high: [_counted(bar, 4 if HOURS[(bar - 1) // 4] > 5 else 2), bar]),
    "in_a_block": (
        'shown = 0\nif close > 5\n    shown := of("60") + of("30")\n',
        lambda bar, high: [_counted(bar, 4) + _counted(bar, 2)
                           if HOURS[(bar - 1) // 4] > 5 else 0, 2 * high]),
}


@pytest.mark.parametrize("name", list(PASSED_BY_IN_ONE_LINE))
def test_two_calls_in_one_line_count_where_a_bar_comes_to_them(name):
    lines, values = PASSED_BY_IN_ONE_LINE[name]
    bars = _shown(COUNTS + OF + lines + "chart = box.count\n", ["shown", "chart"], HOURS, parts=4,
                  chart="15")
    above = [HOURS[bar // 4] > 5 for bar in range(20)]
    assert bars == [values(bar, sum(above[:bar])) for bar in range(1, 21)]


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
    "a_list_with_a_second_name_in_a_function": (
        STAYS + "taken() =>\n    list = q\n    list.pop()\n", ["taken()"], "q.size()",
        lambda bar, close: 50 - bar),
    "an_object": (COUNTS, ["ofObject()"], "box.count", lambda bar, close: bar),
    "a_map": (COUNTS, ["ofMap()"], 'nz(held.get("n"))', lambda bar, close: bar),
}

# A way to ask, the parts of 15 minutes in each bar of the chart, and its timeframe. The
# finer request asks for a sum: it doesn't know yet what kind of value a list's method gives.
ASKED = {
    "an_hour": ('request.security(syminfo.tickerid, "60", {})', 4, "15"),
    "the_charts_own_bars": ("request.security(syminfo.tickerid, timeframe.period, {})", 4, "15"),
    "finer_bars": ('request.security_lower_tf(syminfo.tickerid, "15", {} + 0)', 3, "45"),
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


# A line of the function around a request changes what the script keeps, and the request asks
# for what the line gave. The line runs once a bar on the chart, and once an hour for the
# request. For each row lines of a script, those of the function, what the request asks for
# and its value after so many hours, and what tells the chart's own count.
KEPT_BY_THE_FUNCTION = {
    "an_object": (COUNTS, ["kept = ofObject()"], "kept", lambda hours: hours, "box.count"),
    "a_map": (COUNTS, ["kept = ofMap()"], "kept", lambda hours: hours, 'held.get("n")'),
    "a_list": (FILLS, ["kept = adds()"], "kept", lambda hours: hours, "a.size()"),
    "a_function_of_one_line": (
        STAYS + "taken() => q.pop()\n", ["kept = taken()"], "kept", lambda hours: 7,
        "50 - q.size()"),
    "a_name_that_the_script_has_too": (
        COUNTS + "kept = 1\n", ["kept = ofObject()"], "kept", lambda hours: hours,
        "box.count + kept - 1"),
    "read_twice": (
        COUNTS, ["kept = ofObject()"], "10 * kept + kept", lambda hours: 11 * hours, "box.count"),
    "through_another_variable": (
        COUNTS, ["kept = ofObject()", "more = kept + 1"], "more", lambda hours: hours + 1,
        "box.count"),
    # The first line reads the count that the hour before left.
    "behind_a_line_that_reads_it": (
        COUNTS + "counted() => box.count\n", ["before = counted()", "kept = ofObject()"],
        "10 * before + kept", lambda hours: 10 * (hours - 1) + hours, "box.count"),
    # The request doesn't read what the first line gave.
    # expectation corrected: refused -> twice an hour, because a request runs the lines above it,
    # those of its function, too (recorded for what another request asks for in such a line).
    "behind_another_line_that_counts": (
        COUNTS, ["other = ofObject()", "kept = ofObject()"], "kept", lambda hours: 2 * hours,
        "box.count / 2"),
    "a_list_that_a_line_fills": (
        FILLS, ["a.push(close)"], "a.size()", lambda hours: hours, "a.size()"),
}


@pytest.mark.parametrize("name", list(KEPT_BY_THE_FUNCTION))
def test_a_request_asks_for_what_a_line_of_its_function_gave_when_it_changed_something(name):
    lines, above, asked, value, count = KEPT_BY_THE_FUNCTION[name]
    bars = _shown(
        lines + "asks(string on) =>\n" + "".join(f"    {line}\n" for line in above)
        + f"    nz(request.security(syminfo.tickerid, on, {asked}), -1)\n"
        + f'hour = asks("60")\nchart = {count}\n', ["hour", "chart"], HOURS, parts=4, chart="15")
    assert bars == [[value(bar // 4) if bar > 3 else -1, bar] for bar in range(1, 21)]


def test_two_requests_ask_for_one_variable_of_their_function():
    bars = _shown(COUNTS + """asks() =>
    kept = ofObject()
    hour = request.security(syminfo.tickerid, "60", kept)
    half = request.security(syminfo.tickerid, "30", kept)
    [nz(hour, -1), nz(half, -1)]
[hour, half] = asks()
chart = box.count
""", ["hour", "half", "chart"], HOURS, parts=4, chart="15")
    assert bars == [[bar // 4 if bar > 3 else -1, bar // 2 if bar > 1 else -1, bar]
                    for bar in range(1, 21)]


def test_a_request_for_such_a_variable_is_refused_where_a_count_would_be_missing():
    # A bar can pass the function by.
    with pytest.raises(CompileError, match="kept"):
        transpile(HEAD + COUNTS + "asks() =>\n    kept = ofObject()\n"
                  '    request.security(syminfo.tickerid, "60", kept)\n'
                  "asked = 0\nif bar_index % 2 == 0\n    asked := asks()\nplot(asked)\n")


HOUR = 'request.security(syminfo.tickerid, "60", {})'
AHEAD = HOUR.replace("{}", "{}, lookahead = barmerge.lookahead_on")
# An object that the script keeps, and requests that use it, all with lookahead but for the last
# one: two that count in it, for an hour and for half an hour, and one that reads the count for an
# hour.
BOX = """type Box
    int count = 0
var Box own = Box.new()
add(Box box) =>
    box.count += 1
    box.count
"""
USES = {
    "@COUNT": AHEAD.format("add(own)"),
    "@HALF": AHEAD.format("add(own)").replace('"60"', '"30"'),
    "@READ": AHEAD.format("own.count"),
    "@ENDED": HOUR.format("add(own)"),
    "@PAIR": AHEAD.format("[add(own), bar_index]"),
}
# Recorded on TradingView on 24 December 2026, 192 of 192 bars each, with two timeframes of which
# one is twice the other. For each row the lines, the variables that they fill, and what these hold
# with the hour's number, the half's number and the chart's bar; then the chart's own count, which
# most of the recorded scripts show.
TOGETHER = {
    # All that a line writes out is one row: each of its requests runs all of it on its own bars, in
    # the order of the line. So the first of two gives one less than twice its number.
    "two_in_one_line": (
        "a = @COUNT * 1000 + @COUNT\n", ["a"],
        lambda hour, half, bar: [1000 * (2 * hour - 1) + 2 * hour, 2 * bar]),
    "three_in_one_line": (
        "a = (@COUNT * 1000 + @HALF) * 1000 + @COUNT\n", ["a"],
        lambda hour, half, bar: [
            (1000 * (3 * hour - 2) + 3 * half - 1) * 1000 + 3 * hour, 3 * bar]),
    "with_and_without_lookahead": (
        "a = @COUNT * 1000 + nz(@ENDED)\n", ["a"],
        lambda hour, half, bar: [1000 * (2 * hour - 1) + 2 * (bar // 4), 2 * bar]),
    "in_two_arms": (
        "a = bar_index % 3 == 0 ? @COUNT : @HALF\n", ["a"],
        lambda hour, half, bar: [2 * hour - 1 if bar % 3 == 1 else 2 * half, 2 * bar]),
    "in_a_tuple_of_a_function": (
        "asks() => [@COUNT, @COUNT]\n[a, b] = asks()\n", ["a", "b"],
        lambda hour, half, bar: [2 * hour - 1, 2 * hour, 2 * bar]),
    "one_reads_behind_the_count": (
        "a = @COUNT * 1000 + @READ\n", ["a"], lambda hour, half, bar: [1001 * hour, bar]),
    "one_reads_ahead_of_the_count": (
        "a = @READ * 1000 + @COUNT\n", ["a"],
        lambda hour, half, bar: [1000 * (hour - 1) + hour, bar]),
    # A function that is called there runs behind the row, wherever it stands in the line.
    "ahead_of_a_call": (
        "asks() => @COUNT\na = @COUNT * 1000 + asks()\n", ["a"],
        lambda hour, half, bar: [1000 * hour + 2 * hour, 2 * bar]),
    "behind_a_call": (
        "asks() => @COUNT\na = asks() * 1000 + @COUNT\n", ["a"],
        lambda hour, half, bar: [1000 * 2 * hour + hour, 2 * bar]),
    # No request sees what else the line does, nor what a call on the way to it is given. Where its
    # expression takes that, it works it out itself, ahead of the expression.
    "beside_the_charts_count": (
        "a = add(own) * 1000 + @READ\n", ["a"], lambda hour, half, bar: [1000 * bar, bar]),
    "in_a_function_that_is_given_a_count": (
        "asks(int more) => more * 1000 + @READ\na = asks(add(own))\n", ["a"],
        lambda hour, half, bar: [1000 * bar, bar]),
    "below_a_line_of_such_a_function": (
        "asks(int more) =>\n    counted = add(own)\n    more * 0 + " + AHEAD.format("counted")
        + "\na = asks(add(own))\n", ["a"], lambda hour, half, bar: [hour, 2 * bar]),
    "with_the_count_that_is_given": (
        "asks(int x) => " + AHEAD.format("add(own) * 100 + x") + "\na = asks(add(own))\n", ["a"],
        lambda hour, half, bar: [202 * hour - 1, 2 * bar]),
    # The requests in the condition of a block stand above it, and nothing else of the condition.
    "in_a_condition_and_its_block": (
        "a = 0\nif @COUNT > 0\n    a := @HALF\n", ["a"],
        lambda hour, half, bar: [2 * half, 2 * bar]),
    "below_the_charts_count_in_a_condition": (
        "a = -1\nif add(own) > 0\n    a := @READ\n", ["a"], lambda hour, half, bar: [0, bar]),
    # Of two lines the lower one runs what the upper one asks for: in the script, in a function, in
    # two calls, and in a block or a loop once on each of its bars, whether that comes there or not.
    "on_two_lines": (
        "a = @COUNT\nb = @COUNT\n", ["a", "b"],
        lambda hour, half, bar: [hour, 2 * hour, 2 * bar]),
    "in_one_function": (
        "asks() =>\n    first = @COUNT\n    second = @HALF\n    [first, second]\n[a, b] = asks()\n",
        ["a", "b"], lambda hour, half, bar: [hour, 2 * half, 2 * bar]),
    "in_variables_of_a_function": (
        "asks() =>\n    first = 0\n    second = 0\n    first := @COUNT\n    second := @COUNT\n"
        "    [first, second]\n[a, b] = asks()\n", ["a", "b"],
        lambda hour, half, bar: [hour, 2 * hour, 2 * bar]),
    "in_two_calls": (
        "asks(simple string on) => " + AHEAD.format("add(own)").replace('"60"', "on")
        + '\na = asks("60")\nb = asks("30")\n', ["a", "b"],
        lambda hour, half, bar: [hour, 2 * half, 2 * bar]),
    "in_one_block": (
        "a = 0\nb = 0\nif bar_index % 3 == 0\n    a := @COUNT\n    b := @COUNT\n", ["a", "b"],
        lambda hour, half, bar: [
            *([hour, 2 * hour] if bar % 3 == 1 else [0, 0]), 2 * ((bar + 2) // 3)]),
    "in_one_loop": (
        "a = 0\nb = 0\nfor turn = 0 to 1\n    a := @COUNT\n    b := @COUNT\n", ["a", "b"],
        lambda hour, half, bar: [hour, 2 * hour, 4 * bar]),
    # Two declarations of a function with the same words have one request, which doesn't see what a
    # line between them changes.
    "declared_twice_in_a_function": (
        "asks() =>\n    first = @COUNT\n    between = add(own)\n    second = @COUNT\n"
        "    [first, second + between * 0]\n[a, b] = asks()\n", ["a", "b"],
        lambda hour, half, bar: [hour, hour, 2 * bar]),
    # Also where the request is a part of what both say, but not where one says more than the
    # other; for tuples; and in a block of a function, but not of the script. Recorded on 25
    # December 2026.
    "declared_twice_inside_a_call": (
        "asks() =>\n    first = nz(@COUNT, -1)\n    second = nz(@COUNT, -1)\n    [first, second]\n"
        "[a, b] = asks()\n", ["a", "b"], lambda hour, half, bar: [hour, hour, bar]),
    "declared_alone_and_in_a_sum": (
        "asks() =>\n    first = @COUNT\n    second = @COUNT + 0\n    [first, second]\n"
        "[a, b] = asks()\n", ["a", "b"], lambda hour, half, bar: [hour, 2 * hour, 2 * bar]),
    "declared_twice_as_a_tuple": (
        "asks() =>\n    [first, one] = @PAIR\n    [second, two] = @PAIR\n    [first, second]\n"
        "[a, b] = asks()\n", ["a", "b"], lambda hour, half, bar: [hour, hour, bar]),
    "declared_twice_in_a_block_of_a_function": (
        "asks() =>\n    both = 0\n    if bar_index >= 0\n        first = @COUNT\n"
        "        second = @COUNT\n        both := first * 1000 + second\n    both\na = asks()\n",
        ["a"], lambda hour, half, bar: [1001 * hour, bar]),
    "declared_twice_in_a_block_of_the_script": (
        "a = 0\nif bar_index >= 0\n    first = @COUNT\n    second = @COUNT\n"
        "    a := first * 1000 + second\n", ["a"],
        lambda hour, half, bar: [1002 * hour, 2 * bar]),
}


def _counts(lines: str, names: list[str]) -> list[list[float]]:
    """What ``names`` and the chart's own count hold on each bar."""
    for mark, request in USES.items():
        lines = lines.replace(mark, request)
    return _shown(BOX + lines + "chart = own.count\n", [*names, "chart"], HOURS, parts=4,
                  chart="15")


@pytest.mark.parametrize("name", list(TOGETHER))
def test_requests_that_use_one_object_run_in_their_order(name):
    lines, names, values = TOGETHER[name]
    assert _counts(lines, names) == [
        values((bar + 3) // 4, (bar + 1) // 2, bar) for bar in range(1, 21)]


def _every_third(bar: int, *values) -> list:
    """``values`` on a bar that comes to the block, and nothing on any other one."""
    return [value if bar % 3 == 1 else 0 for value in values]


# The same rule on each step of the way to a request: its bars run the lines above that step, in a
# block, in a loop and in a function, with what the requests in them ask for, and nothing else of
# the step. So each row has the values of the same requests on lines of their own. These ways to a
# request aren't recorded one by one. Such scripts were refused (PF-E3016, PF-E3126).
CALLS = "asks() => @COUNT\n"
CALLS_ON = "asks(simple string on) => " + AHEAD.format("add(own)").replace('"60"', "on") + "\n"
A_AND_B = "a = 0\nb = 0\n"
REACHED = A_AND_B + "if bar_index % 3 == 0\n"
IN_PASSES = A_AND_B + "for turn = 1 to 2\n"
OUTER = "outer() =>\n"
ON_THE_WAY = {
    # A line above calls a function that makes a request, or holds one in a block of its own.
    "a_call_below_a_call_in_a_block": (
        CALLS + REACHED + "    a := asks()\n    b := asks()\n", ["a", "b"],
        lambda hour, half, bar: [*_every_third(bar, hour, 2 * hour), 2 * ((bar + 2) // 3)]),
    "a_request_below_a_call_in_a_block": (
        CALLS + REACHED + "    a := asks()\n    b := @COUNT\n", ["a", "b"],
        lambda hour, half, bar: [*_every_third(bar, hour, 2 * hour), 2 * ((bar + 2) // 3)]),
    "a_call_below_a_request_in_a_block": (
        CALLS + REACHED + "    a := @COUNT\n    b := asks()\n", ["a", "b"],
        lambda hour, half, bar: [*_every_third(bar, hour, 2 * hour), 2 * ((bar + 2) // 3)]),
    "below_a_call_in_a_sum": (
        CALLS + REACHED + "    int one = nz(asks(), -1) + 5\n    a := one\n    b := asks()\n",
        ["a", "b"],
        lambda hour, half, bar: [*_every_third(bar, hour + 5, 2 * hour), 2 * ((bar + 2) // 3)]),
    "below_a_call_for_another_timeframe": (
        CALLS_ON + REACHED + '    a := asks("60")\n    b := asks("30")\n', ["a", "b"],
        lambda hour, half, bar: [*_every_third(bar, hour, 2 * half), 2 * ((bar + 2) // 3)]),
    "a_call_below_a_call_in_a_loop": (
        CALLS + IN_PASSES + "    a := asks()\n    b := asks()\n", ["a", "b"],
        lambda hour, half, bar: [hour, 2 * hour, 4 * bar]),
    "a_call_below_a_call_in_a_function": (
        CALLS + OUTER + "    one = asks()\n    two = asks()\n    [one, two]\n[a, b] = outer()\n",
        ["a", "b"], lambda hour, half, bar: [hour, 2 * hour, 2 * bar]),
    "a_request_below_a_call_in_a_function": (
        CALLS + OUTER + "    one = asks()\n    two = @HALF\n    [one, two]\n[a, b] = outer()\n",
        ["a", "b"], lambda hour, half, bar: [hour, 2 * half, 2 * bar]),
    # An hour runs such a block as any line above, where its condition holds on the hour's bar.
    "below_a_block_with_a_request_in_a_function": (
        OUTER + "    one = 0\n    if bar_index % 2 == 0\n        one := @COUNT\n    two = @COUNT\n"
        "    [one, two]\n[a, b] = outer()\n", ["a", "b"],
        lambda hour, half, bar: [
            hour if bar % 2 else 0, hour + (hour + 1) // 2, bar + (bar + 1) // 2]),
    # A function around the call changes the object itself.
    "in_a_function_that_counts": (
        CALLS + OUTER + "    own.count += 10\n    asks()\na = outer()\n", ["a"],
        lambda hour, half, bar: [11 * hour, 11 * bar]),
    "in_a_function_that_counts_on_some_bars": (
        CALLS + OUTER + "    if bar_index % 2 == 0\n        own.count += 10\n    asks()\n"
        "a = outer()\n", ["a"], lambda hour, half, bar: [
            hour + 10 * ((hour + 1) // 2), bar + 10 * ((bar + 1) // 2)]),
    "in_a_function_that_counts_what_it_is_given": (
        CALLS + "outer(int more) =>\n    own.count += more\n    asks()\n"
        "a = outer(10)\nb = outer(20)\n", ["a", "b"],
        lambda hour, half, bar: [11 * hour, 32 * hour, 32 * bar]),
    "in_two_functions_that_count": (
        CALLS + "inner() =>\n    own.count += 100\n    asks()\n" + OUTER
        + "    own.count += 10\n    inner()\na = outer()\n", ["a"],
        lambda hour, half, bar: [111 * hour, 111 * bar]),
    # One line of a loop makes two calls. They don't see each other, and every pass has the one
    # value of the requested bar.
    "twice_in_a_line_of_a_loop": (
        CALLS + IN_PASSES + "    a := asks() + asks()\n", ["a"],
        lambda hour, half, bar: [2 * hour, 4 * bar]),
    "twice_in_a_line_of_a_loop_with_a_condition": (
        CALLS + A_AND_B + "while b < 2\n    b += 1\n    a := asks() + asks()\n", ["a"],
        lambda hour, half, bar: [2 * hour, 4 * bar]),
    "two_timeframes_in_a_line_of_a_loop": (
        CALLS_ON + IN_PASSES + '    a := asks("60") * 100 + asks("30")\n', ["a"],
        lambda hour, half, bar: [100 * hour + half, 4 * bar]),
    "twice_in_a_line_of_a_loop_in_a_function": (
        CALLS + OUTER + "    got = 0\n    for turn = 1 to 2\n        got := asks() + asks()\n"
        "    got\na = outer()\n", ["a"], lambda hour, half, bar: [2 * hour, 4 * bar]),
}


@pytest.mark.parametrize("name", list(ON_THE_WAY))
def test_a_request_has_what_the_lines_on_the_way_to_it_change(name):
    lines, names, values = ON_THE_WAY[name]
    assert _counts(lines, names) == [
        values((bar + 3) // 4, (bar + 1) // 2, bar) for bar in range(1, 21)]


# The same for a list. For each row the lines, what they show, and its values with the number of the
# hour and of the chart's bar.
POPS = "fresh = array.from(1, 2, 3, 4)\npops() => " + AHEAD.format("fresh.pop()") + "\n"
ON_THE_WAY_TO_A_LIST = {
    "a_call_below_a_call_in_a_block": (
        POPS + REACHED + "    a := pops()\n    b := pops()\nleft = fresh.size()\n",
        ["a", "b", "left"],
        lambda hour, bar: [*_every_third(bar, 4, 3), 2 if bar % 3 == 1 else 4]),
    "twice_in_a_line_of_a_loop": (
        POPS + IN_PASSES + "    a := pops() + pops()\nleft = fresh.size()\n", ["a", "left"],
        lambda hour, bar: [8, 0]),
    "in_a_function_that_fills_it": (
        "var kept = array.new<int>()\nfills() =>\n    kept.push(1)\n    kept.size()\n"
        "asks() => " + AHEAD.format("fills()") + "\n" + OUTER
        + "    kept.push(0)\n    asks()\na = outer()\nleft = kept.size()\n", ["a", "left"],
        lambda hour, bar: [2 * hour, 2 * bar]),
}


@pytest.mark.parametrize("name", list(ON_THE_WAY_TO_A_LIST))
def test_a_request_has_the_list_as_the_lines_on_the_way_to_it_leave_it(name):
    lines, names, values = ON_THE_WAY_TO_A_LIST[name]
    assert _shown(lines, names, HOURS, parts=4, chart="15") == [
        values((bar + 3) // 4, bar) for bar in range(1, 21)]


# The expression that changes the object makes a request itself. That one has the value of the same
# request on a line of its own ahead. For each row the lines with it in the expression and with it
# ahead, and how often an hour and the chart count.
INNER = AHEAD.format("bar_index").replace('"60"', '"30"')
WITH_ANOTHER = AHEAD.format("add(own) * 100 + @INNER")
BESIDE_ANOTHER = f"inner = {INNER}\na = {WITH_ANOTHER.replace('@INNER', 'inner')}\n"
ANOTHER_INSIDE = {
    "on_a_line": (
        f"a = {WITH_ANOTHER}\n", BESIDE_ANOTHER, lambda hour, bar: [hour, bar]),
    "in_a_function": (
        f"asks() => {WITH_ANOTHER}\na = asks()\n", BESIDE_ANOTHER,
        lambda hour, bar: [hour, bar]),
    "in_a_function_that_the_expression_calls": (
        "both() =>\n    own.count += 1\n    own.count * 100 + @INNER\n"
        f"a = {AHEAD.format('both()')}\n", BESIDE_ANOTHER, lambda hour, bar: [hour, bar]),
    "in_a_block": (
        f"a = 0\nif bar_index % 3 == 0\n    a := {WITH_ANOTHER}\n",
        f"inner = {INNER}\na = 0\nif bar_index % 3 == 0\n"
        f"    a := {WITH_ANOTHER.replace('@INNER', 'inner')}\n",
        lambda hour, bar: [*_every_third(bar, hour), (bar + 2) // 3]),
    "in_a_tuple": (
        f"[c, d] = {AHEAD.format('[add(own) * 100, @INNER]')}\na = c + d\n",
        f"inner = {INNER}\n[c, d] = {AHEAD.format('[add(own) * 100, inner]')}\na = c + d\n",
        lambda hour, bar: [hour, bar]),
    # The call decides what the other request asks for, and a function around that call counts.
    "in_a_line_above_that_the_call_decides": (
        "half(simple string on) => " + INNER.replace('"30"', "on") + "\n"
        "asks(simple string on) =>\n    more = half(on)\n    "
        + AHEAD.format("add(own) * 100 + more") + "\n" + OUTER
        + '    own.count += 10\n    asks("30")\na = outer()\n',
        "own.count += 10\n" + BESIDE_ANOTHER, lambda hour, bar: [11 * hour, 11 * bar]),
}


@pytest.mark.parametrize("name", list(ANOTHER_INSIDE))
def test_another_request_in_the_expression_has_the_value_of_one_on_a_line_ahead(name):
    inside, ahead, values = ANOTHER_INSIDE[name]
    bars = _counts(inside.replace("@INNER", INNER), ["a"])
    assert bars == _counts(ahead, ["a"])
    # The hundreds are the count.
    assert [[a // 100, chart] for a, chart in bars] == [
        values((bar + 3) // 4, bar) for bar in range(1, 21)]


# Here the request would miss a change, or the change would miss what a request gave.
MISSES_A_CHANGE = {
    "a_bar_can_pass_the_function_that_counts_by": (
        CALLS + OUTER + "    own.count += 10\n    asks()\n" + REACHED + "    a := outer()\n"),
    "a_line_counts_what_a_request_gave": (
        CALLS + REACHED + "    a := asks()\n    own.count += a\n    b := asks()\n"),
    "the_request_in_the_expression_counts_too": (
        f"a = {WITH_ANOTHER.replace('@INNER', '@HALF')}\n"),
    "the_request_in_the_expression_reads_the_count": (
        f"a = {WITH_ANOTHER.replace('@INNER', '@READ')}\n"),
}


@pytest.mark.parametrize("name", list(MISSES_A_CHANGE))
def test_a_request_that_would_miss_a_change_is_refused(name):
    with pytest.raises(CompileError) as refused:
        _counts(MISSES_A_CHANGE[name], ["a"])
    assert refused.value.diagnostics[0].code == "PF-E3016"


def test_two_requests_take_from_one_list_one_after_the_other():
    # Recorded on TradingView on 24 December 2026, 192 of 192 bars. Ahead of its own number the
    # second request takes the one that the first request asks for, from the list that each bar
    # makes and from the one that stays. The chart takes both.
    fresh = AHEAD.format("fresh.pop()")
    kept = AHEAD.format("kept.pop() + 900 - kept.size()")
    bars = _shown(f"""fresh = array.from(1, 2, 3, 4)
var kept = array.new<int>(900, 0)
a = {fresh}
b = {fresh}
rest = fresh.size()
c = {kept}
d = {kept}
gone = 900 - kept.size()
""", ["a", "b", "rest", "c", "d", "gone"], HOURS, parts=4, chart="15")
    assert bars == [[4, 3, 2, (bar + 3) // 4, 2 * ((bar + 3) // 4), 2 * bar]
                    for bar in range(1, 21)]


TWICE = "    s = 0.0\n    for e in array.from(x, x)\n        s += e\n    s\n"
# What a request ``@`` reads of a variable that its own block writes above it. Each of its bars
# runs the lines above the request in that block, also where the block's condition doesn't hold on
# the requested bar; an inner block or a loop among these lines is worked out as anywhere. For each
# row the lines, what the request asks for, and what it gives in the hour n, which closes at c and
# the hours before it at p and pp. Every third bar of the chart comes to the block.
IN_ITS_BLOCK = {
    # Recorded on TradingView on 24 December 2026, 192 of 192 bars.
    "a_number": (
        "int v = 0\nif reached\n    v := bar_index + 1\n    @\n", "v", lambda n, c, p, pp: n),
    "a_var": ("var int v = 0\nif reached\n    v += 1\n    @\n", "v", lambda n, c, p, pp: n),
    "the_past_of_a_text": (
        'string v = "0"\nif reached\n    v := str.tostring(bar_index + 1)\n    @\n',
        "str.tonumber(v[1])", lambda n, c, p, pp: n - 1 if n > 1 else NA),
    "an_inner_if": (
        "int v = 0\nif reached\n    if bar_index % 2 == 0\n        v := bar_index + 1\n    @\n",
        "v", lambda n, c, p, pp: n if n % 2 else 0),
    "an_inner_loop": (
        "var int v = 0\nif reached\n    for i = 0 to 1\n        v += 1\n    @\n", "v",
        lambda n, c, p, pp: 2 * n),
    "a_name_of_the_block": (
        "if reached\n    int v = bar_index + 1\n    @\n", "v", lambda n, c, p, pp: n),
    "an_else_arm": (
        "int v = 0\nif not reached\n    v := 1\nelse\n    v := 2\n    @\n", "v",
        lambda n, c, p, pp: 2),
    # What only another arm writes never comes to the request. Every hour whose bar comes to that
    # arm had it, 50 more, in all versions and without a word.
    "what_only_an_earlier_arm_writes": (
        "int v = 0\nif not reached\n    v := 50\nelse\n    @\n", "bar_index * 100 + v",
        lambda n, c, p, pp: 100 * (n - 1)),
    # The same rule for other values and other lines. Not recorded one by one.
    "an_arm_of_a_switch": (
        "int v = 0\nswitch\n    reached =>\n        v := bar_index + 1\n        @\n"
        "    => v := -5\n", "v", lambda n, c, p, pp: n),
    "a_bool": (
        "bool v = false\nif reached\n    v := bar_index % 2 == 0\n    @\n", "v ? 1 : 0",
        lambda n, c, p, pp: n % 2),
    "under_an_indicator": (
        "float v = 0.0\nif reached\n    v := close\n    @\n", "ta.sma(v, 2)",
        lambda n, c, p, pp: (c + p) / 2),
    "one_variable_from_another": (
        "float u = 0.0\nfloat v = 0.0\nif reached\n    v := close\n    u := v * 2\n    v := -1.0\n"
        "    @\n", "u + v", lambda n, c, p, pp: 2 * c - 1),
    "a_name_and_a_variable": (
        "int v = 0\nif reached\n    int own = bar_index\n    v := own + 1\n    own := v * 10\n"
        "    @\n", "own + v", lambda n, c, p, pp: 11 * n),
    # A name of the block that a later line writes. The request gave 0 on every bar, without a word.
    "a_name_written_again": (
        "if reached\n    float v = open\n    v := close\n    v += 1.0\n    @\n", "v",
        lambda n, c, p, pp: c + 1),
    "a_name_that_an_inner_if_writes": (
        "if reached\n    float v = -1.0\n    if close > 5.0\n        v := close\n    @\n", "v",
        lambda n, c, p, pp: c if c > 5 else -1),
    # 7, 3 + 7, 9 + 10 + 7, 4 + 26 + 10 and 10 + 40 + 26.
    "a_name_that_an_inner_loop_adds_its_past_to": (
        "if reached\n    float v = close\n    for i = 1 to 2\n        v += nz(v[i])\n    @\n", "v",
        lambda n, c, p, pp: (7, 10, 26, 40, 76)[n - 1]),
    "a_name_that_stays": (
        "if reached\n    var float v = 0.0\n    v += close\n    @\n", "v",
        lambda n, c, p, pp: (7, 10, 19, 23, 33)[n - 1]),
    # The past of a text that a block, a selection or a loop above the request writes. It was the
    # chart's, with a warning.
    "a_text_from_a_var_of_an_inner_if": (
        'string v = "0"\nif reached\n    if close > 0.0\n        var string kept = "1"\n'
        "        kept := str.tostring(close)\n        v := kept\n    @\n", "str.tonumber(v[1])",
        lambda n, c, p, pp: p),
    "a_text_on_a_closed_bar": (
        'var string v = "0"\nif reached\n    if barstate.isconfirmed\n'
        "        v := str.tostring(close)\n    @\n", "str.tonumber(v[1])", lambda n, c, p, pp: p),
    "a_text_in_the_value_of_an_if": (
        'string v = "0"\nif reached\n    other = if close > 0.0\n        v := str.tostring(close)\n'
        "        1\n    else\n        0\n    @\n", "str.tonumber(v[1])", lambda n, c, p, pp: p),
    "a_text_in_the_value_of_a_switch": (
        'string v = "0"\nif reached\n    other = switch\n        close > 0.0 =>\n'
        "            v := str.tostring(close)\n            1\n        => 0\n    @\n",
        "str.tonumber(v[1])", lambda n, c, p, pp: p),
    "a_text_in_the_value_of_a_for": (
        'string v = "0"\nif reached\n    other = for i = 0 to 1\n        v := str.tostring(close)\n'
        "        i\n    @\n", "str.tonumber(v[1])", lambda n, c, p, pp: p),
    "a_text_from_the_past_of_a_part": (
        "pair() => [str.tostring(open), 1]\n[u, w] = pair()\nu := str.tostring(close)\n"
        'var string v = "0"\nif reached\n    v := u[1]\n    @\n', "str.tonumber(v[1])",
        lambda n, c, p, pp: pp),
    "a_text_behind_the_value_of_an_if": (
        'string u = "0"\nvar string v = "0"\nif reached\n    other = if close > 0.0\n'
        "        u := str.tostring(close)\n        1\n    else\n        0\n    v := u\n    @\n",
        "str.tonumber(v[1])", lambda n, c, p, pp: p),
    # Beside a function or a method with a loop, which gives twice the close. The first one was
    # refused, the second one ran on the chart's bar, with a warning.
    "beside_a_function_with_a_loop": (
        "f(float x) =>\n" + TWICE + "float v = 0.0\nif reached\n    v := close\n    @\n",
        "nz(f(close)) + v", lambda n, c, p, pp: 3 * c),
    "beside_a_method_with_a_loop": (
        "method both(float x) =>\n" + TWICE + "float v = 0.0\nif reached\n    v := close\n    @\n",
        "close.both() + v", lambda n, c, p, pp: 3 * c),
    # The first request belongs to the lines above the second one, on the bars of that one.
    "from_another_request": (
        'float v = 0.0\nif reached\n    v := request.security(syminfo.tickerid, "30", close)\n'
        "    @\n", "v + close", lambda n, c, p, pp: 2 * c),
}


@pytest.mark.parametrize("name", list(IN_ITS_BLOCK))
def test_a_request_runs_the_lines_above_it_in_its_block(name):
    lines, expression, value = IN_ITS_BLOCK[name]
    bars = _shown(
        "bool reached = bar_index % 3 == 0\nfloat asked = -1\n"
        + lines.replace("@", "asked := " + AHEAD.format(expression)), ["asked"], HOURS, parts=4,
        chart="15")
    closes = (NA, NA, *HOURS)
    expected = [value(n, closes[n + 1], closes[n], closes[n - 1]) if bar % 3 == 1 else -1
                for bar in range(1, 21) for n in [(bar + 3) // 4]]
    assert [asked for asked, in bars] == pytest.approx(expected, nan_ok=True)


# Every third bar comes to a block that writes ``v`` or fills ``held``, and calls a function below
# that line whose request reads this. The request runs the line all the same, on each of its bars.
# Recorded on TradingView on 25 December 2026, 192 of 192 bars. For each row the lines and what the
# request gives in the hour n.
WRITES = "bool reached = bar_index % 3 == 0\nint v = 0\nfloat asked = -1\n"
HELD = "held = array.new<float>()\n"
BELOW_A_LINE = {
    # These four gave the chart's value of the bar before, with a warning (PF-W3020).
    "it_makes_the_request": (
        "asks() => " + AHEAD.format("v")
        + "\nif reached\n    v := bar_index + 1\n    asked := asks()\n", lambda n: n),
    "it_is_given_the_variable": (
        "asks(int x) => " + AHEAD.format("x")
        + "\nif reached\n    v := bar_index + 1\n    asked := asks(v)\n", lambda n: n),
    "two_functions": (
        "asks(int x) => " + AHEAD.format("x") + "\nhands(int y) => asks(y + 1)\n"
        "if reached\n    v := bar_index + 1\n    asked := hands(v)\n", lambda n: n + 1),
    "in_a_later_arm": (
        "asks() => " + AHEAD.format("v")
        + "\nif not reached\n    asked := -1\nelse\n    v := bar_index + 1\n    asked := asks()\n",
        lambda n: n),
    "a_variable_that_stays": (
        "var int w = 0\nasks(int x) => " + AHEAD.format("x")
        + "\nif reached\n    w += 1\n    asked := asks(w)\n", lambda n: n),
    # The same rule for other lines. Not recorded one by one.
    "beside_a_name_of_the_block": (
        "asks(int x) => " + AHEAD.format("x") + "\nif reached\n    int own = bar_index\n"
        "    v := own + 1\n    own := v * 10\n    asked := asks(own + v)\n", lambda n: 11 * n),
    "a_list_that_the_block_fills": (
        "var " + HELD + "asks(int x) => " + AHEAD.format("x")
        + "\nif reached\n    held.push(close)\n    asked := asks(held.size())\n", lambda n: n),
    "a_list_that_a_later_arm_fills_too": (
        "var " + HELD + "asks(int x) => " + AHEAD.format("x") + "\nif reached\n"
        "    held.push(close)\n    asked := asks(held.size())\nelse\n    held.push(0.0)\n",
        lambda n: n),
    "in_a_block_of_the_block": (
        "asks() => " + AHEAD.format("v") + "\nif reached\n    v := bar_index + 1\n"
        "    if bar_index >= 0\n        v += 1\n        asked := asks()\n", lambda n: n + 1),
    "in_a_loop_below_the_line": (
        "asks() => " + AHEAD.format("v") + "\nif reached\n    v := bar_index + 1\n"
        "    for turn = 1 to 2\n        asked := asks()\n", lambda n: n),
    # What another arm writes, too, is nothing to it, as for a request that stands there itself.
    "where_the_first_arm_writes_it_too": (
        "asks() => " + AHEAD.format("v") + "\nif not reached\n    v := -5\nelse\n"
        "    v := bar_index + 1\n    asked := asks()\n", lambda n: n),
    "where_a_later_arm_writes_it_too": (
        "var int w = 0\nasks(int x) => " + AHEAD.format("x") + "\nif reached\n    w += 1\n"
        "    asked := asks(w)\nelse\n    w += 100\n", lambda n: n),
    # Only another arm writes it: the request has it as it was above the block. TradingView gives
    # that for an earlier arm. expectation corrected: the warning PF-W3020, with 5 in every hour
    # that comes to the other arm -> this value, because that answer is recorded by now.
    "where_only_an_earlier_arm_writes_it": (
        "asks() => " + AHEAD.format("v")
        + "\nif not reached\n    v := 5\nelse\n    asked := asks()\n", lambda n: 0),
    "where_only_a_later_arm_writes_it": (
        "asks() => " + AHEAD.format("v") + "\nswitch\n    reached =>\n        asked := asks()\n"
        "    =>\n        v := 5\n", lambda n: 0),
    # A function that the request itself calls reads it. TradingView gives it so for a ``var``, for
    # a function beside a number and for the past. expectation corrected: the warning PF-W3020, with
    # the value by the condition of the block -> this value, because of these recordings.
    "a_function_reads_a_var": (
        "var int w = 0\nreads() => w\nif reached\n    w := bar_index + 1\n    asked := "
        + AHEAD.format("reads()") + "\n", lambda n: n),
    "a_function_beside_a_number": (
        "reads() => v\nif reached\n    v := bar_index + 1\n    asked := "
        + AHEAD.format("bar_index * 100 + reads()") + "\n", lambda n: 100 * (n - 1) + n),
    "a_function_beside_a_price": (
        "reads() => v\nif reached\n    v := bar_index + 1\n    asked := "
        + AHEAD.format("close + reads()") + "\n", lambda n: HOURS[n - 1] + n),
    "a_function_reads_the_past": (
        "before() => v[1]\nif reached\n    v := bar_index + 1\n    asked := nz("
        + AHEAD.format("before()") + ", -2)\n", lambda n: n - 1 if n > 1 else -2),
    "a_function_reads_what_only_an_earlier_arm_writes": (
        "int w = bar_index + 1\nreads() => w\nif not reached\n    w := 0\nelse\n    asked := "
        + AHEAD.format("reads()") + "\n", lambda n: n),
}


@pytest.mark.parametrize("name", list(BELOW_A_LINE))
def test_a_request_runs_the_lines_of_a_block_through_a_function(name):
    lines, value = BELOW_A_LINE[name]
    bars = _shown(WRITES + lines, ["asked"], HOURS, parts=4, chart="15")
    assert bars == [[value((bar + 3) // 4) if bar % 3 == 1 else -1] for bar in range(1, 21)]


def test_each_call_of_a_function_has_the_lines_above_itself_alone():
    # Two blocks write ``v`` and call the same function. The second call's request runs the first
    # block as any line of the script, where its condition holds on the hour's own bar, and then
    # its own line.
    bars = _shown(WRITES + "var int w = 0\nasks() => " + AHEAD.format("v * 100 + w") + """
if reached
    v := bar_index + 1
    w += 1
    asked := asks()
if not reached
    v := -bar_index
    asked := asks()
""", ["asked"], HOURS, parts=4, chart="15")
    assert bars == [[101 * hour if bar % 3 == 1 else (1 - hour) * 100 + (hour + 2) // 3]
                    for bar in range(1, 21) for hour in [(bar + 3) // 4]]


def test_a_call_outside_of_the_block_has_none_of_its_lines():
    # The function is called ahead of the block, in it and below it. The first call has ``v`` as it
    # was there, and the last one has it by the condition of the block.
    bars = _shown(WRITES + "asks() => " + AHEAD.format("v") + """
v := 5
first = asks()
if reached
    v := bar_index + 1
    asked := asks()
last = asks()
""", ["first", "asked", "last"], HOURS, parts=4, chart="15")
    assert bars == [[5, hour if bar % 3 == 1 else -1, hour if hour % 3 == 1 else 5]
                    for bar in range(1, 21) for hour in [(bar + 3) // 4]]


def test_two_calls_of_a_function_in_one_block_have_the_change_between_them():
    bars = _shown(WRITES + "second = -1\nasks(int x) => " + AHEAD.format("x") + """
if reached
    v := bar_index + 1
    asked := asks(v)
    v := v * 10
    second := asks(v)
""", ["asked", "second"], HOURS, parts=4, chart="15")
    assert bars == [[hour, 10 * hour] if bar % 3 == 1 else [-1, -1]
                    for bar in range(1, 21) for hour in [(bar + 3) // 4]]


# A line above the block works something out of ``w``, and an arm of the block writes ``w``. A
# request ``@`` in another arm never has this write, nor in the hours behind it: none of its bars
# runs that arm. Each of them runs the lines above the block, and those above the request in its own
# arm. For each row the lines and what the request gives in the hour n. The other arm would write
# in the second, the third and the fifth hour.
OTHER_ARM = "if not reached\n    w := 50\nelse\n    asked := @\n"
COPIED_ABOVE_A_BLOCK = {
    "a_copy": ("var int w = 7\nint copied = w\n" + OTHER_ARM, lambda n: 7),
    "worked_out_of_it": ("var int w = 7\nint copied = w * 2\n" + OTHER_ARM, lambda n: 14),
    "worked_out_of_one_without_var": (
        "int w = 7\nint copied = w * 2\n" + OTHER_ARM, lambda n: 14),
    "through_two_lines": (
        "var int w = 7\nint first = w\nint copied = first + 1\n" + OTHER_ARM, lambda n: 8),
    # There is no sum of two in the first hour.
    "under_an_indicator": (
        "var int w = 7\nfloat copied = nz(math.sum(w, 2), -2)\n" + OTHER_ARM,
        lambda n: 14 if n > 1 else -2),
    "as_it_was_on_the_bar_before": (
        "int w = 7\nint copied = nz(w[1], 7)\n" + OTHER_ARM, lambda n: 7),
    "through_a_function": (
        "var int w = 7\nreads() => w\nint copied = reads()\n" + OTHER_ARM, lambda n: 7),
    "in_a_sum_that_stays": (
        "var int w = 0\nvar int copied = 0\ncopied += w\n" + OTHER_ARM, lambda n: 0),
    "in_a_switch": (
        "var int w = 7\nint copied = w\nswitch\n    not reached => w := 50\n    => asked := @\n",
        lambda n: 7),
    "in_an_inner_block": (
        "var int w = 7\nint copied = w\nif not reached\n    w := 50\nelse\n    if bar_index >= 0\n"
        "        asked := @\n", lambda n: 7),
    "both_arms_in_an_inner_block": (
        "var int w = 7\nint copied = w\nif bar_index >= 0\n    if not reached\n        w := 50\n"
        "    else\n        asked := @\n", lambda n: 7),
    "a_function_makes_the_request": (
        "var int w = 7\nint copied = w\nasks() => @\nif not reached\n    w := 50\nelse\n"
        "    asked := asks()\n", lambda n: 7),
    "a_function_makes_it_ahead_of_the_arm_that_writes": (
        "var int w = 7\nint copied = w\nasks() => @\nif reached\n    asked := asks()\nelse\n"
        "    w := 50\n", lambda n: 7),
    # The arm of the request writes it above the request: every hour runs that line, so each has
    # the number of the hour before.
    "its_own_arm_writes_it": (
        "var int w = 7\nint copied = w\nif reached\n    w := bar_index + 1\n    asked := @\n",
        lambda n: n - 1 if n > 1 else 7),
    # Nothing changes for these.
    "a_later_arm_writes_it": (
        "var int w = 7\nint copied = w\nif reached\n    asked := @\nelse\n    w := 50\n",
        lambda n: 7),
    "a_copy_of_one_without_var": ("int w = 7\nint copied = w\n" + OTHER_ARM, lambda n: 7),
    # A block that doesn't hold the request runs where its condition holds on the hour's own bar.
    "another_block_writes_it": (
        "var int w = 7\nint copied = w\nif not reached\n    w := 50\nif reached\n    asked := @\n",
        lambda n: 50 if n > 2 else 7),
}


@pytest.mark.parametrize("name", list(COPIED_ABOVE_A_BLOCK))
def test_a_request_has_what_a_line_above_its_block_worked_out_without_the_other_arm(name):
    lines, value = COPIED_ABOVE_A_BLOCK[name]
    bars = _shown(WRITES + lines.replace("@", AHEAD.format("copied")), ["asked"], HOURS, parts=4,
                  chart="15")
    assert bars == [[value((bar + 3) // 4) if bar % 3 == 1 else -1] for bar in range(1, 21)]


# The request asks for a call of a function that only reads a variable without ``var`` which a
# block of the script has written above it. No requested bar works that out: it is the chart's own
# value, on every bar of the chart. Recorded on TradingView with lookahead and without it, in the
# block that writes it and below that block, there also behind a second function and for another
# market. For each row the lines and what the request gives on a bar of the chart.
CALLED_BY_THE_REQUEST = {
    # expectation corrected: the number of the hour -> that of the chart's bar, because of that
    # recording.
    "in_the_block": (
        "reads() => v\nif reached\n    v := bar_index + 1\n    asked := "
        + AHEAD.format("reads()") + "\n", lambda bar: bar if bar % 3 == 1 else -1),
    # By the condition of the block on the hour's own bar it was 1, 0, 0, 4 and 0.
    "below_the_block": (
        "reads() => v\nif reached\n    v := bar_index + 1\nasked := "
        + AHEAD.format("reads()") + "\n", lambda bar: bar if bar % 3 == 1 else 0),
    # Without lookahead it was that of the last closed hour.
    "without_lookahead_in_the_block": (
        "reads() => v\nif reached\n    v := bar_index + 1\n    asked := "
        + HOUR.format("reads()") + "\n", lambda bar: bar if bar % 3 == 1 else -1),
    "without_lookahead": (
        "reads() => v\nif reached\n    v := bar_index + 1\nasked := "
        + HOUR.format("reads()") + "\n", lambda bar: bar if bar % 3 == 1 else 0),
    "behind_a_second_function": (
        "reads() => v\nagain() => reads()\nif reached\n    v := bar_index + 1\n    asked := "
        + AHEAD.format("again()") + "\n", lambda bar: bar if bar % 3 == 1 else -1),
    # The run has no bars of it, and needs none.
    "for_another_market": (
        "reads() => v\nif reached\n    v := bar_index + 1\n    asked := "
        + AHEAD.format("reads()").replace("syminfo.tickerid", '"SYNTH:OTHER"')
        + '\nif asked > 100\n    strategy.entry("L", strategy.long)\n',
        lambda bar: bar if bar % 3 == 1 else -1),
    # A line outside of every block writes it again behind the block.
    "behind_a_later_line_outside": (
        "reads() => v\nif reached\n    v := 50\nv := v + bar_index + 1\nasked := "
        + AHEAD.format("reads()") + "\n", lambda bar: bar + 50 if bar % 3 == 1 else bar),
    # The same rule for other lines. Not recorded one by one.
    "beside_numbers": (
        "reads(int times) => v * times + 1\nif reached\n    v := bar_index + 1\nasked := "
        + AHEAD.format("reads(2)") + "\n", lambda bar: 2 * bar + 1 if bar % 3 == 1 else 1),
    "with_its_body_on_a_line_of_its_own": (
        "reads() =>\n    v\nif reached\n    v := bar_index + 1\nasked := "
        + AHEAD.format("reads()") + "\n", lambda bar: bar if bar % 3 == 1 else 0),
    # The block gives another variable its value.
    "in_the_value_of_another_variable": (
        "float x = 0.0\nreads() => v\nx := if reached\n    v := bar_index + 1\n    1.0\n"
        "else\n    0.0\nasked := " + AHEAD.format("reads()") + "\n",
        lambda bar: bar if bar % 3 == 1 else 0),
}


@pytest.mark.parametrize("name", list(CALLED_BY_THE_REQUEST))
def test_a_function_that_a_request_calls_gives_the_charts_value_of_a_variable(name):
    lines, value = CALLED_BY_THE_REQUEST[name]
    bars = _shown(WRITES + lines, ["asked"], HOURS, parts=4, chart="15")
    assert bars == [[value(bar)] for bar in range(1, 21)]


# Any other variable is the requested bar's for such a function, as if its name stood in the
# request: a ``var``, and one that no block above the request writes, but only a line outside of
# every block, a line below the request or another arm of its ``if``. So are both of two variables
# where one is of this kind. TradingView gives it for each of these rows. For each the lines, and
# what the request gives on a bar of the chart in the hour.
WORKED_OUT_FOR_A_FUNCTION = {
    "a_var_that_every_bar_writes": (
        "var int w = 0\nreads() => w\nw += 1\nasked := " + AHEAD.format("reads()") + "\n",
        lambda bar, hour: hour),
    "a_variable_that_every_bar_writes": (
        "reads() => v\nv := bar_index + 1\nasked := " + AHEAD.format("reads()") + "\n",
        lambda bar, hour: hour),
    # expectation corrected: the chart's own count, (bar + 2) // 3 -> that of the hours on which the
    # condition holds, because TradingView's answer is recorded by now.
    "a_var_that_a_block_above_writes": (
        "var int w = 0\nreads() => w\nif reached\n    w += 1\nasked := "
        + AHEAD.format("reads()") + "\n", lambda bar, hour: (hour + 2) // 3),
    "a_var_that_a_line_below_writes": (
        "var int w = 0\nreads() => w\nasked := " + AHEAD.format("reads()") + "\nw += 1\n",
        lambda bar, hour: 0),
    "a_variable_that_a_later_arm_writes": (
        "int w = bar_index + 1\nreads() => w\nif reached\n    asked := "
        + AHEAD.format("reads()") + "\nelse\n    w := 0\n",
        lambda bar, hour: hour if bar % 3 == 1 else -1),
    "a_var_that_a_later_arm_writes": (
        "var int w = 0\nreads() => w\nif reached\n    asked := " + AHEAD.format("reads()")
        + "\nelse\n    w := bar_index + 1\n", lambda bar, hour: 0 if bar % 3 == 1 else -1),
    "a_variable_that_a_block_below_writes": (
        "int w = bar_index + 1\nreads() => w\nasked := " + AHEAD.format("reads()")
        + "\nif reached\n    w := 50\n", lambda bar, hour: hour),
    # The hour's bar runs the block where its condition holds, every third hour.
    "one_of_a_block_and_one_from_outside": (
        "int w = 0\nreads() => v * 1000 + w\nif reached\n    v := bar_index + 1\n"
        "w := bar_index + 1\nasked := " + AHEAD.format("reads()") + "\n",
        lambda bar, hour: 1001 * hour if hour % 3 == 1 else hour),
}


@pytest.mark.parametrize("name", list(WORKED_OUT_FOR_A_FUNCTION))
def test_a_function_that_a_request_calls_has_any_other_variable_of_the_requested_bar(name):
    lines, value = WORKED_OUT_FOR_A_FUNCTION[name]
    bars = _shown(WRITES + lines, ["asked"], HOURS, parts=4, chart="15")
    assert bars == [[value(bar, (bar + 3) // 4)] for bar in range(1, 21)]


@pytest.mark.parametrize("function, asked, hours", [
    # ``v`` of the hour before. There is none before the first one. Recorded on TradingView on
    # 25 December 2026, 192 of 192 bars.
    pytest.param("before() => v[1]\n", "before()", (-2, 1, 0, 0, 4), id="the_past_of_the_variable"),
    # The closes 7, 3, 9, 4 and 10 with ``v``. Not recorded, the value of earlier versions.
    pytest.param("reads() => v\n", "close + reads()", (8, 3, 9, 8, 10), id="beside_a_price"),
    # Recorded on TradingView: a function that reads more than the variable, and one of two lines.
    pytest.param("reads() => bar_index * 100 + v\n", "reads()", (1, 100, 200, 304, 400),
                 id="with_the_number_of_the_bar_in_it"),
    pytest.param("reads() =>\n    int held = v\n    held + 0\n", "reads()", (1, 0, 0, 4, 0),
                 id="in_two_lines"),
])
def test_a_function_that_a_request_calls_has_the_variable_by_the_condition_of_the_block(
        function, asked, hours):
    # A requested bar writes ``v`` where the condition holds on it, so the hours have 1, 0, 0, 4
    # and 0.
    bars = _shown(WRITES + function + "if reached\n    v := bar_index + 1\nasked := nz("
                  + AHEAD.format(asked) + ", -2)\n", ["asked"], HOURS, parts=4, chart="15")
    assert bars == [[hours[bar // 4]] for bar in range(20)]


# Every bar comes to a loop that writes ``v`` or fills ``held``, or every third one to a block that
# does, and a function stands between that line and the request which reads this. For each row the
# lines, the call at which the warning stands, and the name in it. Each bar makes the list anew. One
# that stays is refused in such a loop.
THROUGH_A_FUNCTION = {
    # The rows of the requests that the script makes itself below the line are in ``BELOW_A_LINE``
    # by now, with those where only another arm writes ``v``.
    "in_a_block_behind_two_functions": (
        "reads() => v\nasks() => " + AHEAD.format("reads()")
        + "\nif reached\n    v := bar_index + 1\n    asked := asks()\n", "asks()", "v"),
    # Without the gaps it would be the chart's own value. Nobody has recorded what they change.
    "alone_with_gaps": (
        "reads() => v\nif reached\n    v := bar_index + 1\n    asked := nz("
        + AHEAD.format("reads(), gaps = barmerge.gaps_on") + ")\n", "request.", "v"),
    "a_list_that_a_function_of_the_expression_reads": (
        HELD + "reads() => held.size()\nif reached\n    held.push(close)\n    asked := "
        + AHEAD.format("reads()") + "\n", "request.", "held"),
    "a_list_that_only_another_arm_fills": (
        HELD + "asks() => " + AHEAD.format("held.size()")
        + "\nif not reached\n    held.push(close)\nelse\n    asked := asks()\n", "asks()", "held"),
    "in_a_loop_behind_two_functions": (
        "reads() => v\nasks() => " + AHEAD.format("reads()")
        + "\nfor turn = 1 to 2\n    v += 1\n    asked := asks()\n", "asks()", "v"),
    "a_list_that_a_loop_fills": (
        HELD + "asks() => " + AHEAD.format("held.size()")
        + "\nfor turn = 1 to 2\n    held.push(close)\n    asked := asks()\n", "asks()", "held"),
    "a_list_that_a_loop_fills_below": (
        HELD + "asks() => " + AHEAD.format("held.size()")
        + "\nfor turn = 1 to 2\n    asked := asks()\n    held.push(close)\n", "asks()", "held"),
}


@pytest.mark.parametrize("name", list(THROUGH_A_FUNCTION))
def test_a_warning_names_a_variable_that_a_request_reads_through_a_function(name):
    lines, call, variable = THROUGH_A_FUNCTION[name]
    script = HEAD + WRITES + lines + "plot(asked)\n"
    line = script[:script.rindex(call)].count("\n") + 1
    assert [(found.location.line, found.args) for found in transpile_full(script)["diagnostics"]
            if found.code == "PF-W3020"] == [(line, {"name": variable})]


# For each row the lines, the code and the name of the one warning at the request in the loop.
# Nothing of this is recorded. What the loop changes above the request in the list or the field
# that it reads is refused, by the name that the loop has for it
# (tests/test_request_reads_function_locals.py).
NAMED_IN_A_LOOP = {
    "a_list_that_a_line_above_it_fills_under_another_name": (
        HELD + "also = held\nfor turn = 1 to 2\n    also.push(close)\n    asked := "
        + AHEAD.format("held.size()") + "\n", "PF-W3021", "held"),
    "an_object_that_a_line_behind_the_loop_changes": (
        BOX + "for turn = 1 to 2\n    asked := " + AHEAD.format("own.count")
        + "\nown.count += 1\n", "PF-W3021", "own"),
    # The words for the function stand for both.
    "one_list_itself_and_one_through_a_function": (
        HELD + "also = held\nother = array.new<float>()\nreads() => other.size()\n"
        "for turn = 1 to 2\n    also.push(close)\n    other.push(close)\n    asked := "
        + AHEAD.format("held.size() + reads()") + "\n", "PF-W3020", "other"),
}


@pytest.mark.parametrize("name", list(NAMED_IN_A_LOOP))
def test_a_warning_names_a_list_or_an_object_that_a_request_in_a_loop_reads(name):
    lines, code, variable = NAMED_IN_A_LOOP[name]
    script = HEAD + WRITES + lines + "plot(asked)\n"
    line = script[:script.rindex("request.")].count("\n") + 1
    assert [(found.code, found.location.line, found.args)
            for found in transpile_full(script)["diagnostics"]
            if found.code in ("PF-W3020", "PF-W3021")] == [(code, line, {"name": variable})]


def test_another_field_than_the_one_that_a_loop_changes_is_refused_in_other_words():
    # Nobody has recorded what TradingView does with it, so the refusal doesn't say that
    # TradingView refuses it, too. A line ahead of the loop can't stand for this request yet: the
    # loop changes the object.
    with pytest.raises(CompileError) as refused:
        transpile(HEAD + WRITES + "type Pair\n    int one = 0\n    int two = 0\n"
                  "var Pair own = Pair.new()\nfor turn = 1 to 2\n    own.two += 1\n"
                  "    asked := " + AHEAD.format("own.one") + "\n")
    [found] = refused.value.diagnostics
    assert found.message == "the payload reads 'own' on the chart's bar"


@pytest.mark.parametrize("lines", [
    pytest.param("if reached\n    v := bar_index + 1\n    asked := " + AHEAD.format("v") + "\n",
                 id="the_request_names_it"),
    pytest.param("asks() => " + AHEAD.format("v")
                 + "\nv := bar_index + 1\nif reached\n    asked := asks()\n",
                 id="the_line_stands_above_the_block"),
    pytest.param("asks(int x) => " + AHEAD.format("x")
                 + "\nif reached\n    int own = bar_index\n    own := own + 1\n"
                 "    asked := asks(own)\n", id="the_name_is_the_blocks_own"),
    pytest.param("asks() => " + AHEAD.format("close")
                 + "\nif reached\n    v := bar_index + 1\n    asked := asks()\n",
                 id="the_request_reads_something_else"),
    pytest.param("asks() => " + AHEAD.format("v")
                 + "\nfor turn = 1 to 2\n    asked := asks()\n    v += 1\n",
                 id="a_loop_writes_it_below_the_call"),
    pytest.param(HELD + "fills() =>\n    held.push(close)\n    held.size()\nasks() => "
                 + AHEAD.format("fills()") + "\nfor turn = 1 to 2\n    asked := asks()\n",
                 id="only_the_request_fills_it_in_a_loop"),
    pytest.param(HELD + "held.push(close)\nfor turn = 1 to 2\n    asked := "
                 + AHEAD.format("held.size()") + "\n", id="a_line_ahead_of_the_loop_fills_it"),
    pytest.param(BOX + "own.count += 1\nfor turn = 1 to 2\n    asked := "
                 + AHEAD.format("own.count") + "\n", id="a_line_ahead_of_the_loop_changes_it"),
    pytest.param(HELD + "for turn = 1 to 2\n    held.push(close)\nasked := "
                 + AHEAD.format("held.size()") + "\n", id="the_request_stands_behind_the_loop"),
    pytest.param("asks() => " + AHEAD.format("v")
                 + "\nif reached\n    asked := asks()\n    v := bar_index + 1\n",
                 id="its_own_arm_writes_it_below_the_call"),
    pytest.param("asks() => " + AHEAD.format("v")
                 + "\nif reached\n    asked := asks()\nelse\n    asked := 0\n",
                 id="no_arm_writes_it"),
    *(pytest.param(lines, id=name) for name, (lines, _value) in (
        BELOW_A_LINE | CALLED_BY_THE_REQUEST | WORKED_OUT_FOR_A_FUNCTION).items()),
])
def test_no_warning_where_the_lines_above_a_request_are_known(lines):
    found = transpile_full(HEAD + WRITES + lines + "plot(asked)\n")["diagnostics"]
    assert {"PF-W3020", "PF-W3021"}.isdisjoint(message.code for message in found)


def test_a_request_in_a_function_sees_what_a_line_puts_in_under_another_name():
    bars = _shown(f"""asks() =>
    q = array.from(1.0)
    other = q
    other.push(close)
    {AHEAD.format("q.last()")}
p = asks()
""", ["p"], HOURS, parts=4, chart="15")
    assert bars == [[HOURS[bar // 4]] for bar in range(20)]


def test_each_request_of_a_block_runs_the_lines_above_itself_alone():
    # The lines of the first request aren't the second one's, nor those of a request behind the
    # block: there the condition of the block counts on the hour's own bar, as for every line of the
    # script (every third hour). The chart counts on where it comes to the block.
    bars = _shown(f"""bool reached = bar_index % 3 == 0
var int v = 0
int first = -1
int second = -1
if reached
    v += 1
    first := {AHEAD.format("v")}
    v += 10
    second := {AHEAD.format("v")}
int behind = {AHEAD.format("v")}
""", ["first", "second", "behind", "v"], HOURS, parts=4, chart="15")
    # Each hour adds what stands above the request, 1 for the first one and 11 for the second one.
    assert bars == [
        [*([hour, 11 * hour] if bar % 3 == 1 else [-1, -1]), 11 * ((hour + 2) // 3),
         11 * ((bar + 2) // 3)] for bar in range(1, 21) for hour in [(bar + 3) // 4]]


def test_the_expression_of_a_request_that_a_bar_passes_by_runs_with_its_line():
    # Recorded on TradingView on 24 December 2026, 192 of 192 bars. Every third bar comes to each of
    # the three requests: in a block, in an arm and behind ``and``. A request works its expression
    # out on each of its own bars all the same. The chart does so on the bars that come to the line:
    # on every third one in the block, and on every one for the other two, whose lines stand in no
    # block. So does a request below them, on its own bars.
    bars = _shown(f"""type Box
    int count = 0
var Box one = Box.new()
var Box two = Box.new()
var Box three = Box.new()
add(Box box) =>
    box.count += 1
    box.count
bool reached = bar_index % 3 == 0
int x = -1
if reached
    x := {AHEAD.format("add(one)")}
int y = reached ? {AHEAD.format("add(two)")} : -1
int z = reached and {AHEAD.format("add(three)")} > 0 ? 1 : 0
int inBlock = {AHEAD.format("one.count")}
int inArm = {AHEAD.format("two.count")}
int behindAnd = {AHEAD.format("three.count")}
c1 = one.count
c2 = two.count
c3 = three.count
""", ["x", "y", "z", "inBlock", "inArm", "behindAnd", "c1", "c2", "c3"], HOURS, parts=4, chart="15")
    assert bars == [
        [*([hour, hour, 1] if bar % 3 == 0 else [-1, -1, 0]), (hour + 2) // 3, hour, hour,
         bar // 3 + 1, bar + 1, bar + 1] for bar in range(20) for hour in [bar // 4 + 1]]


def test_a_list_of_each_bar_loses_a_number_wherever_the_bar_comes_to_the_line():
    # Recorded on TradingView on 24 December 2026, 192 of 192 bars. Every third bar comes to a
    # request in a block, in an arm of ``?:``, in one of both arms of an ``if``, in an arm of a
    # ``switch``, behind ``and`` and in a function that a block calls. The seventh one gives a
    # ``var`` its first value. Each of them takes the 4 wherever it is asked. The chart's own list
    # has three left where the bar comes to the line, also if it doesn't reach the arm.
    lists = ("inBlock", "inArm", "inBoth", "inSwitch", "behindAnd", "byCall", "once")
    taken = {name: AHEAD.format(f"{name}.pop()") for name in lists}
    bars = _shown(
        "".join(f"{name} = array.from(1, 2, 3, 4)\n" for name in lists)
        + f"""bool reached = bar_index % 3 == 0
asks() => {taken["byCall"]}
int v1 = 0
if reached
    v1 := {taken["inBlock"]}
int s1 = inBlock.size()
int v2 = reached ? {taken["inArm"]} : 0
int v3 = 0
if reached
    v3 := {taken["inBoth"]}
else
    v3 := {taken["inBoth"]}
int v4 = switch
    reached => {taken["inSwitch"]}
    => 0
int v5 = reached and {taken["behindAnd"]} == 4 ? 1 : 0
int v6 = 0
if reached
    v6 := asks()
var int v7 = {taken["once"]}
int below = {taken["inBlock"]}
""" + "".join(f"int s{place} = {name}.size()\n" for place, name in enumerate(lists[1:], 2)),
        [*(f"v{place}" for place in range(1, 8)), *(f"s{place}" for place in range(1, 8)), "below"],
        HOURS, parts=4, chart="15")
    # A request below the first block runs it on its own bars: the first hour and the fourth reach
    # the line and leave three.
    assert bars == [
        [*([4, 4, 4, 4, 1, 4, 4, 3, 3, 3, 3, 3, 3, 3] if bar % 3 == 0
           else [0, 0, 4, 0, 0, 0, 4, 4, 3, 3, 4, 3, 4, 3]), 4 if bar // 4 % 3 else 3]
        for bar in range(20)]


def test_all_conditions_of_a_block_are_worked_out_with_its_line():
    # Recorded on TradingView on 24 December 2026, 192 of 192 bars. Every third bar takes the first
    # arm. The chart's list has three left on every bar where a request in the condition of an
    # ``else if`` or in a later case of a ``switch`` takes a number out: the line is the whole
    # block. Where a function makes the request, in an arm of ``?:`` or behind ``and``, that is so
    # only on the bars that call it. The head of a ``while`` and the last number of a ``for`` count
    # once.
    lists = ("inElseIf", "inCase", "inArm", "behindAnd", "inWhile", "inFor")
    taken = {name: AHEAD.format(f"{name}.pop()") for name in lists}
    bars = _shown(
        "".join(f"{name} = array.from(1, 2, 3, 4)\n" for name in lists)
        + f"""bool reached = bar_index % 3 == 0
asks(array<int> list) => {AHEAD.format("list.pop()")}
int v1 = 0
if reached
    v1 := 1
else if {taken["inElseIf"]} == 4
    v1 := 2
int v2 = switch
    reached => 1
    {taken["inCase"]} == 4 => 2
    => 0
int v3 = (reached ? asks(inArm) : 0) == 4 ? 2 : 0
int v4 = reached and asks(behindAnd) == 4 ? 2 : 0
int turns = 0
while {taken["inWhile"]} > 0 and turns < 2
    turns += 1
int passes = 0
for turn = 0 to {taken["inFor"]} > 0 ? 1 : 0
    passes += 1
""" + "".join(f"int s{place} = {name}.size()\n" for place, name in enumerate(lists, 1)),
        ["v1", "v2", "v3", "v4", "turns", "passes", *(f"s{place}" for place in range(1, 7))],
        HOURS, parts=4, chart="15")
    assert bars == [
        [1, 1, 2, 2, 2, 2, 3, 3, 3, 3, 3, 3] if bar % 3 == 0
        else [2, 2, 0, 0, 2, 2, 3, 3, 4, 4, 3, 3] for bar in range(20)]


# For each row the lines around a request ``@``, and how often the chart has worked its expression
# out behind the bar 0, 1, 2 and so on.
PLACES = {
    "a_block": (
        "float asked = na\nif bar_index % 2 == 0\n    asked := @\n", lambda bar: bar // 2 + 1),
    "a_loop_over_a_list": (
        "float asked = na\nfor turn in array.from(1, 2)\n    asked := @\n",
        lambda bar: 2 * (bar + 1)),
    "an_arm": ("asked = bar_index % 2 == 0 ? @ : -1\n", lambda bar: bar + 1),
    "behind_and": ("asked = bar_index % 2 == 0 and @ > 0 ? 1 : 0\n", lambda bar: bar + 1),
    "an_arm_in_a_block": (
        "asked = 0\nif bar_index % 2 == 0\n    asked := bar_index % 3 == 0 ? @ : 1\n",
        lambda bar: bar // 2 + 1),
    "the_condition_of_an_else_if": (
        "asked = 0\nif bar_index % 2 == 0\n    asked := 1\nelse if @ > 0\n    asked := 2\n",
        lambda bar: bar + 1),
    # The bars 3, 9 and 15 come to it.
    "an_arm_behind_an_else_if": (
        "asked = 0\nif bar_index % 2 == 0\n    asked := 1\nelse if bar_index % 3 == 0\n"
        "    asked := @\n", lambda bar: (bar + 3) // 6),
    "a_later_case_of_a_switch": (
        "asked = switch\n    bar_index % 2 == 0 => 0\n    @ > 0 => 1\n    => 2\n",
        lambda bar: bar + 1),
    "the_condition_of_a_while": (
        "asked = 0\nwhile @ > 0 and asked < 2\n    asked += 1\n", lambda bar: bar + 1),
    "the_end_of_a_for": (
        "asked = 0\nfor turn = 0 to @ > 0 ? 1 : 0\n    asked += 1\n", lambda bar: bar + 1),
    "a_block_of_a_function": (
        "asks() =>\n    got = 0\n    if bar_index % 2 == 0\n        got := @\n    got\n"
        "asked = asks()\n", lambda bar: bar // 2 + 1),
    "a_function_called_in_a_block": (
        "asks() => @\nfloat asked = na\nif bar_index % 2 == 0\n    asked := asks()\n",
        lambda bar: bar // 2 + 1),
    "a_function_called_in_an_arm": (
        "asks() => @\nasked = bar_index % 2 == 0 ? asks() : -1\n", lambda bar: bar // 2 + 1),
    "a_function_called_behind_and": (
        "asks() => @\nasked = bar_index % 2 == 0 and asks() > 0 ? 1 : 0\n",
        lambda bar: bar // 2 + 1),
    "the_first_value_of_a_var": ("var asked = @\n", lambda bar: bar + 1),
}
# The one such line where TradingView isn't recorded.
UNKNOWN_PLACE = "asks() => @\nvar asked = asks()\n"
COUNTER = """type Counter
    int count = 0
method adds(Counter self) =>
    self.count += 1
    self.count
"""
# For each row lines of a script, what a request asks for, the name of what it changes there, what
# the chart reads of it, that number ahead of the first bar, and what each time adds to it.
KEPT = {
    "an_object": (COUNTS, "ofObject()", "box", "box.count", 0, 1),
    "an_object_by_a_method": (
        COUNTER + "var Counter kept = Counter.new()\n", "kept.adds()", "kept", "kept.count", 0, 1),
    "an_object_in_a_list": (
        COUNTER + "var kept = array.from(Counter.new())\n"
        "adds() =>\n    one = kept.get(0)\n    one.count += 1\n    one.count\n",
        "adds()", "kept", "kept.get(0).count", 0, 1),
    "a_map": (COUNTS, "ofMap()", "held", 'nz(held.get("n"))', 0, 1),
    "a_matrix": (COUNTS, "ofMatrix()", "grid", "grid.get(0, 0)", 0, 1),
    "a_list": (STAYS, "q.pop()", "q", "q.size()", 50, -1),
    "a_list_that_a_function_is_given": (
        STAYS + "taken(list) => list.pop()\n", "taken(q)", "q", "q.size()", 50, -1),
    "a_list_that_a_function_fills": (FILLS, "adds()", "a", "a.size()", 0, 1),
    "another_name_of_a_list": (STAYS + "other = q\n", "other.pop()", "other", "q.size()", 50, -1),
}


@pytest.mark.parametrize("name, place", [
    *((name, "a_block") for name in KEPT),
    *(("a_list", place) for place in PLACES if place != "a_block")])
def test_the_chart_changes_what_it_keeps_where_a_bar_comes_to_the_line(name, place):
    # expectation corrected: refused (PF-E3126) -> these numbers, because what TradingView does on a
    # bar that passes a request by is recorded now (the three tests above).
    lines, expression, _kept, read, first, more = KEPT[name]
    around, times = PLACES[place]
    bars = _shown(lines + around.replace("@", HOUR.format(expression)) + f"left = {read}\n",
                  ["left"], HOURS, parts=4, chart="15")
    assert bars == [[first + more * times(bar)] for bar in range(20)]


@pytest.mark.parametrize("name", list(KEPT))
def test_a_request_is_refused_where_nobody_knows_when_the_chart_changes_what_it_keeps(name):
    lines, expression, kept, *_chart = KEPT[name]
    script = HEAD + lines + UNKNOWN_PLACE.replace("@", HOUR.format(expression)) + "plot(asked)\n"
    with pytest.raises(CompileError) as refused:
        transpile(script)
    line = script[:script.index("asks()\n")].count("\n") + 1
    assert [(found.code, found.location.line, found.args)
            for found in refused.value.diagnostics] == [
        ("PF-E3126", line, {"request_name": "security", "name": kept})]


def test_each_arm_of_a_block_counts_for_itself():
    # Each of two requests in the arms of an ``if`` takes the 4 from the list of its own bar
    # (recorded, above): neither runs what the other one asks for. So each counts its own bars alone
    # in an object that stays. Not recorded for such an object.
    bars = _shown(COUNTS + f"""asked = 0
if bar_index % 2 == 0
    asked := {AHEAD.format("ofObject()")}
else
    asked := {AHEAD.format("ofObject()").replace('"60"', '"30"')}
chart = box.count
""", ["asked", "chart"], HOURS, parts=4, chart="15")
    assert bars == [[bar // 2 + 1 if bar % 2 else bar // 4 + 1, bar + 1] for bar in range(20)]


ASKS = f"asks(int more) => more + nz({HOUR}, -1)\n"
# A function makes the request and gives a ``var`` its first value, beside a call that every bar
# makes or alone. Nobody knows whether the bars behind the first one work the expression out. For
# each row lines of a script, that call, and the name of what is changed.
REFUSED_AT_THE_CALL = {
    "beside_another_call": (
        COUNTS + OF + 'shown = of("60")\nvar asked = of("30")\n', 'of("30")', "box"),
    "beside_two_in_one_line": (
        COUNTS + OF + 'shown = of("60") + of("30")\nvar asked = of("15")\n', 'of("15")', "box"),
    "alone": (COUNTS + OF + 'var asked = of("30")\n', 'of("30")', "box"),
}


@pytest.mark.parametrize("name", list(REFUSED_AT_THE_CALL))
def test_a_call_is_refused_where_nobody_knows_when_the_chart_counts(name):
    lines, call, kept = REFUSED_AT_THE_CALL[name]
    script = HEAD + lines + "plot(asked)\n"
    with pytest.raises(CompileError) as refused:
        transpile(script)
    line = script[:script.rindex(call)].count("\n") + 1
    assert [(found.code, found.location.line, found.args)
            for found in refused.value.diagnostics] == [
        ("PF-E3126", line, {"request_name": "security", "name": kept})]


EVERY_OTHER = "if bar_index % 2 == 0\n"
# The neighbours of those calls, which are taken. For each row lines of a script, its variables,
# and what they hold on the chart's bar 1, 2, 3 and so on. Where only some bars come to the second
# call, its request counts on each of its own bars all the same, behind the first call.
# expectation corrected: refused (PF-E3126) -> these numbers for a call that a bar can pass by, and
# for one that is given a change of what its request uses, because both are recorded now (the tests
# above): the request doesn't see what the call is given.
TAKEN_AT_THE_CALL = {
    "in_every_pass_of_a_counted_loop": (
        COUNTS + OF + 'one = of("60")\ntwo = 0\nfor turn = 0 to 1\n    two := of("30")\n'
        "chart = box.count\n", ["one", "two", "chart"],
        lambda bar: [_counted(bar, 4), _counted(bar, 2, 2), 3 * bar]),
    "in_a_block": (
        COUNTS + OF + f'one = of("60")\ntwo = 0\n{EVERY_OTHER}    two := of("30")\n'
        "chart = box.count\n", ["one", "two", "chart"],
        lambda bar: [_counted(bar, 4), _counted(bar, 2, 2) if bar % 2 else 0,
                     bar + (bar + 1) // 2]),
    "in_a_function_that_a_block_calls": (
        COUNTS + OF + f'asks() => of("30")\none = of("60")\ntwo = 0\n{EVERY_OTHER}'
        "    two := asks()\nchart = box.count\n", ["one", "two", "chart"],
        lambda bar: [_counted(bar, 4), _counted(bar, 2, 2) if bar % 2 else 0,
                     bar + (bar + 1) // 2]),
    # Each of its bars makes the two calls above as well.
    "in_a_block_below_two_in_one_line": (
        COUNTS + OF + f'one = 100 * of("60") + of("30")\ntwo = 0\n{EVERY_OTHER}'
        '    two := of("15")\nchart = box.count\n', ["one", "two", "chart"],
        lambda bar: [100 * _counted(bar, 4) + _counted(bar, 2), 3 * bar if bar % 2 else 0,
                     2 * bar + (bar + 1) // 2]),
    "in_an_arm": (
        COUNTS + OF + 'one = of("60")\ntwo = bar_index % 2 == 0 ? of("30") : 0\n'
        "chart = box.count\n", ["one", "two", "chart"],
        lambda bar: [_counted(bar, 4), _counted(bar, 2, 2) if bar % 2 else 0,
                     bar + (bar + 1) // 2]),
    "behind_and": (
        COUNTS + OF + 'one = of("60")\ntwo = bar_index % 2 == 0 and of("30") > 0 ? 1 : 0\n'
        "chart = box.count\n", ["one", "two", "chart"],
        lambda bar: [_counted(bar, 4), int(bar % 2 == 1 and bar > 1), bar + (bar + 1) // 2]),
    "in_the_condition_of_an_else_if": (
        COUNTS + OF + f'one = of("60")\ntwo = 0\n{EVERY_OTHER}    two := 1\n'
        'else if of("30") > 0\n    two := 2\nchart = box.count\n', ["one", "two", "chart"],
        lambda bar: [_counted(bar, 4), 1 if bar % 2 else 2, bar + bar // 2]),
    "in_a_later_case_of_a_switch": (
        COUNTS + OF + 'one = of("60")\ntwo = switch\n    bar_index % 2 == 0 => 1\n'
        '    of("30") > 0 => 2\n    => 3\nchart = box.count\n', ["one", "two", "chart"],
        lambda bar: [_counted(bar, 4), 1 if bar % 2 else 2, bar + bar // 2]),
    "given_a_change_of_the_object": (
        COUNTS + ASKS.format("ofObject()") + "one = asks(ofObject())\nchart = box.count\n",
        ["one", "chart"], lambda bar: [2 * bar - 1 + _counted(bar, 4), 2 * bar]),
    "given_a_change_of_the_list": (
        FILLS + ASKS.format("adds()") + "one = asks(adds())\nchart = a.size()\n",
        ["one", "chart"], lambda bar: [2 * bar - 1 + _counted(bar, 4), 2 * bar]),
    # The call and its request take the 4, each from a list of its own.
    "given_a_change_of_a_list_of_each_bar": (
        "kept = array.from(1, 2, 3, 4)\n" + ASKS.format("kept.pop()")
        + "one = asks(kept.pop())\nleft = kept.size()\n", ["one", "left"],
        lambda bar: [4 + (4 if bar > 3 else -1), 2]),
    "given_a_change_through_another_function": (
        COUNTS + ASKS.format("ofObject()") + "outer(int given) => asks(given)\n"
        "one = outer(ofObject())\nchart = box.count\n", ["one", "chart"],
        lambda bar: [2 * bar - 1 + _counted(bar, 4), 2 * bar]),
    "given_a_change_of_an_object_that_it_reads": (
        COUNTS + ASKS.format("box.count") + "one = asks(ofObject())\nchart = box.count\n",
        ["one", "chart"], lambda bar: [bar + (0 if bar > 3 else -1), bar]),
    "given_a_change_of_a_list_that_it_reads": (
        FILLS + ASKS.format("a.size()") + "one = asks(adds())\nchart = a.size()\n",
        ["one", "chart"], lambda bar: [bar + (0 if bar > 3 else -1), bar]),
    # The function's own line changes the object once more, and the request asks what it gave.
    "given_a_change_ahead_of_a_line_of_the_function": (
        COUNTS + ASKS.replace("=> ", "=>\n    kept = ofObject()\n    ").format("kept")
        + "one = asks(ofObject())\nchart = box.count\n", ["one", "chart"],
        lambda bar: [2 * bar - 1 + _counted(bar, 4), 2 * bar]),
    "given_a_change_of_another_object": (
        COUNTS + ASKS.format("ofObject()") + "one = asks(ofAhead())\nchart = box.count\n",
        ["one", "chart"], lambda bar: [bar + _counted(bar, 4), bar]),
    "given_a_change_of_another_list": (
        STAYS + FILLS + ASKS.format("adds()") + "one = asks(q.pop())\nchart = a.size()\n",
        ["one", "chart"], lambda bar: [7 + _counted(bar, 4), bar]),
    "given_a_choice_that_changes_nothing": (
        COUNTS + ASKS.format("ofObject()") + "one = asks(close > open ? 1 : 0)\n"
        "chart = box.count\n", ["one", "chart"], lambda bar: [_counted(bar, 4), bar]),
    # The request works out what the call is given itself: once, and ahead of its expression.
    "given_a_change_that_it_takes_behind_another": (
        COUNTS + f"asks(int x) => nz({HOUR.format('ofObject() - x')}, -1)\n"
        "one = asks(ofObject())\nchart = box.count\n", ["one", "chart"],
        lambda bar: [1 if bar > 3 else -1, 2 * bar]),
    "given_a_change_that_a_line_of_the_function_takes": (
        COUNTS + "asks(int x) =>\n    kept = 100 * ofObject() + x\n"
        f"    nz({HOUR.format('kept')}, -1)\none = asks(ofObject())\nchart = box.count\n",
        ["one", "chart"], lambda bar: [202 * (bar // 4) - 1 if bar > 3 else -1, 2 * bar]),
    "of_a_method_whose_request_reads_its_list": (
        "var kept = array.new<int>()\nkept.push(bar_index)\n"
        f"method asks(array<int> self) => nz({HOUR.format('self.size()')}, -1)\n"
        "one = kept.asks()\nchart = kept.size()\n",
        ["one", "chart"], lambda bar: [_counted(bar, 4), bar]),
    # Every other bar takes a second number out of the list that it has made.
    "in_a_block_with_a_list_of_each_bar": (
        "kept = array.from(1, 2, 3, 4)\n" + OF.replace("ofObject()", "kept.pop()")
        + 'one = of("60")\nif bar_index % 2 == 0\n    one := of("30")\nleft = kept.size()\n',
        ["left"], lambda bar: [2 if bar % 2 else 3]),
}


@pytest.mark.parametrize("name", list(TAKEN_AT_THE_CALL))
def test_a_call_is_taken_where_nobody_misses_a_change(name):
    lines, names, values = TAKEN_AT_THE_CALL[name]
    assert _shown(lines, names, HOURS, parts=4, chart="15") == [
        values(bar) for bar in range(1, 21)]


# The condition of a block calls the function and so changes the list or the object ahead of the
# call in the block. It isn't recorded whether the second request sees that, so no line of the
# script can stand for it. One line of a loop with two calls stood here: that runs now (in the rows
# above).
CALLED_IN_THE_CONDITION = (
    "asks() => @\nfloat asked = na\nif asks() > 0\n    asked := asks()\n")


# What the script keeps can't be changed there. What the function makes itself can, as the
# hint says.
@pytest.mark.parametrize("code, made, change", [
    pytest.param("PF-E3019", "var kept = array.new<float>()\n",
                 "    kept.push(close)\n    kept.sum()\n", id="an_array"),
    pytest.param("PF-E3016", "var Sum kept = Sum.new()\n",
                 "    kept.total += close\n    kept.total\n", id="an_object"),
])
def test_a_refused_change_names_the_way_out(code, made, change):
    asks = CALLED_IN_THE_CONDITION.replace("@", HOUR.format("changed()")) + "plot(asked)\n"
    with pytest.raises(CompileError) as refused:
        transpile(HEAD + SUM + made + "changed() =>\n" + change + asks)
    found, = refused.value.diagnostics
    assert found.code == code
    assert "make it inside the function" in found.hint
    transpile(HEAD + SUM + "changed() =>\n    " + made + change + asks)


OPEN_AND_CLOSE = """both() =>
    sum = 0.0
    for price in array.from(close, open)
        sum += price
    sum
"""


@pytest.mark.parametrize("second", ["one.copy()", "Level.copy(one)", "Level.new(one.closes)"])
def test_a_request_runs_a_loop_beside_a_second_object_with_the_same_list(second):
    # expectation corrected: a refusal (PF-E3026) -> the values, because a copy holds the list of
    # its original until its bar ends, on the requested bars as on the chart.
    script = OPEN_AND_CLOSE + f"""type Level
    array<float> closes
var one = Level.new(array.new<float>())
two = {second}
two.closes.push(close)
p = """ + HOUR.format("nz(both()) + two.closes.size()") + "\n"
    bars = _shown(script, ["p"], HOURS, parts=4, chart="15")
    # Each hour has one price only and puts one number more into the list.
    assert [p for p, in bars[3::4]] == [2 * close + hour for hour, close in enumerate(HOURS, 1)]


def test_the_counter_of_a_loop_is_refused_ahead_of_a_function_beside_it():
    # TradingView refuses the counter, so no other way to write the function would help.
    script = (HEAD + OPEN_AND_CLOSE + "p = 0.0\nfor turn = 1 to 3\n    p += "
              + HOUR.format("nz(both()) + turn") + "\nplot(p)\n")
    with pytest.raises(CompileError) as refused:
        transpile(script)
    found, = refused.value.diagnostics
    assert (found.code, found.args) == ("PF-E3130", {"name": "turn"})


# What each bar makes anew, how a request changes it, what the chart reads of it, that number as
# the bar makes it, and how much the expression adds to it each time.
MADE_ANEW = {
    "a_list": ("kept = array.from(1, 2, 3, 4)\n", "kept.pop()", "kept.size()", 4, -1),
    "a_list_by_a_function": (
        "kept = array.from(1, 2, 3, 4)\ntaken() => kept.pop()\n", "taken()", "kept.size()", 4, -1),
    "an_object": (COUNTER + "Counter kept = Counter.new()\n", "kept.adds()", "kept.count", 0, 1),
}


def _warned(script: str) -> list[tuple]:
    return [(found.code, found.location.line, found.args)
            for found in transpile_full(script)["diagnostics"] if found.code == "PF-W3018"]


@pytest.mark.parametrize("name, place", [
    *((name, "a_block") for name in MADE_ANEW),
    *(("a_list", place) for place in PLACES if place != "a_block")])
def test_the_chart_changes_what_a_bar_made_where_it_comes_to_the_line(name, place):
    # expectation corrected: as the bar made it, with a warning (PF-W3018) -> changed, without one,
    # because TradingView's chart works the expression out with its line (recorded; the tests of a
    # request that a bar passes by are above).
    lines, expression, read, made, more = MADE_ANEW[name]
    around, times = PLACES[place]
    script = lines + around.replace("@", HOUR.format(expression)) + f"left = {read}\n"
    assert _warned(HEAD + script + "plot(left)\n") == []
    assert _shown(script, ["left"], HOURS, parts=4, chart="15") == [
        [made + more * (times(bar) - times(bar - 1))] for bar in range(20)]


@pytest.mark.parametrize("name", list(MADE_ANEW))
def test_what_each_bar_makes_anew_has_a_warning_where_nobody_knows(name):
    lines, expression, read, made, _more = MADE_ANEW[name]
    script = lines + UNKNOWN_PLACE.replace("@", HOUR.format(expression)) + f"left = {read}\n"
    line = (HEAD + script)[:(HEAD + script).index("asks()\n")].count("\n") + 1
    assert _warned(HEAD + script + "plot(asked)\n") == [
        ("PF-W3018", line, {"request_name": "security", "name": "kept"})]
    # The chart's list or object stays as the bar made it.
    assert _shown(script, ["left"], HOURS, parts=4, chart="15") == [[made]] * 20


# The sum has a loop of its own, so its request needs lines, which stand ahead of the loop. For
# each row the line above it in the loop, whose request takes from the same list.
TAKES_AND_SUMS = f"""kept = array.from(1, 2, 3, 4)
total() =>
    sum = 0
    for one in kept
        sum += one
    sum
asked = 0
more = 0
for turn in array.from(1, 2)
@    more := nz({HOUR.format("total()")})
left = kept.size()
"""


def test_the_second_request_of_a_loop_sums_what_the_first_one_has_left():
    # Its bars take the 4 out first, once, and the chart takes a number out in each pass, as in the
    # recorded loop with two requests.
    # expectation corrected: a warning (PF-W3018) and four numbers left -> none and two left,
    # because of that recording.
    script = TAKES_AND_SUMS.replace("@", f"    asked := {HOUR.format('kept.pop()')}\n")
    assert _warned(HEAD + script + "plot(asked + more + left)\n") == []
    assert _shown(script, ["more", "left"], HOURS, parts=4, chart="15") == [
        [6 if bar > 2 else 0, 2] for bar in range(20)]


def test_a_loop_keeps_the_warning_where_a_block_in_it_takes_from_the_list():
    # What the second request does of such a block isn't recorded. Its lines would miss what the
    # chart's own line takes out there, so the chart has none, as before.
    script = TAKES_AND_SUMS.replace(
        "@", f"    if turn == 1\n        asked := {HOUR.format('kept.pop()')}\n")
    assert _warned(HEAD + script + "plot(asked + more + left)\n") == [
        ("PF-W3018", 13, {"request_name": "security", "name": "kept"})]
    assert _shown(script, ["left"], HOURS, parts=4, chart="15") == [[4]] * 20


@pytest.mark.parametrize("name", list(MADE_ANEW))
def test_a_request_without_lines_can_not_change_what_a_bar_makes(name):
    # It would take from the chart's list, as the bar before left it.
    lines, expression, *_chart = MADE_ANEW[name]
    script = (HEAD + lines + CALLED_IN_THE_CONDITION.replace("@", HOUR.format(expression))
              + "plot(asked)\n")
    with pytest.raises(CompileError) as refused:
        transpile(script)
    line = script[:script.index("request.")].count("\n") + 1
    assert [(found.code, found.location.line, found.args)
            for found in refused.value.diagnostics] == [
        ("PF-E3126", line, {"request_name": "security", "name": "kept"})]


@pytest.mark.parametrize("lines, expression", [
    (STAYS, "q.slice(0, 3).sum()"),
    (STAYS + "sorted() =>\n    list = q.copy()\n    list.sort()\n    list.get(25)\n", "sorted()"),
    ("own() =>\n    list = array.new<float>()\n    list.push(close)\n    list.size()\n", "own()"),
    (COUNTER + "var Counter kept = Counter.new()\nmethod twice(Counter self) => 2 * self.count\n",
     "kept.twice()"),
], ids=["a_part_of_a_list", "a_copy_of_a_list", "a_functions_own_list", "a_method_that_reads"])
def test_a_request_that_only_reads_what_the_script_keeps_has_no_such_message(lines, expression):
    stands = PLACES["a_block"][0].replace("@", HOUR.format(expression))
    found = transpile_full(HEAD + lines + stands + "plot(asked)\n")["diagnostics"]
    assert "PF-W3018" not in [message.code for message in found]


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


@pytest.mark.parametrize("asks", [
    f"[ofName, ofPlace] = {HOUR.format('[byName, byPlace]')}\n",
    f"ofName = {HOUR.format('byName')}\nofPlace = {HOUR.format('byPlace')}\n",
], ids=["in_a_tuple", "each_by_itself"])
def test_the_chart_has_a_map_and_a_matrix_of_its_own_from_a_request(asks):
    # As with a list (tests/test_array_names.py), the chart has one of each for
    # a whole hour, with what it writes there. The request goes on with its own:
    # 7, 7 + 3, 10 + 9, 19 + 4 and 23 + 10.
    bars = _shown(f"""var byName = map.new<string, float>()
var byPlace = matrix.new<float>(1, 1, 0.0)
byName.put("a", nz(byName.get("a")) + close)
byPlace.set(0, 0, byPlace.get(0, 0) + close)
{asks}p = 0.0
q = 0.0
if bar_index >= 3
    p := ofName.get("a")
    q := ofPlace.get(0, 0)
    ofName.put("a", -1.0)
    ofPlace.set(0, 0, -1.0)
""", ["p", "q"], HOURS, parts=4, chart="15")
    sums = (7, 10, 19, 23, 33)
    assert bars[3:] == [[sums[place // 4] if place % 4 == 3 else -1] * 2 for place in range(3, 20)]


# What a request can give by itself. For each row lines of the script, the type, what the
# request asks for, another value of the type, and how the script reads its number.
BOOK = """book(int count) =>
    made = map.new<string, int>()
    made.put("a", count)
    made
"""
BY_ITSELF = {
    "a_matrix": ("", "matrix<int>", "matrix.new<int>(1, 1, 5)", "matrix.new<int>(1, 1, 1)",
                 "given.get(0, 0)"),
    "a_map": (BOOK, "map<string, int>", "book(5)", "book(1)", 'given.get("a")'),
    "a_point": ("", "chart.point", "chart.point.from_index(1, 5.0)",
                "chart.point.from_index(1, 1.0)", "given.price"),
}
WAYS = {
    "into_a_new_name": "given = {hour}\n",
    "into_a_name_that_holds_another": "{kind} given = {other}\ngiven := {hour}\n",
    "out_of_a_function": "asks() => {hour}\ngiven = asks()\n",
    "with_gaps": "given = {gaps}\n",
}


@pytest.mark.parametrize("way", list(WAYS))
@pytest.mark.parametrize("name", list(BY_ITSELF))
def test_a_request_gives_it_by_itself(name, way):
    lines, kind, asked, other, read = BY_ITSELF[name]
    hour = HOUR.format(asked)
    given = WAYS[way].format(
        hour=hour, kind=kind, other=other, gaps=f"{hour[:-1]}, barmerge.gaps_on)")
    bars = _shown(f"{lines}{given}p = na(given) ? 0.0 : {read}\n", ["p"], HOURS,
                  parts=4, chart="15")
    # The first hour ends with bar 3. With gaps an hour is there on its last bar alone.
    there = (place % 4 == 3 if way == "with_gaps" else place >= 3 for place in range(20))
    assert bars == [[5 if shown else 0] for shown in there]


# What lines of the script put into a matrix or a map above a request that asks for the whole
# thing. For each row these lines, how the script reads the number, and what the request gives in an
# hour that closes at c. The request gave the matrix as it is declared, with the open, without a
# word. A line above a request runs on each of its bars, as for every other value.
MADE = "m = matrix.new<float>(1, 1, open)\n"
FILLED_ABOVE = {
    "a_matrix_by_a_line": (MADE + "m.set(0, 0, close + 1.0)\n", "given.get(0, 0)", lambda c: c + 1),
    "a_matrix_in_an_if": (
        MADE + "if close > 5.0\n    m.set(0, 0, -1.0)\n", "given.get(0, 0)",
        lambda c: -1 if c > 5 else c),
    "a_matrix_by_a_function": (
        "fills(matrix<float> it) =>\n    it.set(0, 0, close + 1.0)\n    0\n" + MADE
        + "n = fills(m)\n", "given.get(0, 0)", lambda c: c + 1),
    "a_matrix_by_another_name": (
        MADE + "other = m\nother.set(0, 0, close + 1.0)\n", "given.get(0, 0)", lambda c: c + 1),
    "a_map_by_a_line": (
        'm = map.new<string, float>()\nm.put("a", close + 1.0)\n', 'given.get("a")',
        lambda c: c + 1),
}


@pytest.mark.parametrize("name", list(FILLED_ABOVE))
def test_a_request_gives_what_the_lines_above_have_put_into_it(name):
    lines, read, value = FILLED_ABOVE[name]
    bars = _shown(f"{lines}given = {HOUR.format('m')}\np = na(given) ? 0.0 : {read}\n", ["p"],
                  HOURS, parts=4, chart="15")
    # The first hour ends with bar 3.
    assert bars == [[value(HOURS[(place + 1) // 4 - 1]) if place >= 3 else 0]
                    for place in range(20)]


# What a function makes and fills, for two requests of one script. For each row lines of the
# script, what a request asks for, and how the script reads the number out of it.
FILLED = {
    "a_map": (BOOK, "book({})", '{}.get("a")'),
    "a_matrix": ("""grid(int count) =>
    made = matrix.new<int>(1, 1, 0)
    made.set(0, 0, count)
    made
""", "grid({})", "{}.get(0, 0)"),
    # Its objects live for one bar, so their field can hold any list of the script.
    "a_list_beside_a_type_that_has_one": ("""type Row
    array<int> numbers
Row row = Row.new(array.from(1))
listed(int count) =>
    made = array.new<int>()
    made.push(count)
    made
""", "listed({})", "{}.first()"),
    # The function reads a map of the script, and so do the lines behind the requests.
    "a_map_made_from_one_of_the_script": ("""var parts = map.new<string, int>()
parts.put("a", 1)
shared(int count) =>
    made = map.new<string, int>()
    made.put("a", count * parts.get("a"))
    made
""", "shared({})", '{}.get("a") * parts.get("a")'),
    "an_object_with_a_list_in_it": ("""type Levels
    array<int> numbers
levels(int count) =>
    Levels made = Levels.new(array.new<int>())
    made.numbers.push(count)
    made
""", "levels({})", "{}.numbers.first()"),
}


@pytest.mark.parametrize("name", list(FILLED))
def test_two_requests_each_have_what_a_function_fills_for_them(name):
    lines, asked, read = FILLED[name]
    bars = _shown(
        f"{lines}one = {HOUR.format(asked.format(5))}\n"
        f"two = {HOUR.replace('60', '30').format(asked.format(6))}\n"
        f"p = bar_index < 3 ? 0 : {read.format('one')}\n"
        f"q = bar_index < 1 ? 0 : {read.format('two')}\n", ["p", "q"], HOURS, parts=4, chart="15")
    # The first hour ends with bar 3, its first half with bar 1.
    assert bars == [[5 if place >= 3 else 0, 6 if place >= 1 else 0] for place in range(20)]


def test_two_requests_each_have_the_object_that_the_script_keeps():
    # Its map counts the bars: here the hours, and the halves of an hour.
    hour, half = HOUR.format("book"), HOUR.replace("60", "30").format("book")
    bars = _shown(f"""type Book
    map<string, int> counts
var Book book = Book.new(map.new<string, int>())
book.counts.put("bars", nz(book.counts.get("bars")) + 1)
one = {hour}
two = {half}
p = bar_index < 3 ? 0 : one.counts.get("bars")
q = bar_index < 1 ? 0 : two.counts.get("bars")
""", ["p", "q"], HOURS, parts=4, chart="15")
    assert bars == [[(place + 1) // 4, (place + 1) // 2] for place in range(20)]


def test_a_request_is_refused_where_its_map_can_be_the_one_that_another_request_gave():
    # ``either`` holds the map that the function reads, or the one of the first request.
    lines, asked, _read = FILLED["a_map_made_from_one_of_the_script"]
    first, second = asked.format(5), asked.format(6)
    either = "map<string, int> either = parts\nif bar_index % 2 == 0\n    either := one\n"
    with pytest.raises(CompileError, match="cannot run on the requested bars from here"):
        transpile(f"{HEAD}{lines}one = {HOUR.format(first)}\n{either}two = {HOUR.format(second)}\n"
                  'plot(two.get("a"))\n')
    # Both in one request are taken.
    bars = _shown(f"{lines}[one, two] = {HOUR.format(f'[{first}, {second}]')}\n{either}"
                  'p = bar_index < 3 ? 0 : one.get("a") * 10 + two.get("a")\n', ["p"], HOURS,
                  parts=4, chart="15")
    assert bars == [[56 if place >= 3 else 0] for place in range(20)]
