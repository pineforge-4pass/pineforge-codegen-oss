"""A request takes the timeframe that its script holds at the request's line.

A timeframe can be worked out before the first bar or read where the request
runs. A function, a switch or a colour test can give it a fixed value. A loop
or a write between requests can make the value depend on where it is read.
A timeframe chosen by the clock follows the bars.
"""

from __future__ import annotations

import math

import pytest

from pineforge_codegen import transpile_full
from pineforge_codegen.errors import CompileError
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


def test_each_request_reads_the_timeframe_at_its_own_line():
    # Each loop finishes on 60, as does the second slot of the pair. The first
    # read of shared is still on the chart's 15 minutes. A copy made before
    # the write keeps that value even when its request comes later.
    _assert_rows(HEADER + """fetch(string period) => request.security(syminfo.tickerid, period, close)
periods() => ["15", "60"]
string counted = "15"
for i = 1 to 2
    counted := str.tostring(i * 30)
string repeated = "15"
while repeated == "15"
    repeated := "60"
string listed = "15"
for period in array.from("30", "60")
    listed := period
[shorter, longer] = periods()
string shared = "15"
before = request.security(syminfo.tickerid, shared, close)
saved = shared
shared := "60"
after = request.security(syminfo.tickerid, shared, close)
snapshot = request.security(syminfo.tickerid, saved, close)
by_count = request.security(syminfo.tickerid, counted, close)
by_condition = request.security(syminfo.tickerid, repeated, close)
by_list = request.security(syminfo.tickerid, listed, close)
by_pair = request.security(syminfo.tickerid, longer, close)
by_argument = fetch(repeated)
""", {
        "before": CLOSES, "after": HOUR, "snapshot": CLOSES,
        "by_count": HOUR, "by_condition": HOUR, "by_list": HOUR,
        "by_pair": HOUR, "by_argument": HOUR,
    })


def test_a_block_asks_for_the_timeframe_that_it_gives_its_own_name():
    # Recorded on TradingView for by_text and by_choice, on a chart of 15 minutes:
    # the hour. The script's variables of these names hold 15 and 30 minutes.
    # Two blocks declare a variable wanted, and the script has none.
    _assert_rows(HEADER + """frame = timeframe.period
choice = input.bool(true, "Choice") ? "30" : "15"
given = "30"
float by_text = na
float by_choice = na
float by_name = na
float by_first = na
float by_second = na
if bar_index >= 0
    string frame = "60"
    string choice = "60"
    string given = "60"
    by_text := request.security(syminfo.tickerid, frame + "", close)
    by_choice := request.security(syminfo.tickerid, choice + "", close)
    by_name := request.security(syminfo.tickerid, given, close)
if bar_index >= 0
    string wanted = "60"
    by_first := request.security(syminfo.tickerid, wanted, close)
if bar_index >= 0
    string wanted = "30"
    by_second := request.security(syminfo.tickerid, wanted, close)
""", {"by_text": HOUR, "by_choice": HOUR, "by_name": HOUR, "by_first": HOUR, "by_second": HALF})


def test_a_block_can_work_the_timeframe_of_its_own_name_out():
    # A write, a tuple and a choice give the hour where the block runs. The
    # script's variables ask for 15 minutes, and its hourly is false.
    _assert_rows(HEADER + """periods() => ["60", "30"]
written = "15"
longer = "15"
hourly = false
float by_write = na
float by_pair = na
float by_choice = na
if bar_index >= 0
    string written = "15"
    written := "60"
    [longer, shorter] = periods()
    hourly = timeframe.isintraday
    string chosen = if hourly
        "60"
    else
        "30"
    by_write := request.security(syminfo.tickerid, written + "", close)
    by_pair := request.security(syminfo.tickerid, longer + "", close)
    by_choice := request.security(syminfo.tickerid, chosen + "", close)
""", {"by_write": HOUR, "by_pair": HOUR, "by_choice": HOUR})


def test_without_dynamic_requests_only_the_line_knows_what_a_block_writes():
    # The request is set up before the first bar. The 15 minutes of the script's
    # variable are no answer: it is another one of the same name.
    with pytest.raises(CompileError, match="timeframe 'asked' cannot be resolved before the first"):
        transpile_full(HEADER.replace('")', '", dynamic_requests = false)') + """asked = "15"
float got = na
if bar_index >= 0
    string asked = "30"
    asked := "60"
    got := request.security(syminfo.tickerid, asked + "", close)
""")


def test_each_turn_of_a_loop_asks_for_its_own_timeframe():
    # The last finished half hour and the last finished hour, added up.
    both = (NA, NA, NA, 80, 80, 100, 100, 160, 160, 180, 180, 240)
    _assert_rows(HEADER + """fetch(string period) =>
    string asked = period
    request.security(syminfo.tickerid, asked, close)
float by_counter = 0.0
for turn = 1 to 2
    string chosen = turn == 1 ? "30" : "60"
    by_counter += fetch(chosen)
float by_element = 0.0
for period in array.from("30", "60")
    by_element += fetch(period)
float in_the_loop = 0.0
for period in array.from("30", "60")
    in_the_loop += request.security(syminfo.tickerid, period, close)
""", {"by_counter": both, "by_element": both, "in_the_loop": both})


def test_a_number_from_a_loop_is_no_timeframe():
    with pytest.raises(CompileError) as caught:
        transpile_full(HEADER + """fetch(period) =>
    string asked = period
    request.security(syminfo.tickerid, asked, close)
float total = 0.0
for turn = 1 to 2
    total += fetch(turn)
""")
    assert [found.code for found in caught.value.diagnostics] == ["PF-E3063"]


