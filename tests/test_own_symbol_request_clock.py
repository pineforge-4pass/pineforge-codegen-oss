"""A shorter request of the chart's own symbol reads the requested bar's clock.

The engine's ``tests/test_own_symbol_request_clock.cpp`` holds what TradingView's
recordings of such requests show, and the engine answers for the bar that is
read. The generated code has to ask about that bar: with its opening, with the
request's bar before it and with the request's timeframe, never with the chart's.
"""

from __future__ import annotations

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu

SCRIPT = """\
//@version=6
strategy("Own symbol clock")
opened = request.security(syminfo.tickerid, "5", time)
newDay = request.security(syminfo.tickerid, "5", timeframe.change("D"))
slot = request.security(syminfo.tickerid, "5", time(timeframe.period))
length = request.security(syminfo.tickerid, "5", nz(timeframe.in_seconds()))
if newDay and opened == slot and length > 0
    strategy.entry("L", strategy.long)
"""

DRIVER = r"""
#include <iostream>

constexpr std::int64_t minute_ms = 60'000;

struct Observer : GeneratedStrategy {
    void evaluate_security(int id, const Bar& bar, bool complete) override {
        GeneratedStrategy::evaluate_security(id, bar, complete);
        std::cout << id << ' ' << bar.timestamp / minute_ms << ' ';
        if (id == 0) std::cout << _req_sec_0 / minute_ms << '\n';
        else if (id == 1) std::cout << _req_sec_1 << '\n';
        else if (id == 2) std::cout << _req_sec_2 / minute_ms << '\n';
        else std::cout << _req_sec_3 << '\n';
    }
};

int main() {
    Observer strategy;
    strategy.set_syminfo_session("24x7");
    // 23:35 to 00:10, one bar every five minutes; midnight is minute 1440.
    Bar requested[8];
    for (int i = 0; i < 8; ++i)
        requested[i] = {10, 10, 10, 10, 1, (1415 + 5 * i) * minute_ms};
    if (!strategy.set_native_security_feed("5", requested, 8)) {
        std::cerr << "NOT COMPARED: setup error " << strategy.last_error() << ", expected none";
        return 1;
    }
    // The chart bar of 23:50 holds midnight.
    const Bar chart[] = {
        {10, 10, 10, 10, 3, 1415 * minute_ms},
        {10, 10, 10, 10, 3, 1430 * minute_ms},
        {10, 10, 10, 10, 3, 1445 * minute_ms},
    };
    strategy.run(chart, 3, "15", "15");
    if (!strategy.last_error().empty()) {
        std::cerr << "NOT COMPARED: run error " << strategy.last_error() << ", expected none";
        return 1;
    }
}
"""


def test_own_symbol_request_reads_its_own_clock():
    output = run_emitted_tu(transpile(SCRIPT), DRIVER, opt="-O0", label="own symbol request clock")
    # What each request reads on each of its bars, by the bar's opening minute.
    read = {"0": {}, "1": {}, "2": {}, "3": {}}
    for line in output.splitlines():
        request, opening, value = line.split()
        read[request][int(opening)] = float(value)
    opens = [1415, 1420, 1425, 1430, 1435, 1440, 1445, 1450]
    assert [list(values) for values in read.values()] == [opens] * 4, "NOT COMPARED: other bars"
    opened, new_day, slot, length = (list(values.values()) for values in read.values())
    assert opened == opens
    # Only the 00:00 bar follows a bar of another day. The 00:05 bar follows
    # 00:00, not the chart's 23:50.
    assert new_day == [0, 0, 0, 0, 0, 1, 0, 0]
    # timeframe.period is "5" here: every bar opens a slot of its own. The
    # chart's "15" would put three of them into one.
    assert slot == opens
    assert length == [300] * 8
