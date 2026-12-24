"""``ta.highest`` / ``ta.lowest`` with a length chosen on each bar.

A length that picks one of two values by a condition is a series length like
any other: the call keeps one history and reads its length on every bar,
through ``pineforge::source::SeriesLowest`` / ``SeriesHighest``. Their rule is
the engine header's (``pineforge/source/pine_ta_length.hpp``): "A series
length re-windows every call". It is TradingView's, replayed in
``tests/test_e2e_ta_dynamic_length.py``. How a script writes the choice does
not matter.
"""

from __future__ import annotations

import math
import re

import pytest

from pineforge_codegen import transpile, transpile_full
from pineforge_codegen.errors import CompileError
from tests._compile import compile_cpp
from tests.test_float_relational_runtime import _compile_and_run


def _series_length_cpp(source: str, *, check_support: bool = True) -> str | None:
    """The C++ of a program whose length changes by bar, which reads it
    through a series class; None when the program is refused."""
    try:
        cpp = transpile(source, check_support=check_support)
    except CompileError:
        return None
    assert re.search(r"pineforge::source::Series(Lowest|Highest) ", cpp), cpp
    return cpp


def _series_call(cpp: str, family: str) -> str:
    """The line that calls the script's one window of ``family``, which reads
    its length on every bar."""
    [member] = re.findall(
        rf"pineforge::source::Series{family}\s+(_ta_\w+_\d+)\s*;", cpp
    )
    assert not _member_periods(cpp, family)
    return next(line for line in cpp.splitlines() if f"{member}.compute(" in line)


def _member_periods(cpp: str, family: str) -> list[int]:
    # A length fixed for the run is a fixed call: its checked fixed-length type.
    names = re.findall(
        rf"pineforge::source::PineFixed{family}\s+(_ta_\w+_\d+)\s*;", cpp
    )
    periods: list[int] = []
    for name in names:
        match = re.search(rf"\b{re.escape(name)}\((\d+)\)", cpp)
        assert match, (name, cpp)
        periods.append(int(match.group(1)))
    return periods


def test_a_length_chosen_between_two_inputs_reads_one_history() -> None:
    src = """//@version=6
strategy("length by regime")
normalSwingLookback = input.int(10, "Normal", minval=1)
highVolSwingLookback = input.int(7, "High Vol", minval=1)
highVolThreshold = input.float(1.2, "Threshold")
regimeFastAtrLen = input.int(14, "Fast Regime ATR", minval=3)
regimeSlowAtrLen = input.int(200, "Slow Regime ATR", minval=50)
fastRegimeAtr = ta.atr(regimeFastAtrLen)
slowRegimeAtr = ta.atr(regimeSlowAtrLen)
volatilityRatio = slowRegimeAtr != 0 ? fastRegimeAtr / slowRegimeAtr : 1.0
activeSwingLookback = volatilityRatio >= highVolThreshold ? highVolSwingLookback : normalSwingLookback
globalLowestLow = ta.lowest(low, activeSwingLookback)
globalHighestHigh = ta.highest(high, activeSwingLookback)
plot(globalLowestLow + globalHighestHigh)
"""

    cpp = transpile(src)

    # pine_ta_length.hpp: "A series length re-windows every call". The call
    # passes the length as the script names it.
    assert (".compute(current_bar_.low, pineforge::source::ta_number(activeSwingLookback))"
            in _series_call(cpp, "Lowest"))
    assert (".compute(current_bar_.high, pineforge::source::ta_number(activeSwingLookback))"
            in _series_call(cpp, "Highest"))


@pytest.mark.parametrize("family,source", [("lowest", "low"), ("highest", "high")])
@pytest.mark.parametrize("aliased", [False, True])
def test_inline_and_aliased_choice_forms_compile(
    family: str, source: str, aliased: bool
) -> None:
    choice = "selected" if aliased else "(bar_index % 2 == 0 ? fastLen : slowLen)"
    alias = (
        "selected = bar_index % 2 == 0 ? fastLen : slowLen\n"
        if aliased else ""
    )
    src = f"""//@version=6
strategy("finite choice form")
fastLen = input.int(2, "Fast", minval=1)
slowLen = input.int(4, "Slow", minval=1)
{alias}value = ta.{family}({source}, {choice})
plot(value)
"""

    cpp = transpile(src)
    cxx_family = "Lowest" if family == "lowest" else "Highest"
    # pine_ta_length.hpp: "A series length re-windows every call".
    assert (f".compute(current_bar_.{source}, pineforge::source::ta_number("
            in _series_call(cpp, cxx_family))
    compile_cpp(cpp, label=f"finite_choice_{family}_{'alias' if aliased else 'inline'}")


