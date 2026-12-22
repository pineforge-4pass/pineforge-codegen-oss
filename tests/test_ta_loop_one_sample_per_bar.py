"""An indicator that a loop calls several times on a bar takes one sample for the bar.

TradingView brings a built-in indicator forward once a bar, by the last call that
ran on it: each pass of a loop starts again from what the bar before left. So the
loop leaves the value of the same call written once outside it, with the last
pass's input, and a variable such as ``ta.obv`` has the value it has outside. Six
functions count every call instead, as a ``var`` does. TradingView's values are
recorded for both kinds; only ``ta.vwap`` with an anchor or with bands goes by the
rule alone.

The prices are made up. An expected value has its arithmetic beside it, or it is
the value of the single call in the same script.
"""

from __future__ import annotations

import math
import re

import pytest

from pineforge_codegen import transpile
from tests import _series_sma_oracle as oracle
from tests._compile import run_emitted_tu

HEADER = '//@version=6\nstrategy("One sample for each bar")\n'
NA = math.nan
# Six bars, each closing 10 above the one before, so ``close > open`` on all.
RISING_CLOSES = (10, 20, 30, 40, 50, 60)
# The member of an indicator that has a bar marker.
MARKER = re.compile(r"^\s*int _pf_ta_bar(_ta_\w+) = -1;$", re.M)

# ``x`` is ten times the bar's number and ``i`` the pass, 1 to 3: the last pass
# brings x + 3, which is 3, 13, 23, 33, 43 and 53.
LAST_CALL_COUNTS = HEADER + """x = bar_index * 10.0
summed(float v) => ta.cum(v)
holds_the_loop() =>
    float s = 0.0
    for i = 1 to 3
        s := ta.cum(i)
    s
float got_cum = na
float got_rma = na
float got_change = na
float got_rsi = na
float got_skipped = na
float got_called = na
float got_first_pass = na
float got_while = na
for i = 1 to 3
    got_cum := ta.cum(i)
    got_rma := ta.rma(x + i, 3)
    got_change := ta.change(x + i)
    got_rsi := ta.rsi(x + i, 3)
    if i <= 2
        got_skipped := ta.cum(i)
    got_called := summed(i) + 100.0 * summed(1.0)
    got_first_pass := ta.barssince(i == 1)
got_in_a_function = holds_the_loop()
int n = 0
while n < 3
    n += 1
    got_while := ta.cum(n)
"""
LAST_CALL_VALUES = {
    # The last pass adds 3 on each bar.
    "got_cum": (3, 6, 9, 12, 15, 18),
    # The mean of 3, 13 and 23, then a third of the new input and two thirds of
    # the value before: 11 + 26 / 3, 43 / 3 + 118 / 9 and 53 / 3 + 494 / 27.
    "got_rma": (NA, NA, 13, 59 / 3, 247 / 9, 971 / 27),
    "got_change": (NA, 10, 10, 10, 10, 10),
    # It needs three changes, and all of them go up.
    "got_rsi": (NA, NA, NA, 100, 100, 100),
    # The third pass doesn't call it, so the second pass's 2 is added.
    "got_skipped": (2, 4, 6, 8, 10, 12),
    # Two calls of one function, each with a sum of its own: 3 and 100 on each bar.
    "got_called": (103, 206, 309, 412, 515, 618),
    # The condition holds on the first pass only, and that isn't the last call.
    "got_first_pass": (NA, NA, NA, NA, NA, NA),
    "got_in_a_function": (3, 6, 9, 12, 15, 18),
    "got_while": (3, 6, 9, 12, 15, 18),
}

# These six count every call. That is recorded on TradingView, so it isn't a
# mistake to repair.
EVERY_CALL_COUNTS = HEADER + """x = bar_index * 10.0
float got_valuewhen = na
float got_rising = na
float got_falling = na
float got_nearest_rank = na
float got_linear = na
float got_fixnan = na
for i = 1 to 3
    got_valuewhen := ta.valuewhen(close > open, x + i, 1)
    got_rising := ta.rising(x + i, 3) ? 1.0 : 0.0
    got_falling := ta.falling(-x - i, 3) ? 1.0 : 0.0
    got_nearest_rank := ta.percentile_nearest_rank(x + i, 5, 50)
    got_linear := ta.percentile_linear_interpolation(x + i, 5, 50)
    got_fixnan := fixnan(i < 3 ? x + i : na)
"""
EVERY_CALL_VALUES = {
    # Each pass is an occurrence; the one before the last is the second pass's x + 2.
    "got_valuewhen": (2, 12, 22, 32, 42, 52),
    # Every pass is above the pass before it. The first bar has two such steps.
    "got_rising": (0, 1, 1, 1, 1, 1),
    "got_falling": (0, 1, 1, 1, 1, 1),
    # The window of five holds the bar's three inputs and the last two of the bar
    # before. The middle one is x + 1.
    "got_nearest_rank": (NA, 11, 21, 31, 41, 51),
    "got_linear": (NA, 11, 21, 31, 41, 51),
    # The last pass brings na, so the second pass's x + 2 stays.
    "got_fixnan": (2, 12, 22, 32, 42, 52),
}

