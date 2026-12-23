"""The past of a parameter in a function that ``request.security`` runs.

Recorded on TradingView (``tests/fixtures/function_global_history/README.md``):
each written call of a function has one slot for each bar, with what the call
saw when it last ran, na before its first run, and a parameter that is read with
history is on the same clock. A request runs the function on the requested bars
as a chart of these bars does. What the parameter is given and which bars the
request reads are no part of that rule. So one table holds for every kind of
request, and for the chart.

A function can hold the request itself and read the past of its own parameter
there. What the request takes from the function is the caller's argument, worked
out on the requested bar (``tests/test_requests_in_functions.py``). So the rule
is the same (``HOLDERS``).
"""

from __future__ import annotations

import re

import pytest

from pineforge_codegen import transpile, transpile_full
from tests._compile import run_emitted_tu
from tests.test_conditional_calls_in_every_request import CLOSES, DRIVER, NA, REQUESTS

HEAD = """//@version=6
strategy("The past of a parameter")
moved(float x) => x - x[1]
raised(float x) =>
    float y = x
    y += 1.0
    y - x[1]
later(float hour) => hour - hour[1]
before(float v) => v[1]
relays(float w) => before(w)
relays_by_name(float v) => before(v)
relays_time(float time) => before(time)
back(float v, int k) => v[k]
mean_before(float v) => ta.sma(v[1], 2)
reaches(float v) => v > 5.0 ? before(v) : -1.0
reaches_with_a_local(float w) =>
    float v = w * 2.0
    w > 5.0 ? before(v) : -1.0
reaches_in_a_block(float w) =>
    float r = -1.0
    if w > 5.0
        r := before(w * 2.0)
    r
whole(int n) => n[1]
was(bool b) => b[1]
said(string s) => s[1]
turned(string s) =>
    last = s[1]
    na(last) ? na : last != s ? 1.0 : 0.0
two_before(string s) =>
    older = s[1]
    str.tonumber(older[1])
hour = ta.sma(close, 2)
doubled = close * 2.0
earlier = close[1]
sized = math.abs(close * 2.0)
var float highest_yet = 0.0
highest_yet := math.max(highest_yet, close)
given = before(close * 2.0)
kept = close > 3.0 ? before(close) : 0.0
chosen = bar_index >= 0 ? "60" : str.tostring(bar_index)
"""

