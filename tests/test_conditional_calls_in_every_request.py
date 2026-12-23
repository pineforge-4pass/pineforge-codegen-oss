"""A call that a requested bar can skip keeps its own state in every kind of request.

Recorded on TradingView for ``request.security`` of the chart's symbol
(``tests/test_requested_function_lines.py``, ``tests/test_requested_loop_state.py``):
behind a condition a function's ``var`` counts only the bars that reach the
call, an indicator takes its samples only there, and every pass of a loop writes
a ``var``. Which bars a request reads is no part of those rules. So one table
holds for the chart's symbol, for another symbol, for Heikin-Ashi bars, for a
lower timeframe array and for a timeframe that the script works out while it
runs.
"""

from __future__ import annotations

import pytest

from pineforge_codegen import transpile, transpile_full
from tests._compile import run_emitted_tu

HEAD = """//@version=6
strategy("Conditional calls in every request")
counts() =>
    var int n = 0
    n += 1
    n
before(float v) => v[1]
mean() =>
    float average = ta.sma(close, 2)
    average
adds(float v) =>
    var float total = 0.0
    total += v
    total
passes() =>
    float s = 0.0
    for i = 1 to 3
        s := adds(i)
    s
type Sum
    float total = 0.0
gathers() =>
    var o = Sum.new()
    o.total += close
    o.total
chosen = bar_index >= 0 ? "60" : str.tostring(bar_index)
walks() =>
    s = 0.0
    for v in array.from(close, close[1])
        s += v
    s
walked = 0.0
for v in array.from(close, close[1])
    walked := walked + v
"""

# The closes of eight requested bars. Open, high and low are the close, so the
# Heikin-Ashi close is the same number.
CLOSES = (7.0, 3.0, 9.0, 4.0, 10.0, 2.0, 8.0, 6.0)
NA = float("nan")

# For each row the expression of the request and its value on the eight bars.
# The bars 0, 2, 4, 6 and 7 are above 5 and reach a call behind the condition.
ROWS = {
    # They are the first, second, third, fourth and fifth to count.
    "a_var": ("close > 5.0 ? counts() : -1", (1, -1, 2, -1, 3, -1, 4, 5)),
    # What the call was given last before this bar: nothing, 7, 9, 10 and 8.
    "an_arguments_past": ("close > 5.0 ? before(close) : -1.0", (NA, -1, 7, -1, 9, -1, 10, 8)),
    # (7 + 9) / 2, (9 + 10) / 2, (10 + 8) / 2 and (8 + 6) / 2.
    "an_indicator": ("close > 5.0 ? mean() : -1.0", (NA, -1, 8, -1, 9.5, -1, 9, 7)),
    # 1 + 2 + 3 for each bar.
    "a_loop": ("passes()", (6, 12, 18, 24, 30, 36, 42, 48)),
    # 7, then 9, 10, 8 and 6 more.
    "an_object": ("close > 5.0 ? gathers() : -1.0", (7, -1, 16, -1, 26, -1, 34, 40)),
    # The close and the one before it, in a function and in a line of the script.
    "a_walk_over_a_list": ("walks()", (NA, 10, 12, 13, 14, 12, 10, 14)),
    "a_line_that_walks_over_a_list": ("walked", (NA, 10, 12, 13, 14, 12, 10, 14)),
}

REQUESTS = {
    "the_charts_symbol": 'request.security(syminfo.tickerid, "60", {}, '
                         "lookahead = barmerge.lookahead_on)",
    "another_symbol": 'request.security("1", "60", {})',
    "heikin_ashi": 'request.security(ticker.heikinashi(syminfo.tickerid), "60", {}, '
                   "lookahead = barmerge.lookahead_on)",
    "a_lower_timeframe": 'request.security_lower_tf(syminfo.tickerid, "15", {})',
    "a_timeframe_of_the_run": "request.security(syminfo.tickerid, chosen, {})",
}

