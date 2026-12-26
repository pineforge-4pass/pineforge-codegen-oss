"""A request reads its timeframe on every bar, also one that an indicator picks.

The timeframe of a request is written out before the script's own lines are, so
what that takes has to be known from the start. And an indicator moves with the
bars even when it names no price, as ``ta.atr(14)``: the request then goes from
one timeframe to the other, as it does for the same choice written with ``? :``.
Recorded on TradingView for both, a timeframe in a variable and one that a
function gives.
"""

from __future__ import annotations

import math

from pineforge_codegen import transpile
from tests import _series_sma_oracle as oracle
from tests._compile import compile_cpp, run_emitted_tu
from tests._numeric_expected import integer_store

HEADER = '//@version=6\nstrategy("A timeframe from an indicator")\n'

# ``ta.cum(1.0)`` is the number of the bar, 1 for the first. ``ta.atr(1)`` is the
# range of the bar, 1 on the first and 10 on every other one.
PICKS = "ta.atr(1) > (ta.cum(1.0) % 2 == 0 ? -1.0 : 1000.0)"

INDICATOR = HEADER + f"""frame() => str.tostring({PICKS} ? 60 : 30)
picked = {PICKS}
chosen = str.tostring(30 + 30 * (picked ? 1 : 0))
got_variable = request.security(syminfo.tickerid, chosen, close)
got_function = request.security(syminfo.tickerid, frame(), close)
[got_open, got_pair] = request.security(syminfo.tickerid, chosen, [open, close])
"""

# Three hours of 15-minute bars that close at 10, 20, 30 and so on to 120. The
# even ones, counted from 1, ask for 60 minutes and the odd ones for 30. Each
# reads the close of the last bar of that length that is finished:
#   30 minutes: na 20 20 40 40 60 60 80 80 100 100 120
#   60 minutes: na na na 40 40 40 40 80 80  80  80 120
CLOSES = tuple(range(10, 130, 10))
NA = math.nan
EXPECTED = (NA, NA, 20, 40, 40, 40, 60, 80, 80, 80, 100, 120)


def test_an_indicator_picks_the_timeframe_on_every_bar():
    names = ("got_variable", "got_function", "got_pair")
    rows = oracle.per_bar_rows(
        run_emitted_tu(
            transpile(INDICATOR),
            oracle.per_bar_driver(names, closes=CLOSES, minutes=15),
            opt="-O0", label="timeframe from an indicator"),
        len(names), len(CLOSES))
    for index, name in enumerate(names):
        got = oracle.column(rows, index)
        assert [value if value == value else None for value in got] == [
            value if value == value else None for value in EXPECTED], (name, got)


def test_the_text_of_an_enum_names_the_timeframe():
    # The timeframe is the only place that asks for the text of a member.
    cpp = transpile(HEADER + """enum Frame
    half = "30"
    hour = "60"
Frame picked = Frame.half
if input.bool(false, "Hour")
    picked := Frame.hour
got = request.security(syminfo.tickerid, str.tostring(picked), close)
if got > close
    strategy.entry("L", strategy.long)
""")
    # expectation corrected: picked -> picked as a whole number, because the variable is
    # a double and the lookup takes an int (pine_policy_support.hpp).
    assert f"const int _pf_place = {integer_store('picked')};" in cpp
    assert "pine_enum_str_at(Frame_str_values, 2, _pf_place)" in cpp
    assert cpp.startswith("#include <pineforge/source/pine_policy_support.hpp>\n")
    compile_cpp(cpp, label="timeframe from the text of an enum")
