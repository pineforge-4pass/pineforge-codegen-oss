"""A per-bar length is lowered to the function's engine series class where TradingView compiles it.

TradingView compiles a length the script computes on each bar for the window
functions of ``CASES`` (and for the stdev multiplier of ``ta.vwap``'s bands).
Such a call is lowered to the function's engine class
``pineforge::source::Series*`` (``_TA_SERIES_LENGTH_CLASSES`` in
``pineforge_codegen/codegen/ta.py``) wherever it stands: on the chart, in a
function that receives the length, in a request.security and in a loop. Every
call passes what the fixed-length class's ``compute`` takes, then the fixed
class's other constructor arguments the script spells, then the per-call
value last. Most of the classes are declared in three engine headers of their
own, each included only by a script that uses one of its classes; the others
stand in the header of the lowering itself. A constant or input length keeps
its fixed-length class and constructor.

TradingView refuses a per-bar value for the length of ta.ema, ta.rma, ta.rsi,
ta.atr, ta.hma, ta.tsi, ta.macd, ta.dmi, ta.kc, ta.kcw and ta.rci, for
ta.supertrend's atrPeriod, for the ``mult`` of ta.bb and for the ``offset`` of
ta.linreg. Each of those stays (or, for the offset, becomes) a refusal here.

The value test runs the script natively on the eighteen invented bars of
``tests/_series_sma_oracle.py``. The length is 2, 3, 4, repeating. Each bar's
value is compared with the same function's constant-length call of that bar's
length, which the same script computes on the same bars with the fixed-length
class, and, where the window formula is elementary, with a recomputation
written here from the bars. That each bar answers with its own length, over
the bars of the context the call stands in, is recorded on TradingView in a
request for ta.sma, ta.wma, ta.stdev and ta.mom, in a function that receives
the length for ta.wma and ta.linreg, and with the length in a ``var`` for
ta.wma and ta.variance. The other functions are held to the same rule. So is
a loop, with one more rule, recorded for lengths that stay the same: an
indicator takes one sample for each bar, the last call's, and a few count
every call.
"""

from __future__ import annotations

import math
import re

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.codegen.helpers import checked_int_length
from pineforge_codegen.errors import CompileError, Phase
from tests import _series_sma_oracle as oracle
from tests._compile import compile_cpp, run_emitted_tu

HEADER = '//@version=6\nstrategy("series length classes")\n'
# 2, 3, 4, repeating: bar b computes its call with the length b % 3 + 2.
LENGTH = "n = bar_index % 3 + 2\n"
LENGTHS = (2, 3, 4)
ENGINE = "pineforge::source::Series"
LENGTH_HEADER = "#include <pineforge/source/pine_ta_length.hpp>\n"

CLOSES = oracle.CLOSES
OPENS = oracle.OPENS
# The driver of tests/_series_sma_oracle.py builds each bar's high and low
# from its open and close.
HIGHS = tuple(max(o, c) for o, c in zip(OPENS, CLOSES))
LOWS = tuple(min(o, c) for o, c in zip(OPENS, CLOSES))

