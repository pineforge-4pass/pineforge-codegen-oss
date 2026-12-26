"""na-preserving ``double`` -> ``int`` narrowing in the emitted C++.

Pine's ``na`` is a NaN at the ``double`` level and the engine's integer
sentinel (``na<int>() == INT_MIN``, ``include/pineforge/na.hpp``) at the
integer level. A whole number that can be na is kept in a ``double`` (quirk 9 in
docs/reference/known-codegen-quirks.md). Wherever codegen still puts a
``double``-valued expression into an ``int``-typed slot, such as an argument of
the engine, it must translate between the two: an *implicit* narrowing
of a NaN is undefined behaviour ([conv.fpint]), and the compilers disagree
about it — AppleClang arm64 and g++ aarch64 yield 0 at every ``-O``, g++
x86-64 yields ``INT_MIN`` at ``-O0``/``-O1`` and 0 at ``-O2``/``-O3``. One
strategy therefore booked one trade more built at ``-O3`` than at ``-O1``, where it
had as many as TradingView, from the same source.

The three checks here are layered:

* the unit witness pins the emitted *text* for the minimal reproducer;
* the class check asks the compiler for every implicit narrowing left in a
  battery of emissions — the same ``-Wfloat-conversion`` oracle that found
  the population-wide site list, so a new emission path that reintroduces a
  raw narrowing fails here rather than in a backtest;
* the behavioural witness compiles and *runs* the emitted translation unit
  against the real engine at two optimisation levels and reads the number
  back, which is the only check that can see a UB resolution.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone

import pytest

from pineforge_codegen import transpile

from ._compile import narrowing_diagnostics, run_emitted_tu
from ._numeric_expected import ROUND_WHOLE


# Minimal reproducer: ``ta.sma`` is ``na`` through its warm-up window, so the
# ``int`` variable is fed a NaN on the first bars. Shape of closed bench slot
# 181's ``t5Score = math.round(math.max(-100, math.min(100, <na-able sum>)))``.
NA_INT_PINE = """//@version=6
strategy("na int narrowing", overlay=true)
naSrc = ta.sma(close, 20)
naInt = math.round(naSrc)
"""


def _assignment_line(cpp: str, target: str) -> str:
    """The single emitted statement assigning ``target``."""
    hits = [
        ln for ln in cpp.splitlines()
        if re.match(rf"\s*{re.escape(target)} = ", ln)
    ]
    assert len(hits) == 1, f"expected one assignment to {target}, got {hits}"
    return hits[0]


def test_int_var_from_math_round_of_na_is_a_double():
    """``math.round(<na-able>)`` is stored as the double that it is.

    A double holds the na and every whole number up to 2 to the 53rd, so a
    value outside 32 bits is the number (``test_int_cast_wide.py``), and
    nothing is narrowed (quirk 9 in docs/reference/known-codegen-quirks.md).
    """
    cpp = transpile(NA_INT_PINE)
    assert "    double naInt = 0.0;" in cpp, "naInt can be na, so a double keeps it"
    assert _assignment_line(cpp, "naInt").strip() == f"naInt = {ROUND_WHOLE}(naSrc);"


def test_integer_valued_math_call_fits_an_int_parameter():
    source = """//@version=6
strategy("integer math argument")
f(int n) => n + 1
value = math.floor(close)
plot(f(value))
"""
    cpp = transpile(source)
    # math.floor returns Pine int (64-bit), so the declared int parameter is
    # the same 64-bit integer type the argument has: no narrowing at the call.
    # expectation corrected: int64_t -> double for what f gives, because the sum can
    # leave the whole numbers that 53 bits hold. Recorded on TradingView: such a sum
    # is rounded as that of two floats.
    assert "double f(int64_t n)" in cpp


# One Pine snippet per emission site that can put a double-valued expression
# into an int slot. Each must emit a translation unit with no implicit
# narrowing left.
NARROWING_SITES = {
    "assignment": """//@version=6
strategy("s", overlay=true)
var int slot = 0
slot := math.round(ta.sma(close, 20))
""",
    "var_decl": """//@version=6
