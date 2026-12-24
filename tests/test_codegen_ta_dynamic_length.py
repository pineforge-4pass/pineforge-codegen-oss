"""The C++ of a ``ta.*`` call whose length (or supertrend factor) the
constructor cannot take -- neither a compile-time constant nor an
input/timeframe expression the runtime reset re-reads.

TradingView answers such a call by its Pine qualifier; the
rules and their tapes are in the engine header
``pineforge/source/pine_ta_length.hpp`` and the replays in
``tests/test_e2e_ta_dynamic_length.py``):

* ta.supertrend: ``pineforge::source::PineSupertrend``, factor and atrPeriod
  passed on the call and read on its first execution;
* series leftbars or rightbars, ta.pivothigh / ta.pivotlow:
  ``pineforge::source::SeriesPivotHigh`` / ``SeriesPivotLow``, both strengths
  passed on every call;
* simple length (fixed for the run) of any family, however the script makes it:
  worked out once, when the run is set up (``prepare_script_run``), for the
  class of a constant length, which keeps its reset and its sweep where it
  checks the length itself;
* such a length where the class takes any, one known only at the call's own
  line, between two writes of its name, and in a request one that reads the
  symbol, which is the requested one there:
  ``pineforge::source::FirstCallBound<class>``, the constant-length class built
  on the call's first execution, the length checked by ``simple_ta_length``
  (``tests/test_constant_folding.py``);
* series length of ta.highest, ta.sma and the other window functions
  TradingView compiles that way (ta.percentile_nearest_rank, ta.wma, ta.stdev,
  ...): the function's ``pineforge::source::Series*`` class, the length passed
  last on every call (``tests/test_ta_series_length_classes.py``);
* series length of another family: still refused (TradingView refuses it for
  the recursive ones).

Constant- and input-length calls keep their constructor cadence; EMA-family
objects use the paired checked source adapters for every qualifier.
"""

from __future__ import annotations

import functools
import math
import re
from pathlib import Path

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.errors import CompileError
from tests import _series_sma_oracle as oracle
from tests._compile import compile_cpp, run_emitted_tu
from tests._checked_ta_cpp import with_checked_ta, with_pine_source_ta, without_ordered_na_predicate
from tests._e2e import reference_codegen, transpile_json
from tests._legacy_cpp import (
    legacy_tickerid_cpp,
    without_loop_watchdog, without_restore_script_state, without_trade_history_policy,
)


# Accepted scaffold for whole-C++ noninterference only; historical semantic
# and compile comparisons keep their separate pre-feature references.
CPP_IDENTITY_REFERENCE = "1e6eb83354b74ede1326fe55e576e91ea81f156b"


def _member_type(cpp: str, member: str) -> str:
    match = re.search(rf"^\s*(\S.*?)\s+{re.escape(member)};$", cpp, re.M)
    assert match, member
    return match.group(1)


def _members(cpp: str, cpp_type: str) -> list[str]:
    return re.findall(rf"^\s*{re.escape(cpp_type)}\s+(\w+);$", cpp, re.M)


def _set_up(cpp: str) -> str:
    """The function that sets a run up, before its first bar."""
    return cpp.split("void prepare_script_run(", 1)[1].split("\n    }", 1)[0]


def _reset(cpp: str, member: str) -> str:
    """The statement that builds an indicator on its first use."""
    reset = cpp.split("if (!_ta_initialized_) {\n", 1)[1].split("_ta_initialized_ = true;", 1)[0]
    [statement] = [part for part in re.split(r"^ {12}(?=_)", reset, flags=re.M)
                   if part.startswith(f"{member} = ")]
    return statement


def _first_call(cpp: str, member: str) -> str:
    """The indicator that a call builds when it runs for the first time."""
    return cpp.split(f"{member}.compute([&]() {{ return ", 1)[1].split(
        f"{member}.recompute(", 1)[0]


def _percentile_compute_line(cpp: str) -> str:
    return next(
        line for line in cpp.splitlines()
        if "_ta_percentile_nearest_rank_" in line and ".compute(" in line
    )


def test_series_percentile_loop_length_uses_the_engine_series_class() -> None:
    src = """//@version=6
strategy("repro")
length = input.int(20, "Length")
float acc = 0.0
for len = 2 to 4
    acc += ta.percentile_nearest_rank(close, len, 50)
plot(acc)
"""
    cpp = transpile(src)
    assert _members(cpp, "pineforge::source::SeriesPercentileNearest")
    line = _percentile_compute_line(cpp)
    # The length stands last, as in every class for one that changes.
    assert re.search(r"\.compute\([^,\n]+, [^,\n]+, pineforge::source::ta_number\(len\)\)", line), line


def test_series_percentile_loop_counter_shadows_same_named_input() -> None:
    src = """//@version=6
strategy("shadowed percentile")
length = input.int(20, "Length")
float acc = 0.0
for length = 2 to 4
    acc += ta.percentile_nearest_rank(close, length, 50)
plot(acc)
"""
    cpp = transpile(src)
    line = _percentile_compute_line(cpp)
    assert "pineforge::source::ta_number(length)" in line
    assert 'get_input_int("Length"' not in line


def test_series_percentile_keeps_the_ema_refusal() -> None:
    cases = (
        (
            "ta.ema(close, length)",
            "PF-E5009",
            "ta::EMA",
            "",
        ),
    )
    reason = (
        "it is neither a compile-time constant nor derived from an input, so "
        "PineForge cannot size the indicator buffer."
    )
    for call, code, name, suffix in cases:
        src = (
            '//@version=6\nstrategy("refused loop length")\n'
            "float out = 0.0\n"
            "for length = 2 to 4\n"
            f"    out += {call}\n"
            "plot(out)\n"
        )
        with pytest.raises(CompileError) as caught:
            transpile(src)
        diagnostic = caught.value.diagnostics[0]
        assert diagnostic.code == code
        expected = (
            f"Unsupported TA constructor length 'length' for {name}: {reason}"
        )
        if suffix:
            expected += f" {suffix}"
        assert diagnostic.message == expected


def test_series_sma_loop_length_reads_the_loop_counter() -> None:
    # Same script bytes as the former ta.sma arm of the refusal test above.
    src = (
        '//@version=6\nstrategy("refused loop length")\n'
        "float out = 0.0\n"
        "for length = 2 to 4\n"
        "    out += ta.sma(close, length)\n"
        "plot(out)\n"
    )
    cpp = transpile(src)
    [member] = _members(cpp, "_PFSeriesSma")
    line = _compute_line(cpp, member)
    assert "current_bar_.close" in line
    assert "pineforge::source::ta_number(length)" in line
    compile_cpp(cpp, label="series_sma_loop_length")


def test_series_length_extremes_take_the_series_classes() -> None:
    src = """//@version=6
strategy("series extremes")
up = ta.crossover(close, ta.sma(close, 9))
n = math.max(1, ta.barssince(up) + 1)
lo = ta.lowest(low, n)
hi = ta.highest(n)
lob = ta.lowestbars(n)
hib = ta.highestbars(high, n)
if close > open and ta.lowest(close, n) < open
    strategy.entry("L", strategy.long)
plot(lo + hi + lob + hib)
"""
    cpp = transpile(src)
    assert "#include <pineforge/source/pine_ta_length.hpp>" in cpp
    assert len(_members(cpp, "pineforge::source::SeriesLowest")) == 2
    assert len(_members(cpp, "pineforge::source::SeriesHighest")) == 1
    assert len(_members(cpp, "pineforge::source::SeriesLowestBars")) == 1
    assert len(_members(cpp, "pineforge::source::SeriesHighestBars")) == 1
    # The one-argument forms keep their default source; the length is read on
    # the bar, compute and recompute alike.
    assert re.search(r"\.compute\(current_bar_\.high, pineforge::source::ta_number\(", cpp)
    assert re.search(r"\.recompute\(current_bar_\.low, pineforge::source::ta_number\(", cpp)
    # No constructor argument and no precalculated series for these sites.
    assert not re.search(r"_ta_(lowest|highest)\w*_\d+\(", cpp.split("GeneratedStrategy()")[1].split("{")[0])
    assert "_precalc__ta_lowest" not in cpp
    compile_cpp(cpp, label="series_extremes")


