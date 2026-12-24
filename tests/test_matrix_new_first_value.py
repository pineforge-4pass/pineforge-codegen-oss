"""``matrix.new`` without an ``initial_value`` makes a matrix of missing cells.

Recorded on TradingView for one matrix of each type, two cells a row: every
int, float and string cell is na, and every bool cell is false. A first value
that is written stays, 0 and 0.0 too.
"""

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu


MATRICES = """\
//@version=6
strategy("cells without a first value")
intCell(int v) => na(v) ? "na" : str.tostring(v)
floatCell(float v) => na(v) ? "na" : str.tostring(v)
stringCell(string v) => na(v) ? "na" : "text"
ints = matrix.new<int>(1, 2)
floats = matrix.new<float>(1, 2)
strings = matrix.new<string>(1, 2)
flags = matrix.new<bool>(1, 2)
var keptInts = matrix.new<int>(1, 2)
var keptFloats = matrix.new<float>(1, 2)
zeroInt = matrix.new<int>(1, 1, 0)
var zeroFloat = matrix.new<float>(1, 1, 0.0)
"""

CELLS = [
    ("intCell(ints.get(0, 0))", "na"),
    ("intCell(ints.get(0, 1))", "na"),
    ("floatCell(floats.get(0, 0))", "na"),
    ("floatCell(floats.get(0, 1))", "na"),
    ("stringCell(strings.get(0, 1))", "na"),
    ("str.tostring(flags.get(0, 1))", "false"),
    ("intCell(keptInts.get(0, 1))", "na"),
    ("floatCell(keptFloats.get(0, 1))", "na"),
    ("intCell(zeroInt.get(0, 0))", "0"),
    ("floatCell(zeroFloat.get(0, 0))", "0"),
]

DRIVER = r'''
#include <iostream>
int main() {
    GeneratedStrategy strategy;
    pineforge::Bar bar{100.0, 104.0, 99.0, 101.0, 10.0, 1743466500000LL};
    strategy.run(&bar, 1, "15", "15");
    if (!strategy.last_error().empty()) {
        std::cerr << strategy.last_error();
        return 2;
    }
    std::cout << strategy.observed << '\n';
}
'''


def test_cells_without_a_first_value_are_missing() -> None:
    source = MATRICES + "observed = " + ' + "," + '.join(cell for cell, _ in CELLS) + "\n"
    output = run_emitted_tu(transpile(source), DRIVER, opt="-O0", label="matrix without a first value")
    read = output.strip().split(",")
    assert dict(zip([cell for cell, _ in CELLS], read, strict=True)) == dict(CELLS)
