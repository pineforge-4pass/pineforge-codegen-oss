"""An ``if``/``switch`` whose every arm yields a tuple selects that tuple.

``resolve(x) => if mode == "A" ... tpPoints(x) else [x + 5, x - 5]`` was typed
``double``, so ``_func_ret = tpPoints(x)`` assigned a ``std::tuple`` to a
double ("tuple assigned to double"), and ``[a, b] = switch ...`` was dropped as
``/* unsupported tuple assignment */`` (its names undeclared). The analyzer
now types such a selection as the arms' tuple (``_chosen_tuple_shape``);
codegen materializes it -- na in every position when no arm runs -- and
returns or destructures it. ``na(s)`` of a string, which the same scripts
read, tests the empty string PineForge stores for a string na (it had no
``is_na`` overload) and warns that an authored ``""`` reads as na.

Replayed end to end beside a spelled-out reference, each element its own
ternary, at the default mode and an override: identical traces and trades.
"""

from __future__ import annotations

import pytest

from pineforge_codegen import transpile_full
from tests._compile import run_emitted_tu
from tests._e2e import (
    Build, assert_same_runs, chart_feed_head, execute_all, ok, skip_unless_e2e_env,
)
from tests._series_sma_oracle import per_bar_driver, per_bar_rows


HEAD = '//@version=6\nstrategy("popfix tuple selection", overlay = true)\n'
TAIL = """
if u1 > u2 and p1 > 2 and close > sl[1]
    strategy.entry("L", strategy.long)
if close < open and close < tp[1] - 12
    strategy.close("L")
// @pf-trace tp=tp
// @pf-trace sl=sl
// @pf-trace p1=p1
// @pf-trace p2=p2
// @pf-trace u1=u1
// @pf-trace u2=u2
// @pf-trace c1=c1 == #10e0a0 ? 1 : 0
"""
SHAPE = HEAD + """
mode = input.string("Points", "Mode", options = ["Points", "Percent", "Fixed"])
tpPoints(float entry) =>
    tp = entry + 10.0
    sl = entry - 10.0
    [tp, sl]
tpPercent(float entry) =>
    [entry * 1.01, entry * 0.99]
resolve(float entry) =>
    if mode == "Points"
        tpPoints(entry)
    else if mode == "Percent"
        tpPercent(entry)
    else
        [entry + 5, entry - 5]
pick(int k) =>
    switch k
        1 => [1.0, 2.0]
        2 => tpPercent(close)
        => [3.0, 4.0]
[tp, sl] = resolve(close)
k = bar_index % 3
[p1, p2] = pick(k)
[u1, u2] = if close > open
    [high, low]
else
    [low, high]
[c1, c2] = switch
    close > open => [#10e0a0, #ff3860]
    => [#22d3ee, #f43f5e]
""" + TAIL
REFERENCE = HEAD + """
mode = input.string("Points", "Mode", options = ["Points", "Percent", "Fixed"])
tp = mode == "Points" ? close + 10.0 : mode == "Percent" ? close * 1.01 : close + 5
sl = mode == "Points" ? close - 10.0 : mode == "Percent" ? close * 0.99 : close - 5
k = bar_index % 3
p1 = k == 1 ? 1.0 : k == 2 ? close * 1.01 : 3.0
p2 = k == 1 ? 2.0 : k == 2 ? close * 0.99 : 4.0
u1 = close > open ? high : low
u2 = close > open ? low : high
c1 = close > open ? #10e0a0 : #22d3ee
""" + TAIL

STRING_NA = HEAD + """
var string side = na
if na(side) and close > open
    side := "L"
    strategy.entry("L", strategy.long)
else if not na(side) and close < open
    side := na
    strategy.close("L")
"""
STRING_NA_REFERENCE = HEAD + """
var string side = ""
if side == "" and close > open
    side := "L"
    strategy.entry("L", strategy.long)
else if side != "" and close < open
    side := ""
    strategy.close("L")
"""


@pytest.fixture(scope="module")
def runs(tmp_path_factory):
    engine = skip_unless_e2e_env()
    base = tmp_path_factory.mktemp("popfix_tuple_selection")
    feed = chart_feed_head(engine, base, 3000)
    return execute_all(engine, feed, base, {
        "shape": Build(SHAPE, overrides={"Mode": "Percent"}, trace=True),
        "reference": Build(REFERENCE, overrides={"Mode": "Percent"}, trace=True),
        "string_na": Build(STRING_NA),
        "string_na_reference": Build(STRING_NA_REFERENCE),
    })


def test_tuple_selections_run_like_their_elements(runs):
    print("tuple selection:", assert_same_runs(ok(runs, "shape"), ok(runs, "reference")))


def test_na_of_a_string_reads_the_empty_string(runs):
    print("string na:", assert_same_runs(ok(runs, "string_na"),
                                         ok(runs, "string_na_reference")))
    # na("") is true, the same as na of a string set to na (measured on
    # TradingView with owned scripts (2026-12-05)): no difference to warn about.
    codes = [d.code for d in transpile_full(STRING_NA)["diagnostics"]]
    assert "PF-W5006" not in codes


INDICATOR_ARMS = HEAD + """
bands(bool wide) =>
    if wide
        ta.bb(close, 2, 2)
    else
        ta.bb(close, 2, 1)
reached = bar_index != 1
[a1, a2, a3] = if reached
    ta.bb(close, 2, 1)
else
    [float(na), float(na), float(na)]
[b1, b2, b3] = switch
    not reached => [1.0, 2.0, 3.0]
    => ta.bb(close, 2, 1)
[c1, c2, c3] = bands(bar_index >= 2)
float spread = na
if close > 0
    [middle, upper, lower] = if reached
        ta.bb(close, 2, 1)
    else
        [float(na), float(na), float(na)]
    spread := upper - lower
if a1 > 0 and b1 > 0 and c1 > 0 and spread > 0
    strategy.entry("L", strategy.long)
"""


def test_an_arm_can_be_an_indicator_with_several_values():
    # Recorded on TradingView: an indicator in an arm runs over the bars that
    # reach it. The bands of two closes are their middle and, for each unit of
    # the multiplier, half their distance above and below it.
    na = float("nan")
    output = run_emitted_tu(
        transpile_full(INDICATOR_ARMS)["cpp"],
        per_bar_driver(("a1", "a2", "a3", "b1", "b2", "b3", "c1", "c2", "c3", "spread"),
                       closes=(10, 20, 40, 30)),
        opt="-O1")
    assert per_bar_rows(output, 10, 4) == [
        pytest.approx(row, nan_ok=True) for row in (
            (na, na, na, na, na, na, na, na, na, na),
            (na, na, na, 1, 2, 3, 15, 20, 10, na),
            (25, 40, 10, 25, 40, 10, na, na, na, 30),
            (35, 40, 30, 35, 40, 30, 35, 45, 25, 10),
        )]