# ta.pivothigh / ta.pivotlow with a leftbars or rightbars that is a value of
# each bar. TradingView declares both strengths series for both overloads; the
# call used to be refused ("Unsupported TA constructor length"), because the
# constructor of ta::PivotHigh / ta::PivotLow fixes both strengths for the run.
_SERIES_PIVOT_CLASSES = {
    "pivothigh": "pineforge::source::SeriesPivotHigh",
    "pivotlow": "pineforge::source::SeriesPivotLow",
}
_PIVOT_DEFAULT_SOURCE = {"pivothigh": "high", "pivotlow": "low"}


@pytest.mark.parametrize("function", ["pivothigh", "pivotlow"])
def test_series_pivot_strengths_take_the_per_bar_class(function: str) -> None:
    field = _PIVOT_DEFAULT_SOURCE[function]
    src = f"""//@version=6
strategy("series pivot strengths")
n = 1 + bar_index % 2
p = ta.{function}(1, n)
q = ta.{function}(close, n, 2)
plot(p + q)
"""
    cpp = transpile(src)
    first, second = _members(cpp, _SERIES_PIVOT_CLASSES[function])
    # The two-argument form keeps its default source; both strengths are
    # passed on every call, compute and recompute alike.
    implicit = _compute_line(cpp, first)
    assert f"{first}.compute(current_bar_.{field}, pineforge::source::ta_number(" in implicit
    assert f"{first}.recompute(current_bar_.{field}, pineforge::source::ta_number(" in implicit
    assert implicit.count("pineforge::source::ta_number(n)") == 2
    assert implicit.count("pineforge::source::ta_number(") == 4
    explicit = _compute_line(cpp, second)
    assert f"{second}.compute(current_bar_.close, pineforge::source::ta_number(n), " in explicit
    assert explicit.count("pineforge::source::ta_number(") == 4
    # No constructor argument, no fixed-strength class and no precalculated
    # series for these sites.
    assert not re.search(
        rf"_ta_{function}_\d+\(", cpp.split("GeneratedStrategy()")[1].split("{")[0])
    assert not re.search(r"ta::Pivot(?:High|Low)\s+_ta_", cpp)
    assert f"_precalc__ta_{function}" not in cpp
    assert "#include <pineforge/source/pine_ta_length.hpp>" in cpp


def test_a_var_pivot_strength_is_read_on_every_call() -> None:
    # A script-level ``var`` written on the bar is a series strength too: the
    # call reads it each time instead of sizing a constructor from it.
    src = """//@version=6
strategy("var pivot strength")
var int pivotStrength = 2
pivotStrength := close > open ? 1 : 2
x = ta.pivothigh(high, pivotStrength, pivotStrength)
plot(x)
"""
    cpp = transpile(src)
    [member] = _members(cpp, _SERIES_PIVOT_CLASSES["pivothigh"])
    line = _compute_line(cpp, member)
    assert f"{member}.compute(current_bar_.high, pineforge::source::ta_number(" in line
    assert len(re.findall(
        r"pineforge::source::ta_number\([^,]*\bpivotStrength\b[^,]*\)", line)) == 4
    assert not re.search(r"ta::PivotHigh\s+_ta_", cpp)


def test_constant_pivot_strengths_keep_the_constructor_class() -> None:
    # The per-bar classes stay out of every other script: a constant or input
    # strength keeps ta::PivotHigh / ta::PivotLow.
    src = """//@version=6
strategy("constant pivot strengths")
len = input.int(3, "Strength")
p = ta.pivothigh(2, 2)
q = ta.pivotlow(low, len, len)
plot(p + q)
"""
    cpp = transpile(src)
    assert re.search(r"ta::PivotHigh\s+_ta_pivothigh_\d+;", cpp)
    assert re.search(r"ta::PivotLow\s+_ta_pivotlow_\d+;", cpp)
    assert "SeriesPivot" not in cpp


def test_a_request_security_copy_takes_the_per_bar_pivot_class() -> None:
    # The requested copy reads its strengths on every requested bar, with the
    # requested bar's high / low as the source of both overloads.
    src = """//@version=6
strategy("security pivot strengths")
n = math.max(1, ta.barssince(close > open) + 1)
ph = request.security(syminfo.tickerid, "60", ta.pivothigh(high, 1, n))
pl = request.security(syminfo.tickerid, "60", ta.pivotlow(n, 1))
plot(ph + pl)
"""
    cpp = transpile(src)
    high = re.search(r"source::SeriesPivotHigh\s+(_sec\d+__ta_pivothigh_\d+);", cpp)
    low = re.search(r"source::SeriesPivotLow\s+(_sec\d+__ta_pivotlow_\d+);", cpp)
    assert high and low
    assert re.search(
        rf"{high.group(1)}\.compute\(bar\.high, pineforge::source::ta_number\(", cpp)
    assert re.search(
        rf"{low.group(1)}\.compute\(bar\.low, pineforge::source::ta_number\(", cpp)
    compile_cpp(cpp, label="security_pivot_strengths")


def test_a_callable_clone_takes_the_per_bar_pivot_class_per_call_site() -> None:
    src = """//@version=6
strategy("pivot clones")
pivotOf(n) => ta.pivothigh(high, n, n)
fixed = pivotOf(5)
dynamic = pivotOf(math.max(1, ta.barssince(close > open) + 1))
plot(fixed + dynamic)
"""
    cpp = transpile(src)
    # The constant clone keeps its constructor; the series one reads its
    # argument on every call.
    assert re.search(r"ta::PivotHigh\s+_ta_pivothigh_\w+;", cpp)
    assert _members(cpp, _SERIES_PIVOT_CLASSES["pivothigh"])
    compile_cpp(cpp, label="pivot_clones")


_SERIES_PIVOT_VALUE_DRIVER = r"""
#include <iostream>

int main() {
    const double prices[] = {@PRICES@};
    const std::size_t total = sizeof(prices) / sizeof(prices[0]);
    std::vector<pineforge::Bar> bars(total);
    for (std::size_t i = 0; i < total; ++i) {
        bars[i].open = bars[i].high = bars[i].low = bars[i].close = prices[i];
        bars[i].volume = 1.0;
        bars[i].timestamp = 1704067200000LL + static_cast<long long>(i) * 60000LL;
    }
    GeneratedStrategy strategy;
    strategy.run(bars.data(), bars.size(), "1", "1");
    if (!strategy.last_error().empty()) {
        std::cerr << strategy.last_error() << "\n";
        return 14;
    }
    std::cout << strategy.implicit_trace << "\n" << strategy.explicit_trace << "\n"
              << strategy.fixed_trace << "\n";
    return 0;
}
"""

