"""A linefill goes with either of its lines.

Pine's own page: "If any line of the two is deleted, the linefill object is
also deleted." The engine holds the rule. The C++ asks for it where a line can
go: behind a delete, and where the limit on lines takes the oldest ones.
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
    # The fifth line of the second bar is the seventh of all and takes the
    # six before it away, both lines of the linefill among them.
    pytest.param(ONE_LINE + """var linefill band = linefill.new(
     line.new(0, 2.0, 1, 2.0), line.new(0, 1.0, 1, 1.0), color.red)
if bar_index == 1
    for i = 1 to 5
        line.new(bar_index, close, bar_index + 1, close)
""", "0 1", "1 0", id="the-limit-on-lines"),
])
def test_a_linefill_goes_with_its_line(script, before, after):
    bars = run_emitted_tu(
        transpile(script + READ), DRIVER, opt="-O0", label="linefills").splitlines()
    assert bars == [before, after]


def test_the_rule_is_asked_for_behind_a_delete_and_at_the_limit():
    cpp = cpp_code_only(transpile(HEADER + LINES + BAND + DELETE))
    assert ("(pf_line_delete(_pf_lines_, lower), "
            "pf_linefills_follow(_pf_linefills_, _pf_lines_))") in cpp
    collector = cpp[cpp.index("Line _pf_collect_lines_("):cpp.index("Box _pf_collect_boxes_(")]
    collected, follow, rest = collector.partition(
        "            pf_linefills_follow(this->_pf_linefills_, this->_pf_lines_);\n        }\n")
    assert follow and "_pf_collect_drawings(this->_pf_lines_, 50, _pf_held," in collected
    assert rest.startswith("        return _pf_new;")
    # Nothing is asked for in a script that makes no linefill.
    assert "linefills_follow" not in transpile(HEADER + LINES + DELETE)