strategy("s", overlay=true)
slot = math.round(ta.sma(close, 20))
plot(slot)
""",
    "na_reassign": """//@version=6
strategy("s", overlay=true)
var int slot = 0
if close > open
    slot := na
plot(slot)
""",
    "series_push": """//@version=6
strategy("s", overlay=true)
slot = math.floor(ta.sma(close, 20))
prev = slot[1]
plot(prev)
""",
    "function_argument": """//@version=6
strategy("s", overlay=true)
f(int n) => n * 2
plot(f(math.ceil(ta.sma(close, 20))))
""",
    "function_return": """//@version=6
strategy("s", overlay=true)
f() =>
    int r = 0
    r := math.round(ta.sma(close, 20))
    r
plot(f())
""",
    "ternary": """//@version=6
strategy("s", overlay=true)
slot = close > open ? math.round(ta.sma(close, 20)) : 0
plot(slot)
""",
    "for_bounds": """//@version=6
strategy("s", overlay=true)
n = math.round(ta.sma(close, 20))
total = 0.0
for i = 0 to n
    total += 1
plot(total)
""",
    "int_input": """//@version=6
strategy("s", overlay=true)
len = input.int(14, "len")
slot = math.round(ta.sma(close, len))
plot(slot)
""",
    "compound_assign": """//@version=6
strategy("s", overlay=true)
var int acc = 0
acc += math.round(ta.sma(close, 20))
plot(acc)
""",
    "for_bounds_from_array_size": """//@version=6
strategy("s", overlay=true)
var a = array.new<float>(0)
a.push(close)
total = 0.0
for i = 0 to a.size() - 1
    total += a.get(i)
plot(total)
""",
    # A calculation is kept in a double, also one that is made of settings alone.
    "for_bounds_from_settings": """//@version=6
strategy("s", overlay=true)
n = input.int(3)
first = n - 1
last = n * 4
stride = n + 1
total = 0
for i = first to last by stride
    total += i
for i = first + 1 to last - i by stride
    total += i
plot(total)
""",
    "runtime_var_init": """//@version=6
strategy("s", overlay=true)
var int anchor = bar_index - ta.highestbars(high, 20)
plot(anchor)
""",
    "color_parameter": """//@version=6
strategy("s", overlay=true)
paint(color c) => na(c) ? 0 : 1
plot(paint(na))
""",
    "trade_accessor_index": """//@version=6
strategy("s", overlay=true)
idx = math.round(ta.sma(close, 20))
p = strategy.closedtrades > 0 ? strategy.closedtrades.profit(idx) : 0.0
plot(p)
""",
    "udt_int_field": """//@version=6
strategy("s", overlay=true)
type Zone
    int strength
var z = Zone.new(0)
z.strength := math.round(ta.sma(close, 20))
plot(z.strength)
""",
    "int_series_history": """//@version=6
strategy("s", overlay=true)
var int state = 0
state := math.round(ta.sma(close, 20))
prev = state[1]
plot(prev)
""",
    "timestamp_calendar_fields": """//@version=6
strategy("s", overlay=true)
h = math.round(ta.sma(close, 20))
ts = timestamp(2024, 1, 1, h, 0, 0)
plot(ts > 0 ? 1 : 0)
""",
    # A 64-bit product over an int that can be na is na where that is; every
    # integer store of it keeps the na: an epoch array's elements (a braced
    # array.from does not narrow implicitly at all), a map or matrix int
    # value, and a function's, method's or history parameter's int.
    "wide_product_epoch_array": """//@version=6
strategy("s", overlay=true)
var int n = na
if bar_index >= 3
    n := bar_index
var ts = array.new_int()
ts.push(time)
ts.push(n * 1000000000)
ts.set(0, n * 1000000000)
ts.insert(0, n * 1000000000)
ts.unshift(n * 1000000000)
ts.fill(n * 1000000000)
a2 = array.from(time, time + n * 900000)
a3 = array.new_int(2, time + n * 900000)
plot(ts.size() + a2.size() + a3.size())
""",
    "wide_product_map_matrix": """//@version=6
strategy("s", overlay=true)
var int n = na
if bar_index >= 3
    n := bar_index
