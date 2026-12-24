"""A whole number of Pine has 53 bits, whoever made it, and no end.

Recorded on TradingView: ``100000 * 100000``, ``int()`` of 5000000000 and three times that are
exact, on the chart, in a request, in an array and in a map. From 2 to the 53rd on every sum,
difference and product is rounded as that of two floats is, and none ends at 64 bits. The C++ of a
whole number has 32 bits only where every value of it is known to fit in them, and is a double where
one isn't known to stay below 2 to the 53rd (``TypeInferer._int_range``).

The expected values below are plain arithmetic, stated beside each row, or recorded ones. The rows
run at ``-O0`` and ``-O2``: a sum past 32 bits of two C++ ``int`` is undefined, so one level alone
shows little.
"""

import math
import re

import pytest

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu
from tests._series_sma_oracle import per_bar_driver, per_bar_rows

HEAD = '//@version=6\nstrategy("Whole numbers")\n'

# Four functions of one line, each adding the one before to itself: 16 * 3 * 100000 = 4800000, and
# 4800000 * 4800000 = 23040000000000.
CHAIN = (
    "f0(x) => x * 3\n"
    + "".join(f"f{n}(x) => f{n - 1}(x) + f{n - 1}(x)\n" for n in range(1, 5))
    + "square(x) => f4(x) * f4(x)\n"
)

