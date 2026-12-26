"""``math.sum`` moves with the bars, whatever it adds up.

``math.sum(1.0, 4)`` is missing on the first three bars and 4 from then on. So a
request that takes its timeframe from a sum asks anew on every bar, and a length
made from a sum changes with the bars of its request, as with any indicator. A
call that is copied to another place has none of the values that the sum keeps:
the converter must not take the sum of constants or inputs for a fixed number,
nor a sum in the arm of a requested choice for one that any copy can work out.
"""

from __future__ import annotations

import math

import pytest

from pineforge_codegen import transpile
from tests import _series_sma_oracle as oracle
from tests._compile import run_emitted_tu

HEADER = """//@version=6
strategy("A rolling sum is not fixed")
one = input.float(1.0, "One")
mean(float src, int length) => ta.sma(src, length)
"""

# Three hours of 15-minute bars that close at 10, 20, 30 and so on to 120. Each
# bar reads the close of the last requested bar that is finished:
#   30 minutes: na 20 20 40 40 60 60 80 80 100 100 120
#   60 minutes: na na na 40 40 40 40 80 80  80  80 120
CLOSES = tuple(range(10, 130, 10))
NA = math.nan

# The sum of four ones is missing on bars 0 to 2: they ask for 60 minutes, and
# every later one for 30.
FROM_THE_FOURTH_BAR = (NA, NA, NA, 40, 40, 60, 60, 80, 80, 100, 100, 120)
# On bars of 30 minutes the length is 1 on the first one and 2 on every other:
# 20, then (20 + 40) / 2, (40 + 60) / 2 and so on.
MEANS = (NA, 20, 20, 30, 30, 50, 50, 70, 70, 90, 90, 110)
# The last two of 40, 80, 120, 160, 200 and 240, added up.
SUMS_OF_TWO = (NA, NA, NA, 120, 120, 200, 200, 280, 280, 360, 360, 440)

PLACES = {
    "a timeframe from the sum of a constant": ("""
frame = math.sum(1.0, 4) > 3 ? "30" : "60"
asked = request.security(syminfo.tickerid, frame, close)
""", FROM_THE_FOURTH_BAR),
    "a timeframe from the sum of an input": ("""
asked = request.security(syminfo.tickerid, math.sum(one, 4) > 3 ? "30" : "60", close)
""", FROM_THE_FOURTH_BAR),
    "a timeframe from a sum with a name": ("""
total = math.sum(one, 4)
frame = total > 3 ? "30" : "60"
asked = request.security(syminfo.tickerid, frame, close)
""", FROM_THE_FOURTH_BAR),
    "a length that a requested function is given": ("""
asked = request.security(syminfo.tickerid, "30", mean(close, math.sum(1.0, 2) > 1 ? 2 : 1))
""", MEANS),
    "a length with a name": ("""
length = math.sum(one, 2) > 1 ? 2 : 1
asked = request.security(syminfo.tickerid, "30", mean(close, length))
""", MEANS),
    "an arm of several lines": ("""
picked = switch
    close > 0.0 =>
        float twice = close * 2.0
        math.sum(twice, 2)
    => close
asked = request.security(syminfo.tickerid, "30", picked)
""", SUMS_OF_TWO),
}


@pytest.mark.parametrize("place", list(PLACES))
def test_a_sum_is_worked_out_on_every_bar(place):
    script, expected = PLACES[place]
    rows = oracle.per_bar_rows(
        run_emitted_tu(
            transpile(HEADER + script + "if asked > close\n"
                      '    strategy.entry("Long", strategy.long)\n'),
            oracle.per_bar_driver(("asked",), closes=CLOSES, minutes=15),
            opt="-O0", label=place),
        1, len(CLOSES))
    got = oracle.column(rows, 0)
    assert [None if math.isnan(value) else value for value in got] == [
        None if math.isnan(value) else value for value in expected]
