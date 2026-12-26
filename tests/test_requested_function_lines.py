"""A function that ``request.security`` calls runs on the requested bar, every
line of it, whatever stands around the call.

Recorded on TradingView with a chart of 15 minutes and a request of an hour: a
function of one line or of several, with an ``if``, a ``var`` or an indicator,
bare, under one or two built-in calls, under an indicator, behind ``?`` and
behind ``and`` shows the requested hour's value on 2,013 of 2,013 chart bars.
Behind a condition its ``var`` counts only the hours that reach the call.

An indicator behind a condition does the same, as it does on a chart
(``tests/test_lazy_edge_ta_every_bar.py``): it takes a sample only on the hours
that reach it. An hour reaches the line of a variable and the argument of a
call also where only an arm reads their value. In a live run, each chart bar
updates the open hour, starting from what the previous hour left
(``tests/test_requested_loop_state.py``).
"""

from __future__ import annotations

import pytest

from pineforge_codegen import transpile, transpile_full
from tests._compile import compile_cpp
from tests._own_lines import no_own_lines
from tests.test_requested_loop_state import _closed_and_open_runs, HOUR_MS, NA

# ``quarters`` counts the quarters of an hour up to the start of the bar: 0, 4,
# 8, 12 and 16 on the five hours, and one more on each bar of the chart.
HEAD = """//@version=6
strategy("Functions on requested bars")
float size = 0.0
size := close * 2.0
one_line() => time / 900000.0 + 1.0
two_lines() =>
    float quarters = time / 900000.0
    quarters + 1.0
branches() =>
    float quarters = 0.0
    if close >= 5.0
        quarters := time / 900000.0
    else
        quarters := 0.0 - time / 900000.0
    quarters
counts() =>
    var int n = 0
    n += 1
    n
mean() =>
    float average = ta.sma(time / 900000.0 + 1.0, 3)
    average
given(float v) =>
    float next = v + 1.0
    next
on_the_first_bar() =>
    float first = barstate.isfirst ? 1.0 : 0.0
    first
method since(float v) =>
    float quarters = time / 900000.0
    quarters + v
method counted(float v) =>
    var int n = 0
    n += 1
    n + v * 0.0
float quarter = time / 900000.0
int hours = 3
doubled(float quarter) => quarter * 2.0
one_more(float quarter) =>
    float next = quarter + 1.0
    next
handed_on(float quarter) => one_more(quarter)
mean_of(float quarter, int hours) => ta.sma(quarter, hours)
hour_before(float quarter) => quarter[1]
method and_one(float quarter) => quarter + 1.0
mean_in_an_arm() =>
    float average = -1.0
    if close >= 5.0
        average := ta.sma(close, 2)
    average
mean_from_five = close >= 5.0 ? ta.sma(close, 2) : -1.0
var float lasting = 0.0
lasting := close * 2.0
with_size(float v) =>
    float next = v + size
    next
in_an_if(float v) =>
    float next = v
    if v > 0.0
        next := next + size
    next
in_a_loop(float v) =>
    float next = v
    for i = 1 to 2
        next += size / 2.0
    next
both(float v) =>
    float next = v + size
    [next, v]
out_of_a_tuple(float v) =>
    [next, same] = both(v)
    next + same * 0.0
with_a_var(float v) =>
    float next = v + lasting
    next
method and_size(float v) =>
    float next = v + size
    next
twice_that_mean = mean_from_five * 2.0
that_mean() =>
    float average = mean_from_five
    average
sum_of(float v) =>
    float next = v * 1.0
    ta.cum(next)
summed = sum_of(close)
sum_so_far(float v) =>
    float sum = ta.cum(v)
    sum
running = sum_so_far(close)
but_for_nine(float v) => close != 9.0 ? v : -2.0
but_for_nine_at_last(float v) =>
    float last = close
    last != 9.0 ? v : -2.0
but_for_nine_in_an_if(float v) =>
    float chosen = -2.0
    if close != 9.0
        chosen := v
    chosen
bool always = input.bool(true, "Always")
"""

EACH_HOUR = (1, 5, 9, 13, 17)
# The hours 0, 2 and 4 end above 5: they are the first, second and third to
# count. What an open hour added is gone when it ends at 5 or below.
ABOVE_FIVE = ((-1, 1, -1, 1), (2, -1, -1, -1), (-1, 2, 2, 2), (3, -1, 3, -1), (-1, 3, 3, 3))
# The hours 0, 2 and 4 end at 5 or above and leave 7, 9 and 10. The 8 with
# which hour 1 starts, (7 + 8) / 2, is gone when it ends at 3: hour 2 goes on
# from the 7, (7 + 5) / 2 to (7 + 9) / 2.
MEAN_FROM_FIVE = ((-1, NA, NA, NA), (7.5, -1, -1, -1), (6, 7.5, 8.5, 8), (10, 7, 7.5, -1),
                  (7, 8.5, 10, 9.5))
