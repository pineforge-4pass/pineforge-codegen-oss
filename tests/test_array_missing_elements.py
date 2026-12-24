"""Numeric array operations distinguish missing elements from missing arguments."""

import pytest

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu


def _observe(kind, body, observations):
    source = f"""//@version=6
strategy("Missing array elements", calc_on_order_fills=true)
gap = {kind}(na)
two = {kind}(2)
six = {kind}(6)
fourteen = {kind}(14)
thirty = {kind}(30)
{body}
"""
    driver = r"""
#include <iostream>
int main() {
    GeneratedStrategy s;
    Bar bar{9.0, 9.0, 9.0, 9.0, 1.0, 60000};
    s.run(&bar, 1);
    if (!s.last_error().empty()) {
        std::cerr << s.last_error();
        return 1;
    }
    auto show = [](auto value) {
        if (is_na(value) && !std::isinf((double)value)) std::cout << "na ";
        else std::cout << value << ' ';
    };
    OBSERVATIONS
}
"""
    return run_emitted_tu(
        transpile(source), driver.replace("OBSERVATIONS", observations),
        opt="-O0", label=f"missing {kind} elements",
    ).split()


@pytest.mark.parametrize("kind", ["int", "float"])
def test_extrema_and_median_ignore_missing_elements(kind):
    actual = _observe(kind, """
mixed = array.from(gap, fourteen, six, thirty, two)
odd = array.from(thirty, gap, two, gap, six)
missing = array.from(gap, gap)
float least = array.min(mixed)
float greatest = mixed.max()
float evenMiddle = mixed.median()
float oddMiddle = array.median(odd)
float missingLow = missing.min()
float missingHigh = array.max(missing)
float missingMiddle = missing.median()
""", """
    show(s.least); show(s.greatest); show(s.evenMiddle); show(s.oddMiddle);
    show(s.missingLow); show(s.missingHigh); show(s.missingMiddle);
""")
    assert actual == ["2", "30", "10", "6", "na", "na", "na"]


@pytest.mark.parametrize("kind", ["int", "float"])
def test_sort_reverses_the_position_of_missing_elements(kind):
    actual = _observe(kind, """
upward = array.from(gap, fourteen, two, gap, six)
var downward = array.from(six, gap, two, fourteen, gap)
array.sort(upward)
downward.sort(order.descending)
""", """
    for (auto v : s.upward) show(v);
    for (auto v : s.downward) show(v);
""")
    assert actual == ["2", "6", "14", "na", "na", "na", "na", "14", "6", "2"]


@pytest.mark.parametrize("kind", ["int", "float"])
def test_percentiles_count_missing_elements_and_only_interpolate_complete_arrays(kind):
    actual = _observe(kind, """
mixed = array.from(two, six, fourteen, thirty, gap)
twice = array.from(gap, six, gap, two)
missing = array.from(gap)
complete = array.from(two, six, fourteen, thirty)
float firstRank = twice.percentile_nearest_rank(0)
float ranked = array.percentile_nearest_rank(mixed, 50)
float tailRank = twice.percentile_nearest_rank(75)
float firstPlace = mixed.percentile_linear_interpolation(0)
float between = array.percentile_linear_interpolation(mixed, 25)
float exact = mixed.percentile_linear_interpolation(50)
float beforeGap = mixed.percentile_linear_interpolation(70)
float inGap = twice.percentile_linear_interpolation(62.5)
float tail = mixed.percentile_linear_interpolation(100)
float onlyRank = missing.percentile_nearest_rank(0)
float onlyLinear = missing.percentile_linear_interpolation(50)
float interpolated = complete.percentile_linear_interpolation(25)
""", """
    show(s.firstRank); show(s.ranked); show(s.tailRank);
    show(s.firstPlace); show(s.between); show(s.exact); show(s.beforeGap);
    show(s.inGap); show(s.tail);
    show(s.onlyRank); show(s.onlyLinear); show(s.interpolated);
""")
    assert actual == [
        "2", "14", "na", "2", "na", "14", "30", "na", "na", "na", "na", "4",
    ]


# 100 / (9 - 9) is infinite.
INFINITE = """
top = {kind}(100 / (close - close))
numbers = array.from({kind}(3), -top, {kind}(5), top)
mixed = array.from({kind}(3), -top, {kind}(5), top, gap)
"""


# Recorded on TradingView: here an infinity is a number, below or above all
# others, and only na is missing.
@pytest.mark.parametrize("kind", ["int", "float"])
@pytest.mark.parametrize("call, expected", [
    pytest.param("seen = mixed.copy()\nseen.sort()", "-inf 3 5 inf na", id="sort"),
    pytest.param("seen = mixed.copy()\nseen.sort(order.descending)", "na inf 5 3 -inf", id="sort-down"),
    pytest.param("seen = mixed.sort_indices()", "1 0 2 3 4", id="sort-indices"),
    pytest.param("seen = mixed.sort_indices(order.descending)", "4 3 2 0 1", id="sort-indices-down"),
    pytest.param("seen = numbers.abs()", "3 inf 5 inf", id="abs"),
    # Each number is there once, so the smallest is the most frequent one.
    pytest.param("seen = array.new<float>(1, numbers.mode())", "-inf", id="mode"),
    # The second of the four, and halfway between the second and the third.
    pytest.param("seen = array.new<float>(1, numbers.percentile_nearest_rank(50))", "3", id="nearest-rank"),
    pytest.param("seen = array.new<float>(1, numbers.percentile_linear_interpolation(50))", "4", id="linear"),
])
def test_an_order_and_abs_take_an_infinity_as_a_number(kind, call, expected):
    actual = _observe(kind, INFINITE.format(kind=kind) + call, "for (auto v : s.seen) show(v);")
    assert " ".join(actual) == expected


# Recorded on TradingView: the median counts both infinities, so the two
# middle numbers are 3 and 5. The other operations here skip infinities.
@pytest.mark.parametrize("kind", ["int", "float"])
def test_sums_extremes_and_searches_skip_an_infinity(kind):
    actual = _observe(kind, INFINITE.format(kind=kind) + """
float least = numbers.min()
float greatest = numbers.max()
float total = numbers.sum()
float width = numbers.range()
float mean = numbers.avg()
float middle = numbers.median()
float spread = numbers.stdev()
place = numbers.indexof(top)
""", """
    show(s.least); show(s.greatest); show(s.total); show(s.width);
    show(s.mean); show(s.middle); show(s.spread); show(s.place);
""")
    assert actual == ["3", "5", "8", "2", "4", "4", "1", "-1"]