# For each function: the engine class after "Series"; the engine header that
# declares it (``pine_ta_series_<this>.hpp``, None for ``LENGTH_HEADER``); how
# many arguments the class's compute() takes for the call, the per-call value
# included (ta.vwap's omitted-anchor form spells its symbol clock through one
# macro, which the count takes as written); and the statements that leave the
# call's value in ``{out}`` when its per-call argument is ``{n}``.
CASES = {
    "highest": ("Highest", None, 2, "float {out} = ta.highest(close, {n})\n"),
    "lowest": ("Lowest", None, 2, "float {out} = ta.lowest({n})\n"),
    "highestbars": (
        "HighestBars", None, 2, "float {out} = ta.highestbars(close, {n})\n"),
    "lowestbars": (
        "LowestBars", None, 2, "float {out} = ta.lowestbars(close, {n})\n"),
    "percentile_nearest_rank": (
        "PercentileNearest", None, 3,
        "float {out} = ta.percentile_nearest_rank(close, {n}, 50)\n"),
    "wma": ("Wma", "ma", 2, "float {out} = ta.wma(close, {n})\n"),
    "vwma": ("Vwma", "ma", 3, "float {out} = ta.vwma(close, {n})\n"),
    "alma": ("Alma", "ma", 4, "float {out} = ta.alma(close, {n}, 0.85, 6)\n"),
    "alma_floor": (
        "Alma", "ma", 5, "float {out} = ta.alma(close, {n}, 0.85, 6, true)\n"),
    "linreg": ("Linreg", "ma", 3, "float {out} = ta.linreg(close, {n}, 0)\n"),
    "bb": (
        "Bb", "ma", 3,
        "[{out}_m, {out}_u, {out}_l] = ta.bb(close, {n}, 2.0)\n"
        "float {out} = {out}_m + 0.5 * {out}_u - 0.25 * {out}_l\n"),
    "bbw": ("Bbw", "ma", 3, "float {out} = ta.bbw(close, {n}, 2.0)\n"),
    "vwap_bands": (
        "VwapBands", "ma", 4,
        "[{out}_v, {out}_u, {out}_l] = ta.vwap(close, stdev_mult={n})\n"
        "float {out} = {out}_v + 0.5 * {out}_u - 0.25 * {out}_l\n"),
    "vwap_anchored_bands": (
        "VwapBands", "ma", 7,
        "[{out}_v, {out}_u, {out}_l] = ta.vwap(close, close > open, {n})\n"
        "float {out} = {out}_v + 0.5 * {out}_u - 0.25 * {out}_l\n"),
    "stdev": ("Stdev", "stats", 2, "float {out} = ta.stdev(close, {n})\n"),
    "stdev_unbiased": (
        "Stdev", "stats", 3, "float {out} = ta.stdev(close, {n}, false)\n"),
    "variance": ("Variance", "stats", 2, "float {out} = ta.variance(close, {n})\n"),
    "dev": ("Dev", "stats", 2, "float {out} = ta.dev(close, {n})\n"),
    "range": ("Range", "stats", 2, "float {out} = ta.range(close, {n})\n"),
    "median": ("Median", "stats", 2, "float {out} = ta.median(close, {n})\n"),
    "mode": ("Mode", "stats", 2, "float {out} = ta.mode(close, {n})\n"),
    "percentrank": (
        "Percentrank", "stats", 2, "float {out} = ta.percentrank(close, {n})\n"),
    "percentile_linear_interpolation": (
        "PercentileLinear", "stats", 3,
        "float {out} = ta.percentile_linear_interpolation(close, {n}, 50)\n"),
    "correlation": (
        "Correlation", "stats", 3,
        "float {out} = ta.correlation(close, open, {n})\n"),
    "sum": ("MathSum", "stats", 2, "float {out} = math.sum(close, {n})\n"),
    "stoch": ("Stoch", "osc", 4, "float {out} = ta.stoch(close, high, low, {n})\n"),
    "cci": ("Cci", "osc", 2, "float {out} = ta.cci(close, {n})\n"),
    "mfi": ("Mfi", "osc", 3, "float {out} = ta.mfi(close, {n})\n"),
    "mom": ("Mom", "osc", 2, "float {out} = ta.mom(close, {n})\n"),
    "change": ("Change", "osc", 2, "float {out} = ta.change(close, {n})\n"),
    "roc": ("Roc", "osc", 2, "float {out} = ta.roc(close, {n})\n"),
    "cmo": ("Cmo", "osc", 2, "float {out} = ta.cmo(close, {n})\n"),
    "wpr": ("Wpr", "osc", 4, "float {out} = ta.wpr({n})\n"),
    "cog": ("Cog", "osc", 2, "float {out} = ta.cog(close, {n})\n"),
    "rising": (
        "Rising", "osc", 2, "float {out} = ta.rising(close, {n}) ? 1.0 : 0.0\n"),
    "falling": (
        "Falling", "osc", 2, "float {out} = ta.falling(close, {n}) ? 1.0 : 0.0\n"),
}