def test_one_argument_form_keeps_its_default_source() -> None:
    src = """//@version=6
strategy("finite choice default source")
a = input.int(2, "A", minval=1)
b = input.int(5, "B", minval=1)
n = close > open ? a : b
lo = ta.lowest(n)
hi = ta.highest(n)
plot(lo + hi)
"""

    cpp = transpile(src)
    # pine_ta_length.hpp: "A series length re-windows every call".
    assert (".compute(current_bar_.low, pineforge::source::ta_number(n))"
            in _series_call(cpp, "Lowest"))
    assert (".compute(current_bar_.high, pineforge::source::ta_number(n))"
            in _series_call(cpp, "Highest"))


def test_stable_input_selector_keeps_existing_single_object_route() -> None:
    src = """//@version=6
strategy("stable finite choice")
useShort = input.bool(true, "Use short")
shortLen = input.int(2, "Short", minval=1)
longLen = input.int(4, "Long", minval=1)
n = useShort ? shortLen : longLen
x = ta.lowest(low, n)
plot(x)
"""

    cpp = transpile(src)
    assert len(_member_periods(cpp, "Lowest")) == 1


def test_input_manifest_contains_only_authored_inputs() -> None:
    src = """//@version=6
strategy("finite choice manifest")
shortLen = input.int(2, "Short", minval=1)
longLen = input.int(4, "Long", minval=1)
n = close > open ? shortLen : longLen
x = ta.lowest(low, n)
plot(x)
"""

    full = transpile_full(src)
    assert [item["title"] for item in full["inputs"]] == ["Short", "Long"]


