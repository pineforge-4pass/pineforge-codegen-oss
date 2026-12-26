"""Regression: ``int x = time(...) / time_close(...) / timestamp(...)`` must
not be stored in 32 bits. The Pine ``int`` type collapses to C++ 32-bit
``int`` by default, but ``pine_time`` returns ``na<int64_t>() == INT64_MIN``
outside the requested session, and that sentinel narrows to ``0`` when stored
in ``int`` — silently breaking ``is_na`` detection in strategy gates.

A time that can't be missing is an ``int64_t``. One that can is a ``double``,
like every number that can be missing (docs/reference/known-codegen-quirks.md,
9); it holds each time exactly.
"""

from __future__ import annotations

import pytest

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu


def test_time_in_a_session_is_a_double():
    src = """//@version=6
strategy("t")
int sessId = time(timeframe.period, "0930-1600", "America/New_York")
plot(na(sessId) ? na : 1.0)
"""
    cpp = transpile(src)
    # expectation corrected, here and in the next test: 64 bits -> a double, because the time is
    # missing outside the session.
    assert "double sessId = " in cpp
    # No bare ``Series<int>`` / ``int sessId`` slipping through (allow ``int64``).
    assert "Series<int> sessId" not in cpp
    assert "int sessId" not in cpp.replace("int64_t sessId", "")


def test_time_close_in_a_session_is_a_double():
    src = """//@version=6
strategy("t")
int tc = time_close(timeframe.period, "0930-1600", "America/New_York")
plot(na(tc) ? na : 1.0)
"""
    cpp = transpile(src)
    assert "double tc = " in cpp
    assert "Series<int> tc" not in cpp


def test_timestamp_int64_storage():
    src = """//@version=6
strategy("t")
int t0 = timestamp("2025-01-01")
plot(close + (t0 == 0 ? 0 : 1))
"""
    cpp = transpile(src)
    assert "int64_t" in cpp


def test_var_time_int64_storage():
    src = """//@version=6
strategy("t")
var int firstSess = time(timeframe.period, "0930-1600", "America/New_York")
plot(na(firstSess) ? na : 1.0)
"""
    cpp = transpile(src)
    # Outside the session the time is missing.
    assert "double firstSess" in cpp
    assert "Series<int> firstSess" not in cpp


@pytest.mark.parametrize("name", ["last_bar_time", "time_tradingday"])
def test_bare_time_int64_storage(name):
    cpp = transpile(f"""//@version=6
strategy("t")
var int kept = na
kept := {name}
plot(kept)
""")
    assert "double kept;" in cpp


# An order fills at the next bar's open: the first trade is open from bar 1 to
# bar 2, and the second one from bar 3.
_TRADES = """//@version=6
strategy("Time of a trade")
if bar_index == 0 or bar_index == 2
    strategy.entry("L", strategy.long)
if bar_index == 1
    strategy.close("L")
"""

_FOUR_BARS = r"""
#include <iomanip>
#include <iostream>
int main() {
    Bar bars[] = {
        Bar{100.0, 100.0, 100.0, 100.0, 1.0, 1700000000000LL},
        Bar{100.0, 100.0, 100.0, 100.0, 1.0, 1700000060000LL},
        Bar{100.0, 100.0, 100.0, 100.0, 1.0, 1700000120000LL},
        Bar{100.0, 100.0, 100.0, 100.0, 1.0, 1700000180000LL},
    };
    GeneratedStrategy strategy;
    strategy.run(bars, 4);
    if (!strategy.last_error().empty()) return 2;
    std::cout << std::fixed << std::setprecision(0) << strategy.seen << '\n';
    return 0;
}
"""