# Invented bars with open = high = low = close. ``n = 1 + bar_index % 2`` is
# 1, 2, 1, 2, ... A bar's window is the last left + right + 1 prices, left and
# right being the bar's own. It answers the highest of them (pivothigh; the
# lowest for pivotlow) where that price stands exactly ``right`` bars back,
# the newest of equal ones, and na elsewhere; it answers na while fewer than
# left + right + 1 bars exist. str.tostring prints na as NaN. The last column
# is a constant (1, 1) call on the same bars: where it differs from the first
# two, a lowering that froze the strength at 1 fails.
#
# right = n, left = 1, prices 2 6 3 5 2 7 4 (pivothigh):
#   bar 2 (right 1): 2 6 3, 6 is one bar back                       -> 6
#   bar 3 (right 2): 2 6 3 5, 6 is two bars back                    -> 6
#   bar 4 (right 1): 3 5 2, 5 is one bar back                       -> 5
#   bar 5 (right 2): 3 5 2 7, 7 is this bar's                       -> na
#   bar 6 (right 1): 2 7 4, 7 is one bar back                       -> 7
#   constant (1, 1): bar 3 has 6 3 5, and 6 is two bars back -> na; bar 5
#   has 5 2 7, and 7 is this bar's -> na.
# left = n, right = 1, prices 3 8 5 2 4 1 7 2 6 (pivothigh):
#   bar 2 (left 1): 3 8 5, 8 is one bar back                        -> 8
#   bar 3 (left 2): 3 8 5 2, 8 is two bars back                     -> na
#   bar 4 (left 1): 5 2 4, 5 is two bars back                       -> na
#   bar 5 (left 2): 5 2 4 1, 5 is three bars back                   -> na
#   bar 6 (left 1): 4 1 7, 7 is this bar's                          -> na
#   bar 7 (left 2): 4 1 7 2, 7 is one bar back                      -> 7
#   bar 8 (left 1): 7 2 6, 7 is two bars back                       -> na
#   constant (1, 1): bar 5 has 2 4 1, and 4 is one bar back -> 4.
# The pivotlow rows are the same bars mirrored (price -> 10 - price).
_SERIES_PIVOT_VALUE_CASES = {
    "pivothigh-right": (
        "pivothigh", "1, n", (2, 6, 3, 5, 2, 7, 4),
        "NaN,NaN,6,6,5,NaN,7,", "NaN,NaN,6,NaN,5,NaN,7,"),
    "pivotlow-right": (
        "pivotlow", "1, n", (8, 4, 7, 5, 8, 3, 6),
        "NaN,NaN,4,4,5,NaN,3,", "NaN,NaN,4,NaN,5,NaN,3,"),
    "pivothigh-left": (
        "pivothigh", "n, 1", (3, 8, 5, 2, 4, 1, 7, 2, 6),
        "NaN,NaN,8,NaN,NaN,NaN,NaN,7,NaN,", "NaN,NaN,8,NaN,NaN,4,NaN,7,NaN,"),
    "pivotlow-left": (
        "pivotlow", "n, 1", (7, 2, 5, 8, 6, 9, 3, 8, 4),
        "NaN,NaN,2,NaN,NaN,NaN,NaN,3,NaN,", "NaN,NaN,2,NaN,NaN,6,NaN,3,NaN,"),
}


@pytest.mark.parametrize("case", sorted(_SERIES_PIVOT_VALUE_CASES))
def test_series_pivot_values_follow_each_bars_strengths(case: str) -> None:
    function, strengths, prices, expected, constant = _SERIES_PIVOT_VALUE_CASES[case]
    field = _PIVOT_DEFAULT_SOURCE[function]
    src = (
        '//@version=6\nstrategy("series pivot values")\n'
        "n = 1 + bar_index % 2\n"
        f"p = ta.{function}({strengths})\n"
        f"q = ta.{function}({field}, {strengths})\n"
        f"steady = ta.{function}(1, 1)\n"
        'var string implicit_trace = ""\n'
        'var string explicit_trace = ""\n'
        'var string fixed_trace = ""\n'
        'implicit_trace := implicit_trace + str.tostring(p, "#.##") + ","\n'
        'explicit_trace := explicit_trace + str.tostring(q, "#.##") + ","\n'
        'fixed_trace := fixed_trace + str.tostring(steady, "#.##") + ","\n'
        "plot(p + q + steady)\n"
    )
    cpp = transpile(src)
    assert len(_members(cpp, _SERIES_PIVOT_CLASSES[function])) == 2
    output = run_emitted_tu(
        cpp,
        _SERIES_PIVOT_VALUE_DRIVER.replace(
            "@PRICES@", ", ".join(str(price) for price in prices)),
        opt="-O0", label=f"series_pivot_values_{case}",
    )
    assert output == f"{expected}\n{expected}\n{constant}\n"


# Strengths of 1, once as a value of each bar (``k``) and once written: the
# answers are the same. TradingView's rule for a missing source and a skipped
# bar was recorded with written strengths. The window is the last
# 1 + 1 + 1 = 3 numbers the call was given; a missing value takes no place
# among them, and the bars back are the chart's, not the call's.
#
# Every bar reached, closes 2 6 9 3 1 5 9 4 2, the source na on bars 2 and 6:
#   bar 2: 2 6 so far, 6 is one bar back                            -> 6
#   bar 3: 2 6 3, 6 is two bars back                                -> na
#   bar 4: 6 3 1, 6 is three bars back                              -> na
#   bar 5: 3 1 5, 5 is this bar's                                   -> na
#   bar 6: 3 1 5 again, 5 is one bar back                           -> 5
#   bar 7: 1 5 4, 5 is two bars back                                -> na
#   bar 8: 5 4 2, 5 is three bars back                              -> na
# Bars 3 and 7 skipped, closes 2 3 8 9 5 9 4 9 1:
#   bar 2: 2 3 8, 8 is this bar's                                   -> na
#   bar 4: 3 8 5, 8 is one call but two bars back                   -> na
#   bar 5: 8 5 9, 9 is this bar's                                   -> na
#   bar 6: 5 9 4, 9 is one bar back                                 -> 9
#   bar 8: 9 4 1, 9 is three bars back                              -> na
# ta.pivotlow gets 10 - source, the same bars upside down.
_STEADY_PIVOT_CASES = {
    "missing-values": (
        (2, 6, 9, 3, 1, 5, 9, 4, 2),
        "bar_index == 2 or bar_index == 6 ? na : close", "bar_index >= 0",
        "NaN,NaN,6,NaN,NaN,NaN,5,NaN,NaN,"),
    "skipped-bars": (
        (2, 3, 8, 9, 5, 9, 4, 9, 1),
        "close", "bar_index != 3 and bar_index != 7",
        "NaN,NaN,NaN,NaN,NaN,NaN,9,NaN,NaN,"),
}


@pytest.mark.parametrize("case", sorted(_STEADY_PIVOT_CASES))
def test_steady_pivot_strengths_answer_like_written_ones(case: str) -> None:
    prices, source, reached, expected = _STEADY_PIVOT_CASES[case]
    src = (
        '//@version=6\nstrategy("steady pivot strengths")\n'
        "k = bar_index < 0 ? 2 : 1\n"
        f"float src = {source}\n"
        "float top = na\nfloat bottom = na\nfloat written = na\n"
        f"if {reached}\n"
        "    top := ta.pivothigh(src, k, k)\n"
        "    bottom := 10 - ta.pivotlow(10 - src, k, k)\n"
        "    written := ta.pivothigh(src, 1, 1)\n"
        'var string implicit_trace = ""\n'
        'var string explicit_trace = ""\n'
        'var string fixed_trace = ""\n'
        'implicit_trace := implicit_trace + str.tostring(top, "#.##") + ","\n'
        'explicit_trace := explicit_trace + str.tostring(bottom, "#.##") + ","\n'
        'fixed_trace := fixed_trace + str.tostring(written, "#.##") + ","\n'
        "plot(top + bottom + written)\n"
    )
    cpp = transpile(src)
    for cpp_type in _SERIES_PIVOT_CLASSES.values():
        assert len(_members(cpp, cpp_type)) == 1
    output = run_emitted_tu(
        cpp,
        _SERIES_PIVOT_VALUE_DRIVER.replace(
            "@PRICES@", ", ".join(str(price) for price in prices)),
        opt="-O0", label=f"steady_pivot_values_{case}",
    )
    assert output == f"{expected}\n" * 3