# The same with -2 where the close is 9, on hour 0 while it is open and at the
# end of hour 2. That 9 counts all the same: (9 + 11) / 2 to (9 + 10) / 2.
BUT_FOR_NINE = ((-1, -2, NA, NA), (7.5, -1, -1, -1), (6, 7.5, 8.5, -2), (10, 7, 7.5, -1),
                (7, 8.5, 10, 9.5))
# The mean of every hour's close and the one before, with the same -2.
EVERY_MEAN = ((NA, -2, NA, NA), (7.5, 5.5, 4.5, 5), (4, 5.5, 6.5, -2), (10, 7, 7.5, 6.5),
              (4.5, 6, 7.5, 7))
# The sum of the closes, 7, 10, 19, 23 and 33, with the same -2.
EVERY_CLOSE = ((3, -2, 5, 7), (15, 11, 9, 10), (15, 18, 20, -2), (30, 24, 25, 23),
               (28, 31, 34, 33))
# Three times the close, by functions that add a variable of twice the close in
# a line, an ``if``, a loop, another function that gives a tuple, a method, and
# from a ``var``. Each gives one digit where it is right.
WITH_SIZE = " + ".join(
    f"(ta.sma({call}, 1) == close * 3.0 ? {10 ** at}.0 : 0.0)" for at, call in enumerate((
        "with_size(close)", "in_an_if(close)", "in_a_loop(close)", "out_of_a_tuple(close)",
        "close.and_size()", "with_a_var(close)")))

