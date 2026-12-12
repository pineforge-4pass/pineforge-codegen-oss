"""A missing element must not prevent rank selection from finishing."""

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
