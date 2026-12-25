"""In a request, ``x[1]`` is what ``x`` was on the requested bar before.

That holds for every value and wherever it stands: an indicator that a function
works out from its own names, an expression or a call behind a condition, a yes
or no, a text. What has a history mark is a variable of the block its statement
stands in. It is worked out before the statement, whenever that block runs, and
a bar that skips the block keeps the value given last. TradingView's recordings
of it are in ``tests/test_marked_calls.py`` and
``tests/test_history_in_every_body.py``.

The feed is that of ``tests/test_requested_loop_state.py``: five hours, each
asked for from a chart of 15 minutes. They end at 7, 3, 9, 4 and 10.
"""

from __future__ import annotations

import pytest

from tests.test_requested_loop_state import _closed_and_open_runs, _request_run, NA

IN_AN_ARM = """
f() =>
    bool on = close > 5.0
    on ? ta.cum(1.0)[1] : -1.0
"""

# For each row the lines of the script, what it asks for and the answer on the
# hours 0 to 4. ``ta.cum(1.0)`` counts the hours on which it is worked out.
ROWS = {
    # Twice the close of the hour before.
    "of_a_name_of_the_function": ("""
f() =>
    float twice = close * 2.0
    ta.sma(twice, 1)[1]
""", "f()", [NA, 14, 6, 18, 8]),
    "in_a_function_that_it_calls": ("""
before(float v) => ta.sma(v, 1)[1]
f() =>
    float twice = close * 2.0
    before(twice)
""", "f()", [NA, 14, 6, 18, 8]),
    # The hours 1 and 3 don't ask for it, and count.
    "in_an_arm": (IN_AN_ARM, "f()", [NA, -1, 2, -1, 4]),
    # The hours 2 and 4 never reach the second condition, and count.
    "in_an_else_if": ("""
f() =>
    float out = 0.0
    if close > 8.0
        out := 1.0
    else if ta.cum(1.0)[1] == 3.0
        out := 2.0
    out
""", "f()", [0, 0, 1, 2, 1]),
    # Worked out on the hours 0, 2 and 4. The hours 1 and 3 keep 7 and 9.
    "in_a_block": ("""
f() =>
    float out = 0.0
    if close > 5.0
        out := ta.sma(close, 1)[2]
    out
""", "f()", [NA, 0, 7, 0, 9]),
    # The same for a function that only these hours call.
    "in_a_call_that_some_hours_skip": ("""
f() =>
    float v = close
    ta.sma(v, 1)[2]
""", "close > 5.0 ? f() : 0.0", [NA, 0, 7, 0, 9]),
    # In a function the past of a variable is what the call before saw. Recorded on
    # TradingView for an hour asked for from 15 minutes: called on the hours 0 and 3 of
    # each seven, a function finds ``x[1]`` 4 and 3 hours old. Here the calls are on the
    # hours 0, 2 and 4.
    "of_a_variable_in_a_call_that_some_hours_skip": ("""
v = close + 0.0
f() => v[1]
""", "close > 5.0 ? f() : 0.0", [NA, 0, 7, 0, 9]),
    "of_the_number_of_the_bar_in_such_a_call": (
        "\nf() => bar_index - bar_index[1]\n", "close > 5.0 ? f() : 0.0", [NA, 0, 2, 0, 2]),
    "in_a_function_that_such_a_call_leads_to": ("""
v = close + 0.0
before() => v[1]
f() => before() * 1.0
""", "close > 5.0 ? f() : 0.0", [NA, 0, 7, 0, 9]),
    # Recorded there, too: a constant is na at the first call, and itself from the next
    # one on. Here the calls are on the hours 2 and 4.
    "of_a_constant_in_such_a_call": ("""
seventh = 1.0 / 7.0
f() => na(seventh[1]) ? 10.0 : 20.0
""", "close > 8.0 ? f() : 0.0", [0, 0, 10, 0, 20]),
    # Read twice and counted once: 2 * 1, 2 * 2, 2 * 3 and 2 * 4.
    "in_an_argument_read_twice": ("""
doubled(float v) => v + v
f() =>
    float unused = close
    doubled(ta.cum(1.0)[1])
""", "f()", [NA, 2, 4, 6, 8]),
    # An hour has a volume of 4: na, -4, 0, -4 and 0.
    "of_a_variable": ("""
f() =>
    float unused = close
    ta.obv[1]
""", "f()", [NA, NA, -4, 0, -4]),
    # The close passes 5 upwards on the hours 2 and 4. A yes or no that is
    # missing reads false, so the first hour gives 0.
    "of_a_yes_or_no": ("", "ta.crossover(close, 5.0)[1] ? 1.0 : 0.0", [0, 0, 0, 1, 0]),
    # Two hours back on the hours 0, 2 and 4, and none on the others.
    "at_an_offset_set_in_a_block": ("""
f() =>
    int n = 0
    if close > 5.0
        n := 2
    ta.sma(close, 1)[n]
""", "f()", [NA, 3, 7, 4, 9]),
    "of_a_price_at_that_offset": ("""
f() =>
    int n = 0
    if close > 5.0
        n := 2
    close[n]
""", "f()", [NA, 3, 7, 4, 9]),
    # The text is "1" to "5". The hours 1 and 3 don't read it, and count.
    "of_a_text_in_an_arm": ("""
counted() => str.tostring(ta.cum(1.0))
string said = counted()
""", 'close > 5.0 ? (said[1] == "2" ? 1.0 : 0.0) : -1.0', [0, -1, 1, -1, 0]),
    # The close of the hour before, which nothing asked for in hours 1 and 3.
    "of_an_expression_in_an_arm": (
        "", "close > 5.0 ? (close + 0.0)[1] : -1.0", [NA, -1, 3, -1, 4]),
    "handed_to_a_function_with_an_arm": ("""
chosen(float v) => close > 5.0 ? v : -1.0
""", "chosen((close + 0.0)[1])", [NA, -1, 3, -1, 4]),
    "of_a_function_handed_to_one_with_an_arm": ("""
before(float v) => (v + 0.0)[1]
chosen(float v) => close > 5.0 ? v : -1.0
""", "chosen(before(close))", [NA, -1, 3, -1, 4]),
    # The function counts every hour, 1 to 5.
    "of_a_call_in_an_arm": ("""
counted() =>
    var float n = 0.0
    n += 1.0
    n
""", "close > 5.0 ? counted()[1] : -1.0", [NA, -1, 2, -1, 4]),
    # The variable's line runs on every hour, whoever reads the variable.
    "in_a_variable_that_an_arm_reads": ("""
before(float v) => (v + 0.0)[1]
float past = before(close)
""", "close > 5.0 ? past : -1.0", [NA, -1, 3, -1, 4]),
    # As for the indicator: the hours 1 and 3 keep 7 and 9. One hour back
    # counts a hundredfold: 7 * 100 + 7 and 9 * 100 + 9.
    "of_an_expression_in_a_block": ("""
f() =>
    float out = 0.0
    if close > 5.0
        out := (close + 0.0)[1] * 100.0 + (close + 0.0)[2]
    out
""", "f()", [NA, 0, 707, 0, 909]),
    "of_an_expression_in_an_arm_of_a_switch": ("""
f() =>
    switch
        close > 5.0 => (close + 0.0)[1] * 100.0 + (close + 0.0)[2]
        => 0.0
""", "f()", [NA, 0, 707, 0, 909]),
    "of_an_expression_in_a_call_that_some_hours_skip": ("""
f() =>
    float v = close
    (v + 0.0)[1] * 100.0 + (v + 0.0)[2]
""", "close > 5.0 ? f() : 0.0", [NA, 0, 707, 0, 909]),
    # The hours 1 and 3 keep what the variable was given before.
    "in_a_line_that_fills_a_variable": ("""
var float kept = 0.0
if close > 5.0
    kept := (close + 0.0)[2]
""", "kept", [NA, NA, 7, 7, 9]),
    # Worked out on the hours 1 and 3. A constant in a block is an expression
    # too: hour 0 lies before the first of them and gives na, hour 2 the constant.
    "of_a_constant_in_a_block": ("""
seventh = 1.0 / 7.0
f() =>
    float out = 0.0
    if close < 5.0
        out := (na(seventh[1]) ? 10.0 : 20.0) + (na(seventh[3]) ? 1.0 : 2.0)
    out
""", "f()", [0, 11, 0, 21, 0]),
}