# For each row the expression of the request and its value on the hours 0 to 4;
# four values where an open hour's differs from one of its chart bars to the
# next.
ROWS = {
    "one_line_under_a_built_in": ("nz(one_line())", EACH_HOUR),
    "bare": ("two_lines()", EACH_HOUR),
    "under_a_built_in": ("nz(two_lines())", EACH_HOUR),
    "under_the_larger_of_two": ("math.max(two_lines(), 0.0)", EACH_HOUR),
    "under_two_built_ins": ("math.abs(nz(two_lines()))", EACH_HOUR),
    # Hour 1 and hour 3 end below 5.
    "an_if": ("nz(branches())", (
        (0, 0, 0, 0), (4, -4, -4, -4), (8, 8, 8, 8), (12, 12, 12, -12), (16, 16, 16, 16))),
    "a_var_bare": ("counts()", (1, 2, 3, 4, 5)),
    "a_var": ("nz(counts())", (1, 2, 3, 4, 5)),
    # (1 + 5 + 9) / 3, (5 + 9 + 13) / 3, (9 + 13 + 17) / 3. ``nz`` makes 0 of
    # the two hours without a mean.
    "an_indicator": ("nz(mean())", (0, 0, 5, 9, 13)),
    "an_argument": ("nz(given(time / 900000.0))", EACH_HOUR),
    "under_an_indicator": ("ta.sma(nz(two_lines()), 3)", (NA, NA, 5, 9, 13)),
    "behind_a_condition": ("close > 5.0 ? nz(counts()) : -1.0", ABOVE_FIVE),
    # The function gives 1 on hour 0, and 4 on that hour's last chart bar.
    "behind_an_and": ("close > 5.0 and nz(two_lines()) > 3.0 ? 1.0 : 0.0", (
        (0, 0, 0, 0), (1, 0, 0, 0), (0, 1, 1, 1), (1, 0, 1, 0), (0, 1, 1, 1))),
    # Twice the close where the count isn't reached: the variable is not the
    # ``.size()`` of the count's own lines.
    "beside_a_variable_called_size": ("nz(close > 5.0 ? nz(counts()) : size)", (
        (6, 1, 10, 1), (2, 8, 4, 6), (10, 2, 2, 2), (3, 10, 3, 8), (10, 3, 3, 3))),
    "an_indicator_behind_a_condition": (
        "close >= 5.0 ? ta.sma(close, 2) : -1.0", MEAN_FROM_FIVE),
    "an_indicator_in_an_arm_of_a_function": ("mean_in_an_arm()", MEAN_FROM_FIVE),
    # The line of the variable runs once, however often it is read.
    "an_indicator_behind_a_condition_read_twice": (
        "mean_from_five + 0.0 * mean_from_five", MEAN_FROM_FIVE),
    # It runs on every hour, also on one whose arm doesn't read the variable.
    "a_variables_indicator_that_an_arm_reads": (
        "close != 9.0 ? mean_from_five : -2.0", BUT_FOR_NINE),
    "a_variables_indicator_behind_an_and": (
        "close != 9.0 and mean_from_five > 9.0 ? 1.0 : 0.0",
        (0, 0, 0, (1, 0, 0, 0), (0, 0, 1, 1))),
    "a_variables_indicator_through_another_one": (
        "close != 9.0 ? twice_that_mean / 2.0 : -2.0", BUT_FOR_NINE),
    "a_variables_indicator_that_a_function_reads": ("that_mean()", MEAN_FROM_FIVE),
    "a_variable_from_the_last_line_of_a_function": (
        "close != 9.0 ? summed : -2.0", EVERY_CLOSE),
    "a_variable_from_an_earlier_line_of_a_function": (
        "close != 9.0 ? running : -2.0", EVERY_CLOSE),
    "a_variables_indicator_that_both_arms_read": (
        "close > 5.0 ? mean_from_five : mean_from_five + 1.0", (
            (0, NA, NA, NA), (7.5, 0, 0, 0), (7, 7.5, 8.5, 8), (10, 8, 7.5, 0),
            (8, 8.5, 10, 9.5))),
    "a_variables_indicator_and_its_past": (
        "close != 9.0 ? mean_from_five + 0.0 * nz(mean_from_five[1]) : -2.0", BUT_FOR_NINE),
    # This arm is the same one on every bar.
    "a_variables_indicator_that_an_input_lets_in": (
        "always ? mean_from_five : close", MEAN_FROM_FIVE),
    # An argument is worked out where the call stands, whatever the function
    # does with it.
    "an_argument_that_an_arm_reads": ("but_for_nine(ta.sma(close, 2))", EVERY_MEAN),
    "an_argument_that_the_last_line_reads": (
        "but_for_nine_at_last(ta.sma(close, 2))", EVERY_MEAN),
    "an_argument_that_an_if_reads": ("but_for_nine_in_an_if(ta.sma(close, 2))", EVERY_MEAN),
    "an_argument_of_a_call_behind_a_condition": (
        "close >= 5.0 ? but_for_nine(ta.sma(close, 2)) : -1.0", BUT_FOR_NINE),
    # Here the arm holds the indicator, so the 9 at the end of hour 2 doesn't
    # count. Three times the close, one part of it from a ``var``: 21, 21 + 9,
    # 30 + 12 and 42 + 30.
    "an_indicator_over_a_var_behind_a_condition": (
        "close != 9.0 ? ta.cum(close + lasting) : -2.0", (
            (9, -2, 15, 21), (45, 33, 27, 30), (45, 54, 60, -2), (63, 45, 48, 42),
            (57, 66, 75, 72))),
    # One more than the close: 8, 8 + 4, 12 + 5 and 17 + 11.
    "an_indicator_over_a_function_behind_a_condition": (
        "close != 9.0 ? ta.cum(given(close)) : -2.0", (
            (4, -2, 6, 8), (17, 13, 11, 12), (18, 21, 23, -2), (24, 18, 19, 17),
            (23, 26, 29, 28))),
    # The hours 0, 1 and 3 end below 8 and leave 7, 3 and 4. Hour 1 starts at 8
    # and reaches the indicator with its second chart bar: (7 + 4) / 2.
    "an_indicator_that_the_first_bar_skips": ("close < 8.0 ? ta.sma(close, 2) : -1.0", (
        (NA, -1, NA, NA), (-1, 5.5, 4.5, 5), (4, -1, -1, -1), (-1, 4, 4.5, 3.5),
        (4.5, -1, -1, -1))),
    # The hours open at 3, 8, 5, 11 and 5.
    "a_method_bare": ("open.since()", (3, 12, 13, 23, 21)),
    "a_method": ("nz(open.since())", (3, 12, 13, 23, 21)),
    "a_method_behind_a_condition": ("close > 5.0 ? nz(open.counted()) : -1.0", ABOVE_FIVE),
    # The clock beside the call is the requested hour's too. The day began 0 to
    # 4 hours before, the session holds the hours 1 and 2, and a new period of
    # two hours begins with the hours 2 and 4.
    "beside_the_start_of_the_day": (
        'nz(two_lines()) + (time - time("D")) / 3600000.0', (1, 6, 11, 16, 21)),
    "beside_a_session": (
        'nz(two_lines()) + (na(time(timeframe.period, "0100-0300")) ? 0.0 : 100.0)',
        (1, 105, 109, 13, 17)),
    "beside_a_new_period": (
        'nz(two_lines()) + (timeframe.change("120") ? 100.0 : 0.0)', (1, 5, 109, 13, 117)),
    # A parameter called like the variable of the script that the call gives
    # it. ``quarter`` is 0, 4, 8, 12 and 16 on the five hours.
    "a_parameter_called_like_the_variable": ("doubled(quarter)", (0, 8, 16, 24, 32)),
    "that_parameter_under_a_built_in": ("nz(one_more(quarter))", EACH_HOUR),
    "that_parameter_handed_on": ("handed_on(quarter)", EACH_HOUR),
    "that_parameter_of_a_method": ("nz(quarter.and_one())", EACH_HOUR),
    "that_parameter_an_hour_before": ("nz(hour_before(quarter), -1.0)", (-1, 0, 4, 8, 12)),
    # (0 + 4 + 8) / 3, (4 + 8 + 12) / 3 and (8 + 12 + 16) / 3.
    "an_indicator_and_its_length": ("mean_of(quarter, hours)", (NA, NA, 4, 8, 12)),
    # Saturday is the seventh day, on every bar of every chart.
    "beside_a_constant": ("nz(two_lines()) + dayofweek.saturday", (8, 12, 16, 20, 24)),
    # The function sees twice the close of its own hour. The hours leave 21, 9,
    # 27 and 12: hour 1 starts at (21 + 24) / 2.
    "an_indicator_over_a_function_and_a_variable": ("ta.sma(with_size(close), 2)", (
        NA, (22.5, 16.5, 13.5, 15), (12, 16.5, 19.5, 18), (30, 21, 22.5, 19.5),
        (13.5, 18, 22.5, 21))),
    "whichever_line_of_the_function_reads_it": (WITH_SIZE, (111111,) * 5),
    # The first hour is the requested bars' first one. It adds 1.
    "beside_a_function_of_the_first_bar": (
        "nz(two_lines()) + nz(on_the_first_bar())", (2, 5, 9, 13, 17)),
}