m = map.new<string, int>()
m.put("a", n * 1000000000)
mx = matrix.new<int>(1, 1, n * 1000000000)
mx.set(0, 0, n * 1000000000)
mx.fill(n * 1000000000)
plot(m.size() + mx.rows())
""",
    "wide_product_parameters": """//@version=6
strategy("s", overlay=true)
type T
    int v
method m(T this, int p) => this.v + p
f(int p) => p + 1
g(int src) => src - nz(src[1])
var int n = na
if bar_index >= 3
    n := bar_index
t = T.new(1)
plot(t.m(n * 1000000000) + f(n * 1000000000) + g(n * 1000000000))
""",
    "wide_product_payload_copy": """//@version=6
strategy("s", overlay=true)
var int n = 0
if bar_index >= 3
    n := bar_index
var int w = 0
w := n * 1000000000
w += n * 1000000000
x = request.security(syminfo.tickerid, "60", w)
plot(x)
""",
    "wide_product_format_time": """//@version=6
strategy("s", overlay=true)
var int n = na
if bar_index >= 3
    n := bar_index
s = str.format_time(time + n * 86400000, "yyyy-MM-dd", "UTC")
plot(str.length(s))
""",
    # A number that is worked out from an input is known to be whole. It is read
    # out of a double all the same, the slot of every calculation.
    "known_number_in_a_function": """//@version=6
strategy("s", overlay=true)
k = input.int(9) + 1
one(int m) => m + k
two(int m) =>
    if m > 1
        m + k
    else
        k + 1
plot(one(k) + two(k - 2))
""",
    "known_number_in_a_store": """//@version=6
strategy("s", overlay=true)
type T
    int n
k = input.int(9) + 1
var int held = 0
held := k
held += k
t = T.new(k)
t.n := k
a = array.from(k, 1)
a.push(k)
m = map.new<int, int>()
m.put(k, k)
plot(held + t.n + a.size() + m.size())
""",
    "known_number_in_a_call": """//@version=6
strategy("s", overlay=true)
k = input.int(1) + 1
ts = timestamp(2024, k, k, k, k, k)
s = str.replace("aaaa", "a", "b", k)
p = strategy.closedtrades > k ? strategy.closedtrades.profit(k) : 0.0
plot(ts + str.length(s) + p)
""",
    "enum_text": """//@version=6
strategy("s", overlay=true)
enum Mode
    fast = "Fast mode"
    slow = "Slow mode"
chosen = input.enum(Mode.fast, "Mode")
Mode mode = Mode.slow
if close > open
    mode := na
plot(str.length(str.tostring(chosen) + str.tostring(mode)))
""",
    "color_channel": """//@version=6
strategy("s", overlay=true)
var color tint = color.red
if close > open
    tint := na
channels(color c) => color.r(c) + color.g(c) + color.b(c) + color.t(c)
before() => color.r(tint[1])
plot(channels(tint) + before())
""",
    "array_element_in_place": """//@version=6
strategy("s", overlay=true)
var a = array.from(2, 8, 17)
int n = close > open ? na : 3
a[1] /= n
a[2] %= n
a[1] := n
a[2] += n
plot(a.size())
""",
    # The length of an indicator is worked out as a double here, and the class
    # takes an int. The first is the length of a function that a request calls.
    "length_of_a_requested_function": """//@version=6
strategy("s", overlay=true)
len = input.int(9, "len")
hull(src, n) =>
    half = math.max(1, int(math.round(n / 2.0)))
    root = math.max(1, int(math.round(math.sqrt(n))))
    ta.wma(2.0 * ta.wma(src, half) - ta.wma(src, n), root)
plot(request.security(syminfo.tickerid, "60", hull(close, len)))
""",
    "length_past_53_bits": """//@version=6
strategy("s", overlay=true)
len = input.int(9, "len")
times = input.int(2, "times")
plot(ta.wma(close, len * times))
""",
    "length_beside_a_number_of_the_symbol": """//@version=6