@pytest.mark.parametrize(
    "source",
    [
        # The selected-length alias itself is changed before the call.
        "a = input.int(2, \"A\", minval=1)\nb = input.int(4, \"B\", minval=1)\nn = close > open ? a : b\nn := bar_index % 3 + 1\nx = ta.lowest(low, n)",
        # The condition is written again after the length was chosen.
        "a = input.int(2, \"A\", minval=1)\nb = input.int(4, \"B\", minval=1)\nflip = close > open\nn = flip ? a : b\nflip := not flip\nx = ta.lowest(low, n)",
        # An arm is written after the call.
        "a = input.int(2, \"A\", minval=1)\nb = input.int(4, \"B\", minval=1)\nn = close > open ? a : b\nx = ta.lowest(low, n)\na := 8",
        # A persistent length keeps the choice of its first bar.
        "a = input.int(2, \"A\", minval=1)\nb = input.int(4, \"B\", minval=1)\nvar n = close > open ? a : b\nx = ta.lowest(low, n)",
        # Inputs written in the length itself.
        "x = ta.lowest(low, close > open ? input.int(2, \"A\") : input.int(4, \"B\"))",
        # The arms are declared after the length that reads them.
        "n = close > open ? a : b\na = input.int(2, \"A\", minval=1)\nb = input.int(4, \"B\", minval=1)\nx = ta.lowest(low, n)",
        # So is the condition.
        "a = input.int(2, \"A\", minval=1)\nb = input.int(4, \"B\", minval=1)\nn = flip ? a : b\nflip = close > open\nx = ta.lowest(low, n)",
        # So is a name the condition reads.
        "a = input.int(2, \"A\", minval=1)\nb = input.int(4, \"B\", minval=1)\nflip = close > threshold\nthreshold = input.float(1.0, \"Threshold\")\nn = flip ? a : b\nx = ta.lowest(low, n)",
        # An arm, the length or the condition is declared twice.
        "a = input.int(2, \"A1\", minval=1)\na = input.int(3, \"A2\", minval=1)\nb = input.int(4, \"B\", minval=1)\nn = close > open ? a : b\nx = ta.lowest(low, n)",
        "a = input.int(2, \"A\", minval=1)\nb = input.int(4, \"B\", minval=1)\nn = close > open ? a : b\nn = close < open ? b : a\nx = ta.lowest(low, n)",
        "a = input.int(2, \"A\", minval=1)\nb = input.int(4, \"B\", minval=1)\nflip = close > open\nflip = high > low\nn = flip ? a : b\nx = ta.lowest(low, n)",
        # A function writes an arm.
        "a = input.int(2, \"A\", minval=1)\nb = input.int(4, \"B\", minval=1)\nmutate() =>\n    a := 3\n    a\nn = close > open ? a : b\nx = ta.lowest(low, n)",
        # An arm names another name of an input.
        "base = input.int(2, \"Base\", minval=1)\na = base\nb = input.int(4, \"B\", minval=1)\nn = close > open ? a : b\nx = ta.lowest(low, n)",
        # An arm can be below 1.
        "a = input.int(2, \"A\")\nb = input.int(4, \"B\", minval=1)\nn = close > open ? a : b\nx = ta.lowest(low, n)",
        "a = input.int(2, \"A\", minval=0)\nb = input.int(4, \"B\", minval=1)\nn = close > open ? a : b\nx = ta.lowest(low, n)",
        "a = input.int(2, \"A\", options=[0, 2])\nb = input.int(4, \"B\", minval=1)\nn = close > open ? a : b\nx = ta.lowest(low, n)",
        "n = close > open ? 0 : 4\nx = ta.lowest(low, n)",
        "n = close > open ? -1 : 4\nx = ta.lowest(low, n)",
        # The condition reads a name of a tuple declared after it.
        "a = input.int(2, \"A\", minval=1)\nb = input.int(4, \"B\", minval=1)\nn = flag and close > open ? a : b\n[flag, other] = if true\n    [true, false]\nelse\n    [false, true]\nx = ta.lowest(low, n)",
        # The length or an arm is declared with a type other than int.
        "a = input.int(2, \"A\", minval=1)\nb = input.int(4, \"B\", minval=1)\nfloat n = close > open ? a : b\nx = ta.lowest(low, n)",
        "a = input.int(2, \"A\", minval=1)\nb = input.int(4, \"B\", minval=1)\nbool n = close > open ? a : b\nx = ta.lowest(low, n)",
        "float a = input.int(2, \"A\", minval=1)\nb = input.int(4, \"B\", minval=1)\nn = close > open ? a : b\nx = ta.lowest(low, n)",
        # Conditions that are no comparison: a number, a name, a call.
        "a = input.int(2, \"A\", minval=1)\nb = input.int(4, \"B\", minval=1)\nn = close ? a : b\nx = ta.lowest(low, n)",
        "a = input.int(2, \"A\", minval=1)\nb = input.int(4, \"B\", minval=1)\nflip = close > open\nn = flip ? a : b\nx = ta.lowest(low, n)",
        "a = input.int(2, \"A\", minval=1)\nb = input.int(4, \"B\", minval=1)\nn = ta.crossover(close, open) ? a : b\nx = ta.lowest(low, n)",
        # Comparisons with an operand that is no number, or a call, or a name
        # declared with a type its value does not have.
        "a = input.int(2, \"A\", minval=1)\nb = input.int(4, \"B\", minval=1)\nflag = close > open\nn = flag >= 1 ? a : b\nx = ta.lowest(low, n)",
        "a = input.int(2, \"A\", minval=1)\nb = input.int(4, \"B\", minval=1)\nn = barstate.isconfirmed >= 1 ? a : b\nx = ta.lowest(low, n)",
        "a = input.int(2, \"A\", minval=1)\nb = input.int(4, \"B\", minval=1)\nflag = input.bool(true, \"Flag\")\nn = flag >= close ? a : b\nx = ta.lowest(low, n)",
        "a = input.int(2, \"A\", minval=1)\nb = input.int(4, \"B\", minval=1)\nmode = input.string(\"x\", \"Mode\")\nn = mode >= close ? a : b\nx = ta.lowest(low, n)",
        "a = input.int(2, \"A\", minval=1)\nb = input.int(4, \"B\", minval=1)\nunknown() => close\nn = unknown() >= 1 ? a : b\nx = ta.lowest(low, n)",
        "a = input.int(2, \"A\", minval=1)\nb = input.int(4, \"B\", minval=1)\nfast = input.int(14, \"Fast\", minval=1)\nslow = input.int(20, \"Slow\", minval=1)\nint ratio = ta.atr(fast) / ta.atr(slow)\nn = ratio >= 1.0 ? a : b\nx = ta.lowest(low, n)",
        "a = input.int(2, \"A\", minval=1)\nb = input.int(4, \"B\", minval=1)\nint threshold = input.float(1.2, \"Threshold\")\nn = close >= threshold ? a : b\nx = ta.lowest(low, n)",
        # A name of the script is spelled like a built-in series.
        "a = input.int(2, \"A\", minval=1)\nb = input.int(4, \"B\", minval=1)\ntime = 1\nn = close > open ? a : b\nx = ta.lowest(low, n)",
        "a = input.int(2, \"A\", minval=1)\nb = input.int(4, \"B\", minval=1)\nn = high > open ? a : b\nclose = ta.lowest(low, n)\nx = close",
        # A tuple declares the result's name as well, before or after it.
        "a = input.int(2, \"A\", minval=1)\nb = input.int(4, \"B\", minval=1)\nn = close > open ? a : b\n[x, z] = if true\n    [1.0, 2.0]\nelse\n    [2.0, 1.0]\nx = ta.lowest(low, n)",
        "a = input.int(2, \"A\", minval=1)\nb = input.int(4, \"B\", minval=1)\nn = close > open ? a : b\nx = ta.lowest(low, n)\n[x, z] = if true\n    [1.0, 2.0]\nelse\n    [2.0, 1.0]",
        # The result is declared with a type other than float, or twice.
        "a = input.int(2, \"A\", minval=1)\nb = input.int(4, \"B\", minval=1)\nn = close > open ? a : b\nint x = ta.lowest(low, n)",
        "a = input.int(2, \"A\", minval=1)\nb = input.int(4, \"B\", minval=1)\nn = close > open ? a : b\nbool x = ta.lowest(low, n)",
        "a = input.int(2, \"A\", minval=1)\nb = input.int(4, \"B\", minval=1)\nn = close > open ? a : b\nstring x = ta.lowest(low, n)",
        "a = input.int(2, \"A\", minval=1)\nb = input.int(4, \"B\", minval=1)\nn = close > open ? a : b\nx = 0.0\nx = ta.lowest(low, n)",
        "a = input.int(2, \"A\", minval=1)\nb = input.int(4, \"B\", minval=1)\nn = close > open ? a : b\nx = ta.lowest(low, n)\nx = 0.0",
    ],
)
def test_every_written_form_is_refused_or_takes_the_series_route(source: str) -> None:
    _series_length_cpp(
        f'//@version=6\nstrategy("mutation guard")\n{source}\nplot(x)\n')


