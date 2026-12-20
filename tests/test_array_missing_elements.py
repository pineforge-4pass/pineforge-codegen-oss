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
        if (is_na(value)) std::cout << "na ";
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