def test_simple_lengths_are_worked_out_when_the_run_is_set_up() -> None:
    src = """//@version=6
strategy("simple lengths")
preset = input.string("Custom", "Preset", options=["Custom", "Fast"])
base = input.int(14, "Base")
isCrypto = str.contains(str.upper(syminfo.ticker), "BTC") or syminfo.type == "crypto"
len = isCrypto ? 9 : base
lenP = preset == "Fast" ? 5 : base
r = ta.rsi(close, len)
e = ta.ema(close, lenP)
m = ta.rma(close, len)
a = ta.atr(len)
[p, q, adx] = ta.dmi(len, lenP)
[mc, sg, hs] = ta.macd(close, len, lenP * 2, 9)
w = ta.wma(close, len)
s = ta.sma(close, len) + 0
total = math.sum(close, len)
lo = ta.lowest(low, len)
plot(r + e + m + a + adx + mc + w + s + total + lo)
"""
    cpp = transpile(src)
    # The text moved with the rule, no value did: no bar changes these
    # lengths, so they no longer wait for the call's first execution. They
    # are worked out once, before the run, and the class of a constant length
    # takes them in its reset and in the sweep.
    for cls in ("pineforge::source::PineFixedRsi", "pineforge::source::PineFixedRma",
                "pineforge::source::PineFixedAtr", "pineforge::source::PineFixedDmi",
                "pineforge::source::PineMacd", "pineforge::source::PineFixedMathSum",
                "pineforge::source::PineFixedSma",
                "pineforge::source::PineFixedLowest"):
        [member] = _members(cpp, cls)
        assert _reset(cpp, member).startswith(f"{member} = {cls}(_pf_ta_arg0{member}"), cls
    # The class of ta.wma takes any length, so the call's first execution
    # checks the one that was worked out.
    assert re.findall(r"FirstCallBound<(.*)> _ta_", cpp) == ["ta::WMA"]
    [weighted] = _members(cpp, "pineforge::source::FirstCallBound<ta::WMA>")
    assert ("return ta::WMA(pineforge::source::simple_ta_length("
            f'_pf_ta_arg0{weighted}, "wma", "length"));') in cpp
    [average] = _members(cpp, "pineforge::source::PineFixedSma")
    assert f"_precalc_{average}[i] = {average}.compute(" in cpp
    # ``lenP`` alone is an input.string choice: input-derived, so its EMA keeps
    # the constructor and the runtime reset re-reads the input (the
    # request.security helpers row; tests/test_e2e_lane_compositions.py).
    [ema] = _members(cpp, "pineforge::source::PineEma")
    assert re.search(rf"^\s*{ema} = pineforge::source::PineEma\(.*get_input_string\(\"Preset\"", cpp, re.M)
    # No script variable is set yet: the set-up reads the input through its
    # override-aware getter and syminfo through the engine's record.
    assert 'get_input_int("Base", 14)' in _set_up(cpp) and "syminfo_.ticker" in _set_up(cpp)
    # adxSmoothing is ``lenP``, the input.string choice: the reset reads the
    # input for it, next to the simple diLength.
    [dmi] = _members(cpp, "pineforge::source::PineFixedDmi")
    assert 'get_input_string("Preset"' in _reset(cpp, dmi)
    # A simple window length reads the constant-length ring, not the series
    # classes.
    assert not _members(cpp, "pineforge::source::SeriesLowest")
    compile_cpp(cpp, label="simple_lengths")


# No bar changes these lengths, and the constructor cannot spell them: the
# value of a function of several lines, under a name, as another function's
# argument and out of a tuple; a selection (TradingView, recorded: a length
# that an ``if`` chooses from an input gives every value of the plain length);
# and a call inside a loop. An occurrence and a strength are such numbers too,
# and so is the multiplier of bands whose length does change.
_COMPUTED_LENGTHS = """//@version=6
strategy("computed lengths")
inp = input.int(1, "Len")
grow(int m) =>
    x = m * 2
    x + 1
both(int m) =>
    a = m + 3
    [a, a + 1]
smooth(float src, int len) => ta.rma(src, len)
n = grow(grow(inp))
[p, q] = both(inp)
chosen = if inp > 1
    9
else
    4
top = ta.ema(close, n)
bound = smooth(close, grow(inp))
tupled = ta.rsi(close, q)
picked = ta.rma(close, chosen)
float looped = na
for i = 1 to 3
    looped := ta.wma(close, n)
moved = ta.change(close, n)
summed = math.sum(close, n)
seen = ta.valuewhen(close > open, close, grow(inp))
turned = fixnan(ta.pivotlow(close, 1, grow(inp)))
[middle, band, under] = ta.bb(close, bar_index % 3 + 2, grow(inp))
plot(top + bound + tupled + picked + looped + moved + summed + seen + turned + band)
"""


@pytest.mark.parametrize("inputs, literals", [
    # grow(1) is 3, grow(3) is 7, both(1) is [4, 5].
    ((), {"n": 7, "grow(inp)": 3, "q": 5, "chosen": 4}),
    # grow(2) is 5, grow(5) is 11, both(2) is [5, 6].
    ((("Len", "2"),), {"n": 11, "grow(inp)": 5, "q": 6, "chosen": 9}),
], ids=["default", "override"])
def test_computed_lengths_give_the_values_of_literal_ones(inputs, literals) -> None:
    members = ("top", "bound", "tupled", "picked", "looped", "moved", "summed", "seen",
               "turned", "band")
    fixed = _COMPUTED_LENGTHS
    for length, literal in literals.items():
        last = f", {length})"
        assert last in fixed
        fixed = fixed.replace(last, f", {literal})")
    computed, expected = (
        run_emitted_tu(transpile(src), oracle.per_bar_driver(members, inputs),
                       opt="-O0", label=label)
        for src, label in ((_COMPUTED_LENGTHS, "computed_lengths"), (fixed, "literal_lengths")))
    assert all(map(math.isfinite, oracle.per_bar_rows(expected, len(members))[-1]))
    assert computed == expected


# An occurrence, a strength and the length of ta.change count from zero, so a
# zero is a number like any other: one the symbol or a function gives does what
# the written one does. The closes are oracle.CLOSES, 10 12 11 15 14 18 13 17
# 20 16 22 19 25 21 24 28 23 27, and each bar opens at the close before it, the
# first at 9. A row holds
#   the close of the newest rising bar, this one included;
#   of the last two closes the higher one if it is one bar back, else na;
#   of the last two closes the lower one if it is this bar's, else na;
#   the close less itself.
_ZERO_NUMBERS = """//@version=6
strategy("numbers from zero")
inp = input.int(1, "Len")
shrink(int m) =>
    x = m * 2
    x - 2
number = @NUMBER@
seen = ta.valuewhen(close > open, close, number)
top = ta.pivothigh(close, number, 1)
bottom = ta.pivotlow(close, 1, number)
moved = ta.change(close, number)
plot(seen + top + bottom + moved)
"""
_ZERO_NUMBER_ROWS = """
10 na na 0
12 na na 0
12 12 11 0
15 na na 0
15 15 14 0
18 na na 0
18 18 13 0
17 na na 0
20 na na 0
20 20 16 0
22 na na 0
22 22 19 0
25 na na 0
25 25 21 0
24 na na 0
28 na na 0
28 28 23 0
27 na na 0
"""


@pytest.mark.parametrize("made, number", [
    ("written", "0"),
    ("symbol", 'syminfo.type == "none" ? 1 : 0'),
    ("function", "shrink(inp)"),
])
def test_a_zero_is_a_number_like_any_other(made: str, number: str) -> None:
    output = run_emitted_tu(
        transpile(_ZERO_NUMBERS.replace("@NUMBER@", number)),
        oracle.per_bar_driver(("seen", "top", "bottom", "moved")),
        opt="-O0", label=f"zero_numbers_{made}")
    assert output.split() == _ZERO_NUMBER_ROWS.split()


def test_a_change_whose_length_changes_reads_that_many_bars_back() -> None:
    # ta.change is the source less the source ``length`` bars before. The
    # lengths are 0, 1, 2, 0, 1, 2, ..., so three bars at a time are measured
    # from the close of the first of them:
    # 10 12 11 | 15 14 18 | 13 17 20 | 16 22 19 | 25 21 24 | 28 23 27.
    source = ('//@version=6\nstrategy("a length that changes")\n'
              "moved = ta.change(close, bar_index % 3)\nplot(moved)\n")
    output = run_emitted_tu(
        transpile(source), oracle.per_bar_driver(("moved",)),
        opt="-O0", label="change_per_bar_length")
    assert output.split() == "0 2 1 0 -1 3 0 4 7 0 6 3 0 -4 -1 0 -5 -1".split()


# One length, ``inp + inp * 2``, written five ways: by a function of one line,
# of two lines and with an ``if``, out of a tuple, and under a name that is
# written again. The functions read ``k``, a variable of the script.
_ONE_LENGTH = """//@version=6
strategy("one length")
inp = input.int(1, "Len")
k = inp * 2
oneLine(int m) => m + k
twoLines(int m) =>
    x = m + k
    x
branched(int m) =>
    if m > 1
        m + k
    else
        k + 1
pair(int m) => [m, m + k]
[plain, paired] = pair(inp)
again = 50
again := twoLines(inp)
one = ta.sma(close, oneLine(inp)) + 0
two = ta.sma(close, twoLines(inp)) + 0
branch = ta.sma(close, branched(inp)) + 0
tupled = ta.sma(close, paired) + 0
written = ta.sma(close, again) + 0
"""
_ONE_LENGTH_MEMBERS = ("one", "two", "branch", "tupled", "written")


