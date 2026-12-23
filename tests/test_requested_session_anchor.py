"""A daily anchor compares opens of the requested feed: a bar's and the one the call saw last."""

import pytest

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu


@pytest.mark.parametrize("anchor, means", [
    # Every bar asks. 18:00 starts at 20; 19:00 is (20 + 30) / 2. Midnight
    # belongs to that same day: (20 + 30 + 40) / 3. The next 18:00 starts at 50.
    pytest.param('timeframe.change("D") or bar_index == 0', [10, 20, 25, 30, 50],
                 id="every_bar_asks"),
    # The first bar does not ask, so 18:00 is the call's first bar. "The very
    # first call answers false, on whatever bar it is" (the timeframe.change row
    # of docs/reference/support-contracts.md): the mean goes on, (10 + 20) / 2,
    # (10 + 20 + 30) / 3 and (10 + 20 + 30 + 40) / 4. The next 18:00 is in
    # another day than midnight, which the call saw last: it starts at 50.
    pytest.param('bar_index == 0 or timeframe.change("D")', [10, 15, 20, 25, 50],
                 id="the_first_bar_does_not_ask"),
])
def test_requested_vwap_restarts_at_the_requested_day_open(anchor, means):
    cpp = transpile(f"""\
//@version=6
strategy("Requested day")
v = request.security("1", "60", ta.vwap(close, {anchor}))
if v < 0
    strategy.entry("L", strategy.long)
""")
    output = run_emitted_tu(cpp, r"""
#include <iostream>

constexpr std::int64_t hour_ms = 3'600'000;

struct Observer : GeneratedStrategy {
    void evaluate_security(int id, const Bar& bar, bool complete) override {
        GeneratedStrategy::evaluate_security(id, bar, complete);
        std::cout << bar.timestamp / hour_ms << ' ' << _req_sec_0 << '\n';
    }
};

int main() {
    Observer strategy;
    strategy.set_syminfo_session("24x7");
    const Bar requested[] = {
        {10, 10, 10, 10, 1, 16 * hour_ms},
        {20, 20, 20, 20, 1, 18 * hour_ms},
        {30, 30, 30, 30, 1, 19 * hour_ms},
        {40, 40, 40, 40, 1, 24 * hour_ms},
        {50, 50, 50, 50, 1, 42 * hour_ms},
    };
    const std::int64_t closes[] = {
        17 * hour_ms, 19 * hour_ms, 20 * hour_ms, 25 * hour_ms, 43 * hour_ms,
    };
    if (!strategy.set_symbol_facts("1", "timezone", "UTC")
        || !strategy.set_symbol_facts("1", "session", "1800-1700")
        || !strategy.set_symbol_feed("1", "60", requested, closes, 5)) {
        std::cerr << "NOT COMPARED: setup error " << strategy.last_error() << ", expected none";
        return 1;
    }
    // The first daily bar delivers three hourly opens across a day boundary.
    const Bar chart[] = {{1, 1, 1, 1, 1, 0}, {1, 1, 1, 1, 1, 24 * hour_ms}};
    strategy.run(chart, 2, "D", "D");
    if (!strategy.last_error().empty()) {
        std::cerr << "NOT COMPARED: run error " << strategy.last_error() << ", expected none";
        return 1;
    }
}
""", opt="-O0", label="requested session anchor")
    rows = [line.split() for line in output.splitlines()]
    opens = [int(row[0]) for row in rows]
    expected_opens = [16, 18, 19, 24, 42]
    assert opens == expected_opens, f"NOT COMPARED: opens {opens}, expected {expected_opens}"
    assert [float(row[1]) for row in rows] == means