# Two bars of fifteen minutes. The second opens at 1700000100000; each has a volume of 5000000000.
# name -> (Pine body, the value of o0 after the second bar)
ROWS = {
    "product_of_two_results": (
        CHAIN + "o0 = square(100000) * 1.0\n", 23040000000000),
    "product_of_two_results_in_a_request": (
        CHAIN + 'o0 = request.security(syminfo.tickerid, "15", square(100000) * 1.0)\n',
        23040000000000),
    # The function gives another call a float: 50001 * 50001, and 2 beside it on the chart. Where
    # the function around it takes both as well, 50001 * 50001 + 2 * 2.
    "product_of_two_results_beside_a_float": (
        "same(v) => v\n"
        "o0 = same(bar_index + 50000) * same(bar_index + 50000) + same(2.0)\n", 2500100003),
    "product_of_two_results_beside_a_float_in_a_function": (
        "same(v) => v\nsquare(w) => same(w) * same(w)\n"
        "o0 = square(bar_index + 50000) + square(2.0)\n", 2500100005),
    "product_of_two_results_beside_a_float_in_a_request": (
        "same(v) => v\ntwo = same(2.0)\n"
        'o0 = request.security(syminfo.tickerid, "15", '
        "same(bar_index + 50000) * same(bar_index + 50000))\n", 2500100001),
    # 2000000000 + 2000000000
    "sum_of_two_results": (
        "large() => 2000000000\no0 = large() + large()\n", 4000000000),
    # The same sum of a parameter.
    "sum_of_a_parameter": (
        "twice(int x) => x + x\nint o0 = twice(2000000000)\n", 4000000000),
    # The call of a function tells which method its ``v.name()`` is, and that gets what it brings.
    "time_through_a_method_in_a_function": (
        "method keep(int t) => t\nkept(v) => v.keep()\no0 = kept(time)\n", 1700000100000),
    # 50000 * 100000, and 5 * 100000 beside it.
    "product_of_a_method_in_a_function": (
        "method scaled(int n) => n * 100000\nlarge(v) => v.scaled()\nfive = 5\n"
        "small = five.scaled()\no0 = large(bar_index + 49999)\n", 5000000000),
    # The array of the script is the array of the method.
    "time_in_an_array_that_a_method_fills": (
        "method append(array<int> into, int t) => into.push(t)\n"
        "note(held) =>\n    held.append(time)\n    0\n"
        "times = array.new<int>()\nnote(times)\no0 = times.last()\n", 1700000100000),
    # 48271 * 48271
    "product_of_two_elements": (
        "seeds = array.from(48271, 48271)\n"
        "int o0 = array.get(seeds, 0) * array.get(seeds, 1)\n", 2330089441),
    # 2000000000 + 2000000000
    "sum_of_a_field": (
        "type Box\n    int n\nb = Box.new(2000000000)\nint o0 = b.n + b.n\n", 4000000000),
    # 1500000000 on each of the two bars.
    "count_by_a_large_step": (
        "var int total = 0\ntotal += 1500000000\no0 = total\n", 3000000000),
    # The third pass is at the time plus two.
    "loop_that_starts_at_a_time": (
        "int last = 0\nint passes = 0\n"
        "for i = time to time + 5\n"
        "    last := i\n    passes += 1\n    if passes == 3\n        break\n"
        "o0 = last\n", 1700000100002),
    "part_of_a_requested_tuple": (
        '[v, c] = request.security(syminfo.tickerid, "15", [int(volume), close])\n'
        "o0 = v\n", 5000000000),
    # 4000000000 written once by the function that the request runs.
    "variable_of_a_requested_function": (
        "held() =>\n    var int v = 4000000000\n    v\n"
        'o0 = request.security(syminfo.tickerid, "15", held())\n', 4000000000),
    # The sum goes back into the tuple it came from: 0 + 1 on the first bar and 1 + 1 on the
    # second, times 1500000000.
    "part_that_goes_back_into_its_tuple": (
        "var int p = 0\n[a, b] = if close > open\n    [p, 1]\nelse\n    [0, 2]\n"
        "p := a + b\no0 = p * 1500000000\n", 3000000000),
    # A float is one in a request, too, where a whole number is written to it. On the second bar
    # each of these holds 50001: 50001 * 50001.
    "square_of_a_float_in_a_request": (
        "float x = bar_index + 50000\n"
        'o0 = request.security(syminfo.tickerid, "15", x * x)\n', 2500100001),
    "square_of_a_float_parameter_in_a_request": (
        "square(float v) => v * v\n"
        'o0 = request.security(syminfo.tickerid, "15", square(bar_index + 50000))\n', 2500100001),
    # The same function is given a price as well.
    "square_of_a_parameter_in_a_request": (
        "square(x) => x * x\nprice = square(close)\n"
        'o0 = request.security(syminfo.tickerid, "15", square(bar_index + 50000))\n', 2500100001),
    # Under a built-in call too, without and with that price.
    "square_under_nz_in_a_request": (
        "square(x) => nz(x * x)\n"
        'o0 = request.security(syminfo.tickerid, "15", square(bar_index + 50000))\n', 2500100001),
    "square_under_nz_of_a_parameter_that_takes_a_price_in_a_request": (
        "square(x) => nz(x * x)\nprice = square(close)\n"
        'o0 = request.security(syminfo.tickerid, "15", square(bar_index + 50000))\n', 2500100001),
    # 50002 * 50002
    "square_under_nz_of_a_local_in_a_request": (
        "square(x) =>\n    int y = x + 1\n    nz(y * y)\n"
        'o0 = request.security(syminfo.tickerid, "15", square(bar_index + 50000))\n', 2500200004),
    "square_of_a_float_that_takes_a_count_in_a_request": (
        "var int count = 50000\ncount += 1\nfloat x = count\n"
        'o0 = request.security(syminfo.tickerid, "15", x * x)\n', 2500200004),
    # 5 / 2 * 2, and 4 in whole numbers.
    "half_of_a_float_in_a_request": (
        "float x = bar_index + 4\n"
        'o0 = request.security(syminfo.tickerid, "15", math.abs(x) / 2 * 2)\n', 5),
    "half_of_a_whole_number_in_a_request": (
        'o0 = request.security(syminfo.tickerid, "15", math.abs(bar_index + 4) / 2 * 2)\n', 5),
    "half_of_nz_of_a_parameter_in_a_request": (
        "half(x) => nz(x, 1) / 2 * 2\n"
        'o0 = request.security(syminfo.tickerid, "15", half(bar_index + 4))\n', 5),
    # 50001 * 50001
    "square_of_nz_of_a_parameter_in_a_request": (
        "square(x) => nz(x, 1) * nz(x, 1)\n"
        'o0 = request.security(syminfo.tickerid, "15", square(bar_index + 50000))\n', 2500100001),
    # 30 * 86400000. The absolute value of a whole number is one, too. Nothing bounds the first
    # setting, so its product could pass 53 bits as well.
    "product_of_an_absolute_value": (
        "days = input.int(30)\no0 = math.abs(days) * 86400000\n", 2592000000),
    "product_of_a_bounded_absolute_value": (
        "days = input.int(30, minval = 1, maxval = 365)\n"
        "o0 = math.abs(days) * 86400000\n", 2592000000),
    "product_of_an_absolute_value_of_a_parameter": (
        "far(int n) => math.abs(n) * 86400000\ndays = input.int(30)\no0 = far(days)\n", 2592000000),
    # (30 + 1) * 86400000
    "product_of_a_sum_with_an_absolute_value": (
        "days = input.int(30, minval = 1, maxval = 365)\n"
        "o0 = (math.abs(days) + 1) * 86400000\n", 2678400000),
    # (2000000000 + 2000000000) / 2
    "mean_of_two_large_numbers": (
        "n = input.int(2000000000)\no0 = math.avg(n, n)\n", 2000000000),
    "mean_of_two_large_numbers_in_a_request": (
        "n = input.int(2000000000)\n"
        'o0 = request.security(syminfo.tickerid, "15", math.avg(n, n))\n', 2000000000),
}

DRIVER = r"""
#include <iomanip>
#include <iostream>
int main() {
    GeneratedStrategy strategy;
    Bar series[2] = {Bar{100.0, 101.0, 99.0, 100.5, 5.0e9, 1699999200000LL},
                     Bar{100.0, 101.0, 99.0, 100.5, 5.0e9, 1700000100000LL}};
    strategy.run(series, 2, "15", "15");
    std::cout << std::fixed << std::setprecision(0) << static_cast<double>(strategy.o0)
              << strategy.last_error() << "\n";
}
"""


@pytest.mark.parametrize("opt", ["-O0", "-O2"])
@pytest.mark.parametrize("row", sorted(ROWS))
def test_a_whole_number_past_32_bits_is_exact(row: str, opt: str):
    body, expected = ROWS[row]
    out = run_emitted_tu(transpile(HEAD + body), DRIVER, opt=opt, label=f"whole number {row}")
    assert out == f"{expected}\n"


