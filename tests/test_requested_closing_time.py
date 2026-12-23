"""``time_close`` in a request is where the requested bar ends.

Requested by a 60-minute chart, a week and a month end with the last session in
them, not where the next one opens. The engine's
``tests/test_own_symbol_request_clock.cpp`` holds what TradingView's recordings
of such requests show, and the engine answers for the bar that is read.
"""

from __future__ import annotations

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu

SCRIPT = """\
//@version=6
strategy("The end of a requested bar")
week = request.security(syminfo.tickerid, "W", time_close)
before = request.security(syminfo.tickerid, "W", nz(time_close[1]))
month = request.security(syminfo.tickerid, "M", time_close)
plot(week + before + month)
"""

# Trading from 09:30 to 16:00 UTC, Monday to Friday, in hourly bars. The run goes
# from Thursday 1 January 1970, day 0, to Monday 2 February, day 32.
DRIVER = r"""
#include <iostream>
#include <vector>

constexpr std::int64_t minute_ms = 60'000;

struct Observer : GeneratedStrategy {
    void evaluate_security(int id, const Bar& bar, bool complete) override {
        GeneratedStrategy::evaluate_security(id, bar, complete);
        if (!complete) return;
        const double end = id == 0 ? _req_sec_0 : id == 1 ? _req_sec_1 : _req_sec_2;
        std::cout << id << ' ' << end / minute_ms << '\n';
    }
};

int main() {
    std::vector<Bar> chart;
    for (std::int64_t day = 0; day <= 32; ++day)
        for (std::int64_t at = 570; at < 960 && (day + 3) % 7 < 5; at += 60)
            chart.push_back({1, 1, 1, 1, 1, (day * 1440 + at) * minute_ms});
    Observer strategy;
    strategy.set_syminfo_session("0930-1600");
    strategy.run(chart.data(), int(chart.size()), "60", "60");
    if (!strategy.last_error().empty()) {
        std::cerr << "NOT COMPARED: run error " << strategy.last_error() << ", expected none";
        return 1;
    }
}
"""


def test_a_requested_week_and_month_end_with_their_last_session():
    output = run_emitted_tu(transpile(SCRIPT), DRIVER, opt="-O0", label="requested closing time")
    ends = {"0": [], "1": [], "2": []}
    for line in output.splitlines():
        request, end = line.split()
        ends[request].append(float(end))
    # In minutes: a day has 1440 and 16:00 is its minute 960. The weeks end on Friday,
    # on day 8, 15, 22 and 29: 8 * 1440 + 960 = 12480 and so on. January's last weekday
    # is Friday the 30th, day 29.
    # expectation corrected: a first week that ends at 2400 -> none, because that week
    # began on a Monday before the data. A request leaves such a week out (the engine's
    # change log); 1.16.0 gave the part that it had.
    fridays = [day * 1440 + 960 for day in (8, 15, 22, 29)]
    assert ends == {"0": fridays, "1": [0, *fridays[:-1]], "2": fridays[-1:]}