@pytest.mark.parametrize("shadowed", ["close", "time"])
def test_shadowed_numeric_builtin_is_compared_with_its_declared_type(
    shadowed: str,
) -> None:
    # The comparison is invalid as written (bool against int): the operator
    # typing relation refuses it there.
    src = f"""//@version=6
strategy("finite choice builtin shadow")
a = input.int(2, "A", minval=1)
b = input.int(4, "B", minval=1)
bool {shadowed} = input.bool(true, "Shadow")
n = {shadowed} >= 1 ? a : b
x = ta.lowest(low, n)
plot(x)
"""

    with pytest.raises(CompileError, match="cannot combine bool and int"):
        transpile(src)


@pytest.mark.parametrize("qualifier", ["var", "varip"])
def test_persistent_result_takes_the_series_route(qualifier: str) -> None:
    src = f"""//@version=6
strategy("finite choice persistent result")
a = input.int(2, "A", minval=1)
b = input.int(4, "B", minval=1)
n = close > open ? a : b
{qualifier} float x = ta.lowest(low, n)
plot(x)
"""

    # ``varip`` shares ``var``'s declaration lowering.
    assert _series_length_cpp(src, check_support=False) is not None


@pytest.mark.parametrize("shadowed", ["ta", "input"])
def test_shadowed_namespace_is_refused_or_takes_the_series_route(
    shadowed: str,
) -> None:
    src = f"""//@version=6
strategy("finite choice namespace shadow")
a = input.int(2, "A", minval=1)
b = input.int(4, "B", minval=1)
{shadowed} = close
n = close > open ? a : b
x = ta.lowest(low, n)
plot(x)
"""

    _series_length_cpp(src)