# A variable, a parameter, a field and a function's result have 64 bits wherever 32 may not hold
# what they are given, whoever makes it: an indicator, the sum of an array, the distance of its
# ends, the trace of a matrix, a quotient, a tuple that is chosen, the past of a parameter. And
# wherever it is given to them: also in a part of a tuple, in the header of a loop, in the list
# that a loop goes through and by a function that has a second name for the object. The bars open at
# 1704067200000 and at 1704068100000, and each closes higher than it opens.
GIVEN = """\
n = input.int(50000)
var int from_indicator = 0
from_indicator := ta.valuewhen(close > open, n, 0) * 100000
handed_on(int x) => x
int from_function = handed_on(ta.valuewhen(close > open, n, 0) * 100000)
twins = array.from(2000000000, 2000000000)
var int from_sum = 0
from_sum := twins.sum()
apart = array.from(-2000000000, 2000000000)
var int from_distance = 0
from_distance := apart.range()
grid = matrix.new<int>(2, 2, 2000000000)
var int from_trace = 0
from_trace := grid.trace()
given_back(int x) => x
int from_quotient = given_back(time / 10)
chosen() =>
    [a, b] = if close > open
        [time, 1]
    else
        [0, 2]
    int held = a
    held
int from_tuple = chosen()
earlier(int t) =>
    int before = t[1]
    before
int from_the_past = earlier(time)
in_a_part(int x) => x
type Held
    int it
parts() => [in_a_part(time), Held.new(time), array.from(time)]
[part, held, times] = parts()
int from_a_part = part
int from_a_field = int(held.it / 10)
int from_an_element = times.first()
in_a_header(x) => x
int from_a_header = 0
for i = in_a_header(time) to in_a_header(time)
    from_a_header := i
now = time
method in_a_list(int this) => this
int from_a_list = 0
for v in array.from(now.in_a_list())
    from_a_list := v
type Stamped
    int it
stamp(given) =>
    named = given
    named.it := time
    int read_back = named.it
    int(read_back / 10)
stamped = Stamped.new(0)
int from_a_second_name = stamp(stamped)
int from_a_field_written_there = int(stamped.it / 10)
"""
GIVEN_VALUES = {
    "from_indicator": 5000000000,  # 50000 * 100000
    "from_function": 5000000000,
    "from_sum": 4000000000,  # 2000000000 + 2000000000
    "from_distance": 4000000000,  # 2000000000 - -2000000000
    "from_trace": 4000000000,  # 2000000000 + 2000000000
    "from_quotient": 170406810000,  # 1704068100000 / 10
    "from_tuple": 1704068100000,
    "from_the_past": 1704067200000,
    "from_a_part": 1704068100000,
    "from_a_field": 170406810000,  # 1704068100000 / 10
    "from_an_element": 1704068100000,
    "from_a_header": 1704068100000,
    "from_a_list": 1704068100000,
    "from_a_second_name": 170406810000,  # 1704068100000 / 10
    "from_a_field_written_there": 170406810000,
}


@pytest.mark.parametrize("opt", ["-O0", "-O2"])
def test_a_slot_has_the_bits_of_what_it_is_given(opt: str):
    out = run_emitted_tu(
        transpile(HEAD + GIVEN), per_bar_driver(GIVEN_VALUES, closes=(2, 3), minutes=15),
        opt=opt, label="slots of whole numbers")
    values = per_bar_rows(out, len(GIVEN_VALUES), bars=2)[-1]
    assert dict(zip(GIVEN_VALUES, values)) == GIVEN_VALUES


# Three generators of random numbers. The products of the first and of the third leave 53 bits and
# are rounded there, and the remainder is that of the rounded number.
GENERATORS = """\
var int big = 42
var int small = 42
var int wide = 42
big := (big * 1103515245 + 12345) % 2147483648
small := small * 48271 % 2147483647
wide := (wide * 6364136223 + 1442695040) % 4294967296
drawn() =>
    var int seed = 42
    seed := (seed * 1103515245 + 12345) % 2147483648
    seed
int from_function = drawn()
int from_request = request.security(syminfo.tickerid, "15", drawn())
"""
# Recorded on TradingView: the first twelve numbers of each.
BIG = (1250496027, 1116302080, 1964818176, 1500480256, 1617229568, 1480547072,
       1119088384, 326038272, 105359168, 486008448, 617108672, 2141111808)
GENERATED = {
    "big": BIG,
    "small": (2027382, 1226992407, 551494037, 961371815, 1404753842, 2076553157,
              1350734175, 1538354858, 90320905, 488601845, 1634248641, 1151860813),
    "wide": (2448444054, 2831454208, 3816503296, 3952181248, 287064064, 4247357440,
             2728214528, 516458496, 2447261696, 3668412416, 4007608320, 549879808),
    "from_function": BIG,
    "from_request": BIG,
}


@pytest.mark.parametrize("opt", ["-O0", "-O2"])
def test_a_generator_gives_the_recorded_random_numbers(opt: str):
    out = run_emitted_tu(
        transpile(HEAD + GENERATORS), per_bar_driver(GENERATED, closes=(1,) * 12, minutes=15),
        opt=opt, label="generators of random numbers")
    bars = per_bar_rows(out, len(GENERATED), bars=12)
    assert dict(zip(GENERATED, zip(*bars))) == GENERATED


