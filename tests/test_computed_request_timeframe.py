"""A request takes the timeframe that its script holds at the request's line.

A timeframe that stays the same on all bars is worked out before the first one,
however the script makes it. Recorded on TradingView: a variable that a function
gives, one written after another request, one written in a ``switch``, one chosen
by a colour. That a function reads the inputs as they are set follows from the
language. A timeframe that the clock of the bar picks goes with the bars, as it
does for the same choice written with ``? :``.
"""

from __future__ import annotations

import math

import pytest

from pineforge_codegen import transpile_full
from tests import _series_sma_oracle as oracle
from tests._compile import run_emitted_tu

HEADER = '//@version=6\nstrategy("A computed timeframe")\n'
NA = math.nan

# Three hours of 15-minute bars that close at 10, 20, 30 and so on to 120: the
# close of the last finished half hour and of the last finished hour.
CLOSES = tuple(range(10, 130, 10))
HALF = (NA, 20, 20, 40, 40, 60, 60, 80, 80, 100, 100, 120)
HOUR = (NA, NA, NA, 40, 40, 40, 40, 80, 80, 80, 80, 120)

STAYS = HEADER + """mode = input.string("Hour", "Mode", options = ["Hour", "Half"])
flag = input.bool(true, "Flag")
twice(int minutes) => str.tostring(minutes * 2)
pick() => mode == "Hour" ? "60" : "30"
fetch(string period) => request.security(syminfo.tickerid, period, close)
string given = "15"
given := twice(30)
string asked = "15"
asked := pick()
string switched = "15"
switch flag
    true => switched := "60"
    => switched := "30"
string other = "15"
switch mode
    "Half" => other := "60"
    => other := "30"
string chosen = "15"
chosen := switch mode
    "Hour" => "60"
    => "30"
color tint = color.red
tint := color.green
string painted = "15"
painted := tint == color.green ? "60" : "30"
string later = "15"
got_first = request.security(syminfo.tickerid, "30", close)
got_helper = fetch("30")
later := "60"
got_later = request.security(syminfo.tickerid, later, close)
got_later_helper = fetch(later)
got_given = request.security(syminfo.tickerid, given, close)
got_asked = request.security(syminfo.tickerid, asked, close)
got_direct = request.security(syminfo.tickerid, pick(), close)
got_switched = request.security(syminfo.tickerid, switched, close)
got_other = request.security(syminfo.tickerid, other, close)
got_chosen = request.security(syminfo.tickerid, chosen, close)
got_painted = request.security(syminfo.tickerid, painted, close)
"""


def _assert_rows(source, expected, *, inputs=(), minutes=15):
    result = transpile_full(source)
    # Nothing is left with the value it has before the first bar.
    assert not [d.message for d in result["diagnostics"] if "timeframe reads" in d.message]
    names = tuple(expected)
    rows = oracle.per_bar_rows(
        run_emitted_tu(
            result["cpp"],
            oracle.per_bar_driver(names, inputs, CLOSES, minutes=minutes),
            opt="-O0", label="computed timeframe"),
        len(names), len(CLOSES))
    for index, name in enumerate(names):
        got = oracle.column(rows, index)
        assert [value if value == value else None for value in got] == [
            value if value == value else None for value in expected[name]], (name, got)


@pytest.mark.parametrize("inputs, picked, unpicked", (
    ((), HOUR, HALF),
    ((("Mode", "Half"), ("Flag", "false")), HALF, HOUR),
))
def test_a_timeframe_that_stays_is_worked_out_before_the_first_bar(inputs, picked, unpicked):
    _assert_rows(STAYS, {
        "got_first": HALF, "got_helper": HALF,
        "got_later": HOUR, "got_later_helper": HOUR,
        "got_given": HOUR, "got_painted": HOUR,
        "got_asked": picked, "got_direct": picked,
        "got_switched": picked, "got_chosen": picked,
        "got_other": unpicked,
    }, inputs=inputs)


def test_the_clock_of_the_bar_picks_the_timeframe():
    # The first and the third hour ask for 60 minutes, the second one for 30.
    expected = HOUR[:4] + HALF[4:8] + HOUR[8:]
    _assert_rows(HEADER + """opened = str.tostring(time("60") % 7200000 == 0 ? 60 : 30)
closing() => str.tostring(time_close("60") % 7200000 == 0 ? 30 : 60)
got_opened = request.security(syminfo.tickerid, opened, close)
got_closing = request.security(syminfo.tickerid, closing(), close)
""", {"got_opened": expected, "got_closing": expected})


def test_a_new_day_picks_the_timeframe():
    # Two days of 4-hour bars. The first bar of the second day asks for 8 hours
    # and reads the open of the two bars before it, 40; every other bar asks for
    # the day and reads the open of the last finished one.
    _assert_rows(HEADER + """got = request.security(
     syminfo.tickerid, str.tostring(timeframe.change("D") ? 480 : 1440), open)
""", {"got": (NA, NA, NA, NA, NA, 9, 40, 9, 9, 9, 9, 60)}, minutes=240)
