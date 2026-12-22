"""Regression: ``int x = time(...) / time_close(...) / timestamp(...)`` must
emit ``Series<int64_t>`` (or ``int64_t`` scalar) storage. The Pine ``int``
type collapses to C++ 32-bit ``int`` by default, but ``pine_time`` returns
``na<int64_t>() == INT64_MIN`` outside the requested session, and that
sentinel narrows to ``0`` when stored in ``int`` — silently breaking
``is_na`` detection in strategy gates.
"""

from __future__ import annotations

import pytest

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu


def test_time_int64_storage():
    src = """//@version=6
strategy("t")
int sessId = time(timeframe.period, "0930-1600", "America/New_York")
plot(na(sessId) ? na : 1.0)
"""
    cpp = transpile(src)
    assert "int64_t" in cpp
    # No bare ``Series<int>`` / ``int sessId`` slipping through (allow ``int64``).
    assert "Series<int> sessId" not in cpp
    assert "int sessId" not in cpp.replace("int64_t sessId", "")


def test_time_close_int64_storage():
    src = """//@version=6
strategy("t")
int tc = time_close(timeframe.period, "0930-1600", "America/New_York")
plot(na(tc) ? na : 1.0)
"""
    cpp = transpile(src)
    assert "int64_t" in cpp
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
    assert "Series<int64_t> firstSess" in cpp or "int64_t firstSess" in cpp
    assert "Series<int> firstSess" not in cpp


@pytest.mark.parametrize("name", ["last_bar_time", "time_tradingday"])
def test_bare_time_int64_storage(name):
    cpp = transpile(f"""//@version=6
strategy("t")
var int kept = na
kept := {name}
plot(kept)
""")
    assert "int64_t kept;" in cpp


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
    # On bar 2 the first trade is closed: it opened with bar 1.
    pytest.param("""opened = strategy.closedtrades.entry_time(0)
seen = opened[1]
""", "Series<int64_t> opened;", "1700000060000", id="history"),
    # It closed with bar 2.
    pytest.param("""var int seen = na
if strategy.closedtrades > 0
    seen := strategy.closedtrades.exit_time(0)
""", "int64_t seen;", "1700000120000", id="var"),
    pytest.param("""var times = array.new<int>()
if strategy.closedtrades > 0
    times.push(strategy.closedtrades.entry_time(0))
seen = times.size() > 0 ? times.first() : na
""", "std::vector<int64_t> times;", "1700000060000", id="array"),
    pytest.param("""type Stamp
    int t = na
stamp = Stamp.new(strategy.closedtrades.exit_time(0))
closed = stamp.t
seen = closed[1]
""", "Series<int64_t> closed;", "1700000120000", id="field"),
    # The trade that is open on bar 3 opened with it.
    pytest.param("""opened() =>
    int at = strategy.opentrades.entry_time(0)
    at
seen = opened()
""", "int64_t at = ", "1700000180000", id="local"),
    # The script has an at too, so the function's history has its own name.
    pytest.param("""before() =>
    at = strategy.closedtrades.entry_time(0)
    at[1]
at = close
seen = before()
""", "Series<int64_t> at__pfhist1;", "1700000060000", id="local-history"),
    # There is no tenth trade, so its age stays missing.
    pytest.param("""opened = strategy.closedtrades.entry_time(9)
seen = na(time - opened[1]) ? 1 : 0
""", "Series<int64_t> opened;", "1", id="no-such-trade"),
    # The number of a bar is no time: the first trade opened on bar 1.
    pytest.param("""opened = strategy.closedtrades.entry_bar_index(0)
seen = opened[1]
""", "Series<int> opened;", "1", id="bar-index"),
])
def test_time_of_a_trade_int64_storage(body, storage, seen):
    cpp = transpile(_TRADES + body + "plot(seen)\n")
    assert storage in cpp
    assert run_emitted_tu(cpp, _FOUR_BARS, opt="-O0").strip() == seen