# A generator that keeps its last number in a list. From the seed 1 it makes 48271, 182605794,
# 1291394886, 1914720637, 2078669041, 407355683, 1105902161 and 854716505, two on each bar. The
# whole parts of their 65536ths are 0, 2786, 19705, 29216, 31717, 6215, 16874 and 13041: ``first``
# is 0, 5, 7 and 4, and the second number of ``drawn(10)`` is 6, 6, 5 and 1.
DRAWN = """\
var array<int> state = array.from(1)
var array<int> kept = array.new<int>(1, 0)
drawn(int most) =>
    int s = int((array.get(state, 0) * 48271) % 2147483647)
    array.set(state, 0, s)
    int(s / 65536) % most
int first = drawn(10)
"""
# name -> (what stores the second number, what the list holds after each bar)
STORES = {
    "a_sum": ("kept.set(0, 7 + drawn(10))\n", (13, 13, 12, 8)),
    "a_difference": ("kept.set(0, drawn(10) - 7)\n", (-1, -1, -2, -6)),
    "a_count_times_ten": ("kept.set(0, 10 * (1 + drawn(10)))\n", (70, 70, 60, 20)),
    "a_product": (
        "kept.set(0, first * drawn(10) * 100000)\n", (0, 3000000, 3500000, 400000)),
    # The rest of the second number by 2 is 0, 0, 1 and 1.
    "a_chosen_number": (
        "int q = drawn(2)\nint p = first < 5 ? 0 : 5 + q\nkept.set(0, p)\n", (0, 5, 6, 0)),
    # Two variables hand a number to each other: the second pass stores that of the first.
    "a_number_handed_back": (
        "int q = drawn(2)\nint held = 0\nfor k = 0 to 1\n    int p = k == 0 ? 5 + q : 7\n"
        "    if k == 1\n        p := held\n    held := p\n    kept.set(0, p)\n", (5, 5, 6, 6)),
    "by_a_parameter": (
        "shifted(int more) => more + drawn(10)\nkept.set(0, shifted(7))\n", (13, 13, 12, 8)),
    "in_a_method": (
        "method draw(array<int> this, int more) =>\n    this.set(0, more + drawn(10))\n"
        "    this.size()\nint size = kept.draw(7)\n", (13, 13, 12, 8)),
    "into_a_list_it_is_handed": (
        "put(array<int> list, int number) =>\n    list.set(0, number)\n    list.size()\n"
        "int size = put(kept, 7 + drawn(10))\n", (13, 13, 12, 8)),
    # This sum leaves 32 bits, and the list has 64.
    "a_sum_past_32_bits": (
        "kept.set(0, 2147483645 + drawn(10))\n",
        (2147483651, 2147483651, 2147483650, 2147483646)),
}


@pytest.mark.parametrize("row", sorted(STORES))
def test_a_drawn_number_fits_the_list_it_is_kept_in(row: str):
    body, held = STORES[row]
    out = run_emitted_tu(
        transpile(HEAD + DRAWN + body + "int o0 = kept.get(0)\n"),
        per_bar_driver(("o0",), closes=(1,) * 4, minutes=15), opt="-O0", label=row)
    assert per_bar_rows(out, 1, bars=4) == [(number,) for number in held]


# The same generator, and ``given`` is the first number whose size is asked: ``shown`` hands it
# on. The rests of the first numbers by 3 are 0, 1, 1 and 2. ``other`` is 13, 13, 12 and 8 at the
# end of each bar, and ``given`` takes that of the bar before.
ASKED_BY_NAME = """\
var array<int> state = array.from(1)
var array<int> kept = array.new<int>(1, 0)
var int taken = 0
var int given = 0
var int other = 0
shown() => given
drawn(int most) =>
    int s = int((array.get(state, 0) * 48271) % 2147483647)
    array.set(state, 0, s)
    int(s / 65536) % most
taken := shown()
given := drawn(3) + other
other := 7 + drawn(10)
kept.set(0, other)
kept.set(0, given)
int o0 = kept.get(0)
int o1 = given
int o2 = taken
"""


def test_a_drawn_number_is_as_small_whoever_asks_first():
    out = run_emitted_tu(
        transpile(HEAD + ASKED_BY_NAME),
        per_bar_driver(("o0", "o1", "o2"), closes=(1,) * 4, minutes=15), opt="-O0",
        label="a sum of two drawn numbers")
    assert per_bar_rows(out, 3, bars=4) == [(0, 0, 0), (14, 14, 0), (14, 14, 14), (14, 14, 14)]