def test_one_length_has_one_lowering_however_it_is_written() -> None:
    cpp = transpile(_ONE_LENGTH)
    averages = _members(cpp, "pineforge::source::PineFixedSma")
    assert len(averages) == len(_ONE_LENGTH_MEMBERS)
    for average in averages:
        # The class of a constant length takes what the set-up has worked out,
        # on the bar and in the sweep before the first bar.
        length = f"_pf_ta_arg0{average}"
        assert f"this->{length} = [&]()" in _set_up(cpp)
        assert _reset(cpp, average).strip() == (
            f"{average} = pineforge::source::PineFixedSma({length});")
        assert f"_precalc_{average}[i] = {average}.compute(" in cpp


@pytest.mark.parametrize("inputs, length", [
    ((), 3),  # 1 + 1 * 2
    ((("Len", "2"),), 6),  # 2 + 2 * 2
], ids=["default", "override"])
def test_one_length_gives_one_window_however_it_is_written(inputs, length) -> None:
    rows = oracle.per_bar_rows(
        run_emitted_tu(transpile(_ONE_LENGTH),
                       oracle.per_bar_driver(_ONE_LENGTH_MEMBERS, inputs),
                       opt="-O0", label="one_length"),
        len(_ONE_LENGTH_MEMBERS))
    # The sum of the last ``length`` closes, and none before there are so many.
    windows = [
        (length, sum(oracle.CLOSES[bar + 1 - length:bar + 1]) if bar + 1 >= length else None)
        for bar in range(oracle.BARS)
    ]
    for index, member in enumerate(_ONE_LENGTH_MEMBERS):
        oracle.assert_per_bar(oracle.column(rows, index), windows, member)


# One bar for each value of the script's "Way" input. Each line is what stopped
# the run.
_STOP_DRIVER = r"""
#include <iostream>
#include <string>

int main() {
    pineforge::Bar bar{10.0, 12.0, 9.0, 11.0, 1.0, 1704067200000LL};
    for (int way = 0; way < @WAYS@; ++way) {
        GeneratedStrategy strategy;
        strategy_set_input(&strategy, "Way", std::to_string(way).c_str());
        strategy.run(&bar, 1, "1", "1");
        const std::string error = strategy.last_error();
        std::cout << (error.empty() ? std::string("no stop") : error) << "\n";
    }
    return 0;
}
"""


@pytest.mark.parametrize("call, function", [
    ("ta.stdev(close, {})", "'stdev'->'variance'"),
    ("ta.alma(close, {}, 0.85, 6)", "'alma'"),
], ids=["stdev", "alma"])
def test_a_length_of_zero_stops_the_run_however_it_is_written(call: str, function: str) -> None:
    # Recorded on TradingView for both functions, with the zero of an input and
    # with one that syminfo.type gives: the run stops on the first bar with this
    # text. The last way reaches none of the calls, so nothing stops it.
    lengths = ("0", "inp - 1", "oneLine(inp)", "twoLines(inp)",
               "str.length(syminfo.type) < 0 ? 5 : 0")
    src = """//@version=6
strategy("length of zero")
inp = input.int(1, "Len")
way = input.int(0, "Way")
oneLine(int m) => m - 1
twoLines(int m) =>
    x = m - 1
    x
float held = na
""" + "".join(f"if way == {way}\n    held := {call.format(length)}\n"
              for way, length in enumerate(lengths)) + "plot(held)\n"
    output = run_emitted_tu(
        transpile(src), _STOP_DRIVER.replace("@WAYS@", str(len(lengths) + 1)),
        opt="-O0", label="length_of_zero")
    stop = ("Error on bar 0: Invalid value of the 'length' argument (0) in the "
            f"{function} function. It must be > 0.")
    assert output.splitlines() == [stop] * len(lengths) + ["no stop"]


# The class of these functions takes any length, so their call has to check it.
_CALLS_THAT_CHECK = {
    **{name: f"held := ta.{name}(close, n)" for name in (
        "wma", "dev", "median", "mode", "cci", "mom", "roc", "cmo", "cog", "rci")},
    **{name: f"held := ta.{name}(close, n) ? 1 : 0" for name in ("rising", "falling")},
    "correlation": "held := ta.correlation(close, open, n)",
    "bbw": "held := ta.bbw(close, n, 2)",
    "bb": "[middle, upper, lower] = ta.bb(close, n, 2)\n    held := middle",
}


@functools.cache
def _stops_of_a_length_from_the_symbol() -> list[str]:
    """Five ways for each call: it gets 0, -1, na and 2, and on the fifth
    nothing reaches it with a 0."""
    calls = "".join(
        f"if way >= {5 * index} and way < {5 * index + 4}\n    {call}\n"
        for index, call in enumerate(_CALLS_THAT_CHECK.values()))
    src = f"""//@version=6
strategy("length from the symbol")
way = input.int(0, "Way")
kind = way % 5
n = str.length(syminfo.type) < 0 ? 5 : kind == 1 ? -1 : kind == 2 ? int(na) : kind == 3 ? 2 : 0
float held = na
{calls}plot(held)
"""
    return run_emitted_tu(
        transpile(src), _STOP_DRIVER.replace("@WAYS@", str(5 * len(_CALLS_THAT_CHECK))),
        opt="-O0", label="length_from_the_symbol").splitlines()


@pytest.mark.parametrize("function", _CALLS_THAT_CHECK)
def test_a_length_from_the_symbol_is_checked_where_its_call_runs(function: str) -> None:
    # The words are TradingView's, recorded for ta.ema and ta.rsi with a simple
    # length of zero, below zero and na (pine_ta_length.hpp).
    first = 5 * list(_CALLS_THAT_CHECK).index(function)
    argument = "Error on bar 0: Invalid value of the 'length' argument"
    named = f"in the '{function}' function. It must"
    assert _stops_of_a_length_from_the_symbol()[first:first + 5] == [
        f"{argument} (0) {named} be > 0.", f"{argument} (-1) {named} be > 0.",
        f"{argument} {named} not be na", "no stop", "no stop"]


def test_a_length_of_zero_is_checked_however_the_run_works_it_out() -> None:
    # Each way but the last makes one of the six lengths zero: that of a function
    # of one line, of several, of an ``if`` and of a tuple, and in a request that
    # of a function and one that a function hands on. Three more are zero on every
    # way. An input or the timeframe alone makes them, and such a zero goes on
    # like a written one, in a request as on the chart.
    src = """//@version=6
strategy("worked-out length of zero")
twice = input.int(1, "Len") * 2
minutes = timeframe.multiplier * 2
way = input.int(0, "Way")
oneLine(int made) => way == made ? 0 : 2
twoLines(int made) =>
    x = way == made ? 1 : 3
    x - 1
pair(int made) => [made, way == made ? 0 : 2]
chosen = if way == 2
    0
else
    2
[first, paired] = pair(3)
asked(int k) => request.security(syminfo.tickerid, timeframe.period, ta.wma(close, k))
held = ta.wma(close, oneLine(0)) + ta.wma(close, twoLines(1)) + ta.wma(close, chosen)
held := held + ta.wma(close, paired) + asked(twoLines(5))
held := held + request.security(syminfo.tickerid, timeframe.period, ta.wma(close, twoLines(4)))
held := held + nz(ta.wma(close, twice - 2)) + nz(asked(twice - 2)) + nz(asked(minutes - 2))
if held > 0
    strategy.entry("L", strategy.long)
"""
    stops = run_emitted_tu(transpile(src), _STOP_DRIVER.replace("@WAYS@", "7"),
                           opt="-O0", label="worked_out_length_of_zero").splitlines()
    words = "Invalid value of the 'length' argument (0) in the 'wma' function. It must be > 0."
    assert all(stop.endswith(words) for stop in stops[:6]) and stops[6:] == ["no stop"], stops