strategy("s", overlay=true)
len = input.int(9, "len")
times = input.int(2, "times")
mult = syminfo.type == "crypto" ? 2.5 : 2.0
width(src, n, m) => ta.bbw(src, math.max(1, int(math.round(n / 2.0))), m)
plot(request.security(syminfo.tickerid, "60", width(close, len, mult)))
plot(request.security(syminfo.tickerid, "60", ta.bbw(close, len * times, mult)))
""",
}


@pytest.mark.parametrize("site", sorted(NARROWING_SITES))
def test_no_implicit_double_to_int_narrowing(site):
    """The emitted TU contains no implicit floating-point -> integer conversion.

    The compiler is the oracle (``-Wfloat-conversion``); an explicit cast —
    which every na-preserving lowering is — is silent.
    """
    hits = narrowing_diagnostics(transpile(NARROWING_SITES[site]), label=f"{site}.cpp")
    assert hits == [], (
        f"{site}: implicit double->int narrowing left in the emitted C++:\n"
        + "\n".join(hits)
    )


# Reads the int back out of the emitted class after one bar. ``ta.sma(close,
# 20)`` is na on bar 1, and so is its rounding.
_NA_INT_DRIVER = """
#include <cmath>
#include <cstdio>

int main() {
    GeneratedStrategy s;
    pineforge::Bar bar{100.0, 101.0, 99.0, 100.5, 10.0, 1700000000000LL};
    s.on_source_bar(bar);
    if (std::isnan(s.naInt)) std::puts("naInt=na");
    else std::printf("naInt=%.17g\\n", s.naInt);
    return 0;
}
"""


@pytest.mark.parametrize("opt", ["-O0", "-O2"])
def test_emitted_tu_reads_na_int_at_every_optimisation_level(opt):
    """The *running* TU yields na for an na-fed int, at every -O.

    An implicit narrowing reads 0 on AppleClang arm64 at every level and on
    g++ x86-64 at -O2/-O3, which is the wrong value at every is_na() test
    downstream. The int is a double that holds the na (quirk 9 in
    docs/reference/known-codegen-quirks.md).
    """
    out = run_emitted_tu(
        transpile(NA_INT_PINE), _NA_INT_DRIVER, opt=opt, label="na-int"
    )
    assert out.strip() == "naInt=na", (
        f"emitted TU at {opt} did not preserve na through the int slot: {out!r}"
    )


# The first bar opens on 5 March 2024 at 06:07 UTC. No bar comes before it, so there is no
# ``month[1]`` on it. TradingView counts a missing part of a date as 0, and goes on counting
# from a part outside of its range: month 0 is the December before, hour 25 is one o'clock on
# the next day. A row has the moment on the first bar and, where that is another, on the second.
DATES = {
    # The date of the year 0 lies before 1970 and is a number below 0.
    "no_year": ("math.max(timestamp(year[1], 1, 1), 0)", (1970, 1, 1), (2024, 1, 1)),
    "no_month": ("timestamp(2024, month[1], 1)", (2023, 12, 1), (2024, 3, 1)),
    "no_day": ("timestamp(2024, 1, dayofmonth[1])", (2023, 12, 31), (2024, 1, 5)),
    "no_hour": ("timestamp(2024, 1, 1, hour[1], 0)", (2024, 1, 1), (2024, 1, 1, 6)),
    "no_minute": ("timestamp(2024, 1, 1, 0, minute[1])", (2024, 1, 1), (2024, 1, 1, 0, 7)),
    "no_second": ("timestamp(2024, 1, 1, 0, 0, second[1])", (2024, 1, 1)),
    "no_month_in_a_zone": (
        'timestamp("America/New_York", 2024, month[1], 1)', (2023, 12, 1, 5), (2024, 3, 1, 5)),
    "no_day_in_a_zone": (
        'timestamp("America/New_York", 2024, 1, dayofmonth[1])',
        (2023, 12, 31, 5), (2024, 1, 5, 5)),
    "no_day_ever": ("timestamp(2024, 1, none)", (2023, 12, 31)),
    "in_a_function": ("day_of(2024, month[1], dayofmonth[1])", (2023, 11, 30), (2024, 3, 5)),
    "in_a_request": (
        "request.security(syminfo.tickerid, timeframe.period, timestamp(2024, 1, dayofmonth[1]))",
        (2023, 12, 31), (2024, 1, 5)),
    "day_0": ("timestamp(2024, 3, nought)", (2024, 2, 29)),
    "day_32": ("timestamp(2024, 1, 32 + nought)", (2024, 2, 1)),
    "february_30": ("timestamp(2024, 2, 30 + nought)", (2024, 3, 1)),
    "month_0": ("timestamp(2024, nought, 1)", (2023, 12, 1)),
    "month_13": ("timestamp(2024, 13 + nought, 1)", (2025, 1, 1)),
    "hour_25": ("timestamp(2024, 1, 1, 25 + nought, 0)", (2024, 1, 2, 1)),
    "hour_below_0": ("timestamp(2024, 1, 1, -1 + nought, 0)", (2023, 12, 31, 23)),
    "minute_90": ("timestamp(2024, 1, 1, 0, 90 + nought)", (2024, 1, 1, 1, 30)),
    "second_below_0": (
        "timestamp(2024, 1, 1, 0, 0, -1 + nought)", (2023, 12, 31, 23, 59, 59)),
    "day_0_in_a_zone": ('timestamp("America/New_York", 2024, 3, nought)', (2024, 2, 29, 5)),
}


@pytest.mark.parametrize("opt", ["-O0", "-O2"])
def test_a_date_counts_a_missing_part_as_zero(opt):
    script = ('//@version=6\nstrategy("Dates")\nint none = na\nnought = bar_index - bar_index\n'
              "day_of(int y, int m, int d) => timestamp(y, m, d)\n"
              + "".join(f"{name} = {date}\n" for name, (date, *_moments) in DATES.items()))
    driver = """