# Whole numbers at the border of 53 bits and past the 64th. ``one`` is 1 on the second bar.
LARGE = """\
int one = bar_index
int border = 9007199254740992
int one_on = border + one
int two_on = border + 2 * one
int one_and_one_on = border + one + one
int there_and_back = border + one - border
int third = 3000000019 * (3000000019 * one)
int third_and_back = third + one - third
int third_rest = third % 1000
int half = 4611686018427387904 * one
int twice = half * 2
int four_times = half * 4
int by_itself = half * half
int rest = half * 4 % 7
int cut = int(1e19 * one)
int cut_far = int(1e300 * one)
int cut_and_doubled = int(1e19 * one)
cut_and_doubled := cut_and_doubled * 2
int far = 9007199254740993 * one
int equal = far == 9007199254740992 * one ? 1 : 0
int greater = far > 9007199254740992 * one ? 1 : 0
float as_float = float(far)
int divided = int(far / 3)
int odd = far * 3 % 2
int larger = math.max(far, one)
int unsigned_far = math.abs(-far)
"""
# Recorded on TradingView. It prints 2 to the 62nd as 4611686018427387900, twice that as
# 9223372036854776000, four times as 18446744073709552000 and its square as 2.1267647933E37.
LARGE_VALUES = {
    "one_on": 9007199254740992,
    "two_on": 9007199254740994,
    "one_and_one_on": 9007199254740992,
    "there_and_back": 0,
    "third": 9000000114000000000,
    "third_and_back": 0,
    "third_rest": 0,
    "half": 2**62,
    "twice": 2**63,
    "four_times": 2**64,
    "by_itself": 2**124,
    "rest": 2,
    # int() of a float ends at 64 bits, and twice that doesn't.
    "cut": 2**63,
    "cut_far": 2**63,
    "cut_and_doubled": 2**64,
    "far": 9007199254740992,
    "equal": 1,
    "greater": 0,
    "as_float": 9007199254740992,
    "divided": 3002399751580330,
    "odd": 0,
    "larger": 9007199254740992,
    "unsigned_far": 9007199254740992,
}

# Every place takes such a number as it was worked out and hands it on. ``large`` is 2 to the 62nd
# from the second bar on, and the script is read on the third.
PLACES = """\
type Box
    int n
int large = 4611686018427387904 * (bar_index > 0 ? 1 : 0)
held = Box.new(large * 4)
int from_field = held.n
four_times(int x) => x * 4
int from_function = four_times(large)
kept = array.from(large * 4, 7)
int from_array = kept.get(0)
int small_beside = kept.get(1)
counts = map.new<string, int>()
counts.put("a", large * 4)
int from_map = counts.get("a")
grid = matrix.new<int>(1, 1, large * 4)
int from_matrix = grid.get(0, 0)
with_itself(int x) => [x * 4, x]
[from_tuple, itself] = with_itself(large)
sum_of(array<int> values) =>
    int total = 0
    for value in values
        total += value
    total
int from_loop = sum_of(array.from(large * 4, large * 4))
var int counted = 0
counted += large * 4
int from_the_past = from_field[1]
int from_request = request.security(syminfo.tickerid, "15", large * 4)
"""
PLACES_VALUES = {
    "from_field": 2**64,  # 2**62 * 4
    "from_function": 2**64,
    "from_array": 2**64,
    "small_beside": 7,
    "from_map": 2**64,
    "from_matrix": 2**64,
    "from_tuple": 2**64,
    "itself": 2**62,
    "from_loop": 2**65,  # 2**64 + 2**64
    "counted": 2**65,  # 2**64 on the second bar and on the third
    "from_the_past": 2**64,
    "from_request": 2**64,
}

# What is made of constants alone is worked out before the script runs, and there not even int()
# ends at 64 bits. A ``var`` has such a number from its first bar on.
CONSTANTS = """\
huge = 1e19
int cut = int(1e19)
int cut_below_zero = int(-1e19)
int cut_by_name = int(huge)
int tenfold = int(1e18) * 10
int written = str.tostring(int(1e19)) == "10000000000000000000" ? 1 : 0
int written_below_zero = str.tostring(int(-1e19)) == "-10000000000000000000" ? 1 : 0
int from_request = request.security(syminfo.tickerid, "15", int(1e19))
var int first = int(1e19)
var int first_below_zero = int(-1e19)
var int first_product = 4611686018427387904 * 4
var float first_float = 1e20
int first_before = first[1]
"""
CONSTANTS_VALUES = {
    # Recorded on TradingView: int(1e19) and int(1e18) * 10 are 10000000000000000000.
    "cut": 10**19,
    "cut_below_zero": -(10**19),
    "cut_by_name": 10**19,
    "tenfold": 10**19,
    "written": 1,
    "written_below_zero": 1,
    "from_request": 10**19,
    "first": 10**19,
    "first_below_zero": -(10**19),
    "first_product": 2**64,  # 2**62 * 4
    "first_float": 10**20,
    "first_before": 10**19,
}


@pytest.mark.parametrize("opt", ["-O0", "-O2"])
@pytest.mark.parametrize("body, expected, bars", [
    pytest.param(LARGE, LARGE_VALUES, 2, id="recorded"),
    pytest.param(PLACES, PLACES_VALUES, 3, id="every-place"),
    pytest.param(CONSTANTS, CONSTANTS_VALUES, 2, id="constants"),
])
def test_a_whole_number_past_53_bits_is_rounded_and_has_no_end(
        body: str, expected: dict, bars: int, opt: str):
    out = run_emitted_tu(
        transpile(HEAD + body), per_bar_driver(expected, closes=(1,) * bars, minutes=15),
        opt=opt, label="whole numbers past 53 bits")
    values = per_bar_rows(out, len(expected), bars=bars)[-1]
    assert dict(zip(expected, values)) == expected