def test_positive_options_domains_are_admitted() -> None:
    src = """//@version=6
strategy("finite choice positive options")
a = input.int(2, "A", options=[1, 2])
b = input.int(4, "B", options=[3, 4])
n = close > open ? a : b
x = ta.lowest(low, n)
plot(x)
"""

    cpp = transpile(src)
    # pine_ta_length.hpp: "A series length re-windows every call".
    assert "pineforge::source::ta_number(n)" in _series_call(cpp, "Lowest")
    compile_cpp(cpp, label="finite_choice_positive_options")


def test_explicit_int_choice_and_arm_aliases_are_admitted() -> None:
    src = """//@version=6
strategy("finite choice explicit int")
int a = input.int(2, "A", minval=1)
int b = input.int(4, "B", minval=1)
int n = close > open ? a : b
x = ta.lowest(low, n)
plot(x)
"""

    cpp = transpile(src)
    # pine_ta_length.hpp: "A series length re-windows every call".
    assert "pineforge::source::ta_number(n)" in _series_call(cpp, "Lowest")
    compile_cpp(cpp, label="finite_choice_explicit_int")


def test_explicit_float_extrema_result_is_admitted() -> None:
    src = """//@version=6
strategy("finite choice explicit float result")
int a = input.int(2, "A", minval=1)
int b = input.int(4, "B", minval=1)
int n = close > open ? a : b
float x = ta.lowest(low, n)
plot(x)
"""

    cpp = transpile(src)
    # pine_ta_length.hpp: "A series length re-windows every call".
    assert "pineforge::source::ta_number(n)" in _series_call(cpp, "Lowest")
    compile_cpp(cpp, label="finite_choice_explicit_float_result")


@pytest.mark.parametrize(
    "source",
    [
        # Arbitrary, unbounded series length.
        "n = ta.barssince(close > open)\nx = ta.lowest(low, n)",
        # One arm is itself a value of the bar.
        "a = input.int(2, \"A\")\nn = close > open ? a : int(ta.atr(3))\nx = ta.lowest(low, n)",
        # The source is an expression.
        "a = input.int(2, \"A\")\nb = input.int(4, \"B\")\nn = close > open ? a : b\nx = ta.lowest(low + 0.0, n)",
        # The source is another series: a built-in one, a name written again,
        # or a name of the script spelled like the default source.
        "a = input.int(2, \"A\", minval=1)\nb = input.int(4, \"B\", minval=1)\nn = close > open ? a : b\nx = ta.lowest(close, n)",
        "a = input.int(2, \"A\", minval=1)\nb = input.int(4, \"B\", minval=1)\nn = close > open ? a : b\nx = ta.highest(open, n)",
        "a = input.int(2, \"A\", minval=1)\nb = input.int(4, \"B\", minval=1)\nsrc = low\nsrc := close\nn = close > open ? a : b\nx = ta.lowest(src, n)",
        "a = input.int(2, \"A\", minval=1)\nb = input.int(4, \"B\", minval=1)\nlow = close\nn = close > open ? a : b\nx = ta.lowest(low, n)",
        "a = input.int(2, \"A\", minval=1)\nb = input.int(4, \"B\", minval=1)\n[low, other] = if true\n    [close, open]\nelse\n    [open, close]\nn = close > open ? a : b\nx = ta.lowest(low, n)",
        "a = input.int(2, \"A\", minval=1)\nb = input.int(4, \"B\", minval=1)\n[high, other] = if true\n    [close, open]\nelse\n    [open, close]\nn = close > open ? a : b\nx = ta.highest(high, n)",
    ],
)
def test_unbounded_lengths_and_other_sources_take_the_series_route(source: str) -> None:
    cpp = _series_length_cpp(
        f'//@version=6\nstrategy("negative")\n{source}\nplot(x)\n')
    assert cpp is not None
    compile_cpp(cpp, label="series_length_route")


def test_other_families_keep_their_simple_length_contract() -> None:
    # TradingView refuses a series length for ta.ema at compile time (CE10123,
    # "a 'simple int' is expected"), so PineForge still refuses it.
    with pytest.raises(CompileError, match="simple parameter 'length'"):
        transpile('//@version=6\nstrategy("negative")\na = input.int(2, "A")\n'
                  'b = input.int(4, "B")\nn = close > open ? a : b\n'
                  'x = ta.ema(close, n)\nplot(x)\n')