# The calls and variables that take one sample for each bar. ``{i}`` is the pass
# in the loop, and the last pass's 3 in the single call.
ONE_RESULT = {
    "cum": "ta.cum({i})",
    "ema": "ta.ema(close + {i}, 3)",
    "rma": "ta.rma(close + {i}, 3)",
    "wma": "ta.wma(close + {i}, 4)",
    "highest": "ta.highest(close + {i}, 5)",
    "lowest": "ta.lowest(close - {i}, 5)",
    "change": "ta.change(close + {i})",
    "stdev": "ta.stdev(close * {i}, 5)",
    "rsi": "ta.rsi(close * {i} + {i}, 5)",
    "barssince": "ta.barssince(close > open)",
    "crossover": "ta.crossover(close + {i}, open) ? 1.0 : 0.0",
    "atr": "ta.atr(5)",
    "linreg": "ta.linreg(close + {i}, 5, 0)",
    "sum": "math.sum(close + {i}, 5)",
    "vwma": "ta.vwma(close + {i}, 5)",
    "mom": "ta.mom(close + {i}, 5)",
    "percentrank": "ta.percentrank(close + {i}, 10)",
    "cci": "ta.cci(close + {i}, 5)",
    "pivothigh": "ta.pivothigh(close + {i}, 2, 2)",
    "sar": "ta.sar(0.02, 0.02, 0.2)",
    "median": "ta.median(close + {i}, 5)",
    "sma": "ta.sma(close + {i}, 5)",
    "crossunder": "ta.crossunder(close - {i}, open) ? 1.0 : 0.0",
    "cross": "ta.cross(close + {i}, open) ? 1.0 : 0.0",
    "vwap_of": "ta.vwap(close + {i})",
    "vwap_from": "ta.vwap(close + {i}, bar_index % 4 == 0)",
    "mfi": "ta.mfi(close + {i}, 3)",
    "bbw": "ta.bbw(close + {i}, 5, 2.0)",
    "kcw": "ta.kcw(close + {i}, 5, 1.5)",
    "stoch": "ta.stoch(close + {i}, high, low, 5)",
    "tsi": "ta.tsi(close + {i}, 2, 3)",
    "cmo": "ta.cmo(close + {i}, 5)",
    "cog": "ta.cog(close + {i}, 5)",
    "hma": "ta.hma(close + {i}, 4)",
    "alma": "ta.alma(close + {i}, 5, 0.85, 6)",
    "swma": "ta.swma(close + {i})",
    "variance": "ta.variance(close * {i}, 5)",
    "dev": "ta.dev(close * {i}, 5)",
    "correlation": "ta.correlation(close * {i}, open + {i}, 5)",
    "mode": "ta.mode(close + {i}, 5)",
    "range": "ta.range(close + {i}, 5)",
    "highestbars": "ta.highestbars(close + {i}, 5)",
    "lowestbars": "ta.lowestbars(close - {i}, 5)",
    "pivotlow": "ta.pivotlow(close - {i}, 2, 2)",
    "roc": "ta.roc(close + {i}, 5)",
    "wpr": "ta.wpr(5)",
    "max": "ta.max(close + {i})",
    "min": "ta.min(close - {i})",
    "rci": "ta.rci(close + {i}, 5)",
    "tr": "ta.tr(true)",
    "obv": "ta.obv",
    "accdist": "ta.accdist",
    "nvi": "ta.nvi",
    "pvi": "ta.pvi",
    "pvt": "ta.pvt",
    "wad": "ta.wad",
    "wvad": "ta.wvad",
    "iii": "ta.iii",
    "vwap": "ta.vwap",
}
# The calls with several results, and how many each has.
SEVERAL_RESULTS = {
    "macd": (3, "ta.macd(close + {i}, 2, 3, 2)"),
    "bb": (3, "ta.bb(close + {i}, 5, 2.0)"),
    "kc": (3, "ta.kc(close + {i}, 5, 1.5)"),
    "dmi": (3, "ta.dmi(3, 3)"),
    "supertrend": (2, "ta.supertrend(2.0, 3)"),
    "vwap_bands": (3, "ta.vwap(close + {i}, bar_index % 4 == 0, 2.0)"),
}
NAMES = (*ONE_RESULT, *SEVERAL_RESULTS)