# What a map and a matrix hold, and what reads it. Two bars, each closes at 5000000000.
HELD = """\
counts = map.new<string, int>()
counts.put("a", 5000000000)
grid = matrix.new<int>(1, 2, 5000000000)
int from_map = counts.get("a") * 3
int from_matrix = grid.get(0, 1) * 3
int from_values = counts.values().get(0)
int from_row = grid.row(0).last()
through_loops() =>
    int total = 0
    for [name, count] in counts
        total += count
    for cells in grid
        total += cells.get(0)
    total
int from_loops = through_loops()
store(map<string, int> kept, int count) =>
    kept.put("b", count)
    kept.get("b")
int from_function = store(map.new<string, int>(), 5000000000)
var before = map.new<string, int>()
int from_put = before.put("a", 5000000000 + bar_index)
asked() =>
    kept = map.new<string, int>()
    kept.put("a", int(close))
    cells = matrix.new<int>(1, 1, int(close))
    kept.get("a") + cells.get(0, 0)
int from_request = request.security(syminfo.tickerid, "15", asked())
factors = matrix.new<int>(1, 1, 100000)
int from_product = factors.mult(array.from(100000)).get(0)
"""
HELD_VALUES = {
    "from_map": 15000000000,  # 5000000000 * 3
    "from_matrix": 15000000000,
    "from_values": 5000000000,
    "from_row": 5000000000,
    "from_loops": 10000000000,  # 5000000000 of the map and as much of the matrix
    "from_function": 5000000000,
    "from_put": 5000000000,  # what the first bar put there
    "from_request": 10000000000,  # 5000000000 + 5000000000
    "from_product": 10000000000,  # 100000 * 100000
}

# An array of small numbers has elements of 32 bits. Beside a map or a matrix its numbers stay what
# they are, and what is missing stays missing (None).
BESIDE_ARRAYS = """\
grid = matrix.new<int>(1, 2, 5000000000)
small = array.from(7)
either = bar_index == 0 ? small : grid.row(0)
int from_choice = either.get(0)
of_two(bool first, array<int> one, matrix<int> other) =>
    array<int> taken = if first
        one
    else
        other.row(0)
    taken.get(0)
int from_if = of_two(bar_index == 0, small, grid)
same(array<int> given) => given
sum_of_row(matrix<int> other) =>
    int total = 0
    for cell in same(other.row(0))
        total += cell
    total
int from_loop_header = sum_of_row(grid)
places = array.from(3, 1).sort_indices()
int first_place = places.get(0)
if bar_index > 0
    places := grid.row(0)
int from_places = places.get(0)
sevens = matrix.new<int>(1, 1, 7)
later = matrix.row(sevens, 0)
later.push(5000000000)
int small_in_later = later.get(0)
int wide_in_later = later.get(1)
opened = map.new<int, int>()
opened.put(5000000000, 1)
array<int> keys = opened.keys()
int from_keys = keys.get(0)
int gap = bar_index == 0 ? 1 : na
sums = array.new<int>()
sums.push(gap + 1)
float missing_in_array = sums.get(0)
grown = matrix.new<int>()
grown.add_row(0, array.from(7, gap))
int small_in_row = grown.get(0, 0)
float missing_in_row = grown.get(0, 1)
blank = matrix.new<int>(1, 1)
float missing_element = blank.get(0, 0)
float missing_sum = blank.get(0, 0) + 1
"""
BESIDE_ARRAYS_VALUES = {
    "from_choice": 5000000000,
    "from_if": 5000000000,
    "from_loop_header": 10000000000,  # 5000000000 + 5000000000
    "first_place": 1,  # 1 is smaller than 3
    "from_places": 5000000000,
    "small_in_later": 7,
    "wide_in_later": 5000000000,  # what the script pushed behind the 7
    "from_keys": 5000000000,
    "missing_in_array": None,
    "small_in_row": 7,
    "missing_in_row": None,
    "missing_element": None,
    "missing_sum": None,
}


@pytest.mark.parametrize("opt", ["-O0", "-O2"])
@pytest.mark.parametrize("body, expected", [
    pytest.param(HELD, HELD_VALUES, id="held"),
    pytest.param(BESIDE_ARRAYS, BESIDE_ARRAYS_VALUES, id="beside-arrays"),
])
def test_a_map_and_a_matrix_hold_64_bits(body: str, expected: dict, opt: str):
    out = run_emitted_tu(
        transpile(HEAD + body), per_bar_driver(expected, closes=(5000000000,) * 2, minutes=15),
        opt=opt, label="maps and matrices of whole numbers")
    values = per_bar_rows(out, len(expected), bars=2)[-1]
    assert {name: None if math.isnan(value) else value
            for name, value in zip(expected, values)} == expected


# A setting can be past 32 bits by its default, by ``maxval`` or by one of its ``options``.
SETTINGS = """\
int by_default = input.int(5000000000, "By default")
plain = input(5000000000, "Plain")
int by_bound = input.int(1, "By bound", minval = 0, maxval = 10000000000)
int by_choice = input.int(1, "By choice", options = [1, 6000000000])
int tripled = by_bound * 3
"""
TYPED = (("By bound", 8000000000), ("By choice", 6000000000))
SETTINGS_VALUES = {
    "by_default": 5000000000,
    "plain": 5000000000,
    "by_bound": 8000000000,
    "by_choice": 6000000000,
    "tripled": 24000000000,  # 8000000000 * 3
}