def test_supertrend_factor_is_passed_on_the_call() -> None:
    src = """//@version=6
strategy("supertrend factor")
atrLen = input.int(10, "ATR Length")
var float mult = 1.75
[d1, d2, adx] = ta.dmi(14, 14)
if adx > 25
    mult := 1.75
else if adx < 20
    mult := 4.5
[st, dir] = ta.supertrend(mult, atrLen)
plot(st + dir)
"""
    cpp = transpile(src)
    assert _members(cpp, "pineforge::source::PineSupertrend")
    assert re.search(
        r"\.compute\(pineforge::source::ta_number\(mult\), "
        r"pineforge::source::ta_number\(get_input_int\(\"ATR Length\", 10\)\), "
        r"current_bar_\.high, current_bar_\.low, current_bar_\.close\)", cpp)
    compile_cpp(cpp, label="supertrend_factor")


def test_user_function_clones_lower_per_call_site() -> None:
    src = """//@version=6
strategy("clones")
lowOf(n) => ta.lowest(low, n)
fixed = lowOf(5)
dynamic = lowOf(math.max(1, ta.barssince(close > open) + 1))
plot(fixed + dynamic)
"""
    cpp = transpile(src)
    # The constant clone keeps its constructor; the series one is re-windowed.
    assert re.search(r"pineforge::source::PineFixedLowest\s+_ta_lowest_\w+;", cpp)
    assert _members(cpp, "pineforge::source::SeriesLowest")
    compile_cpp(cpp, label="clones")


def test_request_security_payload_lengths() -> None:
    src = """//@version=6
strategy("security payload")
base = input.int(14, "Base")
len = syminfo.type == "crypto" ? 9 : base
n = math.max(1, ta.barssince(close > open) + 1)
r = request.security(syminfo.tickerid, "60", ta.rsi(close, len))
lo = request.security(syminfo.tickerid, "60", ta.lowest(low, n))
plot(r + lo)
"""
    cpp = transpile(src)
    # No bar changes ``len``, which reads the symbol: the first call builds the
    # indicator, where ``syminfo.*`` is the requested context's
    # (docs/reference/support-contracts.md, "Requests of other symbols"). The
    # text moved from the reset with that sentence, no value did.
    rsi = re.search(
        r"pineforge::source::FirstCallBound<pineforge::source::PineFixedRsi>"
        r"\s+(_sec\d+__ta_rsi_\d+);", cpp)
    lowest = re.search(r"pineforge::source::SeriesLowest\s+(_sec\d+__ta_lowest_\d+);", cpp)
    assert rsi and lowest
    built = _first_call(cpp, rsi.group(1))
    assert built.startswith("pineforge::source::PineFixedRsi(")
    assert "syminfo_.type" in built and 'get_input_int("Base", 14)' in built
    assert re.search(rf"{lowest.group(1)}\.compute\(bar\.low, pineforge::source::ta_number\(", cpp)
    compile_cpp(cpp, label="security_payload")


def test_helper_bound_security_lengths_follow_each_call() -> None:
    # One helper reached from two request.security payloads with different
    # simple lengths: each requested context builds its EMA from the length
    # its own call binds, not from the first call site's.
    src = """//@version=6
strategy("helper-bound lengths")
f(n) => ta.ema(close, n)
lenA = syminfo.type == "crypto" ? 9 : 14
lenB = syminfo.type == "crypto" ? 21 : 30
a = request.security(syminfo.tickerid, "60", f(lenA))
b = request.security(syminfo.tickerid, "240", f(lenB))
plot(a + b)
"""
    cpp = transpile(src)
    # The text moved from the reset to the first call, as in the test above,
    # no value did.
    copies = _members(cpp, "pineforge::source::FirstCallBound<pineforge::source::PineEma>")
    lengths = {member.split("__")[0]: _first_call(cpp, member) for member in copies}
    assert set(lengths) == {"_sec0", "_sec1"}
    for request, own, other in (("_sec0", ("(9)", "(14)"), ("(21)", "(30)")),
                                ("_sec1", ("(21)", "(30)"), ("(9)", "(14)"))):
        assert all(arm in lengths[request] for arm in own), lengths
        assert not any(arm in lengths[request] for arm in other), lengths
    compile_cpp(cpp, label="helper_bound_security")


def _compute_line(cpp: str, member: str) -> str:
    return next(line for line in cpp.splitlines()
                if re.search(rf"\b{re.escape(member)}\.compute\(", line))


def test_a_length_shadowed_in_a_block_reads_the_block() -> None:
    # The if-block's ``n`` and the loop variable shadow the top-level simple
    # ``n``: those calls read the series local; the top-level call takes the
    # simple one. Its text moved with the rule, its value did not: the set-up
    # of the run works that length out, where the first execution used to.
    src = """//@version=6
strategy("shadowed lengths")
n = syminfo.type == "crypto" ? 10 : 20
top = ta.highest(high, n)
float out = na
if close > open
    n = bar_index % 7 + 1
    out := ta.highest(high, n)
float acc = 0.0
for n = 1 to 3
    acc += ta.lowest(low, n)
if out + acc > top
    strategy.entry("L", strategy.long)
"""
    cpp = transpile(src)
    [local] = _members(cpp, "pineforge::source::SeriesHighest")
    [loop] = _members(cpp, "pineforge::source::SeriesLowest")
    [top] = _members(cpp, "pineforge::source::PineFixedHighest")
    body = cpp.split("int n = ", 1)[1]
    assert f"{local}.compute(current_bar_.high, pineforge::source::ta_number(n))" in body
    assert re.search(
        r"for \(int n = [^\n]*\n[^\n]*"
        + re.escape(f"{loop}.compute(current_bar_.low, pineforge::source::ta_number(n))"),
        without_loop_watchdog(cpp),
    )
    assert f"(_pf_ta_arg0{top})" in _reset(cpp, top)
    assert '"crypto"' in _set_up(cpp)
    compile_cpp(cpp, label="shadowed_lengths")


def test_a_series_sma_length_shadowed_in_a_block_reads_the_block() -> None:
    src = """//@version=6
strategy("shadowed sma")
n = syminfo.type == "crypto" ? 10 : 20
float out = na
if close > open
    n = bar_index % 7 + 1
    out := ta.sma(close, n)
plot(out)
"""
    cpp = transpile(src)
    [member] = _members(cpp, "_PFSeriesSma")
    line = _compute_line(cpp, member)
    assert "current_bar_.close" in line
    assert "pineforge::source::ta_number(n)" in line
    assert '"crypto"' not in line
    compile_cpp(cpp, label="shadowed_series_sma")


def test_an_explicit_series_declaration_is_rewindowed() -> None:
    # Both window the reached bars. The series declaration reads m on every
    # call; the simple one is worked out when the run is set up. Its text
    # moved with the rule, its value did not: the window used to be built on
    # the first execution.
    src = """//@version=6
strategy("declared qualifiers")
series int m = syminfo.type == "crypto" ? 4 : 8
simple int k = syminfo.type == "crypto" ? 4 : 8
float a = na
float c = na
if bar_index % 9 < 2
    a := ta.lowest(low, m)
    c := ta.lowest(low, k)
plot(a + c)
"""
    cpp = transpile(src)
    [series] = _members(cpp, "pineforge::source::SeriesLowest")
    [simple] = _members(cpp, "pineforge::source::PineFixedLowest")
    assert "ta_number(m)" in _compute_line(cpp, series)
    assert f"(_pf_ta_arg0{simple})" in _reset(cpp, simple)
    assert '"crypto"' in _set_up(cpp)
    compile_cpp(cpp, label="declared_qualifiers")


