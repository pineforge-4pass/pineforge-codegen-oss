"""A comparison with a float gives what the longer form gave that asked each question by itself.

The converter compares two floats by their difference (``ExprVisitor._emit_float_relational``). The
longer form (``with_long_comparisons``) asked one after the other whether both are finite, equal,
within 1e-10 of each other and there. The two run against each other over every pair of values at
which they could part: missing numbers, infinities, zeros with a sign and, at every size, the
neighbours of the band.
"""

import math
import re
import sys

import pytest

from pineforge_codegen import transpile
from tests._checked_ta_cpp import with_long_comparisons
from tests._compile import run_emitted_tu

SCRIPT = """//@version=6
strategy("Comparisons")
float one = close
float other = open
var int small = 0
small := bar_index
var int large = 0
large := time
var int held = na
held := close > open ? bar_index : na
"""
ORDERINGS = ("<", ">", "<=", ">=")
# Two floats, a float beside a whole number, and one beside a number written out.
FLOATS = [("one", "other"), ("one", "small"), ("small", "one"), ("one", "large"), ("large", "one"),
          ("one", "0"), ("-5", "one"), ("one", "70.0"), ("1e300", "one"), ("small", "0.5")]
# A whole number that can be missing is a double in the C++, and so is what a rounding gives.
WHOLE = [("held", "small"), ("large", "held"), ("math.floor(one)", "small"), ("5", "math.ceil(one)")]
CASES = [*((left, op, right) for left, right in FLOATS for op in (*ORDERINGS, "==", "!=")),
         *((left, op, right) for left, right in WHOLE for op in ORDERINGS)]


def beside(size: float) -> tuple[float, float, float]:
    return math.nextafter(size, 0), size, math.nextafter(size, math.inf)


SIZES = [
    5e-324, 1e-300, 9e-11, *beside(1e-10), 2e-10, 0.5, *beside(1.0), *beside(1 + 1e-10), 5.0,
    *beside(5 + 1e-10), 70.0, *beside(70 + 1e-10), *beside(2.0**20), *beside(2.0**20 + 1e-10),
    2.0**31, *beside(2.0**53), 1e300, sys.float_info.max,
]
# The smallest whole number of each type stands for a missing one.
VALUES = {
    "double": ["std::nan(\"\")", "INFINITY", "-INFINITY", "0.0", "-0.0",
               *(value.hex() for size in SIZES for value in (size, -size))],
    "int": ["std::numeric_limits<int>::min()", "-2147483647", "-5", "-1", "0", "1", "5", "70",
            "2147483647"],
    "int64_t": ["std::numeric_limits<int64_t>::min()", "-9223372036854775807", "-5", "0", "1", "70",
                "9007199254740991", "9007199254740993", "9223372036854775807"],
}
# The function that holds the two answers against each other is one the compiler doesn't look into.
# Without that, gcc 13 at -O2 folded both forms into one question and said that they differ for a
# NaN beside 0, although each of them gave false.
DRIVER = """
#include <cstdio>
#include <vector>
#ifdef __clang__
#define APART __attribute__((noinline, optnone))
#else
#define APART __attribute__((noipa))
#endif
static long all = 0, different = 0;
APART static void compared(bool now, bool before, const char* what, double left, double right) {
    ++all;
    if (now != before && ++different <= 20)
        std::printf("%s with %.17g and %.17g: %d instead of %d\\n", what, left, right, now, before);
}
"""


@pytest.mark.parametrize("opt", ["-O0", "-O2"])
def test_every_comparison_gives_what_the_longer_form_gave(opt: str):
    cpp = transpile(SCRIPT + "".join(
        f"int made_{number} = {left} {op} {right} ? 1 : 0\n"
        for number, (left, op, right) in enumerate(CASES)))
    kinds = {name: kind for kind, name in re.findall(
        r"^    (double|int|int64_t) (one|other|small|large|held)(?: =|;)", cpp, re.M)}
    assert kinds == {"one": "double", "other": "double", "small": "int", "large": "int64_t",
                     "held": "double"}
    lines, expected = [], 0
    for number, (left, op, right) in enumerate(CASES):
        short = re.search(
            rf"^ *made_{number} = .*?(\(\[&\]\{{ auto _pna_l = .*?\}}\(\)\))", cpp, re.M)[1]
        longer = with_long_comparisons(short)
        assert longer != short
        names = re.findall("|".join(kinds), f"{left} {right}")
        expected += math.prod(len(VALUES[kinds[name]]) for name in names)
        shown = ", ".join(f"double({name})" for name in (names * 2)[:2])
        lines += [*(f"    for (auto {name} : values_{kinds[name]})" for name in names),
                  f'        compared(({short}), ({longer}), "{left} {op} {right}", {shown});']
    driver = DRIVER + "".join(
        f"static const std::vector<{kind}> values_{kind} = {{{', '.join(values)}}};\n"
        for kind, values in VALUES.items()
    ) + "int main() {\n" + "\n".join(lines) + '\n    std::printf("%ld compared\\n", all);\n}\n'
    assert run_emitted_tu(cpp, driver, opt=opt, label="comparisons") == f"{expected} compared\n"