# The eight bars close at 7, 3, 9, 4, 10, 2, 8 and 6. The bars 0, 2, 4, 6 and 7
# are above 5. For each row an expression and its value on the eight bars.
ROWS = {
    # Every bar runs the call. 3 - 7, 9 - 3, 4 - 9, 10 - 4, 2 - 10, 8 - 2, 6 - 8.
    "a_price": ("moved(close)", (NA, -4, 6, -5, 6, -8, 6, -2)),
    "a_product": ("moved(close * 2.0)", (NA, -8, 12, -10, 12, -16, 12, -4)),
    # Twice the change less three times the change: each call has its own past.
    "two_calls": ("moved(close * 2.0) - moved(close * 3.0)", (NA, 4, -6, 5, -6, 8, -6, 2)),
    # The function adds 1 to a copy. The past is that of the parameter.
    "a_copy_that_changes": ("raised(close * 2.0)", (NA, -7, 13, -9, 13, -15, 13, -3)),
    "called_like_the_clock": ("later(close * 2.0)", (NA, -8, 12, -10, 12, -16, 12, -4)),
    # The script's own ``hour``: the means of two closes are 5, 6, 6.5, 7, 6, 5 and 7.
    "a_variable_called_like_the_clock": ("hour[1]", (NA, NA, 5, 6, 6.5, 7, 6, 5)),
    "handed_on": ("relays(close * 2.0)", (NA, 14, 6, 18, 8, 20, 4, 16)),
    "handed_on_by_name": ("relays_by_name(close * 2.0)", (NA, 14, 6, 18, 8, 20, 4, 16)),
    "a_past_as_the_argument": ("before(close[1] * 2.0)", (NA, NA, 14, 6, 18, 8, 20, 4)),
    "a_call_as_the_argument": ("before(before(close * 2.0))", (NA, NA, 14, 6, 18, 8, 20, 4)),
    "an_indicator_as_the_argument": ("before(ta.sma(close, 2))", (NA, NA, 5, 6, 6.5, 7, 6, 5)),
    # One bar back above 5, else two: 2 * 3, 2 * 3, 2 * 4, 2 * 4, 2 * 2 and 2 * 8.
    "an_offset_of_the_bar": ("back(close * 2.0, close > 5.0 ? 1 : 2)",
                             (NA, NA, 6, 6, 8, 8, 4, 16)),
    # The sums of the two closes before: 7 + 3, 3 + 9, 9 + 4, 4 + 10, 10 + 2 and 2 + 8.
    "under_an_indicator": ("mean_before(close * 2.0)", (NA, NA, 10, 12, 13, 14, 12, 10)),
    "as_an_indicators_source": ("ta.sma(before(close * 2.0), 2)",
                                (NA, NA, 10, 12, 13, 14, 12, 10)),
    "under_a_builtin": ("nz(given, -1.0)", (-1, 14, 6, 18, 8, 20, 4, 16)),
    "a_whole_number": ("whole(int(close) * 3) * 1.0", (NA, 21, 9, 27, 12, 30, 6, 24)),
    # Before the first bar a bool is false.
    "a_bool": ("was(close > 5.0) ? 1 : 0", (0, 1, 0, 1, 0, 1, 0, 1)),
    "a_text": ("str.tonumber(said(str.tostring(close)))", (NA, 7, 3, 9, 4, 10, 2, 8)),
    # The bars 6 and 7 are both above 5.
    "a_text_in_a_local": ('turned(close > 5.0 ? "up" : "down")', (NA, 1, 1, 1, 1, 1, 1, 0)),
    "the_past_of_that_local": ("two_before(str.tostring(close))", (NA, NA, 7, 3, 9, 4, 10, 2)),
    # A bar can skip the call. It was given 7, 9, 10, 8 and 6 on the bars above 5.
    "behind_a_condition": ("close > 5.0 ? before(math.abs(close)) : -1.0",
                           (NA, -1, 7, -1, 9, -1, 10, 8)),
    "a_variable_as_the_argument": ("close > 5.0 ? before(doubled) : -1.0",
                                   (NA, -1, 14, -1, 18, -1, 20, 16)),
    "a_parameter_as_the_argument": ("reaches(close)", (NA, -1, 7, -1, 9, -1, 10, 8)),
    "a_local_as_the_argument": ("reaches_with_a_local(close)", (NA, -1, 14, -1, 18, -1, 20, 16)),
    "a_parameter_called_time": ("close > 5.0 ? relays_time(close) : -1.0",
                                (NA, -1, 7, -1, 9, -1, 10, 8)),
    "in_a_block": ("reaches_in_a_block(close)", (NA, -1, 14, -1, 18, -1, 20, 16)),
    # It was given false, true, true, false and false on the bars above 5.
    "after_and": ("close > 5.0 and was(close > 8.0) ? 1 : 0", (0, 0, 0, 0, 1, 0, 1, 0)),
    # 6 + 14, 18, 8 + 18, 20, 4 + 20 and 16 + 16.
    "beside_a_call_on_every_bar": (
        "before(close * 2.0) + (close > 5.0 ? before(close * 2.0) : 0.0)",
        (NA, 14, 20, 18, 26, 20, 24, 32)),
    # A variable's line runs on every bar, also where nothing reads it.
    "a_variable_with_a_call": ("close > 5.0 ? given : -1.0", (NA, -1, 6, -1, 8, -1, 4, 16)),
    # Its call runs above 3 and was given 7, 9, 4, 10, 8 and 6 there.
    "a_variable_with_a_skipped_call": ("close > 5.0 ? kept : -1.0",
                                       (NA, -1, 7, -1, 4, -1, 10, 8)),
}

# Functions that hold their request; between the @ stands what it reads. For
# each row the functions, the call and its value on the eight bars.
PAST = "holds(v) => @v[1]@\n"
HOLDERS = {
    "given_a_builtin": (PAST, "holds(math.abs(close))", (NA, 7, 3, 9, 4, 10, 2, 8)),
    # The function gives 4 - 7, 10 - 3, 5 - 9, 11 - 4, 3 - 10, 9 - 2 and 7 - 8.
    "given_a_function": (PAST, "holds(raised(close))", (NA, NA, -3, 7, -4, 7, -7, 7)),
    "given_a_past": (PAST, "holds(close[1])", (NA, NA, 7, 3, 9, 4, 10, 2)),
    # The means of two closes are 5, 6, 6.5, 7, 6, 5 and 7.
    "given_an_indicators_past": (PAST, "holds(ta.sma(close, 2)[1])",
                                 (NA, NA, NA, 5, 6, 6.5, 7, 6)),
    "given_a_number": (PAST, "holds(1.5)", (NA, 1.5, 1.5, 1.5, 1.5, 1.5, 1.5, 1.5)),
    "given_na": ("holds(float v) => @v[1]@\n", "holds(na)", (NA,) * 8),
    "given_a_whole_number": ("holds(v) => @v[1] * 1.0@\n", "holds(int(close))",
                             (NA, 7, 3, 9, 4, 10, 2, 8)),
    "given_a_text": ("holds(v) => @str.tonumber(v[1])@\n", "holds(str.tostring(close))",
                     (NA, 7, 3, 9, 4, 10, 2, 8)),
    "given_a_variable_with_a_builtin": (PAST, "holds(sized)", (NA, 14, 6, 18, 8, 20, 4, 16)),
    "given_a_variable_with_a_past": (PAST, "holds(earlier)", (NA, NA, 7, 3, 9, 4, 10, 2)),
    # The highest close so far is 7, 7, 9, 9, 10, 10, 10 and 10.
    "given_a_variable_that_changes": (PAST, "holds(highest_yet)",
                                      (NA, 7, 7, 9, 9, 10, 10, 10)),
    "handed_on_with_a_builtin": (PAST + "gives(w) => holds(math.abs(w))\n",
                                 "gives(close * 2.0)", (NA, 14, 6, 18, 8, 20, 4, 16)),
    # The script has a variable of the parameter's name. The first call is given
    # that variable, the second one three times the close.
    "given_a_variable_of_that_name": ("holds(doubled) => @doubled[1]@\n", "holds(doubled)",
                                      (NA, 14, 6, 18, 8, 20, 4, 16)),
    "called_like_a_variable": ("holds(doubled) => @doubled[1]@\n",
                               "holds(math.abs(close * 3.0))",
                               (NA, 21, 9, 27, 12, 30, 6, 24)),
    # The function has a local of the name that the argument reads.
    "beside_a_local_of_that_name": ("holds(v) =>\n    doubled = 0.0\n    @v[1]@\n",
                                    "holds(doubled)", (NA, 14, 6, 18, 8, 20, 4, 16)),
}