# The arguments a call spells from the bar itself, by position: the engine
# class takes them where the fixed-length class's compute() does.
BAR_ARGUMENTS = {
    # The form without a source reads the bar's low.
    "lowest": {0: "current_bar_.low"},
    "vwma": {1: "current_bar_.volume"},
    "mfi": {1: "current_bar_.volume"},
    "wpr": {0: "current_bar_.close", 1: "current_bar_.high", 2: "current_bar_.low"},
    # The session-day form: the bar's volume, then its timestamp and the
    # symbol's clock, which one macro of the translation unit appends.
    "vwap_bands": {
        1: "current_bar_.volume",
        2: ("current_bar_.timestamp PF_VWAP_SESSION_ANCHOR_ARGS("
            "syminfo_.timezone, syminfo_.session)"),
    },
    # The anchor form keeps the fixed shim's clock arguments, which the
    # engine class does not read, before Pine's anchor.
    "vwap_anchored_bands": {
        1: "current_bar_.volume", 2: "current_bar_.timestamp",
        3: "syminfo_.timezone", 4: "syminfo_.session",
    },
}


def _statements(case: str, out: str, argument: str) -> str:
    return CASES[case][3].replace("{out}", out).replace("{n}", argument)


def _series_source(case: str) -> str:
    """The function called once, with the per-bar length."""
    return HEADER + LENGTH + _statements(case, "out", "n") + "plot(out)\n"


def _indented(statements: str) -> str:
    return "".join(f"    {line}\n" for line in statements.splitlines())


# The names that hold the call's value in the other places it can stand in: a
# function that receives the length (``handed``, and ``steady`` beside it,
# which gets 4 on every bar), a loop over the three lengths that adds its
# passes up (``total``), and that function in a request of the chart's own
# timeframe, whose bars are the chart's (``asked``).
PLACES = ("handed", "steady", "total", "asked")


def _value_source(case: str) -> str:
    """The per-bar call as ``out``, beside it the same call with each constant
    length as ``r2``, ``r3`` and ``r4``, then the call in its ``PLACES``."""
    return (
        HEADER + LENGTH + _statements(case, "out", "n")
        + "".join(_statements(case, f"r{length}", str(length)) for length in LENGTHS)
        + "place(int k) =>\n" + _indented(_statements(case, "v", "k") + "v")
        + "float handed = place(n)\n"
        + "float steady = place(4)\n"
        + "float total = 0.0\n"
        + "for i = 2 to 4\n"
        + _indented(_statements(case, "each", "i") + "total += each")
        + 'float asked = request.security(syminfo.tickerid, "1", place(n))\n'
    )


def _members(cpp: str, cpp_type: str) -> list[str]:
    return re.findall(rf"^\s*{re.escape(cpp_type)}\s+(\w+);$", cpp, re.M)


def _call_arguments(cpp: str, member: str, method: str) -> list[str]:
    """The arguments of the first ``member.<method>(...)``, split at the
    commas of the call itself."""
    opening = f"{member}.{method}("
    start = cpp.index(opening) + len(opening)
    depth, begin, arguments = 0, start, []
    for position in range(start, len(cpp)):
        char = cpp[position]
        if char in "([{":
            depth += 1
        elif char in ")]}":
            if depth == 0:
                arguments.append(cpp[begin:position].strip())
                return arguments
            depth -= 1
        elif char == "," and depth == 0:
            arguments.append(cpp[begin:position].strip())
            begin = position + 1
    raise AssertionError(f"{opening} is not closed")