@pytest.mark.parametrize("body, storage, seen", [
    # A trade that isn't there has no number, so each place is a double.
    # On bar 2 the first trade is closed: it opened with bar 1.
    pytest.param("""opened = strategy.closedtrades.entry_time(0)
seen = opened[1]
""", "Series<double> opened;", "1700000060000", id="history"),
    # It closed with bar 2.
    pytest.param("""var int seen = na
if strategy.closedtrades > 0
    seen := strategy.closedtrades.exit_time(0)
""", "double seen;", "1700000120000", id="var"),
    pytest.param("""var times = array.new<int>()
if strategy.closedtrades > 0
    times.push(strategy.closedtrades.entry_time(0))
seen = times.size() > 0 ? times.first() : na
""", "std::vector<double> times;", "1700000060000", id="array"),
    pytest.param("""type Stamp
    int t = na
stamp = Stamp.new(strategy.closedtrades.exit_time(0))
closed = stamp.t
seen = closed[1]
""", "Series<double> closed;", "1700000120000", id="field"),
    # The trade that is open on bar 3 opened with it.
    pytest.param("""opened() =>
    int at = strategy.opentrades.entry_time(0)
    at
seen = opened()
""", "double at = ", "1700000180000", id="local"),
    # The script has an at too, so the function's history has its own name.
    pytest.param("""before() =>
    at = strategy.closedtrades.entry_time(0)
    at[1]
at = close
seen = before()
""", "Series<double> at__pfhist1;", "1700000060000", id="local-history"),
    # There is no tenth trade, so its age stays missing.
    pytest.param("""opened = strategy.closedtrades.entry_time(9)
seen = na(time - opened[1]) ? 1 : 0
""", "Series<double> opened;", "1", id="no-such-trade"),
    # The number of a bar is no time: the first trade opened on bar 1.
    pytest.param("""opened = strategy.closedtrades.entry_bar_index(0)
seen = opened[1]
""", "Series<double> opened;", "1", id="bar-index"),
])
def test_time_of_a_trade_int64_storage(body, storage, seen):
    cpp = transpile(_TRADES + body + "plot(seen)\n")
    assert storage in cpp
    assert run_emitted_tu(cpp, _FOUR_BARS, opt="-O0").strip() == seen


# Every whole number a trade gives, what a script counts it from, and how long
# ago it was on the last bar, bar 3, which opens at 1700000180000.
_READINGS = [
    ("closedtrades.entry_time", "time", "120000"),      # opened at 1700000060000
    ("closedtrades.exit_time", "time", "60000"),        # closed at 1700000120000
    ("opentrades.entry_time", "time", "0"),             # opens with bar 3
    ("closedtrades.entry_bar_index", "bar_index", "2"),  # opened on bar 1
    ("closedtrades.exit_bar_index", "bar_index", "1"),   # closed on bar 2
    ("opentrades.entry_bar_index", "bar_index", "0"),    # opens on bar 3
]


@pytest.mark.parametrize("member, now, age", _READINGS, ids=[row[0] for row in _READINGS])
def test_whole_number_of_a_missing_trade_is_na(member, now, age):
    # There is no tenth trade, so its reading is na: a sum with it is na, every
    # comparison with it or with the sum is false, and a function gets na.
    reading = f"strategy.{member}"
    cpp = transpile(_TRADES + f"""gone(float x) => na(x) ? 1 : 0
age = na({now} - {reading}(9)) ? {now} - {reading}(0) : -1
late = {now} - {reading}(9) > 0 or {now} - {reading}(9) <= 0 or {reading}(9) <= {now}
early = {now} - {reading}(0) >= 0 and {reading}(0) <= {now}
handed = gone({reading}(9)) - gone({reading}(0))
plot(age + handed + (late or early ? 1 : 0))
""")
    printed = " << ' ' << ".join(f"strategy.{name}" for name in ("age", "late", "early", "handed"))
    driver = _FOUR_BARS.replace("strategy.seen", printed)
    assert run_emitted_tu(cpp, driver, opt="-O0").strip() == f"{age} 0 1 1"


