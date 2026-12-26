"""A request sees the list as built above its call, on its own bars."""

import pytest

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu
from tests.test_issue_520_requested_string_history import _run_requested


HEADER = '//@version=6\nstrategy("Lists on requested bars")\n'
PERSISTENT = HEADER + """\
var array<float> held = array.new<float>()
n = request.security(syminfo.tickerid, "60", held.size())
held.push(close)
m = request.security(syminfo.tickerid, "60", held.size())
own = held.size()
plot(n + m + own)
"""
FRESH = HEADER + """\
held = array.new<float>()
held.push(close)
n = request.security(syminfo.tickerid, "60", held.size())
array.push(held, open)
m = request.security(syminfo.tickerid, "60", array.size(held))
own = held.size()
plot(n + m + own)
"""


def _completed(cpp, sec_id, minutes=60):
    rows = _run_requested(cpp, sec_id=sec_id)["chart15"]
    closed = [row for row in rows if row.complete]
    # Five hours of 15-minute bars, starting at time zero.
    expected = list(range(0, 300 * 60_000, minutes * 60_000))
    actual = [row.timestamp for row in closed]
    assert actual == expected, f"NOT COMPARED: requested bars {actual}, expected {expected}"
    return [row.value for row in closed]


def test_only_the_later_request_adds_one_element_per_hour():
    cpp = transpile(PERSISTENT)
    # TradingView: no push above n, one above m on each requested bar.
    assert _completed(cpp, 0) == [0, 0, 0, 0, 0]
    assert _completed(cpp, 1) == [1, 2, 3, 4, 5]


def test_a_fresh_list_starts_empty_on_every_requested_bar():
    cpp = transpile(FRESH)
    # TradingView: both calls start anew and see only the pushes above them.
    assert _completed(cpp, 0) == [1, 1, 1, 1, 1]
    assert _completed(cpp, 1) == [2, 2, 2, 2, 2]


@pytest.mark.parametrize("source", [PERSISTENT, FRESH], ids=["persistent", "fresh"])
def test_chart_list_and_first_hour_of_each_run(source):
    driver = r"""
#include <iostream>
struct Observer : GeneratedStrategy {
    void on_source_bar(const Bar& bar) override {
        GeneratedStrategy::on_source_bar(bar);
        std::cout << own << ' ';
        if (is_na(n)) std::cout << '-'; else std::cout << n;
        std::cout << ' ';
        if (is_na(m)) std::cout << '-'; else std::cout << m;
        std::cout << '\n';
    }
};
int main() {
    Bar bars[8];
    for (int i = 0; i < 8; ++i)
        bars[i] = Bar{1., 2., 1., 2., 1., i * 900000LL};
    Observer strategy;
    for (int run = 0; run < 2; ++run) {
        strategy.run(bars, 8, "15", "15");
        if (!strategy.last_error().empty()) return 1;
    }
}
"""
    output = run_emitted_tu(transpile(source), driver, opt="-O0", label="chart list")
    rows = [line.split() for line in output.splitlines()]
    assert len(rows) == 16, f"NOT COMPARED: received {len(rows)} chart bars, expected 16"
    # TradingView: the chart adds one each bar or builds two from scratch.
    # Neither hourly value is available until the fourth child closes.
    expected = []
    for child in range(1, 9):
        own = child if source == PERSISTENT else 2
        n, m = (0, child // 4) if source == PERSISTENT else (1, 2)
        expected.append([str(own)] + (["-", "-"] if child < 4 else [str(n), str(m)]))
    assert rows == expected * 2


def test_two_timeframes_keep_independent_lists():
    cpp = transpile(HEADER + """\
var held = array.new<int>()
array.push(held, 1)
n = request.security(syminfo.tickerid, "60", held.size())
m = request.security(syminfo.tickerid, "30", held.size())
plot(n + m)
""")
    # One push per close gives five hourly and ten half-hourly elements.
    assert _completed(cpp, 0) == list(range(1, 6))
    assert _completed(cpp, 1, 30) == list(range(1, 11))


def test_conditional_writes_use_the_requested_inputs():
    # Rebinding the variable "clear" must leave the method name intact.
    cpp = transpile(HEADER + """\
clear = array.from("seed")
var flags = array.new<bool>(1, false)
if close > open
    clear.clear()
    clear.push(str.tostring(close))
    array.set(flags, 0, close > 6)
n = request.security(syminfo.tickerid, "60", flags.get(0) ? str.length(clear.first()) : 0)
plot(n)
""")
    # Every hourly close exceeds its open. Only 9, 12 and 15 exceed 6.
    assert _completed(cpp, 0) == [0, 0, 1, 2, 2]