@pytest.mark.parametrize("case", list(CASES))
def test_a_per_bar_length_is_lowered_to_the_functions_series_class(case: str) -> None:
    suffix, header, arity, _statement = CASES[case]
    # On a generator without the lowering this transpile is refused (PF-E5009).
    cpp = transpile(_series_source(case))

    [member] = _members(cpp, ENGINE + suffix)
    arguments = _call_arguments(cpp, member, "compute")
    # The engine class's compute() for this call, the per-call value last. The
    # fixed-length class of ta.change takes its length on each call too, as a
    # whole number, and so does the class for one that changes: a number that
    # no whole number can hold is handed over as a missing one.
    assert len(arguments) == arity, arguments
    written = (checked_int_length if case == "change"
               else "pineforge::source::ta_number({})".format)
    assert arguments[-1] in (written("n"), written("n[0]")), arguments
    for position, expected in BAR_ARGUMENTS.get(case, {}).items():
        assert arguments[position] == expected, arguments
    # recompute() is called with the same arguments.
    assert _call_arguments(cpp, member, "recompute") == arguments

    # The header of the lowering itself, then the class's own header, if it has
    # one. The script names no other series header.
    assert cpp.count(LENGTH_HEADER) == 1
    before, after = cpp.split(LENGTH_HEADER)
    assert "pine_ta_series_" not in before
    assert re.findall(r"#include <pineforge/source/pine_ta_series_(\w+)\.hpp>\n", after) == (
        [] if header is None else [header])
    compile_cpp(cpp, label=f"series_length_{case}")


def test_each_header_is_included_once() -> None:
    # Two classes of one header and one of another: each header is included
    # once, in the order of the generator's table whatever order the script
    # calls them in.
    cpp = transpile(
        HEADER + LENGTH
        + "float a = ta.cog(close, n)\n"
        + "float b = ta.wma(close, n)\n"
        + "float c = ta.mom(close, n)\n"
        + "float d = ta.wma(open, n)\n"
        + "plot(a + b + c + d)\n"
    )
    ma = "#include <pineforge/source/pine_ta_series_ma.hpp>\n"
    osc = "#include <pineforge/source/pine_ta_series_osc.hpp>\n"
    assert cpp.count(ma) == 1 and cpp.count(osc) == 1
    assert "pine_ta_series_stats" not in cpp
    assert cpp.index(LENGTH_HEADER) < cpp.index(ma) < cpp.index(osc)
    assert len(_members(cpp, ENGINE + "Wma")) == 2
    compile_cpp(cpp, label="series_length_three_classes")


@pytest.mark.parametrize("statement, fixed", [
    ("float out = ta.wma(close, 5)\n", "ta::WMA"),
    ("varip int p = 5\nfloat out = ta.wma(close, p)\n", "ta::WMA"),
    ('float out = ta.wma(close, input.int(5, "Length"))\n', "ta::WMA"),
    ("float out = ta.cci(close, 5)\n", "pineforge::source::PineCci"),
    ("[out, upper, lower] = ta.vwap(close, stdev_mult=2.0)\n", "ta::VWAPBands"),
])
def test_a_constant_or_input_length_names_no_series_header(
        statement: str, fixed: str) -> None:
    cpp = transpile(HEADER + statement + "plot(out)\n")
    assert _members(cpp, fixed)
    assert "pine_ta_series_" not in cpp
    assert ENGINE not in cpp


def _window(values, bar: int, length: int):
    """The last ``length`` values at ``bar``, oldest first, or None while the
    bar has fewer."""
    if bar + 1 < length:
        return None
    return values[bar + 1 - length:bar + 1]


def _mean(values) -> float:
    return sum(values) / len(values)


def _population_variance(values) -> float:
    mean = _mean(values)
    return sum((value - mean) ** 2 for value in values) / len(values)


def _mean_deviation(values) -> float:
    mean = _mean(values)
    return sum(abs(value - mean) for value in values) / len(values)


def _direct_wma(bar: int, length: int):
    window = _window(CLOSES, bar, length)
    if window is None:
        return None
    # The newest value weighs ``length``, the oldest 1.
    return (sum(value * (index + 1) for index, value in enumerate(window))
            / (length * (length + 1) / 2))


def _direct_linreg(bar: int, length: int):
    window = _window(CLOSES, bar, length)
    if window is None:
        return None
    xs = range(length)
    sum_x, sum_y = sum(xs), sum(window)
    sum_xy = sum(x * y for x, y in zip(xs, window))
    sum_xx = sum(x * x for x in xs)
    slope = (length * sum_xy - sum_x * sum_y) / (length * sum_xx - sum_x ** 2)
    intercept = (sum_y - slope * sum_x) / length
    # Offset 0: the line's value at the newest bar.
    return intercept + slope * (length - 1)


