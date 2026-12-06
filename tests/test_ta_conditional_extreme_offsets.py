"""A sparse highestbars call reports the chart bar of its newest present high."""

import re

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu


_SCRIPT = """//@version=6
strategy("sparse high offsets")
simple int windowLength = 5
peak = bar_index == 10 or bar_index == 18
float sample = bar_index == 28 ? na : peak ? 50.0 : float(bar_index)
var int peakOffset = na
var int visits = 0
if bar_index % 9 < 2
    peakOffset := ta.highestbars(sample, windowLength)
    visits += 1
plot(peakOffset)
"""


def test_simple_highestbars_uses_the_generated_offset_window():
    cpp = transpile(_SCRIPT)
    kinds = re.findall(r"^    (\w[\w:<>, ]*) _ta_highestbars_\d+;$", cpp, re.M)
    expected = ["_PFExecutedExtreme<true, true>"]
    assert kinds == expected, f"NOT COMPARED: expected members {expected}, got {kinds}"


_DRIVER = r"""
#include <iostream>

struct Readings : GeneratedStrategy {
    int seen = 0;
    void on_source_bar(const Bar& bar) override {
        GeneratedStrategy::on_source_bar(bar);
        if (seen == 19 || seen == 37)
            std::cout << seen << ' ' << visits << ' ' << peakOffset << '\n';
        ++seen;
    }
};

int main() {
    Bar bars[41];
    for (int k = 0; k < 41; ++k)
        bars[k] = {10, 10, 10, 10, 1, 1743465600000LL + k * 60000LL};
    Readings strategy;
    strategy.run(bars, 41);
    if (strategy.last_run_status() != 0 || strategy.seen != 41) {
        std::cerr << "NOT COMPARED: expected status=0 bars=41; actual status="
                  << strategy.last_run_status() << " bars=" << strategy.seen
                  << ' ' << strategy.last_error() << '\n';
        return 1;
    }
}
"""


def test_offsets_use_the_newest_high_among_five_present_calls():
    output = run_emitted_tu(transpile(_SCRIPT), _DRIVER, opt="-O0", label="sparse_high_offsets")
    rows = [tuple(map(int, line.split())) for line in output.splitlines()]
    layout = [(len(row), *row[:2]) for row in rows]
    expected = [(3, 19, 6), (3, 37, 10)]
    assert layout == expected, f"NOT COMPARED: expected (fields, bar, calls) {expected}, got {layout}"
    # Bar 19 sees equal highs on 10 and 18. Bar 37 still sees the unique
    # high on 18 because the missing source on 28 took no slot.
    # The rule these rows pin was measured on TradingView with owned scripts (2026-12-06).
    assert [row[2] for row in rows] == [-1, -19]
