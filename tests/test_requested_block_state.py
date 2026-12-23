"""A variable that an arm of a requested function keeps from bar to bar.

``request.security`` runs a function on the requested bar, as a chart of that
timeframe does. A ``var`` in an arm takes its first value on the first requested
bar that reaches its line, and holds what it was given last from then on. A bar
that leaves the arm out carries it on, so its past has every requested bar. A
requested bar that is still open is worked out again on every chart bar, and
each time the variable starts from what the bar before left.
"""

from __future__ import annotations

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.errors import CompileError
from tests._compile import with_unfinished_requested_bars
from tests.test_requested_function_lengths import _hours
from tests.test_requested_loop_state import _request_run

# How many hours have reached the arm, this one included. An hour that leaves it
# out gives the second argument.
COUNTS = """counts(bool reached, float otherwise) =>
    float s = otherwise
    if reached
        var float n = 0.0
        n += 1.0
        s := n
    s
"""

# The hours close at 7, 3, 9, 4 and 10: the hours 0, 2 and 4 are above 5, and
# hour 3 is above 3.5 as well. For each function its lines and its value on the
# hours 0 to 4.
ROWS = {
    "a_count": ("""
    counts(close > 5.0, -1.0)""", (1, -1, 2, -1, 3)),
    # Hour 1 is the first one that reaches the line. It closes at 3.
    "the_first_value": ("""
    float s = -1.0
    if time >= 3600000
        var float first = close
        s := first
    s""", (-1, 3, 3, 3, 3)),
    # The count, and what it was one hour and two hours before: 1, na and na;
    # 2, 1 and 1; 3, 2 and 2.
    "its_past": ("""
    float s = -1.0
    if close > 5.0
        var float n = 0.0
        n += 1.0
        s := n * 100.0 + nz(n[1]) * 10.0 + nz(n[2])
    s""", (100, -1, 211, -1, 322)),
    # 10, 11 and 12 in the arm. The one outside stays 3.
    "beside_one_of_the_same_name": ("""
    float s = 0.0
    var float n = 3.0
    if close > 5.0
        var float n = 9.0
        n += 1.0
        s := n
    s * 100.0 + n""", (1003, 3, 1103, 3, 1203)),
    # Each arm counts its own hours, from 0 and from 10.
    "one_in_each_arm": ("""
    float s = 0.0
    if close > 5.0
        var int a = 0
        a += 1
        s := a
    else
        var int a = 10
        a += 1
        s := a
    s""", (1, 11, 2, 12, 3)),
    # The hours above 3.5 are 0, 2, 3 and 4.
    "an_arm_in_an_arm": ("""
    float s = -1.0
    if close > 3.5
        var float outer = 0.0
        outer += 1.0
        if close > 5.0
            var float inner = 0.0
            inner += 1.0
            s := outer * 10.0 + inner
    s""", (11, -1, 22, -1, 43)),
    # Each written call counts for itself: 1 to 3, and 1 to 4 times 100.
    "two_calls": ("""
    counts(close > 5.0, 0.0) + 100.0 * counts(close > 3.5, 0.0)""", (101, 0, 202, 300, 403)),
    # Hour 1 leaves out the call, and hour 3 the arm.
    "a_call_behind_a_condition": ("""
    close > 3.5 ? counts(close > 5.0, 0.0) : -1.0""", (1, -1, 2, 0, 3)),
    "a_whole_number_from_na": ("""
    float s = -1.0
    if close > 5.0
        var int n = na
        n := nz(n) + 1
        s := n
    s""", (1, -1, 2, -1, 3)),
    "a_string": ("""
    float s = -1.0
    if close > 5.0
        var string t = ""
        t := t + "x"
        s := str.length(t)
    s""", (1, -1, 2, -1, 3)),
    # False when the arm is reached for the first time.
    "a_bool": ("""
    float s = -1.0
    if close > 5.0
        var bool seen = false
        s := seen ? 1.0 : 0.0
        seen := true
    s""", (0, -1, 1, -1, 1)),
    "in_the_last_statement": ("""
    if close > 5.0
        var float n = 0.0
        n += 1.0
        n
    else
        -1.0""", (1, -1, 2, -1, 3)),
}