def _direct_correlation(bar: int, length: int):
    closes, opens = _window(CLOSES, bar, length), _window(OPENS, bar, length)
    if closes is None:
        return None
    mean_c, mean_o = _mean(closes), _mean(opens)
    covariance = sum((c - mean_c) * (o - mean_o) for c, o in zip(closes, opens))
    return covariance / math.sqrt(
        sum((c - mean_c) ** 2 for c in closes) * sum((o - mean_o) ** 2 for o in opens))


def _direct_stoch(bar: int, length: int):
    highs, lows = _window(HIGHS, bar, length), _window(LOWS, bar, length)
    if highs is None:
        return None
    return 100 * (CLOSES[bar] - min(lows)) / (max(highs) - min(lows))


def _direct_wpr(bar: int, length: int):
    highs, lows = _window(HIGHS, bar, length), _window(LOWS, bar, length)
    if highs is None:
        return None
    return 100 * (CLOSES[bar] - max(highs)) / (max(highs) - min(lows))


def _direct_lowest(bar: int, length: int):
    lows = _window(LOWS, bar, length)
    return None if lows is None else min(lows)


def _direct_cci(bar: int, length: int):
    window = _window(CLOSES, bar, length)
    if window is None:
        return None
    return (CLOSES[bar] - _mean(window)) / (0.015 * _mean_deviation(window))


def _direct_cog(bar: int, length: int):
    window = _window(CLOSES, bar, length)
    if window is None:
        return None
    # The newest value weighs 1, the oldest ``length``.
    weighted = sum(value * (index + 1) for index, value in enumerate(reversed(window)))
    return -weighted / sum(window)


def _over_window(function):
    def direct(bar: int, length: int):
        window = _window(CLOSES, bar, length)
        return None if window is None else function(window)
    return direct


def _against_bar_back(function):
    def direct(bar: int, length: int):
        return None if bar < length else function(CLOSES[bar], CLOSES[bar - length])
    return direct


# The functions whose window formula is elementary, recomputed from the bars:
# ``(bar, length)`` gives the value, or None where the window is incomplete
# (such a bar is left to the constant-length comparison).
DIRECT = {
    "highest": _over_window(max),
    "lowest": _direct_lowest,
    # How many bars back the extreme stands, below zero. No two closes of a
    # window are equal.
    "highestbars": _over_window(lambda window: -window[::-1].index(max(window))),
    "lowestbars": _over_window(lambda window: -window[::-1].index(min(window))),
    # Counted from the lowest value, the one in place length / 2, rounded up.
    "percentile_nearest_rank": _over_window(
        lambda window: sorted(window)[math.ceil(len(window) / 2) - 1]),
    "sum": _over_window(sum),
    "range": _over_window(lambda window: max(window) - min(window)),
    "stdev": _over_window(lambda window: math.sqrt(_population_variance(window))),
    "variance": _over_window(_population_variance),
    "dev": _over_window(_mean_deviation),
    "mom": _against_bar_back(lambda now, then: now - then),
    "change": _against_bar_back(lambda now, then: now - then),
    "roc": _against_bar_back(lambda now, then: 100 * (now - then) / then),
    "wma": _direct_wma,
    "linreg": _direct_linreg,
    "correlation": _direct_correlation,
    "stoch": _direct_stoch,
    "wpr": _direct_wpr,
    "cci": _direct_cci,
    "cog": _direct_cog,
}


def _close_to(value: float, expected: float) -> bool:
    return abs(value - expected) <= 1e-9 * max(1.0, abs(expected))


