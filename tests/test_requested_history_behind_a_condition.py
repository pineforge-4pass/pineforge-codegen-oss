"""A variable of the script has a past on every requested bar.

``request.security`` works a variable of the script out on each requested bar,
as its line does on a chart of that timeframe. So ``v[1]`` is the value of the
requested bar before, also where ``?``, ``and`` or an arm left out the read of
``v[1]`` on that bar.

That TradingView works such a variable out on every requested bar is recorded
(``test_security_global_history.py``), and on a chart so is its past after bars
that skipped the read. No recording shows the two together.
"""

from __future__ import annotations

import pytest

from pineforge_codegen import transpile
from tests._compile import compile_cpp
from tests.test_requested_function_lengths import _hours
from tests.test_requested_loop_state import _closed_and_open_runs, NA

# ``nth`` is 1 to 5 on the hours 0 to 4, and so are ``from_lines`` and ``count``.
# The hours close at 7, 3, 9, 4 and 10: hour 1 and hour 3 are not above 5.
SCRIPT = """nth = math.abs(time / 3600000.0) + 1.0
up = math.abs(close) > 5.0
mean = math.abs(ta.sma(nth, 2))
two_lines() =>
    float n = time / 3600000.0
    n + 1.0
counted() =>
    var float n = 0.0
    n += 1.0
    n
whole_or_na() =>
    int n = na
    if close > 5.0
        n := 3
    n
chosen(bool take, float v) => take ? v : -1.0
from_lines = two_lines()
count = counted()
whole = whole_or_na()
in_an_arm() =>
    float s = -1.0
    if close > 5.0
        s := nth[1]
    s
in_an_arm_and_after() =>
    float s = 0.0
    if close > 5.0
        s := count[1]
    s + count
var float last = na
if close > 5.0
    last := nth[1]
"""

# For each row the expression of the request and its value on the hours 0 to 4.
ROWS = {
    "behind_a_question_mark": ("close > 5.0 ? nth[1] : -1.0", (NA, -1, 2, -1, 4)),
    "two_hours_before": ("close > 5.0 ? nth[2] : -1.0", (NA, -1, 1, -1, 3)),
    # ``up`` is new on the hours 0, 2 and 4.
    "behind_an_and": ("up and not up[1] ? 1.0 : 0.0", (1, 0, 1, 0, 1)),
    # The mean of two hours is na, 1.5, 2.5, 3.5 and 4.5.
    "with_an_indicator": ("close > 5.0 ? mean[1] : -1.0", (NA, -1, 1.5, -1, 3.5)),
    "of_a_function": ("close > 5.0 ? from_lines[1] : -1.0", (NA, -1, 2, -1, 4)),
    # The function counts every hour once.
    "of_a_function_that_counts": (
        "close > 5.0 ? count - nz(count[1]) : 0.0", (1, 0, 1, 0, 1)),
    "in_an_arm_of_a_function": ("in_an_arm()", (NA, -1, 2, -1, 4)),
    # 2, then 2 + 3, 4 and 4 + 5.
    "in_an_arm_and_after_it": ("in_an_arm_and_after()", (NA, 2, 5, 4, 9)),
    # The hours 1 and 3 keep what the hour before gave.
    "in_a_line_that_fills_a_variable": ("last", (NA, NA, 2, 2, 4)),
    "as_an_argument_that_an_arm_reads": (
        "chosen(close > 5.0, nth[1])", (NA, -1, 2, -1, 4)),
    # ``whole`` is 3, na, 3, na and 3.
    "a_whole_number_that_is_missing": ("na(whole[1]) ? 7.0 : 8.0", (7, 8, 7, 8, 7)),
}


@pytest.mark.parametrize("name", list(ROWS))
def test_the_past_of_a_variable_has_every_requested_bar(name):
    payload, expected = ROWS[name]
    assert _hours(SCRIPT, payload, f"the past {name}") == pytest.approx(
        list(expected), nan_ok=True)


def test_an_hour_that_is_still_open_adds_nothing_to_the_past():
    """The run "closed" works an hour out once, with its last close. The run
    "open" works it out on each of its four chart bars."""
    payload, expected = ROWS["of_a_function_that_counts"]
    source = (
        '//@version=6\nstrategy("The past of a variable")\n' + SCRIPT
        + f'row = request.security(syminfo.tickerid, "60", {payload}, '
        "lookahead = barmerge.lookahead_on)\nplot(row)\n")
    rows = {"closed": [], "open": []}
    for line in _closed_and_open_runs(source, "the past in an open hour").splitlines():
        run, _timestamp, closed, _close, value = line.split()
        if run == "open" or closed == "1":
            rows[run].append(float(value))
    assert rows["closed"] == list(expected)
    # 1 on each quarter that is above 5 at that time.
    assert rows["open"] == [
        0, 1, 0, 1,
        1, 0, 0, 0,
        0, 1, 1, 1,
        1, 0, 1, 0,
        0, 1, 1, 1,
    ]


def test_the_variable_is_worked_out_once():
    # Its line stands once on a requested bar, ahead of the arms that read it.
    cpp = transpile(
        '//@version=6\nstrategy("One value for each requested bar")\n' + SCRIPT
        + 'row = request.security(syminfo.tickerid, "60", '
        "close > 5.0 ? nth - nth[1] : nth[2])\nplot(row)\n")
    evaluator = cpp[cpp.index("void _eval_security_0("):cpp.index("void evaluate_security(")]
    assert evaluator.count("std::abs(") == 1, evaluator
    compile_cpp(cpp, label="a variable that is worked out once")