@pytest.mark.parametrize("series_first", [False, True])
def test_helper_bound_security_copies_are_planned_per_call(series_first: bool) -> None:
    # One helper reached from two request.security payloads: each copy takes
    # the lowering of the length its own call binds, in either call order.
    # The text of the simple one moved from the reset to its first call
    # (test_request_security_payload_lengths), its value did not.
    calls = ['a = request.security(syminfo.tickerid, "60", f(lenA))',
             'b = request.security(syminfo.tickerid, "240", f(bar_index % 5 + 1))']
    if series_first:
        calls.reverse()
    src = ("//@version=6\nstrategy(\"helper copies\")\nf(n) => ta.highest(high, n)\n"
           "lenA = syminfo.type == \"crypto\" ? 9 : 14\n" + "\n".join(calls) + "\nplot(a + b)\n")
    cpp = transpile(src)
    simple_sec, series_sec = (1, 0) if series_first else (0, 1)
    assert _member_type(cpp, f"_sec{simple_sec}__ta_highest_1") == \
        "pineforge::source::FirstCallBound<pineforge::source::PineFixedHighest>"
    assert _member_type(cpp, f"_sec{series_sec}__ta_highest_1") == \
        "pineforge::source::SeriesHighest"
    # A payload's bar_index is the requested bar's count (requested bar_index
    # lowering, originally commit 41c5e4f; tests/test_e2e_cgint4_compositions.py runs the window).
    assert f"_sec{series_sec}_bar_index_" in _compute_line(cpp, f"_sec{series_sec}__ta_highest_1")
    assert '"crypto"' in _first_call(cpp, f"_sec{simple_sec}__ta_highest_1")
    compile_cpp(cpp, label=f"helper_copies_{series_first}")


def test_a_payload_length_reads_the_requested_timeframe() -> None:
    # TradingView evaluates the payload in the requested context:
    # timeframe.isdaily is true inside a "D" request on any chart. The
    # length's text moved from the reset to the first call
    # (test_request_security_payload_lengths), its value did not.
    src = """//@version=6
strategy("payload timeframe")
r = request.security(syminfo.tickerid, "D", ta.rsi(close, timeframe.isdaily and syminfo.type == "crypto" ? 9 : 14))
plot(r)
"""
    cpp = transpile(src)
    length = _first_call(cpp, "_sec0__ta_rsi_1")
    assert 'tf_is_daily("D")' in length and "script_tf_" not in length
    compile_cpp(cpp, label="payload_timeframe")


# Three hours: the chart closes at 1, 2 and 6, the stock "1" at 10, 20 and 60.
_TWO_SYMBOLS_DRIVER = r"""
#include <iostream>
#include <vector>

int main() {
    constexpr std::int64_t hour_ms = 3'600'000;
    std::vector<Bar> chart, stock;
    std::vector<std::int64_t> ends;
    for (const double price : {1.0, 2.0, 6.0}) {
        const std::int64_t at = hour_ms * std::int64_t(chart.size());
        const double ten = 10.0 * price;
        chart.push_back({price, price, price, price, 1, at});
        stock.push_back({ten, ten, ten, ten, 1, at});
        ends.push_back(at + hour_ms);
    }
    GeneratedStrategy strategy;
    strategy.set_syminfo_session("24x7");
    strategy.set_syminfo_type("crypto");
    strategy.set_syminfo_mintick(0.01);
    if (!strategy.set_symbol_facts("1", "timezone", "UTC")
        || !strategy.set_symbol_facts("1", "session", "24x7")
        || !strategy.set_symbol_facts("1", "type", "stock")
        || !strategy.set_symbol_facts("1", "mintick", "1")
        || !strategy.set_symbol_feed("1", "60", stock.data(), ends.data(), 3)) {
        std::cerr << strategy.last_error();
        return 1;
    }
    strategy.run(chart.data(), 3, "60", "60");
    if (!strategy.last_error().empty()) {
        std::cerr << strategy.last_error();
        return 1;
    }
    std::cout << strategy.seen;
}
"""

# A length that is 3 for the stock and 2 for the chart's symbol, with the lines
# it needs: made of the symbol alone, beside an input, and by a function.
_LENGTHS_OF_THE_SYMBOL = {
    "its_type": ("", 'syminfo.type == "stock" ? 3 : 2'),
    "its_tick": ("", "syminfo.mintick > 0.5 ? 3 : 2"),
    "beside_an_input": (
        "base = input.int(2)\nsteps = syminfo.mintick > 0.5 ? 3 : base\n", "steps"),
    "of_a_function": (
        'chosen() =>\n    int n = syminfo.type == "stock" ? 3 : 2\n    n\n', "chosen()"),
}


@pytest.mark.parametrize("call", ["ta.sma(close, {})", "mean({})"], ids=["written", "handed"])
@pytest.mark.parametrize("name", list(_LENGTHS_OF_THE_SYMBOL))
def test_a_length_made_of_the_symbol_is_that_of_the_requested_one(name: str, call: str) -> None:
    # docs/reference/support-contracts.md, "Requests of other symbols":
    # ``syminfo.*`` is the requested context's.
    made, length = _LENGTHS_OF_THE_SYMBOL[name]
    average = call.format(length)
    src = (
        '//@version=6\nstrategy("lengths of two symbols")\n'
        "mean(int k) => ta.sma(close, k)\n"
        f"{made}here = {average}\n"
        f'own = request.security(syminfo.tickerid, "60", {average})\n'
        f'other = request.security("1", "60", {average})\n'
        'var string seen = ""\n'
        'seen := str.tostring(here) + " " + str.tostring(own) + " " + str.tostring(other)\n'
        # Another symbol's bars are read only for a value that an order needs.
        "if here + own + other < 0\n"
        '    strategy.entry("L", strategy.long)\n'
    )
    output = run_emitted_tu(
        transpile(src), _TWO_SYMBOLS_DRIVER, opt="-O0", label=f"length of the symbol, {name}")
    # (2 + 6) / 2 on the chart and in its own request, (10 + 20 + 60) / 3 for
    # the stock. With the other symbol's length they are 3 and 40.
    assert output == "4 4 30"


def test_a_callable_request_security_takes_each_call_sites_length() -> None:
    # Cloned per call site (two timeframes): each copy its call's length.
    src = """//@version=6
strategy("callable copies")
lenA = syminfo.type == "crypto" ? 9 : 14
g(tf, len) => request.security(syminfo.tickerid, tf, ta.highest(high, len))
a = g("60", lenA)
b = g("240", syminfo.type == "crypto" ? 21 : 30)
c = g("120", 7)
plot(a + b + c)
"""
    cpp = transpile(src)
    # The requests stand in no fixed order: each is found by its timeframe.
    copies = {}
    for request, timeframe in re.findall(r'register_security_eval\((\d+), "(\d+)",', cpp):
        [copy] = set(re.findall(rf"\b_sec{request}__ta_highest_\d+\b", cpp))
        copies[timeframe] = copy
    # The text moved from the reset, no value did: the first call works out
    # the two lengths made of the symbol
    # (test_request_security_payload_lengths), the constructor takes the
    # written one.
    assert "(9) : (14)" in _first_call(cpp, copies["60"])
    assert "(21) : (30)" in _first_call(cpp, copies["240"])
    assert f"{copies['120']}(7)" in cpp
    compile_cpp(cpp, label="callable_copies")


def test_two_lengths_for_one_timeframe_have_an_evaluator_each() -> None:
    # Each takes the lowering of the length that its call passes, as two requests
    # written out do (test_helper_bound_security_copies_are_planned_per_call).
    src = """//@version=6
strategy("an evaluator for each call")
lenA = syminfo.type == "crypto" ? 9 : 14
g(len) => request.security(syminfo.tickerid, "60", ta.highest(high, len))
a = g(lenA)
b = g(bar_index % 5 + 1)
plot(a + b)
"""
    cpp = transpile(src)
    # expectation corrected: _sec0__ta_highest_1 and _sec1__ta_highest_1 -> _ta_highest_1 and
    # _ta_highest_1_cs1, because the function's own lines run on the requested bars, a copy for
    # each call. The set-up of the run works the simple length out; its value did not move.
    assert _member_type(cpp, "_ta_highest_1") == "pineforge::source::PineFixedHighest"
    assert '"crypto"))) ? (9) : (14)' in _set_up(cpp)
    assert _member_type(cpp, "_ta_highest_1_cs1") == "pineforge::source::SeriesHighest"
    assert "pineforge::source::ta_number(len)" in _compute_line(cpp, "_ta_highest_1_cs1")
    # The index in that length is the requested bar's: the call stands in the lines of the
    # second request, and while these run pine_bar_index() answers for the requested bar.
    lines = cpp.split("std::tuple<double> _pf_requested_lines_1_() {", 1)[1].split("\n    }", 1)[0]
    called, = re.findall(r"\b(g__\w+)\(\)", lines)
    body = cpp.split(f"double {called}() {{", 1)[1].split("\n    }", 1)[0]
    assert "(pine_bar_index())" in body
    assert "return _pf_requested_bar_ ? _pf_requested_bar_->_pf_index\n" in cpp
    compile_cpp(cpp, label="an_evaluator_for_each_call")