# What the loop of ``_value_source`` adds up on a bar for the functions that
# count every call, also the second and the third on one bar. All three passes
# give the bar's close. ta.rising and ta.falling count the changes in a row:
# the later passes change nothing, which sets the count back to 0, so no pass
# reaches its length. ta.percentile_linear_interpolation reads the values of
# the last 2, 3 and 4 calls halfway up: the pass of the bar before and this
# one, then twice the bar's close. ta.percentile_nearest_rank takes the lower
# of the first two, then the second lowest, which is the bar's close too. The
# first call of all has one value for the two it asks for. Every other function
# keeps one sample for the bar, so each pass answers what the call with its
# constant length answers. Both rules are recorded on TradingView for lengths
# that stay the same; the sums below follow from them.
COUNTS_EVERY_CALL = {
    "rising": lambda bar: 0.0,
    "falling": lambda bar: 0.0,
    "percentile_linear_interpolation": lambda bar: (
        (CLOSES[bar - 1] + CLOSES[bar]) / 2 + 2 * CLOSES[bar] if bar else math.nan),
    "percentile_nearest_rank": lambda bar: (
        min(CLOSES[bar - 1], CLOSES[bar]) + 2 * CLOSES[bar] if bar else math.nan),
}


@pytest.mark.parametrize("case", list(CASES))
def test_a_per_bar_length_answers_each_bars_own_window(case: str) -> None:
    members = ("out",) + tuple(f"r{length}" for length in LENGTHS) + PLACES
    # On a generator without the lowering this transpile is refused (PF-E5009).
    cpp = transpile(_value_source(case))
    rows = oracle.per_bar_rows(
        run_emitted_tu(cpp, oracle.per_bar_driver(members), opt="-O0",
                       label=f"series_length_values_{case}"),
        len(members))

    compared = 0
    recomputed = 0
    for bar, row in enumerate(rows):
        length = bar % 3 + 2
        value, constant = row[0], row[1 + LENGTHS.index(length)]
        what = f"{case}: bar {bar}, length {length}"
        if math.isnan(constant):
            assert math.isnan(value), (
                f"{what}: {value!r}; the constant-length call answers na")
        else:
            compared += 1
            assert _close_to(value, constant), (
                f"{what}: {value!r}; the constant-length call answers {constant!r}")
        direct = DIRECT[case](bar, length) if case in DIRECT else None
        if direct is not None:
            recomputed += 1
            assert _close_to(value, direct), (
                f"{what}: {value!r}; the recomputation from the bars gives {direct!r}")
        held = dict(zip(members, row))
        wanted = {
            "handed": constant,
            "asked": constant,
            "steady": held["r4"],
            "total": (COUNTS_EVERY_CALL[case](bar) if case in COUNTS_EVERY_CALL
                      else held["r2"] + held["r3"] + held["r4"]),
        }
        for place in PLACES:
            found, expected = held[place], wanted[place]
            assert (math.isnan(found) if math.isnan(expected)
                    else _close_to(found, expected)), (
                f"{what}, {place}: {found!r}; {expected!r} is expected")
    # Neither comparison may pass on warm-up bars alone.
    assert compared >= 9, f"{case}: NOT COMPARED, only {compared} bars hold a value"
    if case in DIRECT:
        assert recomputed >= 9, f"{case}: NOT COMPARED, only {recomputed} bars recomputed"


# The functions of ``CASES``, and two whose class has its tests elsewhere.
STEADY_CASES = {case: row[3] for case, row in CASES.items()} | {
    "sma": "float {out} = ta.sma(close, {n})\n",
    "percentile_nearest_rank":
        "float {out} = ta.percentile_nearest_rank(close, {n}, 50)\n",
}


