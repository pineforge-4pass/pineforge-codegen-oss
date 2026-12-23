"""A true range reads the close one bar back, on whichever bars its call runs.

Recorded on TradingView (2026-09-06, a sparse ``ta.atr`` on an hourly chart,
398 of 398 executions): ``ta.atr(n)`` inside a block that does not execute
every bar advances its RMA on the executions only, but its true range always
reads ``close[1]`` of the chart, never the close of the call's previous
execution. So does every function with a true range inside, on the chart and
in a request: the engine's class takes that close from the context the call
stands in (``ta::ATR`` in ``pineforge/ta.hpp``: "The true range reads the close
one bar back, never that of the last call"). The generated call hands over the
bar alone.
"""

from __future__ import annotations

import math
import re
from itertools import accumulate

import pytest

import pineforge_codegen as pc
from tests import _series_sma_oracle as oracle
from tests._compile import run_emitted_tu

PRELUDE = '//@version=6\nstrategy("t", overlay=true)\n'


def _gen(src: str) -> str:
    return pc.transpile(PRELUDE + src, check_support=False)


def test_sparse_atr_gets_the_bar_alone():
    cpp = _gen(
        "reach = close[1] > open[1] and close < open\n"
        "var float a = na\n"
        "if reach\n"
        "    a := ta.atr(3)\n"
        "plot(a)\n"
    )
    assert (
        "_ta_atr_1.compute(current_bar_.high, current_bar_.low, current_bar_.close)"
        in cpp
    ), cpp
    assert (
        "_ta_atr_1.recompute(current_bar_.high, current_bar_.low, current_bar_.close)"
        in cpp
    ), cpp


def test_every_bar_tr_gets_the_bar_alone_and_so_does_the_precalc():
    cpp = _gen("t = ta.tr(true) + 0\nplot(t)\n")
    assert (
        "_ta_tr_1.compute(current_bar_.high, current_bar_.low, current_bar_.close)"
        in cpp
    ), cpp
    # The expression reads a vector, so there is a precalc pre-pass. It walks
    # the bar array in order: the close of the call before is the one of the
    # bar before.
    steps = re.findall(r"_precalc__ta_tr_1\[i\] = _ta_tr_1\.compute\(([^;]*)\);", cpp)
    assert steps == ["bars[i].high, bars[i].low, bars[i].close"]


def test_security_context_atr_gets_the_requested_bar_alone():
    cpp = _gen(
        'a = request.security(syminfo.tickerid, "D", ta.atr(14))\n'
        "plot(a)\n"
    )
    assert re.search(r"compute\(bar\.high, bar\.low, bar\.close\)", cpp), cpp


# Twelve of the eighteen bars run the call; bars 1, 4, 7, 10, 13 and 16 skip it.
# A bar opens at the close before it, so its true range is the distance between
# the two closes, and 10 - 9 on the first bar. Against the close of the call's
# last run it would be 2, 7, 6, 4 and 5 on the bars 2, 8, 11, 14 and 17.
RANGES = {0: 1, 2: 1, 3: 4, 5: 4, 6: 5, 8: 3, 9: 4, 11: 3, 12: 6, 14: 3, 15: 4, 17: 4}
SPARSE = {
    "ta.tr(true)": RANGES,
    # The mean of the first two ranges, then (average + range) / 2 on each run.
    "ta.atr(2)": {
        bar: average for bar, average in zip(
            RANGES, accumulate(RANGES.values(), lambda average, new: (average + new) / 2))
        if bar
    },
    # Both bands of length 1 lie one range from the close: the width is
    # 2 * range / close. The first bar has no close before it, so no range.
    "ta.kcw(close, 1, 1.0) * close / 2": {bar: new for bar, new in RANGES.items() if bar},
}


@pytest.mark.parametrize("call", list(SPARSE))
def test_a_sparse_true_range_reads_the_close_one_bar_back(call):
    # The request has the chart's own timeframe, so its bars are the chart's.
    members = ("on_chart", "in_a_request")
    cpp = pc.transpile(
        PRELUDE
        + "sparse() =>\n"
        "    float r = na\n"
        "    if bar_index % 3 != 1\n"
        f"        r := {call}\n"
        "    r\n"
        "float on_chart = sparse()\n"
        'float in_a_request = request.security(syminfo.tickerid, "1", sparse())\n'
    )
    rows = oracle.per_bar_rows(
        run_emitted_tu(cpp, oracle.per_bar_driver(members), opt="-O0",
                       label="sparse_true_range"),
        len(members))
    for bar, row in enumerate(rows):
        expected = SPARSE[call].get(bar, math.nan)
        for member, value in zip(members, row):
            assert (math.isnan(value) if math.isnan(expected)
                    else abs(value - expected) <= 1e-9), (bar, member, value, expected)