EXPECTED = {name: list(row[-1]) for name, row in {**ROWS, **HOLDERS}.items()}
KINDS = {**REQUESTS, "the_chart": "{}"}


def _row(kind: str, name: str) -> str:
    """The line of a row, after the functions that only this row has."""
    if name in ROWS:
        return f"row_{name} = {KINDS[kind].format(ROWS[name][0])}\n"
    functions, call, _expected = HOLDERS[name]
    functions = re.sub("@(.*)@", lambda read: KINDS[kind].format(read[1]), functions)
    return re.sub(r"\b(holds|gives)\(", rf"\1_{name}(", f"{functions}row_{name} = {call}\n")


def _script(kind: str, names) -> str:
    """One request for each row. No value is below -100, so no order is ever
    placed; but another symbol's bars are read only for a value that an order
    needs."""
    source = HEAD
    for name in names:
        source += _row(kind, name)
        if kind != "a_lower_timeframe":
            source += f'if row_{name} < -100.0\n    strategy.entry("L", strategy.long)\n'
    return source


def _values(kind: str) -> dict[str, list[float]]:
    """The value of every row on the eight bars."""
    lower = kind == "a_lower_timeframe"
    on_the_chart = kind in ("a_timeframe_of_the_run", "the_chart")
    names = list(EXPECTED)
    result = "_req_sec_lower_tf_{}.back()" if lower else "_req_sec_{}"
    finished = "true" if lower else "complete"
    evaluated = "".join(
        f"if (id == {number} && {finished}) "
        f"std::cout << {number} << ' ' << {result.format(number)} << '\\n';\n"
        for number in range(len(names)))
    shown = "".join(f"std::cout << {number} << ' ' << row_{name} << '\\n';\n"
                    for number, name in enumerate(names))
    output = run_emitted_tu(
        transpile(_script(kind, names)),
        DRIVER
        .replace("@EVALUATED@", "" if on_the_chart else evaluated)
        .replace("@CHART@", shown if on_the_chart else "")
        .replace("@CLOSES@", ", ".join(map(str, CLOSES)))
        .replace("@QUARTERS@", "1" if lower or kind == "the_chart" else "4")
        .replace("@OTHER@", str(kind == "another_symbol").lower())
        .replace("@CHART_TIMEFRAME@", "60" if lower else "15"),
        opt="-O0", label=f"the past of a parameter, {kind}",
    )
    values = {name: [] for name in names}
    for line in output.splitlines():
        number, value = line.split()
        values[names[int(number)]].append(float(value))
    if kind == "a_timeframe_of_the_run":
        # The chart shows an hour's value from the hour's last quarter on.
        values = {name: rows[3::4] for name, rows in values.items()}
    return values


@pytest.mark.parametrize("kind", list(KINDS))
def test_a_parameters_past_is_what_its_call_was_given(kind):
    assert _values(kind) == {
        name: pytest.approx(expected, nan_ok=True) for name, expected in EXPECTED.items()}


@pytest.mark.parametrize("name", list(EXPECTED))
def test_the_function_runs_on_the_requested_bars(name):
    for kind in REQUESTS:
        messages = [d.message for d in transpile_full(_script(kind, [name]))["diagnostics"]]
        assert not [message for message in messages
                    if "on the chart's bar" in message
                    or "does not recompute on the requested bars" in message], kind
