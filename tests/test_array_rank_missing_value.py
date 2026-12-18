"""Ranked array minima and maxima with and without missing elements."""

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu


def test_rank_selection_finishes_with_a_missing_element():
    source = '''//@version=6
strategy("Rank with a missing element")
values = array.from(4.0, 3.0, 7.0, float(na), 2.0, 6.0, 1.0)
rankedLow = values.min(nth = 3)
rankedHigh = array.max(values, 6)
'''
    run_emitted_tu(transpile(source), r"""
#include <iostream>
int main() {
    GeneratedStrategy strategy;
    Bar bar{9.0, 9.0, 9.0, 9.0, 1.0, 60000};
    strategy.run(&bar, 1);
    if (!strategy.last_error().empty()) {
        std::cerr << strategy.last_error();
        return 1;
    }
    return 0;
}
""", opt="-O0", label="rank with a missing element")


def test_ranked_min_and_max_put_missing_values_last():
    source = '''//@version=6
strategy("Ranked minimum and maximum")
array<int> ints = array.from(4, 3, int(na), 2, 6, 1)
float intLow = array.min(ints, 0)
float intHigh = array.max(ints, 0)
float intLowTail = ints.min(nth = 5)
float intHighTail = ints.max(nth = 5)
floats = array.from(4.0, 3.0, 7.0, float(na), 2.0, 6.0, 1.0)
float floatLow = array.min(floats, 0)
float floatHigh = array.max(floats, 0)
float floatLowTail = floats.min(nth = 6)
float floatHighTail = floats.max(nth = 6)
'''
    output = run_emitted_tu(transpile(source), r"""
#include <cmath>
#include <iostream>
int main() {
    GeneratedStrategy strategy;
    Bar bar{9.0, 9.0, 9.0, 9.0, 1.0, 60000};
    strategy.run(&bar, 1);
    if (!strategy.last_error().empty()) {
        std::cerr << strategy.last_error();
        return 1;
    }
    std::cout << strategy.intLow << ' ' << strategy.intHigh << ' '
              << std::isnan(strategy.intLowTail) << ' '
              << std::isnan(strategy.intHighTail) << '\n';
    std::cout << strategy.floatLow << ' ' << strategy.floatHigh << ' '
              << std::isnan(strategy.floatLowTail) << ' '
              << std::isnan(strategy.floatHighTail) << '\n';
}
""", opt="-O0", label="ranked minimum and maximum")
    assert output.splitlines() == ["1 6 1 1", "1 7 1 1"]


def test_ranked_min_and_max_honor_nth_in_function_and_method_calls():
    source = '''//@version=6
strategy("Ranked array calls")
vals = array.from(10.0, 20.0, 30.0, 40.0)
float second_max = array.max(vals, 1)
float third_min = array.min(vals, 2)
float top = vals.min(3)
float member_max = vals.max(1)
'''
    output = run_emitted_tu(transpile(source), r"""
#include <iostream>
int main() {
    GeneratedStrategy strategy;
    Bar bar{9.0, 9.0, 9.0, 9.0, 1.0, 60000};
    strategy.run(&bar, 1);
    if (!strategy.last_error().empty()) {
        std::cerr << strategy.last_error();
        return 1;
    }
    std::cout << strategy.second_max << ' ' << strategy.third_min << ' '
              << strategy.top << ' ' << strategy.member_max << '\n';
}
""", opt="-O0", label="ranked array calls")
    assert output.splitlines() == ["30 30 40 30"]