@pytest.mark.parametrize("opt", ["-O0", "-O2"])
def test_a_setting_past_32_bits_is_exact(opt: str):
    out = run_emitted_tu(
        transpile(HEAD + SETTINGS), per_bar_driver(SETTINGS_VALUES, TYPED, closes=(2, 3)),
        opt=opt, label="settings past 32 bits")
    values = per_bar_rows(out, len(SETTINGS_VALUES), bars=2)[-1]
    assert dict(zip(SETTINGS_VALUES, values)) == SETTINGS_VALUES


def test_the_check_of_a_setting_has_the_bits_of_its_value():
    source = HEAD + SETTINGS + 'length = input.int(14, "Length")\n'
    rows = transpile(source).split("_pf_settings_inputs() const {", 1)[1].split("};", 1)[0]
    bits = {name: int(re.search(rf'{{"{name}", "int", .*, (32|64), true, ', rows)[1])
            for name in ("By default", "Plain", "By bound", "By choice", "Length")}
    assert bits == {"By default": 64, "Plain": 64, "By bound": 64, "By choice": 64, "Length": 32}


# The quotient of two whole numbers counts among the whole numbers and keeps its fraction, as
# recorded on TradingView. Each bar closes at 5000000001: half of that is 2500000000.5.
QUOTIENTS = """\
half = int(close) / 2
[a, b, c, d] = request.security(syminfo.tickerid, "15", [int(close) / 2, half, half + 1, int(close)])
float written = a
float named = b
float in_a_sum = c
float whole = d
"""
QUOTIENTS_VALUES = {
    "written": 2500000000.5,
    "named": 2500000000.5,
    "in_a_sum": 2500000001.5,  # 2500000000.5 + 1
    "whole": 5000000001,
}


@pytest.mark.parametrize("opt", ["-O0", "-O2"])
def test_a_quotient_in_a_requested_tuple_keeps_its_fraction(opt: str):
    out = run_emitted_tu(
        transpile(HEAD + QUOTIENTS),
        per_bar_driver(QUOTIENTS_VALUES, closes=(5000000001,) * 2, minutes=15),
        opt=opt, label="quotients in a requested tuple")
    values = per_bar_rows(out, len(QUOTIENTS_VALUES), bars=2)[-1]
    assert dict(zip(QUOTIENTS_VALUES, values)) == QUOTIENTS_VALUES


# A lower timeframe gives an array with one element for each of its bars. The bar opens at
# 5000000000 and closes at 5000000001: half of that is 2500000000.5.
ELEMENTS = """\
half = int(close) / 2
wholes = request.security_lower_tf(syminfo.tickerid, "1", int(close))
halves = request.security_lower_tf(syminfo.tickerid, "1", half)
gaps = request.security_lower_tf(syminfo.tickerid, "1", close > open ? int(na) : int(close))
plot(wholes.size() + halves.size() + gaps.size())
"""
ELEMENTS_DRIVER = r"""
#include <iomanip>
#include <iostream>
int main() {
    GeneratedStrategy strategy;
    strategy.configure_security_evaluators();
    const Bar bar{5000000000.0, 5000000001.0, 5000000000.0, 5000000001.0, 1.0, 1704067200000LL};
    for (int request : {0, 1, 2}) strategy.evaluate_security(request, bar, true);
    std::cout << std::setprecision(17) << strategy._req_sec_lower_tf_0.at(0) << " "
              << strategy._req_sec_lower_tf_1.at(0) << " "
              << (is_na(strategy._req_sec_lower_tf_2.at(0)) ? "na" : "a number")
              << strategy.last_error() << "\n";
}
"""


@pytest.mark.parametrize("opt", ["-O0", "-O2"])
def test_an_element_of_a_lower_timeframe_is_exact(opt: str):
    out = run_emitted_tu(transpile(HEAD + ELEMENTS), ELEMENTS_DRIVER, opt=opt,
                         label="whole numbers of a lower timeframe")
    assert out == "5000000001 2500000000.5 na\n"


# Each variable is written twice: one that is written once with an operation is a double.
@pytest.mark.parametrize("body, declaration", [
    # 100 * 1000000 at most.
    ("k = input.int(14, minval = 1, maxval = 100)\nint o0 = 0\no0 := k * 1000000\n",
     "int o0 = 0;"),
    # 10 * 100000000 at most.
    ("k = input.int(5, options = [5, 10])\nint o0 = 0\no0 := k * 100000000\n", "int o0 = 0;"),
    # A remainder is smaller than its divisor: 999 * 2000000 at most.
    ("n = input.int(14)\nint o0 = 0\no0 := int(n % 1000) * 2000000\n", "int o0 = 0;"),
    # A count goes up by one, or by one at most.
    ("var int o0 = 0\no0 += 1\n", "int o0;"),
    ("var int o0 = 0\no0 += close > open ? 1 : 0\n", "int o0;"),
    ("type Box\n    int n\nvar b = Box.new(0)\nb.n += 1\nvar int o0 = 0\no0 := nz(b.n)\n",
     "int o0;"),
    ("int n = 0\nfor i = 0 to 10\n    n := n + 1\nvar int o0 = 0\no0 := n\n", "int o0;"),
    # A loop's variable goes from its start to its end.
    ("int o0 = 0\nfor i = 0 to 10\n    o0 := i * 200000000\n", "int o0 = 0;"),
    # An indicator that picks one of the numbers it is given gives no larger one. nz() stands in
    # until there is one: a number that can be missing is a double
    # (docs/reference/known-codegen-quirks.md, 9).
    ("var int o0 = 0\no0 := nz(ta.valuewhen(close > open, bar_index, 0))\n", "int o0;"),
])
def test_a_whole_number_known_to_fit_has_32_bits(body: str, declaration: str):
    lines = [line.strip() for line in transpile(HEAD + body).splitlines()]
    assert declaration in lines


