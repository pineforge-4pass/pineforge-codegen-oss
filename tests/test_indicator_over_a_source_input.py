"""An indicator over a source input whose name doesn't hold the input on each bar.

Such a call can stand inside an expression, as in ``ta.sma(src, 3) + 0``. The converter
works out some of these ahead of the bars and replays the input there. It must not do so
for a ``var``, which keeps the value of its first bar, nor for a name that another line
writes. The first is recorded on TradingView (``fixtures/cgint6_tv/cgint6_var_source``),
the others follow from the order in which a script runs.
"""

from __future__ import annotations

import math

import pytest

from pineforge_codegen import transpile
from tests import _series_sma_oracle as oracle
from tests._compile import run_emitted_tu


def _means(values):
    """The mean of three bars, missing as long as one of them is."""
    return [sum(values[bar - 2:bar + 1]) / 3 if bar > 1 else math.nan
            for bar in range(oracle.BARS)]


INPUT = 'input.source(close, "Source")'
CASES = {
    "nobody writes it": (
        f"src = {INPUT}\nx = ta.sma(src, 3) + 0\n", _means(oracle.CLOSES)),
    "a var keeps its first bar": (
        f"var src = {INPUT}\nx = ta.sma(src, 3) + 0\n", _means(oracle.CLOSES[:1] * oracle.BARS)),
    "a line writes it": (
        f"src = {INPUT}\nsrc := open\nx = ta.sma(src, 3) + 0\n", _means(oracle.OPENS)),
    "a block writes it": (
        f"src = {INPUT}\nif bar_index >= 0\n    src := open\nx = ta.sma(src, 3) + 0\n",
        _means(oracle.OPENS)),
    "a line behind the call writes it": (
        f"src = {INPUT}\nx = ta.sma(src[1], 3) + 0\nsrc := open\n",
        _means((math.nan,) + oracle.OPENS[:-1])),
}


# Only a run that is told no timeframe works calls out ahead of its bars.
TOLD = 'strategy.run(bars.data(), count, "1", "1");'
DRIVERS = {"told its timeframe": oracle.per_bar_driver(["x"])}
DRIVERS["told none"] = DRIVERS["told its timeframe"].replace(TOLD, "strategy.run(bars.data(), count);")


@pytest.mark.parametrize("run", DRIVERS)
@pytest.mark.parametrize("name", CASES)
def test_the_indicator_takes_what_the_name_holds(name, run):
    script, expected = CASES[name]
    assert (TOLD in DRIVERS[run]) == (run == "told its timeframe")
    output = run_emitted_tu(
        transpile('//@version=6\nstrategy("Over a source input")\n' + script),
        DRIVERS[run], opt="-O0", label=name)
    read = [row[0] for row in oracle.per_bar_rows(output, 1)]
    assert read == pytest.approx(expected, nan_ok=True)