_RUNTIME_PINE = """//@version=6
strategy("finite choice runtime")
fastLen = input.int(2, "Fast", minval=1)
slowLen = input.int(4, "Slow", minval=1)
selected = bar_index % 2 == 0 ? fastLen : slowLen
lo = ta.lowest(low, selected)
hi = ta.highest(high, selected)

var float lo2 = na
var float hi2 = na
var float lo3 = na
var float hi3 = na
var float lo4 = na
var float hi4 = na
var float lo5 = na
var float hi5 = na
if bar_index == 2
    lo2 := lo
    hi2 := hi
if bar_index == 3
    lo3 := lo
    hi3 := hi
if bar_index == 4
    lo4 := lo
    hi4 := hi
if bar_index == 5
    lo5 := lo
    hi5 := hi
"""


_RUNTIME_DRIVER = r"""
#include <iomanip>
#include <iostream>

int main() {
    const double highs[] = {10, 12, 11, 15, 13, 14};
    const double lows[] = {5, 4, 6, 3, 7, 2};
    Bar bars[6];
    for (int i = 0; i < 6; ++i) {
        const double mid = (highs[i] + lows[i]) / 2.0;
        bars[i] = Bar{mid, highs[i], lows[i], mid, 1.0,
                      static_cast<int64_t>(i) * 900000};
    }

    GeneratedStrategy strategy;
    strategy.run(bars, 6);
    std::cout << std::setprecision(17)
              << strategy.lo2 << '\t' << strategy.hi2 << '\t'
              << strategy.lo3 << '\t' << strategy.hi3 << '\t'
              << strategy.lo4 << '\t' << strategy.hi4 << '\t'
              << strategy.lo5 << '\t' << strategy.hi5 << '\n';
    return 0;
}
"""


def test_runtime_alternating_lengths_read_one_history() -> None:
    cpp = transpile(_RUNTIME_PINE)
    stdout = _compile_and_run(cpp + _RUNTIME_DRIVER)
    observed = tuple(float(value) for value in stdout.strip().split("\t"))
    assert observed == (4.0, 12.0, 3.0, 15.0, 3.0, 15.0, 2.0, 15.0)
    assert all(math.isfinite(value) for value in observed)


_LONG_INACTIVE_PINE = """//@version=6
strategy("finite choice long inactive runtime")
shortLen = input.int(2, "Short", minval=1)
longLen = input.int(5, "Long", minval=1)
selected = bar_index < 6 ? shortLen : longLen
lo = ta.lowest(low, selected)
reverseSelected = bar_index < 6 ? longLen : shortLen
reverseLo = ta.lowest(low, reverseSelected)
equalSelected = bar_index % 2 == 0 ? 3 : 3
equalLo = ta.lowest(low, equalSelected)

var float early0 = na
var float early1 = na
var float beforeFlip = na
var float afterFlip = na
var float reverseAfterFlip = na
var float equalAfterFlip = na
if bar_index == 0
    early0 := lo
if bar_index == 1
    early1 := lo
if bar_index == 5
    beforeFlip := lo
if bar_index == 6
    afterFlip := lo
    reverseAfterFlip := reverseLo
    equalAfterFlip := equalLo
"""


_LONG_INACTIVE_DRIVER = r"""
#include <iomanip>
#include <iostream>

int main() {
    const double lows[] = {9, 8, 1, 7, 6, 5, 4};
    Bar bars[7];
    for (int i = 0; i < 7; ++i) {
        bars[i] = Bar{lows[i] + 1.0, lows[i] + 2.0, lows[i],
                      lows[i] + 1.0, 1.0,
                      static_cast<int64_t>(i) * 900000};
    }

    GeneratedStrategy strategy;
    strategy.run(bars, 7);
    std::cout << std::setprecision(17)
              << strategy.early0 << '\t' << strategy.early1 << '\t'
              << strategy.beforeFlip << '\t' << strategy.afterFlip << '\t'
              << strategy.reverseAfterFlip << '\t'
              << strategy.equalAfterFlip << '\n';
    return 0;
}
"""


def test_runtime_longer_length_reads_older_bars_after_a_late_flip() -> None:
    cpp = transpile(_LONG_INACTIVE_PINE)
    stdout = _compile_and_run(cpp + _LONG_INACTIVE_DRIVER)
    observed = tuple(float(value) for value in stdout.strip().split("\t"))
    # Pin the engine's first-bar na warmup and first available value.  After six
    # bars of the short length, the long one at once reads the last five bars.
    assert math.isnan(observed[0])
    assert observed[1:] == (8.0, 5.0, 1.0, 4.0, 4.0)