def _read(target: str, name: str, i: str) -> list[str]:
    """The lines that leave the call ``name`` of the pass ``i`` in ``target``.
    Several results become one number, each with a weight of its own."""
    if name in ONE_RESULT:
        return [f"{target} := {ONE_RESULT[name].format(i=i)}"]
    count, call = SEVERAL_RESULTS[name]
    results = [f"{target}_{k}" for k in range(count)]
    total = " + ".join(
        f"{weight} * {result}" for weight, result in zip((1.0, 0.5, 0.25), results))
    return [f"[{', '.join(results)}] = {call.format(i=i)}", f"{target} := {total}"]


# Each call three times on a bar by a loop, and once outside it.
PAIRS = HEADER + "".join(line + "\n" for line in (
    *(f"float {side}_{name} = na" for name in NAMES for side in ("in", "out")),
    "for i = 1 to 3",
    *("    " + line for name in NAMES for line in _read(f"in_{name}", name, "i")),
    *(line for name in NAMES for line in _read(f"out_{name}", name, "3")),
))


def _columns(script: str, members, closes, label: str) -> list[list[float]]:
    """The values of each of ``members``, bar by bar."""
    output = run_emitted_tu(
        transpile(script), oracle.per_bar_driver(members, closes=closes),
        opt="-O0", label=label)
    rows = oracle.per_bar_rows(output, len(members), bars=len(closes))
    return [oracle.column(rows, k) for k in range(len(members))]


@pytest.mark.parametrize("script, values", [
    pytest.param(LAST_CALL_COUNTS, LAST_CALL_VALUES, id="the_last_call"),
    pytest.param(EVERY_CALL_COUNTS, EVERY_CALL_VALUES, id="every_call"),
])
def test_which_calls_of_a_bar_count(script, values):
    columns = _columns(script, tuple(values), RISING_CLOSES, "calls_that_count")
    for (name, expected), actual in zip(values.items(), columns):
        assert actual == pytest.approx(expected, rel=1e-9, nan_ok=True), name


def test_a_loop_leaves_the_value_of_the_single_call():
    members = [f"{side}_{name}" for name in NAMES for side in ("in", "out")]
    columns = _columns(PAIRS, members, oracle.CLOSES, "loops_and_single_calls")
    different = []
    for name, inside, outside in zip(NAMES, columns[::2], columns[1::2]):
        assert not all(math.isnan(value) for value in outside), name
        if inside != pytest.approx(outside, rel=1e-9, abs=1e-9, nan_ok=True):
            different.append(name)
    assert not different, different


def test_a_repeated_call_has_a_bar_marker_unless_it_counts_every_call():
    cpp = transpile(PAIRS)
    marked = MARKER.findall(cpp)
    # One for each call in the loop, none for the single calls.
    assert len(marked) == len(NAMES)
    for member in marked:
        assert f"(history_advances_new_bar() ? {member}.compute(" not in cpp
    assert not MARKER.search(transpile(EVERY_CALL_COUNTS))


# A loop reads its start, its step and its list once, on entry. It reads its end or
# its condition again on every pass, and an inner loop's start on every outer pass.
@pytest.mark.parametrize("loop, marked", [
    pytest.param("for i = ta.barssince(close > open) to 0\n    n += 1\n", 0, id="start"),
    pytest.param("for i = 0 to 4 by math.max(ta.barssince(close > open), 1)\n    n += 1\n",
                 0, id="step"),
    pytest.param("for v in array.from(ta.cum(1.0))\n    n += 1\n", 0, id="list"),
    pytest.param("for i = 0 to ta.barssince(close > open)\n    n += 1\n", 1, id="end"),
    pytest.param("while n < ta.barssince(close > open)\n    n += 1\n", 1, id="condition"),
    pytest.param("for i = 1 to 2\n    for k = ta.barssince(close > open) to 0\n        n += 1\n",
                 1, id="inner_start"),
])
def test_a_call_in_a_header_has_a_marker_where_the_loop_reads_it_again(loop, marked):
    cpp = transpile(HEADER + "int n = 0\n" + loop + "plot(n)\n")
    assert len(MARKER.findall(cpp)) == marked