@pytest.mark.parametrize("body, seen", [
    # The first trade closed on bar 2: 2 * 3 + 2 / 2 + 2 % 2 = 7.
    pytest.param("""product = na(strategy.closedtrades.exit_bar_index(9) * 3)
quotient = na(strategy.closedtrades.exit_bar_index(9) / 2)
rest = na(strategy.closedtrades.exit_bar_index(9) % 2)
minus = na(-strategy.closedtrades.exit_bar_index(9) + 0.5)
seen = not (product and quotient and rest and minus) ? -1 : strategy.closedtrades.exit_bar_index(0) * 3 + strategy.closedtrades.exit_bar_index(0) / 2 + strategy.closedtrades.exit_bar_index(0) % 2
""", "7", id="operators"),
    # One trade is open on bar 3, so the second number is 1 - 2 = -1 as well.
    pytest.param("""first = na(time - strategy.closedtrades.entry_time(-1))
second = na(bar_index - strategy.opentrades.entry_bar_index(strategy.opentrades - 2))
seen = first and second ? 1 : 0
""", "1", id="number-below-zero"),
    # On bar 0 no trade has closed, so no number has one.
    pytest.param("""var seen = 0
if bar_index == 0 and na(time - strategy.closedtrades.entry_time(int(na)))
    seen := 1
""", "1", id="number-missing"),
    pytest.param("""seen = na(bar_index > 0 ? strategy.closedtrades.entry_time(9) : 0.5) ? 1 : 0
""", "1", id="conditional"),
    pytest.param("""int last = if bar_index > 0
    strategy.closedtrades.entry_bar_index(9)
else
    na
seen = na(last) ? 1 : 0
""", "1", id="selected-by-if"),
    # math.max gives na when one of its values is na; the first trade closed on bar 2.
    pytest.param("""seen = na(math.max(strategy.closedtrades.entry_time(9), 0)) ? math.max(strategy.closedtrades.exit_bar_index(0), 0) : -1
""", "2", id="math-max"),
    pytest.param("""opened = strategy.closedtrades.entry_time(9)
seen = na(opened) and na(time - opened) ? 1 : 0
""", "1", id="variable"),
    pytest.param("""seen = na((time - strategy.closedtrades.entry_time(9))[1]) ? 1 : 0
""", "1", id="history-of-a-sum"),
    # expectation corrected: na -> the close of the bar itself, because TradingView
    # reads it at an offset that is na (recorded).
    pytest.param("""seen = close[bar_index - strategy.opentrades.entry_bar_index(9)] == close ? 1 : 0
""", "1", id="offset"),
    # A loop with a bound that is na doesn't run. The last one runs for 1, 2 and 3.
    pytest.param("""int seen = 0
for i = 0 to bar_index - strategy.opentrades.entry_bar_index(9)
    seen += 100
for i = strategy.opentrades.entry_bar_index(9) to 2
    seen += 10
for i = strategy.closedtrades.entry_bar_index(0) to bar_index
    seen += 1
""", "3", id="loop-bounds"),
    pytest.param("""method gone(float this) => na(this) ? 1 : 0
seen = strategy.closedtrades.entry_time(9).gone() - strategy.closedtrades.entry_time(0).gone()
""", "1", id="method"),
    # nz gives 7. The three others are na, and tostring spells that NaN.
    pytest.param("""int kept = nz(strategy.closedtrades.entry_time(9), na)
mark = line.new(strategy.closedtrades.entry_bar_index(9), close, bar_index, close)
spelled = str.tostring(strategy.closedtrades.entry_time(9))
seen = nz(strategy.closedtrades.entry_bar_index(9), 7) + (na(kept) and na(line.get_x1(mark)) and spelled == "NaN" ? 10 : 0)
""", "17", id="na-aware-functions"),
    # The other arm holds a decimal, so the variable does: 2.5 * 2 = 5.
    pytest.param("""half = if bar_index < 0
    strategy.closedtrades.entry_bar_index(0)
else
    2.5
seen = half * 2
""", "5", id="decimal-arm"),
    pytest.param("""type Stamp
    int t = na
stamp = Stamp.new(nz(strategy.closedtrades.entry_time(0)))
seen = stamp.t
""", "1700000060000", id="field"),
])
def test_missing_trade_where_its_number_is_used(body, seen):
    cpp = transpile(_TRADES + body + "plot(seen)\n")
    assert run_emitted_tu(cpp, _FOUR_BARS, opt="-O0").strip() == seen


# Bar 0 opens at 1700000000000 and every bar one minute later. Each script reads
# seen on bar 3, which opens at 1700000180000.
_HANDED_ON = """//@version=6
strategy("A time handed on")
"""


