"""A linefill goes with either of its lines when the script deletes one.

Pine's own page: "If any line of the two is deleted, the linefill object is
also deleted." A line that the limit on lines takes leaves its linefill
standing. Both are recorded on TradingView (2026-12-23).
"""

from __future__ import annotations

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.codegen.helpers import cpp_code_only
from tests._compile import run_emitted_tu


HEADER = '//@version=6\nstrategy("linefills", overlay = true)\n'
# TradingView keeps up to five lines more than the limit. The next one leaves
# as many as the limit says, the newest.
ONE_LINE = '//@version=6\nstrategy("linefills", overlay = true, max_lines_count = 1)\n'
LINES = """var line upper = line.new(0, 3.0, 1, 3.0)
var line middle = line.new(0, 2.0, 1, 2.0)
var line lower = line.new(0, 1.0, 1, 1.0)
"""
BAND = "var linefill band = linefill.new(middle, lower, color.red)\n"
DELETE = "if bar_index == 1\n    line.delete(lower)\n"
# The fifth line of the second bar is the seventh of all and takes the six
# before it away, both lines of the linefill among them.
OVER_THE_LIMIT = ONE_LINE + """var linefill band = linefill.new(
     line.new(0, 2.0, 1, 2.0), line.new(0, 1.0, 1, 1.0), color.red)
if bar_index == 1
    for i = 1 to 5
        line.new(bar_index, close, bar_index + 1, close)
"""
READ = """gone = na(band) ? 1 : 0
fills = linefill.all.size()
"""

# Prints what each of two bars reads.
DRIVER = r"""
#include <iostream>
int main() {
    Bar bars[] = {{1, 2, 1, 2, 1, 0}, {1, 2, 1, 2, 1, 60000}};
    for (int count : {1, 2}) {
        GeneratedStrategy strategy;
        strategy.run(bars, count);
        std::cout << strategy.last_error() << strategy.gone << " " << strategy.fills << "\n";
    }
}
"""


@pytest.mark.parametrize("script, before, after", [
    pytest.param(HEADER + LINES + BAND + DELETE, "0 1", "1 0", id="a-deleted-line"),
    # Only the one over the deleted line goes.
    pytest.param(HEADER + LINES + BAND
                 + "var linefill other = linefill.new(upper, middle, color.blue)\n" + DELETE,
                 "0 2", "1 1", id="beside-another-linefill"),
    # Each bar makes a linefill, and the second bar's own line goes again. The
    # first bar's linefill stands.
    pytest.param(HEADER + """pair() =>
    low = line.new(0, 1.0, 1, 1.0)
    [low, linefill.new(low, line.new(0, 2.0, 1, 2.0), color.red)]
[lower, band] = pair()
""" + DELETE, "0 1", "1 1", id="made-in-a-tuple"),
    # Recorded on TradingView (2026-12-23): in each of four scripts a linefill
    # whose lines went by the limit is still found in linefill.all.
    pytest.param(OVER_THE_LIMIT, "0 1", "0 1", id="the-limit-on-lines"),
    # A delete takes the linefills of its own line only. The one line left
    # after the limit is none of the two.
    pytest.param(OVER_THE_LIMIT + "    line.delete(line.all.last())\n",
                 "0 1", "0 1", id="another-line-deleted-behind-the-limit"),
])
def test_a_linefill_goes_with_its_line(script, before, after):
    bars = run_emitted_tu(
        transpile(script + READ), DRIVER, opt="-O0", label="linefills").splitlines()
    assert bars == [before, after]


def test_only_a_delete_asks_for_the_linefills_of_a_line():
    cpp = cpp_code_only(transpile(HEADER + LINES + BAND + DELETE))
    assert "_pf_delete_line(_pf_lines_, _pf_linefills_, lower)" in cpp
    collector = cpp[cpp.index("Line _pf_collect_lines_("):cpp.index("Box _pf_collect_boxes_(")]
    assert "_pf_collect_drawings(this->_pf_lines_, 50, _pf_held," in collector
    assert "_pf_linefills_" not in collector
    # Nothing is asked for in a script that makes no linefill.
    plain = transpile(HEADER + LINES + DELETE)
    assert "pf_line_delete(_pf_lines_, lower)" in plain
    assert "_pf_delete_line" not in plain and "_pf_one_linefill" not in plain