# The chart has bars of 15 minutes. Four of them make an hour with one close; a
# lower timeframe array has the eight closes in the quarters of two hours.
DRIVER = r"""
#include <iomanip>
#include <iostream>
#include <vector>

constexpr std::int64_t quarter_ms = 900'000;

struct Observer : GeneratedStrategy {
    void evaluate_security(int id, const Bar& bar, bool complete) override {
        GeneratedStrategy::evaluate_security(id, bar, complete);
        @EVALUATED@
    }
    void on_source_bar(const Bar& bar) override {
        GeneratedStrategy::on_source_bar(bar);
        @CHART@
    }
};

int main() {
    const double prices[] = {@CLOSES@};
    std::vector<Bar> hours, quarters;
    std::vector<std::int64_t> ends;
    for (const double price : prices) {
        hours.push_back({price, price, price, price, 4, 4 * quarter_ms * std::int64_t(hours.size())});
        ends.push_back(4 * quarter_ms * std::int64_t(hours.size()));
        for (int part = 0; part < @QUARTERS@; ++part)
            quarters.push_back(
                {price, price, price, price, 1, quarter_ms * std::int64_t(quarters.size())});
    }
    std::cout << std::setprecision(17);
    Observer strategy;
    if (@OTHER@) {
        strategy.set_syminfo_session("24x7");
        if (!strategy.set_symbol_facts("1", "timezone", "UTC")
            || !strategy.set_symbol_facts("1", "session", "24x7")
            || !strategy.set_symbol_feed("1", "60", hours.data(), ends.data(), int(hours.size()))) {
            std::cerr << "NOT COMPARED: setup error " << strategy.last_error() << ", expected none";
            return 1;
        }
    }
    strategy.run(quarters.data(), int(quarters.size()), "15", "@CHART_TIMEFRAME@");
    if (!strategy.last_error().empty()) {
        std::cerr << strategy.last_error();
        return 1;
    }
}
"""


def _script(kind: str, expression: str) -> str:
    """The script of a row. No value is below -1, so its order is never placed;
    but another symbol's bars are read only for a value that an order needs."""
    source = HEAD + f"row = {REQUESTS[kind].format(expression)}\n"
    if kind == "a_lower_timeframe":
        return source
    return source + 'if row < -2.0\n    strategy.entry("L", strategy.long)\n'


def _values(kind: str, expression: str) -> list[float]:
    """The request's value on each finished requested bar."""
    lower = kind == "a_lower_timeframe"
    of_the_run = kind == "a_timeframe_of_the_run"
    evaluated = "if (complete) std::cout << _req_sec_0 << '\\n';"
    if lower:
        evaluated = "std::cout << _req_sec_lower_tf_0.back() << '\\n';"
    output = run_emitted_tu(
        transpile(_script(kind, expression)),
        DRIVER
        .replace("@EVALUATED@", "" if of_the_run else evaluated)
        .replace("@CHART@", "std::cout << row << '\\n';" if of_the_run else "")
        .replace("@CLOSES@", ", ".join(map(str, CLOSES)))
        .replace("@QUARTERS@", "1" if lower else "4")
        .replace("@OTHER@", str(kind == "another_symbol").lower())
        .replace("@CHART_TIMEFRAME@", "60" if lower else "15"),
        opt="-O0", label=f"conditional call, {kind}",
    )
    values = [float(line) for line in output.split()]
    # The chart shows an hour's value from the hour's last quarter on.
    return values[3::4] if of_the_run else values


@pytest.mark.parametrize("kind", list(REQUESTS))
@pytest.mark.parametrize("name", list(ROWS))
def test_every_kind_of_request_keeps_the_calls_state_alike(name, kind):
    expression, expected = ROWS[name]
    assert _values(kind, expression) == pytest.approx(list(expected), nan_ok=True)


@pytest.mark.parametrize("kind", list(REQUESTS))
def test_no_call_stays_on_the_chart(kind):
    for expression, _ in ROWS.values():
        diagnostics = transpile_full(_script(kind, expression))["diagnostics"]
        assert not [d.message for d in diagnostics if "on the chart's bar" in d.message]


def test_a_lower_timeframe_array_reads_the_finished_bars_before_the_chart():
    # The feed can begin before the chart does. Those bars are no part of an
    # array, but they are the past of its first element.
    cpp = transpile(HEAD + 'row = request.security_lower_tf(syminfo.tickerid, "15", close[1])\n')
    assert ("if (pineforge::source::PineStrategyHost::current_request_delivery(0).actual_complete) {\n"
            "            _sec0_hist_close.push(bar.close);\n"
            "        }") in cpp