# Below 2 to the 53rd a whole number of C++ and a double are equal, and the first is faster.
@pytest.mark.parametrize("body, cpp_type", [
    # A time and an hour, the distance of two times, and a time that goes a minute further each bar.
    # Where a time is missing, nz() gives a number (docs/reference/known-codegen-quirks.md, 9).
    ("var int o0 = 0\no0 := time + 3600000\n", "int64_t"),
    ("var int o0 = 0\no0 := time - nz(time[1])\n", "int64_t"),
    ("var int o0 = 0\nif barstate.isfirst\n    o0 := time\no0 += 60000\n", "int64_t"),
    # 2147483646 * 2 at most, by way of 4294967292 * 48271.
    ("var int o0 = 42\no0 := o0 * 48271 % 2147483647 * 2\n", "int64_t"),
    # No line says how large a volume is, nor where a number that grows by a factor ends.
    ("var int o0 = 0\no0 := int(volume) * 2\n", "double"),
    ("var int o0 = 1\no0 := o0 * 3\n", "double"),
])
def test_a_whole_number_that_may_pass_53_bits_is_a_double(body: str, cpp_type: str):
    assert re.search(r"^ *(\w+) o0;$", transpile(HEAD + body), re.M)[1] == cpp_type


# An element that counts is no larger than the steps of a run.
@pytest.mark.parametrize("body, declaration", [
    ("var hits = array.new_int(1, 0)\nhits.set(0, hits.get(0) + 1)\n",
     "std::vector<int64_t> hits;"),
    ('var hits = map.new<string, int>()\nhits.put("a", nz(hits.get("a")) + 1)\n',
     "PineMap<std::string, int64_t> hits;"),
])
def test_an_element_that_counts_stays_a_whole_number(body: str, declaration: str):
    lines = [line.strip() for line in transpile(HEAD + body).splitlines()]
    assert declaration in lines


# A request writes a ``switch`` as a chain of ``?:``, and that has the common type of its arms,
# whatever the first one is made of. On the second bar the arm that is taken gives 5: 5 / 2 * 2 is
# 5, and 4 in whole numbers. name -> (the lines above, the value, what it is)
CHOSEN = {
    "absolute_value": (
        "chosen(k) =>\n    switch k\n        0 => math.abs(bar_index + 4)\n        => 4\n",
        "chosen(0) / 2 * 2", 5),
    "nz": (
        "chosen(k, x) =>\n    switch k\n        0 => nz(x, 1)\n        => 4\n",
        "chosen(0, bar_index + 4) / 2 * 2", 5),
    "parameter": (
        "chosen(k, x) =>\n    switch k\n        0 => x\n        => 4\n",
        "chosen(0, bar_index + 4) / 2 * 2", 5),
    "arm_of_two_lines": (
        "chosen(k) =>\n    switch k\n        0 =>\n            n = bar_index + 4\n"
        "            math.abs(n)\n        => 4\n",
        "chosen(0) / 2 * 2", 5),
    "variable_of_the_script": (
        "chosen = switch\n    bar_index > 0 => math.abs(bar_index + 4)\n    => 4\n",
        "chosen / 2 * 2", 5),
    # It can be missing, which makes it a float.
    "without_a_default": (
        "chosen(k) =>\n    switch k\n        0 => math.abs(bar_index + 4)\n",
        "chosen(0) / 2 * 2", 5),
    # Here the arms write to a variable instead: 3 + 1 + 1, and 5 written out.
    "arm_that_counts": (
        "chosen(k) =>\n    switch k\n        0 =>\n            var int n = 3\n            n += 1\n"
        "            n\n        => 4\n",
        "chosen(0) / 2 * 2", 5),
    "in_an_if": (
        "chosen(k) =>\n    if k == 0\n        5\n    else\n        4\n",
        "chosen(0) / 2 * 2", 5),
    # 50001 * 50001
    "product": (
        "chosen(k, x) =>\n    switch k\n        0 => x\n        => 4\n",
        "chosen(0, bar_index + 50000) * chosen(0, bar_index + 50000)", 2500100001),
}


@pytest.mark.parametrize("place", ["{}", 'request.security(syminfo.tickerid, "15", {})'],
                         ids=["chart", "request"])
@pytest.mark.parametrize("row", sorted(CHOSEN))
def test_a_choice_between_whole_numbers_is_one(row: str, place: str):
    lines, value, expected = CHOSEN[row]
    out = run_emitted_tu(transpile(f"{HEAD}{lines}o0 = {place.format(value)}\n"), DRIVER,
                         opt="-O0", label=f"chosen whole number {row}")
    assert out == f"{expected}\n"