@pytest.mark.parametrize("call", [
    # ta.wma and ta.stdev left this list: TradingView compiles their series
    # length, and tests/test_ta_series_length_classes.py pins their lowering.
    "ta.rsi(close, n)", "ta.ema(close, n)", "ta.atr(n)",
])
def test_other_series_lengths_stay_refused(call: str) -> None:
    src = ("//@version=6\nstrategy(\"refused\")\n"
           "n = math.max(1, ta.barssince(close > open) + 1)\n"
           f"x = {call}\nplot(x)\n")
    # TradingView requires a simple length for these three indicators.
    with pytest.raises(CompileError) as caught:
        transpile(src)
    diagnostic, = caught.value.diagnostics
    assert diagnostic.code == "PF-E2080"
    function = call.partition("(")[0]
    assert diagnostic.message == (
        f"Cannot call '{function}' with a series argument for simple parameter 'length'.")


def test_a_barssince_series_sma_length_is_bound_per_call() -> None:
    # Same script bytes as the former ta.sma parameter of the test above.
    src = ("//@version=6\nstrategy(\"refused\")\n"
           "n = math.max(1, ta.barssince(close > open) + 1)\n"
           "x = ta.sma(close, n)\nplot(x)\n")
    cpp = transpile(src)
    [member] = _members(cpp, "_PFSeriesSma")
    line = _compute_line(cpp, member)
    assert "current_bar_.close" in line
    assert "pineforge::source::ta_number(n)" in line
    compile_cpp(cpp, label="barssince_series_sma")


_SERIES_SMA_VALUE_DRIVER = r"""
#include <iostream>

int main() {
    std::vector<pineforge::Bar> bars(6);
    for (std::size_t i = 0; i < bars.size(); ++i) {
        bars[i].open = bars[i].high = bars[i].low = bars[i].close = double(i + 1);
        bars[i].volume = 1.0;
        bars[i].timestamp = 1704067200000LL + static_cast<long long>(i) * 60000LL;
    }
    GeneratedStrategy strategy;
    strategy.run(bars.data(), bars.size(), "1", "1");
    if (!strategy.last_error().empty()) {
        std::cerr << strategy.last_error() << "\n";
        return 14;
    }
    std::cout << strategy.outer_trace << "\n" << strategy.inner_trace << "\n";
    return 0;
}
"""


def test_series_sma_values_follow_each_bars_length_and_binding() -> None:
    # Closes are 1..6. The top-level call reads n = bar_index % 3 + 1
    # (1, 2, 3, 1, 2, 3); the block call reads its own n = bar_index % 2 + 1
    # (1, 2, 1, 2, 1, 2). Each is the mean of the last n closes:
    #   outer: 1, (1+2)/2, (1+2+3)/3, 4, (4+5)/2, (4+5+6)/3
    #   inner: 1, (1+2)/2, 3, (3+4)/2, 5, (5+6)/2
    # A constant length, a length of 1, or the block call reading the
    # top-level n (bar 2 would be 2, not 3) all print different rows.
    src = (
        '//@version=6\nstrategy("series sma values")\n'
        "n = bar_index % 3 + 1\n"
        "s = ta.sma(close, n)\n"
        "float t = na\n"
        "if close > 0\n"
        "    n = bar_index % 2 + 1\n"
        "    t := ta.sma(close, n)\n"
        'var string outer_trace = ""\n'
        'var string inner_trace = ""\n'
        'outer_trace := outer_trace + str.tostring(s, "#.##") + ","\n'
        'inner_trace := inner_trace + str.tostring(t, "#.##") + ","\n'
        "plot(s + t)\n"
    )
    cpp = transpile(src)
    assert len(_members(cpp, "_PFSeriesSma")) == 2
    output = run_emitted_tu(
        cpp, _SERIES_SMA_VALUE_DRIVER, opt="-O0", label="series_sma_values",
    )
    assert output == "1,1.5,2,4,4.5,5,\n1,1.5,3,3.5,5,5.5,\n"


# Explicit sizing originally isolated TA lengths from LEGACY (7a39cb3):
# that build left an omitted initial_capital /
# default_qty_type / default_qty_value to the host's defaults, which are not
# TradingView's Pine v6 defaults (test_e2e_strategy_defaults).
# The active whole-C++ comparison uses the immutable accepted scaffold pinned
# by CPP_IDENTITY_REFERENCE; the probe's original sizing remains unchanged.
_CONSTANT_AND_INPUT = """//@version=6
strategy("constant and input lengths", initial_capital=1000000, default_qty_type=strategy.fixed, default_qty_value=1)
len = input.int(14, "Length")
fast = len * 2 - 1
up = ta.crossover(close, ta.sma(close, 9))
lo = ta.lowest(low, 10)
hi = ta.highest(high, len)
r = ta.rsi(close, fast)
[st, dir] = ta.supertrend(3.0, len)
e = request.security(syminfo.tickerid, "60", ta.ema(close, len))
p_const = ta.percentile_nearest_rank(close, 9, 50)
p_input = ta.percentile_nearest_rank(close, len, 50)
if up and close > lo
    strategy.entry("L", strategy.long)
plot(hi + r + st + dir + e + p_const + p_input)
"""


def test_constant_and_input_lengths_keep_their_cpp(tmp_path: Path) -> None:
    parent = reference_codegen(CPP_IDENTITY_REFERENCE)
    if parent is None:
        pytest.fail(f"required C++ identity reference {CPP_IDENTITY_REFERENCE} unavailable; "
                    "restore git history")
    pine = tmp_path / "strategy.pine"
    pine.write_text(_CONSTANT_AND_INPUT, encoding="utf-8")
    ours = transpile_json(pine)
    before = transpile_json(pine, parent)
    assert ours["ok"] and before["ok"]

    # d2e5855 writes direct Program tuple results into their existing members.
    # Require both exact replacements, preserving the complete reference
    # comparison and its existing rollback/trade-history normalisation.
    expected = before["cpp"]
    for name, field in (("st", "value"), ("dir", "direction")):
        assignment = f"{name} = _result__ta_supertrend_6.{field};"
        previous = "double " + assignment
        assert expected.count(previous) == 1
        expected = expected.replace(previous, assignment, 1)
    # A setting without a bound can pass 32 bits when it is doubled. Pine's int
    # has 64, as TradingView's recording shows (tests/test_e2e_int64_products.py).
    for setting in ("len", 'get_input_int("Length", 14)'):
        assert f"({setting} * 2)" in expected
        expected = expected.replace(
            f"({setting} * 2)", f"(static_cast<int64_t>({setting}) * 2)")
    # The checked replay is the documented emission: its source adapter,
    # failure headers, guarded replay, typed invalid-argument catch and cache
    # clearing are all part of the expected C++. The constant-factor
    # Supertrend is the fixed-argument adapter, with its feature guard.
    expected = with_checked_ta(expected, precalc=True, supertrend=True, ema=True)
    # ta.sma, ta.lowest, ta.highest and ta.rsi are built from the checked
    # fixed-length types, whose feature guard follows the Supertrend one.
    expected = with_pine_source_ta(expected)
    # expectation corrected: ``fast`` in 64 bits -> in a double, as in the reference, because
    # a double holds this product exactly. The two products above are the whole change.
    # The rollback hook leaves requested-evaluation state alone since the
    # fill-restore fix; everything else must stay identical.
    assert without_restore_script_state(
        without_trade_history_policy(without_ordered_na_predicate(legacy_tickerid_cpp(ours["cpp"])))
    ) == without_restore_script_state(without_trade_history_policy(expected))
    assert "#include <pineforge/source/pine_ta_length.hpp>" in ours["cpp"]
