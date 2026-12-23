"""An empty timeframe names the chart's, also where finer bars make the chart.

Pine's manual: "An empty string is interpreted as the current timeframe of the
chart". A run can be given bars of one minute and a chart of 15 minutes. The
request then reads the chart's bars of 15 minutes, as ``timeframe.period`` does,
and not the bars of one minute. The prices are made up.
"""

from __future__ import annotations

import pytest

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu

# Five chart bars of 15 minutes, made from bars of one minute. Each minute closes
# at its own number, so the chart closes at 15, 30, 45, 60 and 75.
DRIVER = r'''
#include <cassert>
#include <iostream>
#include <vector>
int main() {
    std::vector<Bar> bars;
    for (int i = 0; i < 75; ++i) {
        const double price = i + 1.0;
        bars.push_back({price, price, price, price, 1.0, 1735689600000LL + i * 60000LL});
    }
    GeneratedStrategy strategy;
    strategy.run(bars.data(), static_cast<int>(bars.size()), "1", "15");
    if (!strategy.last_error().empty()) {
        std::cout << "error " << strategy.last_error();
        return 0;
    }
    std::cout << strategy.observed;
}
'''

HEAD = '//@version=6\nstrategy("Empty timeframe", currency=currency.NONE)\n'

# (45 + 60 + 75) / 3 = 60 on the chart. Three minutes would give 74.
ROWS = {
    "an_empty_text": 'observed = request.security(syminfo.tickerid, "", ta.sma(close, 3))\n',
    "a_constant": 'tf = ""\nobserved = request.security(syminfo.tickerid, tf, ta.sma(close, 3))\n',
    "through_a_function": (
        'average(tf) => request.security(syminfo.tickerid, tf, ta.sma(close, 3))\n'
        'observed = average("")\n'),
    "an_input": (
        'tf = input.timeframe("")\n'
        'observed = request.security(syminfo.tickerid, tf, ta.sma(close, 3))\n'),
    "the_period_itself": (
        'observed = request.security(syminfo.tickerid, timeframe.period, ta.sma(close, 3))\n'),
}


@pytest.mark.parametrize("name", ROWS)
def test_an_empty_timeframe_reads_the_charts_bars(name):
    out = run_emitted_tu(transpile(HEAD + ROWS[name]), DRIVER, opt="-O0", label=name)
    assert out.strip() == "60"


def test_the_requested_timeframe_is_the_charts():
    # 15 minutes, and not the one of the bars the chart is made from.
    body = 'observed = request.security(syminfo.tickerid, "", timeframe.in_seconds())\n'
    out = run_emitted_tu(transpile(HEAD + body), DRIVER, opt="-O0", label="seconds")
    assert out.strip() == "900"