def _hours(source: str, label: str) -> list[float]:
    """What the script's request gives on each hour that has ended."""
    evaluations = [line.split() for line in _request_run(source, "closed", label).splitlines()]
    return [float(value) for _run, _time, ended, _close, value in evaluations if ended == "1"]


def _script(lines: str, payload: str) -> str:
    return ('//@version=6\nstrategy("The past on requested bars")' + (lines or "\n")
            + f'row = request.security(syminfo.tickerid, "60", {payload}, '
            "lookahead = barmerge.lookahead_on)\nplot(row)\n")


@pytest.mark.parametrize("name", list(ROWS))
def test_the_past_lies_on_the_requested_bars(name):
    lines, payload, values = ROWS[name]
    assert _hours(_script(lines, payload), f"the past {name}") == pytest.approx(
        values, nan_ok=True)


def test_an_open_hour_counts_once():
    """The run "open" works an hour out on each of its four chart bars, and the
    close passes 5 in both directions while the hours are open."""
    output = _closed_and_open_runs(_script(IN_AN_ARM, "f()"), "the past in an open hour")
    values = [float(line.split()[4]) for line in output.splitlines() if line.startswith("open ")]
    assert values == pytest.approx([
        -1, NA, -1, NA,
        1, -1, -1, -1,
        -1, 2, 2, 2,
        3, -1, 3, -1,
        -1, 4, 4, 4,
    ], nan_ok=True)