def test_a_steady_length_answers_like_the_written_one_on_skipped_bars() -> None:
    # ``k`` is 3 on every bar, but it reads the bar, so its calls have the
    # class for a length that changes. Bars 1, 4, 7 and so on skip the calls.
    # The rule is in docs/reference/support-contracts.md: "A length that never
    # changes answers the fixed-length call's values", and a window takes "one
    # value for each bar that reaches it".
    names = [f"{kind}_{case}" for case in STEADY_CASES for kind in ("steady", "written")]
    block = "".join(
        statement.replace("{out}", f"{kind}_{case}_now").replace("{n}", argument)
        + f"{kind}_{case} := {kind}_{case}_now\n"
        for case, statement in STEADY_CASES.items()
        for kind, argument in (("steady", "k"), ("written", "3")))
    cpp = transpile(
        HEADER + "k = bar_index < 0 ? 2 : 3\n"
        + "".join(f"float {name} = na\n" for name in names)
        + "if bar_index % 3 != 1\n" + _indented(block))
    series_types = {ENGINE + row[0] for row in CASES.values()} | {
        "_PFSeriesSma", ENGINE + "PercentileNearestRank"}
    assert sum(len(_members(cpp, name)) for name in series_types) == len(STEADY_CASES)
    rows = oracle.per_bar_rows(
        run_emitted_tu(cpp, oracle.per_bar_driver(names), opt="-O0",
                       label="steady_lengths_on_skipped_bars"),
        len(names))
    differing = {}
    for index, case in enumerate(STEADY_CASES):
        steady, written = (oracle.column(rows, 2 * index + side) for side in (0, 1))
        # Twelve bars reach the calls. Half of them have to hold a value, or
        # the comparison would pass on na alone.
        assert sum(not math.isnan(value) for value in written) >= 6, case
        if not all(math.isnan(a) and math.isnan(b) or _close_to(a, b)
                   for a, b in zip(steady, written)):
            differing[case] = steady, written
    assert differing == {}


def test_a_flag_that_changes_by_bar_is_each_bars_own() -> None:
    # TradingView takes a series for the ``biased`` of ta.stdev and
    # ta.variance. The squared distances of three closes from their mean add
    # up to a sum that is divided by 3 on the bars 0, 2, 4, ... and by 2 on
    # the others: 10 12 11 gives 2 / 3 on bar 2, 12 11 15 gives 26 / 3 / 2 on
    # bar 3.
    source = (
        HEADER
        + "whole = bar_index % 2 == 0\n"
        + "float spread = ta.variance(close, 3, whole)\n"
        + "float width = ta.stdev(close, 3, whole)\n"
        + "plot(spread + width)\n"
    )
    rows = oracle.per_bar_rows(
        run_emitted_tu(transpile(source), oracle.per_bar_driver(("spread", "width")),
                       opt="-O0", label="series_biased_flag"),
        2)
    for bar, (spread, width) in enumerate(rows):
        window = _window(CLOSES, bar, 3)
        if window is None:
            assert math.isnan(spread) and math.isnan(width), bar
            continue
        expected = _population_variance(window) * 3 / (3 if bar % 2 == 0 else 2)
        assert _close_to(spread, expected) and _close_to(width, math.sqrt(expected)), bar


def _refusal(source: str, function: str, parameter: str):
    """TradingView expects a simple value here (CE10123)."""
    with pytest.raises(CompileError) as caught:
        transpile(source)
    diagnostic, = caught.value.diagnostics
    assert diagnostic.code == "PF-E2080"
    assert diagnostic.phase is Phase.ANALYZER
    assert diagnostic.hint is None
    assert diagnostic.message == (
        f"Cannot call '{function}' with a series argument for simple parameter '{parameter}'.")
    return diagnostic


# TradingView refuses a per-bar value for each of these arguments.
TRADINGVIEW_REFUSED = {
    "ema": ("float out = ta.ema(close, n)\n", "length"),
    "rma": ("float out = ta.rma(close, n)\n", "length"),
    "rsi": ("float out = ta.rsi(close, n)\n", "length"),
    "atr": ("float out = ta.atr(n)\n", "length"),
    "hma": ("float out = ta.hma(close, n)\n", "length"),
    "tsi": ("float out = ta.tsi(close, n, 25)\n", "short_length"),
    "macd": ("[out, signal, hist] = ta.macd(close, n, 26, 9)\n", "fastlen"),
    "dmi": ("[plus, minus, out] = ta.dmi(n, 14)\n", "diLength"),
    "kc": ("[out, upper, lower] = ta.kc(close, n, 1.5)\n", "length"),
    "kcw": ("float out = ta.kcw(close, n, 1.5)\n", "length"),
    "rci": ("float out = ta.rci(close, n)\n", "length"),
    "supertrend": ("[out, direction] = ta.supertrend(3.0, n)\n", "atrPeriod"),
    "bb_mult": ("[out, upper, lower] = ta.bb(close, 5, n)\n", "mult"),
    "bb_length_and_mult": ("[out, upper, lower] = ta.bb(close, n, n)\n", "mult"),
    # The length beside it may change: the refusal names the multiplier.
    "bb_mult_beside_length": (
        "[out, upper, lower] = ta.bb(close, bar_index % 5 + 2, n)\n", "mult"),
}


