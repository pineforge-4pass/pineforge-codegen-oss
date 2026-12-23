"""``timeframe.change`` compares a bar with the one that the same place saw last.

Each place of ``timeframe.change(tf)`` keeps the time of the bar it saw last. It
is true exactly when this bar is in another period than that one. The very first
call answers false, on whatever bar it is. A function called from several places
keeps one time for each. In a request the bars are the requested ones.
"""

from __future__ import annotations

import math
import re

from pineforge_codegen import transpile
from tests import _series_sma_oracle as oracle
from tests._compile import run_emitted_tu
from tests._order_comments import differing_comments, order_comments

HEADER = '//@version=6\nstrategy("The bar a place saw last")\n'
NA = math.nan
# The class member of one place: the bar it saw before, and the one it sees now.
MEMBER = re.compile(r"^    std::pair<int64_t, int64_t> (\w+)\{", re.M)

# Six-hour bars from midnight, four to a day: bars 4 and 8 open a new day.
PLACES = HEADER + """new_day() => timeframe.change("D")
float noon = na
float evening = na
if bar_index % 4 == 2
    noon := new_day() ? 1.0 : 0.0
if bar_index % 4 == 3
    evening := new_day() ? 1.0 : 0.0
bool free = bar_index < 2 or bar_index > 5
float behind_and = free and timeframe.change("D") ? 1.0 : 0.0
float passes = 0.0
for i = 1 to 2
    if timeframe.change("D")
        passes += 1
"""
ANSWERS = {
    # Each call runs once a day, so after its first bar it always sees another
    # day. It does not see the bar of the function's other call.
    "noon": (NA, NA, 0, NA, NA, NA, 1, NA, NA, NA, 1, NA),
    "evening": (NA, NA, NA, 0, NA, NA, NA, 1, NA, NA, NA, 1),
    # Bars 2 to 5 skip the call: bar 6 compares with bar 1, the day before.
    "behind_and": (0, 0, 0, 0, 0, 0, 1, 0, 1, 0, 0, 0),
    # Both passes of a bar compare with the bar before.
    "passes": (0, 0, 0, 0, 2, 0, 0, 0, 2, 0, 0, 0),
}


def test_the_recorded_answers_of_eighteen_places():
    """Days, hours and weeks, asked on every bar or behind a condition."""
    # 15-minute bars from 2025-10-01 00:00 UTC. Bars 1400 to 1417 each fill one
    # order, and its comment holds one place's answers on the 1400 bars before.
    played = order_comments("period-change", bars=1418, start_ms=1759276800000, minutes=15)
    assert differing_comments("period-change", played) == []


def test_the_answers_after_skipped_bars():
    output = run_emitted_tu(
        transpile(PLACES),
        oracle.per_bar_driver(tuple(ANSWERS), closes=tuple(range(10, 22)), minutes=360),
        opt="-O0", label="answers after skipped bars")
    rows = oracle.per_bar_rows(output, len(ANSWERS), bars=12)
    for index, (name, expected) in enumerate(ANSWERS.items()):
        actual = oracle.column(rows, index)
        assert [None if math.isnan(value) else value for value in actual] == [
            None if math.isnan(value) else value for value in expected], name


def test_every_place_has_a_member_of_its_own():
    cpp = transpile(PLACES)
    asked = re.findall(
        r"tf_change\(_pf_period_from\((\w+), current_bar_\.timestamp\), "
        r"current_bar_\.timestamp, ", cpp)
    declared = MEMBER.findall(cpp)
    # Two calls of the function, the one behind `and` and the one in the loop.
    assert len(declared) == 4
    assert set(asked) == set(declared)
    assert cpp.count("tf_change(") == len(asked)


def test_a_request_compares_the_bars_it_asked_for():
    cpp = transpile(HEADER + """\
skips = request.security(syminfo.tickerid, "60", close > open and timeframe.change("D"))
always = request.security(syminfo.tickerid, "60", timeframe.change("D") and close > open)
if skips or always
    strategy.entry("L", strategy.long)
""")
    compared_with = set(re.findall(r"tf_change\((.+?), bar\.timestamp, ", cpp))
    member, = MEMBER.findall(cpp)
    # The second call runs on every requested bar, so it saw the one before.
    assert compared_with == {
        f"_pf_period_from({member}, bar.timestamp)",
        'pine_time_offset(bar.timestamp, 1, "", "", "", 0, false)',
    }