def _script(expression: str) -> str:
    return (HEAD + f'row = request.security(syminfo.tickerid, "60", {expression}, '
            "lookahead = barmerge.lookahead_on)\nplot(row)\n")


def _kept_on_the_chart(result: dict) -> list[str]:
    return [d.message for d in result["diagnostics"] if "on the chart's bar" in d.message]


def _value(name: str, hour: int, part: int) -> float:
    value = ROWS[name][1][hour]
    return value[part] if isinstance(value, tuple) else value


@pytest.mark.parametrize("name", list(ROWS))
def test_no_call_stays_on_the_chart(name):
    assert not _kept_on_the_chart(transpile_full(_script(ROWS[name][0])))


@pytest.mark.parametrize("name", list(ROWS))
def test_each_hour_shows_the_requested_bars_value(name):
    """The run "closed" works an hour out once, with its last close. The run
    "open" works it out on each of its four chart bars."""
    output = _closed_and_open_runs(_script(ROWS[name][0]), f"{name} on requested bars")
    rows = {"closed": [], "open": []}
    for line in output.splitlines():
        run, timestamp, closed, _close, value = line.split()
        rows[run].append((int(timestamp) // HOUR_MS, closed == "1", float(value)))

    closed_hours = [row for row in rows["closed"] if row[1]]
    assert [row[0] for row in closed_hours] == list(range(5))
    assert [row[-1] for row in closed_hours] == pytest.approx(
        [_value(name, hour, 3) for hour in range(5)], nan_ok=True)

    assert [row[:2] for row in rows["open"]] == [
        (hour, part == 3) for hour in range(5) for part in range(4)]
    assert [row[-1] for row in rows["open"]] == pytest.approx(
        [_value(name, hour, part) for hour in range(5) for part in range(4)], nan_ok=True)


@pytest.mark.parametrize("name", [
    "an_indicator_behind_a_condition_read_twice",
    "a_variable_from_an_earlier_line_of_a_function",
    "a_variables_indicator_that_both_arms_read",
    "a_variables_indicator_and_its_past",
    "a_variables_indicator_that_an_input_lets_in",
])
def test_a_request_that_misses_no_bar_keeps_its_expression(name):
    script = _script(ROWS[name][0])
    with no_own_lines():
        kept = transpile(script)
    assert transpile(script) == kept


def test_a_method_with_a_var_behind_a_condition_runs_on_heikin_ashi_bars():
    # Which bars a request reads doesn't change where a skipped call runs
    # (the values are in tests/test_conditional_calls_in_every_request.py).
    result = transpile_full(
        HEAD + 'row = request.security(ticker.heikinashi(syminfo.tickerid), "60", '
        "close > 5.0 ? open.counted() : -1.0)\nplot(row)\n")
    assert not _kept_on_the_chart(result)
    compile_cpp(result["cpp"], label="a method with a var behind a condition")
