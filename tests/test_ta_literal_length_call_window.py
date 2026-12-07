"""Conditional extremes count present calls and measure offsets in chart bars."""

import re

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu


_SCRIPT = """//@version=6
strategy("sparse extremes")
sample = math.floor(((bar_index * 5) % 7) / 2.0)
float sourceValue = bar_index == 28 ? na : sample
var float hiValue = na
var float loValue = na
var int hiOffset = na
var int loOffset = na
var int visits = 0
if bar_index % 9 < 2
    visits += 1
    hiValue := ta.highest(sourceValue, 5)
    loValue := ta.lowest(sourceValue, 5)
    hiOffset := ta.highestbars(sourceValue, 5)
    loOffset := ta.lowestbars(sourceValue, 5)
plot(hiValue + loValue + hiOffset + loOffset)
"""


def test_literal_length_member_types():
    cpp = transpile(_SCRIPT)
    for family, expected in (
        ("highest", "_PFExecutedExtreme<true>"),
        ("lowest", "_PFExecutedExtreme<false>"),
        ("highestbars", "pineforge::source::PineFixedHighestBars"),
        ("lowestbars", "pineforge::source::PineFixedLowestBars"),
    ):
        members = re.findall(rf"^    (\w[\w:<>, ]*) (_ta_{family}_\d+);$", cpp, re.M)
        assert len(members) == 1, f"NOT COMPARED: {family} expected one member, got {members}"
        kind, member = members[0]
        assert kind == expected
        assert f"{member}(5)" in cpp


_DRIVER = r"""
#include <iostream>

struct Readings : GeneratedStrategy {
    int seen = 0;
    void on_source_bar(const Bar& bar) override {
        GeneratedStrategy::on_source_bar(bar);
        if (seen == 19 || seen == 36 || seen == 37)
            std::cout << seen << ' ' << visits << ' ' << loValue << ' ' << loOffset
                      << ' ' << hiValue << ' ' << hiOffset << '\n';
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


def test_missing_source_keeps_the_last_five_present_calls():
    output = run_emitted_tu(transpile(_SCRIPT), _DRIVER, opt="-O0", label="sparse_extremes")
    rows = [tuple(map(float, line.split())) for line in output.splitlines()]
    layout = [(len(row), *row[:2]) for row in rows]
    expected = [(6, 19, 6), (6, 36, 9), (6, 37, 10)]
    assert layout == expected, f"NOT COMPARED: expected (fields, bar, calls) {expected}, got {layout}"
    # Low, low offset, high, high offset. Bar 28 has no sample. On bar 37
    # the lows on bars 27 and 37 tie; the offset belongs to the newer one.
    # The rule these rows pin was measured on TradingView with owned scripts (2026-12-06).
    assert [row[2:] for row in rows] == [
        (0, -9, 3, -1),
        (0, -26, 3, -18),
        (1, 0, 3, -19),
    ]