@pytest.mark.parametrize("case", list(TRADINGVIEW_REFUSED))
def test_a_per_bar_value_tradingview_refuses_stays_refused(case: str) -> None:
    statement, parameter = TRADINGVIEW_REFUSED[case]
    function = statement.split(" = ")[1].partition("(")[0]
    diagnostic = _refusal(HEADER + LENGTH + statement + "plot(out)\n", function, parameter)
    assert diagnostic.location.col == statement.rindex("n") + 1


def test_a_call_in_a_function_a_loop_reaches_takes_one_sample_for_the_bar() -> None:
    # ``f`` holds the call and reads the script's length ``n``. A loop runs it
    # three times on a bar, itself or through ``g``. Each pass gives the bar's
    # close, so the bar's constant-length call comes together three times.
    # Counting the passes as bars would answer on bar 1 already, from 10, 10,
    # 12 on its first pass, where ta.wma(close, 3) has two bars and is na.
    source = (
        HEADER + LENGTH
        + "".join(_statements("wma", f"r{length}", str(length)) for length in LENGTHS)
        + "f() => ta.wma(close, n)\n"
        + "g() => f()\n"
        + "float direct = 0.0\n"
        + "float nested = 0.0\n"
        + "for k = 1 to 3\n"
        + "    direct += f()\n"
        + "    nested += g()\n"
    )
    members = ("r2", "r3", "r4", "direct", "nested")
    # A loop that reaches the call used to refuse its length.
    rows = oracle.per_bar_rows(
        run_emitted_tu(transpile(source), oracle.per_bar_driver(members),
                       opt="-O0", label="series_length_reached_from_a_loop"),
        len(members))
    for bar, row in enumerate(rows):
        expected = 3 * row[bar % 3]
        for name, found in zip(members[3:], row[3:]):
            assert (math.isnan(found) if math.isnan(expected)
                    else _close_to(found, expected)), (bar, name, found, expected)


def test_a_per_bar_linreg_offset_is_refused() -> None:
    # TradingView declares ``offset`` simple. The call compiled here, with the
    # offset read on every bar, before this refusal.
    source = (
        HEADER
        + "k = bar_index % 3\n"
        + "float out = ta.linreg(close, 5, k)\n"
        + "plot(out)\n"
    )
    diagnostic = _refusal(source, "ta.linreg", "offset")
    assert diagnostic.location.line == 4


def test_a_per_bar_linreg_offset_is_refused_beside_a_per_bar_length() -> None:
    # The offset is what TradingView refuses: the refusal names it, not the
    # length, which the series class would take.
    source = (
        HEADER + LENGTH
        + "k = bar_index % 3\n"
        + "float out = ta.linreg(close, n, k)\n"
        + "plot(out)\n"
    )
    diagnostic = _refusal(source, "ta.linreg", "offset")
    assert diagnostic.location.line == 5


def test_a_per_bar_linreg_offset_is_refused_in_a_request_security_expression() -> None:
    # TradingView also requires a simple offset in the requested expression.
    source = (
        HEADER
        + 'float out = request.security(syminfo.tickerid, "60", '
        + "ta.linreg(close, 5, bar_index % 3))\n"
        + "plot(out)\n"
    )
    diagnostic = _refusal(source, "ta.linreg", "offset")
    assert diagnostic.location.line == 3


@pytest.mark.parametrize("offset", ["0", "2", 'input.int(1, "Offset")'])
def test_a_simple_linreg_offset_keeps_its_fixed_class(offset: str) -> None:
    source = HEADER + f"float out = ta.linreg(close, 5, {offset})\nplot(out)\n"
    cpp = transpile(source)
    assert _members(cpp, "pineforge::source::PineFixedLinreg")
    assert not _members(cpp, ENGINE + "Linreg")