# The same functions on the four quarters of each hour, which close at
# (3, 9, 5, 7), (8, 4, 2, 3), (5, 8, 10, 9), (11, 5, 6, 4) and (5, 8, 11, 10).
# Hour 1 and hour 3 are above 5 only while they are open: they count nothing.
QUARTERS = {
    "a_count": (
        (-1, 1, -1, 1), (2, -1, -1, -1), (-1, 2, 2, 2), (3, -1, 3, -1), (-1, 3, 3, 3)),
    # Hour 1 takes the close it has at that time, and keeps the last one.
    "the_first_value": (
        (-1, -1, -1, -1), (8, 4, 2, 3), (3, 3, 3, 3), (3, 3, 3, 3), (3, 3, 3, 3)),
    "its_past": (
        (-1, 100, -1, 100), (210, -1, -1, -1), (-1, 211, 211, 211), (321, -1, 321, -1),
        (-1, 322, 322, 322)),
    # Hour 0 ends in the first arm, so hour 1 is the first one of the other.
    "one_in_each_arm": (
        (11, 1, 11, 1), (2, 11, 11, 11), (12, 2, 2, 2), (3, 12, 3, 12), (13, 3, 3, 3)),
}

# For each expression the lines ahead of the request. All of them count the
# hours that close at 5 or above.
ON_OPEN_HOURS = {
    "a_block_of_the_script": ("""chosen = if close >= 5.0
    var float n = 0.0
    n += 1.0
    n
else
    -1.0
""", "chosen"),
    "a_switch": ("""chosen() =>
    switch
        close >= 5.0 =>
            var float n = 0.0
            n += 1.0
            n
        => -1.0
""", "chosen()"),
    "a_function_behind_a_variable": (
        COUNTS + "count = counts(close >= 5.0, -1.0)\n", "count"),
    "a_method": ("""method counted(float v) =>
    float s = -1.0
    if v >= 5.0
        var float n = 0.0
        n += 1.0
        s := n
    s
""", "close.counted()"),
}


def _quarters(script: str, payload: str, label: str) -> list[float]:
    """The value of ``payload`` on the four chart bars of each hour."""
    source = with_unfinished_requested_bars(
        '//@version=6\nstrategy("A variable kept in an arm")\n' + script
        + f'row = request.security(syminfo.tickerid, "60", {payload}, '
        "lookahead = barmerge.lookahead_on)\nplot(row)\n")
    return [float(line.split()[-1])
            for line in _request_run(source, "open", label).splitlines()]


@pytest.mark.parametrize("name", list(ROWS))
def test_a_bar_that_leaves_the_arm_out_carries_the_variable_on(name):
    lines, expected = ROWS[name]
    assert _hours(COUNTS + f"f() =>{lines}\n", "f()", f"kept in an arm: {name}") == list(expected)


@pytest.mark.parametrize("name", list(QUARTERS))
def test_an_open_hour_starts_from_what_the_hour_before_left(name):
    lines, _expected = ROWS[name]
    assert _quarters(COUNTS + f"f() =>{lines}\n", "f()", f"an open hour: {name}") == [
        value for hour in QUARTERS[name] for value in hour]


@pytest.mark.parametrize("name", list(ON_OPEN_HOURS))
def test_an_open_hour_adds_nothing_when_it_ends_without_the_arm(name):
    # Hour 1 is at 8 first and closes at 3, hour 3 closes at 4.
    script, payload = ON_OPEN_HOURS[name]
    assert _quarters(script, payload, f"an open hour: {name}") == [
        -1, 1, 1, 1,
        2, -1, -1, -1,
        2, 2, 2, 2,
        3, 3, 3, -1,
        3, 3, 3, 3,
    ]


def test_such_a_function_is_not_left_on_the_charts_bar():
    # ``barstate.isfirst`` is a fact of the chart. Beside it under a built-in
    # call the function would run there, where nothing puts the count back.
    with pytest.raises(CompileError, match="on the chart's bar"):
        transpile(
            '//@version=6\nstrategy("A variable kept in an arm")\n' + COUNTS
            + 'row = request.security(syminfo.tickerid, "60", '
            "nz(counts(true, 0.0), barstate.isfirst ? 1.0 : 0.0))\nplot(row)\n")
