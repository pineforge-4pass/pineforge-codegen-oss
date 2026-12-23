"""A whole number of Pine has 64 bits, whoever made it.

Recorded on TradingView: ``100000 * 100000``, ``int()`` of 5000000000 and three times that are
exact, on the chart, in a request, in an array and in a map. The C++ of a whole number has 32 bits
only where every value of it is known to fit in them (``TypeInferer._int_range``).

The expected values below are plain arithmetic, stated beside each row. The rows run at ``-O0`` and
``-O2``: a sum past 32 bits of two C++ ``int`` is undefined, so one level alone shows little.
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
    # 2000000000 + 2000000000
    "sum_of_two_results": (
        "large() => 2000000000\no0 = large() + large()\n", 4000000000),
    # The same sum of a parameter.
    "sum_of_a_parameter": (
        "twice(int x) => x + x\nint o0 = twice(2000000000)\n", 4000000000),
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
    # A loop's variable goes from its start to its end.
    ("int o0 = 0\nfor i = 0 to 10\n    o0 := i * 200000000\n", "int o0 = 0;"),
])
def test_a_whole_number_known_to_fit_has_32_bits(body: str, declaration: str):
    lines = [line.strip() for line in transpile(HEAD + body).splitlines()]
    assert declaration in lines