@pytest.mark.parametrize("body, storage, seen", [
    # A place that can hold no time at all is a double, any other has 64 bits.
    # The time of bar 1.
    pytest.param("""var int seen = na
seen := ta.valuewhen(bar_index == 1, time, 0)
""", "double seen;", "1700000060000", id="valuewhen"),
    pytest.param("""int opened = ta.valuewhen(bar_index == 1, time, 0)
seen = opened[1]
""", "Series<double> opened;", "1700000060000", id="history"),
    pytest.param("""seen = int(ta.valuewhen(condition = bar_index == 1, source = time, occurrence = 0))
""", "double seen", "1700000060000", id="cast"),
    pytest.param("""var int seen = na
seen := math.max(nz(ta.valuewhen(bar_index == 1, time, 0)), 0)
""", "double seen;", "1700000060000", id="nested"),
    pytest.param("""times = array.new<int>()
times.push(ta.valuewhen(bar_index == 1, time, 0))
seen = times.last()
""", "std::vector<double> times", "1700000060000", id="array"),
    # Bar 3 opens two minutes after bar 1.
    pytest.param("""age(int since) => time - since
seen = age(ta.valuewhen(bar_index == 1, time, 0))
""", "double since", "120000", id="parameter"),
    # The source goes from 0 to the time of bar 3.
    pytest.param("""var int seen = na
seen := ta.change(bar_index < 3 ? 0 : time)
""", "double seen;", "1700000180000", id="change"),
    # The time of bar 2.
    pytest.param("""before() => nz(time[1])
var int seen = na
seen := before()
""", "double seen;", "1700000120000", id="function"),
    pytest.param("""opened(bool skip) => skip ? na : time
var int seen = na
seen := opened(bar_index == 0)
""", "double seen;", "1700000180000", id="function-with-na"),
    # The line runs from the time of bar 0 for one minute, and so does the box.
    pytest.param("""var mark = line.new(time, close, time + 60000, close, xloc = xloc.bar_time)
ends(line drawn) =>
    int last = drawn.get_x2()
    last
seen = ends(mark)
""", "double last = ", "1700000060000", id="line"),
    pytest.param("""var zone = box.new(time, close, time + 60000, close, xloc = xloc.bar_time)
var int seen = na
seen := box.get_left(zone)
""", "double seen;", "1700000000000", id="box"),
    # The label stands at the time of bar 2.
    pytest.param("""var marks = array.new<label>()
if bar_index == 2
    marks.push(label.new(time, close, xloc = xloc.bar_time))
starts = array.new<int>()
for mark in marks
    starts.push(mark.get_x())
seen = starts.size() > 0 ? starts.last() : 0
""", "std::vector<double> starts", "1700000120000", id="label"),
    # The number of a bar is no time: the line ends at bar 0 + 3.
    pytest.param("""var mark = line.new(bar_index + 2, close, bar_index + 3, close)
var int seen = na
seen := line.get_x2(mark)
""", "double seen;", "3", id="line-by-bar-number"),
    pytest.param("""stamp(chart.point at) =>
    int when = at.time
    when
point = chart.point.from_time(time, close)
seen = stamp(point)
""", "double when = ", "1700000180000", id="chart-point"),
    pytest.param("""times = array.from(time)
copies = array.new<int>()
for opened in times
    copies.push(opened)
seen = copies.last()
""", "std::vector<int64_t> copies", "1700000180000", id="loop-over-times"),
    # The key is the time of bar 1.
    pytest.param("""var held = map.new<int, float>()
if bar_index == 1
    held.put(time, close)
var int seen = na
for [opened, price] in held
    seen := opened
""", "double seen;", "1700000060000", id="loop-over-keys"),
    # A field that is written, and read, through the variable of a loop.
    pytest.param("""type Zone
    int last = na
var zones = array.new<Zone>()
if bar_index == 0
    zones.push(Zone.new())
for zone in zones
    zone.last := time
lasts = array.new<int>()
for zone in zones
    lasts.push(zone.last)
seen = lasts.last()
""", "std::vector<double> lasts", "1700000180000", id="field-in-a-loop"),
    pytest.param("""type Zone
    int start
opened(array<Zone> zones) =>
    int start = zones.first().start
    start
var held = array.new<Zone>()
if bar_index == 1
    held.push(Zone.new(time))
seen = held.size() > 0 ? opened(held) : 0
""", "int64_t seen", "1700000060000", id="field-of-a-parameter"),
    # Nothing is found before bar 2, so on bar 1 the time and its history are na.
    # A variable without the word int holds a decimal, as before.
    pytest.param("""var seen = 0
if bar_index >= 0
    since = ta.valuewhen(bar_index == 2, time, 0)
    if bar_index == 1 and na(time - since) and na(since[1])
        seen := 1
""", "Series<double> since;", "1", id="decimal-in-a-block"),
    pytest.param("""pair() => [ta.valuewhen(bar_index == 2, time, 0), close]
missing() =>
    [since, price] = pair()
    bar_index == 1 and na(time - since) and na(since[1]) ? 1 : 0
var seen = 0
seen := math.max(seen, missing())
""", "Series<double> since;", "1", id="decimal-in-a-tuple"),
])
def test_time_that_is_handed_on_keeps_its_width(body, storage, seen):
    cpp = transpile(_HANDED_ON + body + "plot(seen)\n")
    assert storage in cpp
    assert run_emitted_tu(cpp, _FOUR_BARS, opt="-O0").strip() == seen


@pytest.mark.parametrize("axis, x, value, seen", [
    # On the last bar, bar 3: its own time, the time of bar 0, where the line
    # starts, and the time of bar 2.
    pytest.param("bar_time", "time", "ta.valuewhen(true, time, 0)", "1700000180000",
                 id="valuewhen"),
    pytest.param("bar_time", "time", "line.get_x1(mark)", "1700000000000", id="line"),
    pytest.param("bar_time", "time", "before()", "1700000120000", id="function"),
    pytest.param("bar_index", "bar_index", "line.get_x1(mark)", "0", id="line-by-bar-number"),
])
def test_map_of_int_keeps_a_time_that_is_handed_on(axis, x, value, seen):
    # Recorded on TradingView: a whole number has 64 bits, in a map too.
    cpp = transpile(_HANDED_ON + f"""before() => nz(time[1])
var mark = line.new({x}, close, {x}, close, xloc = xloc.{axis})
var held = map.new<string, int>()
held.put("t", {value})
seen = held.get("t")
plot(seen)
""")
    assert run_emitted_tu(cpp, _FOUR_BARS, opt="-O0").strip() == seen