def test_loop_timeframes_pick_the_finished_intrabars_in_each_hour():
    result = transpile_full(HEADER + """string counted = "15"
for i = 1 to 2
    counted := str.tostring(i * 15)
string repeated = "15"
while repeated == "15"
    repeated := "30"
string listed = "15"
for period in array.from("15", "30")
    listed := period
by_count = request.security_lower_tf(syminfo.tickerid, counted, close)
by_condition = request.security_lower_tf(syminfo.tickerid, repeated, close)
by_list = request.security_lower_tf(syminfo.tickerid, listed, close)
""")
    assert not [d.message for d in result["diagnostics"] if "timeframe reads" in d.message]
    driver = r"""
#include <iostream>
int main() {
    pf_bar_t quarters[12];
    Bar hours[3];
    for (int i = 0; i < 12; ++i) {
        const double price = 10.0 * (i + 1);
        quarters[i] = {price, price, price, price, 1, 1704067200000LL + i * 900000LL};
        if (i % 4 == 3)
            hours[i / 4] = {price - 30, price, price - 30, price, 4,
                            1704067200000LL + (i - 3) * 900000LL};
    }
    for (int n = 1; n <= 3; ++n) {
        GeneratedStrategy strategy;
        int status = strategy_set_aux_security_feed(&strategy, quarters, 4 * n, "15");
        if (status != 0) {
            std::cerr << "NOT COMPARED: expected feed status 0, got " << status;
            return 1;
        }
        strategy.run(hours, n, "60", "60");
        if (!strategy.last_error().empty()) {
            std::cerr << "NOT COMPARED: expected a completed hour, got " << strategy.last_error();
            return 2;
        }
        for (const auto* parts : {&strategy.by_count, &strategy.by_condition, &strategy.by_list}) {
            for (double value : *parts) std::cout << value << ' ';
            std::cout << '\n';
        }
    }
}
"""
    output = run_emitted_tu(result["cpp"], driver, opt="-O0", label="intrabar timeframes")
    # All three loops end on 30 minutes. Each hour has two completed half
    # hours, ending on the second and fourth of its four quarters.
    assert [list(map(float, row.split())) for row in output.splitlines()] == [
        pair for pair in ([20, 40], [60, 80], [100, 120]) for _ in range(3)]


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


# Twelve four-hour bars starting at midnight. Every sixth bar completes a
# day, so the first daily close is 60 and the second is 120. Eight hours
# takes two bars, the same grouping as HALF on the 15-minute chart.
DAY = (NA, NA, NA, NA, NA, 60, 60, 60, 60, 60, 60, 120)


def test_a_function_joins_the_requested_timeframe():
    _assert_rows(HEADER + """hours(int count) =>
    string text = str.tostring(count * 60)
    if count == 24
        text := "D"
    text
daily(int count) =>
    string unit = "1"
    unit += "D"
    request.security(syminfo.tickerid, unit, close)
c = daily(1)
""", {"c": DAY}, minutes=240)
    _assert_rows(HEADER + 'c = request.security(syminfo.tickerid, "1D", close)\n',
                 {"c": DAY}, minutes=240)


@pytest.mark.parametrize("inputs, period, expected", [
    ((), "D", DAY),
    ((("Hours", "8"),), "480", HALF),
])
def test_a_local_timeframe_takes_the_branch_for_the_given_input(inputs, period, expected):
    # 8 * 60 minutes makes an eight-hour bar. 24 selects the daily spelling.
    # The earlier copy keeps the text it read, even after another assignment.
    source = HEADER + """number = input.int(24, "Hours")
const string suffix = "D"
fetch(string tf) => request.security(syminfo.tickerid, tf, close)
hours(int count) =>
    string part = ""
    part += str.tostring(count * 60)
    string unit = part
    if count == 24
        unit := suffix
    string saved = unit
    unit := "240"
    fetch(saved)
selected = hours(number)
"""
    _assert_rows(source, {"selected": expected}, inputs=inputs, minutes=240)
    _assert_rows(HEADER + f'selected = request.security(syminfo.tickerid, "{period}", close)\n',
                 {"selected": expected}, minutes=240)


def test_local_writes_use_the_value_at_each_read_and_each_call():
    # The true arm builds 1D, the false arm builds 480. Each reads its
    # previous text, including a second write in the same arm.
    source = HEADER + """choose(bool daily) =>
    string unit = ""
    if daily
        unit := "1"
        unit += "D"
    else
        unit := "48"
        unit := unit + "0"
    request.security(syminfo.tickerid, unit, close)
dayValue = choose(true)
shortValue = choose(false)
"""
    expected = {"dayValue": DAY, "shortValue": HALF}
    _assert_rows(source, expected, minutes=240)
    _assert_rows(HEADER + """dayValue = request.security(syminfo.tickerid, "1D", close)
shortValue = request.security(syminfo.tickerid, "480", close)
""", expected, minutes=240)


def test_a_second_call_reads_the_text_after_the_append():
    # "48" joined with "0" gives eight hours. The first call sees the
    # preceding daily value, even though it reads the very same name.
    source = HEADER + """fetch(string tf) => request.security(syminfo.tickerid, tf, close)
both() =>
    string unit = "D"
    first = fetch(unit)
    unit := "48"
    unit += "0"
    first + fetch(unit)
total = both()
"""
    expected = {"total": tuple(day + short for day, short in zip(DAY, HALF))}
    _assert_rows(source, expected, minutes=240)
    _assert_rows(HEADER + """a = request.security(syminfo.tickerid, "D", close)
b = request.security(syminfo.tickerid, "480", close)
total = a + b
""", expected, minutes=240)