#include <iostream>
int main() {
    Bar bars[] = {{10, 10, 10, 10, 1, 1709618820000LL}, {10, 10, 10, 10, 1, 1709618880000LL}};
    for (int count = 1; count <= 2; ++count) {
        GeneratedStrategy strategy;
        strategy.run(bars, count, "1", "1");
        for (double seen : {""" + ", ".join(f"double(strategy.{name})" for name in DATES) + """})
            if (is_na(seen)) std::cout << "na\\n";
            else std::cout << static_cast<int64_t>(seen) << "\\n";
        std::cout << strategy.last_error();
    }
}
"""
    out = run_emitted_tu(transpile(script), driver, opt=opt, label="dates").splitlines()
    for bar, seen in enumerate((out[:len(DATES)], out[len(DATES):])):
        assert dict(zip(DATES, seen, strict=True)) == {
            name: str(int(datetime(*moments[-bar], tzinfo=timezone.utc).timestamp()) * 1000)
            for name, (_date, *moments) in DATES.items()
        }, f"bar {bar}"


# On TradingView a date before 15 October 1582 counts by the calendar of that time, in which
# every hundredth year is a leap year too, and in a zone by its standard time of today
# (recorded). The moments here are worked out by that rule. In 1200, and in 1300 ahead of March,
# the old calendar is seven days behind today's. In the year 0 it is two days ahead of it. On
# the first bar ``year[1]`` is missing and counts as that year, a missing month as the December
# before.
OLD_DATES = {
    "missing_year": ("timestamp(year[1], 5, 17)", -62_155_555_200_000),
    "old_date": ("timestamp(1200, 5, 17)", -24_286_435_200_000),
    "missing_month": ("timestamp(1200, month[1], 17)", -24_299_568_000_000),
    "in_a_zone": ('timestamp("Asia/Tokyo", 1200, 5, 17)', -24_286_467_600_000),
    "july_in_a_zone": ('timestamp("Europe/Berlin", 1200, 7, 1)', -24_282_550_800_000),
    "by_an_offset": ('timestamp("GMT+0530", 1200, 5, 17)', -24_286_455_000_000),
    "leap_day_of_1300": ("timestamp(1300, 2, 29)", -21_137_414_400_000),
    # The readers of a time count by today's calendar, there too.
    "read_back": ("dayofmonth(timestamp(1200, 5, 17))", 24),
    # The day behind 4 October 1582 was the 15th.
    "one_day": ("timestamp(1582, 10, 15) - timestamp(1582, 10, 4)", 86_400_000),
    "new_calendar": ("timestamp(1600 + bar_index, 2, 29)", -11_670_998_400_000),
}


def test_a_date_before_1582_counts_by_the_old_calendar():
    script = ('//@version=6\nstrategy("Old dates")\n'
              + "".join(f"{name} = {date}\n" for name, (date, _moment) in OLD_DATES.items()))
    driver = """
#include <iostream>
int main() {
    Bar bar{10, 10, 10, 10, 1, 1709618820000LL};
    GeneratedStrategy strategy;
    strategy.run(&bar, 1, "1", "1");
    for (double seen : {""" + ", ".join(f"double(strategy.{name})" for name in OLD_DATES) + """})
        std::cout << static_cast<int64_t>(seen) << "\\n";
    std::cout << strategy.last_error();
}
"""
    out = run_emitted_tu(transpile(script), driver, opt="-O0", label="old dates").splitlines()
    assert dict(zip(OLD_DATES, map(int, out), strict=True)) == {
        name: moment for name, (_date, moment) in OLD_DATES.items()}


# On the first bar ``bar_index`` is 0 and ``n`` is missing.
_NA_ELEMENT_PINE = """//@version=6
strategy("na element", overlay=true)
var a = array.from(60, 17, 17, 17, 17)
int n = bar_index > 0 ? 1 : na
a[1] /= bar_index
a[2] /= n
a[3] := n
a[4] += n
"""

_NA_ELEMENT_DRIVER = """
#include <iostream>

int main() {
    GeneratedStrategy s;
    pineforge::Bar bar{100.0, 101.0, 99.0, 100.5, 10.0, 1700000000000LL};
    s.run(&bar, 1);
    std::cout << s.last_error();
    for (auto value : s.a) {
        if (pineforge::is_na(value)) std::cout << " na";
        else std::cout << " " << value;
    }
    return 0;
}
"""


@pytest.mark.parametrize("opt", ["-O0", "-O2"])
def test_an_element_written_in_place_keeps_a_missing_number(opt):
    """A whole number divided by zero or by a missing one is missing in Pine,
    also in an array that keeps its elements as ints.

    TradingView refuses a line that writes to ``a[1]``; PineForge takes it
    (docs/reference/support-contracts.md). A plain conversion gives 0 or the
    largest int for such an element on arm64.
    """
    out = run_emitted_tu(
        transpile(_NA_ELEMENT_PINE), _NA_ELEMENT_DRIVER, opt=opt, label="na-element"
    )
    assert out.split() == ["60", "na", "na", "na", "na"]


# The driver sets ``len`` to -4, and there is no root of a number below zero.
_NA_LENGTH_PINE = """//@version=6
strategy("na length", overlay=true)
len = input.int(9, "len")
late(src, n) => ta.mom(src, math.max(1, math.round(math.sqrt(n))))
onChart = late(close, len)
asked = request.security(syminfo.tickerid, timeframe.period, late(close, len))
plot(onChart + asked)
"""

_NA_LENGTH_DRIVER = """
#include <cmath>
#include <iostream>

int main() {
    GeneratedStrategy s;
    strategy_set_input(&s, "len", "-4");
    pineforge::Bar bars[4];
    for (int i = 0; i < 4; ++i)
        bars[i] = {100.0 + i, 101.0 + i, 99.0 + i, 100.5 + i, 10.0, 1700000040000LL + i * 60000LL};
    s.run(bars, 4, "1", "1");
    std::cout << s.last_error() << (std::isnan(s.onChart) ? " na" : " number")
              << (std::isnan(s.asked) ? " na" : " number");
    return 0;
}
"""


@pytest.mark.parametrize("opt", ["-O0", "-O2"])
def test_a_missing_length_stays_missing_in_a_request(opt):
    """A length that is missing is missing for the chart and for a request.

    A plain conversion gives 0 for the length of the request, on arm64 and
    where g++ sees the NaN, and ``ta.mom`` over no bar is 0, not na.
    """
    out = run_emitted_tu(
        transpile(_NA_LENGTH_PINE), _NA_LENGTH_DRIVER, opt=opt, label="na-length"
    )
    assert out.split() == ["na", "na"]
