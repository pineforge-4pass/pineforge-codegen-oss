# Expected values are derived by hand-trace, not measured.
"""Requested placement keeps initializer inputs visible across control flow (#513)."""

from __future__ import annotations

import pytest

from pineforge_codegen import transpile
from tests import _series_sma_oracle as oracle
from tests._compile import compile_cpp, run_emitted_tu


SWITCH_ARM = """//@version=6
strategy("first current-sample read inside a switch arm")
pair(float value) => [value, value + 0.5]
[close, other] = pair(open)
f(v) =>
    switch
        open > low =>
            float s = other
            s + v[0]
        => 1.0
var float acc = 0.0
acc := acc + f(close)
sample = request.security(syminfo.tickerid, "60", acc)
plot(sample)
"""

FOR_IN_ARRAY = """//@version=6
strategy("first current-sample read inside array iteration")
close = math.max(open, low)
f(v) =>
    if open > low
        float r = 0.0
        for weight in array.from(1.0, 2.0)
            r := r + weight * v[0]
        r
    else
        0.0
var float acc = 0.0
acc := acc + f(close)
sample = request.security(syminfo.tickerid, "60", acc)
plot(sample)
"""

WHILE_IN_FOR = """//@version=6
strategy("first current-sample read in a while condition inside a counter-bound for")
close = math.max(open, low)
f(v) =>
    float r = 0.0
    for i = 0 to (i < 2 ? 2 : 1)
        int j = 0
        while 10 * j + i < v[0]
            r := r + 1.0
            j += 1
    r
var float acc = 0.0
acc := acc + f(close)
sample = request.security(syminfo.tickerid, "60", acc)
plot(sample)
"""

ELSE_IF_TUPLE_SIBLING = """//@version=6
strategy("first current-sample read in the second branch of an if chain")
pair(float value) => [value, value + 0.5]
var float basis = 0.0
if open > 0
    basis := open
[close, other] = pair(basis)
f(v) =>
    float r = 0.0
    if open < 10
        r := other
    else if open > low
        r := other + v[0]
    else
        r := 2.0
    r
var float acc = 0.0
acc := acc + f(close)
sample = request.security(syminfo.tickerid, "60", acc)
plot(sample)
"""

TERNARY_FOR_BOUND = """//@version=6
strategy("first current-sample read in a ternary arm that bounds a for loop")
close = math.max(open, low)
f(v) =>
    float r = 0.0
    for i = 0 to (open > low ? int(v[0]) : 0)
        r := r + 1.0
    r
var float acc = 0.0
acc := acc + f(close)
sample = request.security(syminfo.tickerid, "60", acc)
plot(sample)
"""

# The hourly opens are 9, 13, 11, 19, 12. The hourly lows are 9, 11, 11, 12, 12.
# Each expected value sums the contributions through the completed hour.
CLOSES = (10, 13, 12, 11, 16, 19, 14, 12, 18, 17)
ROWS = {
    "switch-arm": (SWITCH_ARM, (1, 27.5, 28.5, 67, 68)),
    "for-in-array": (FOR_IN_ARRAY, (0, 39, 39, 96, 96)),
    "while-in-for": (WHILE_IN_FOR, (2, 6, 9, 13, 17)),
    "else-if-tuple-sibling": (ELSE_IF_TUPLE_SIBLING, (9.5, 36, 38, 76.5, 78.5)),
    "ternary-for-bound": (TERNARY_FOR_BOUND, (1, 15, 16, 36, 37)),
}


@pytest.mark.parametrize("case", ROWS)
def test_requested_placement_shape_compiles(case):
    cpp = transpile(ROWS[case][0], filename=f"issue-513-{case}.pine")
    assert cpp.strip(), f"NOT COMPARED {case}: expected a translation unit, got empty C++"
    compile_cpp(cpp, label=f"issue-513-{case}")


@pytest.mark.parametrize("case", ROWS)
def test_requested_placement_shape_value(case):
    source, expected = ROWS[case]
    cpp = transpile(source, filename=f"issue-513-{case}.pine")
    driver = oracle.per_bar_driver(("sample",), closes=CLOSES, minutes=30)
    output = run_emitted_tu(cpp, driver, opt="-O0", label=f"issue-513-{case}")
    cells = [line.split() for line in output.splitlines()]
    assert len(cells) == 2 * len(expected) and all(len(row) == 1 for row in cells), (
        f"NOT COMPARED {case}: expected {2 * len(expected)} single-value chart rows, "
        f"got {len(cells)}: {cells!r}"
    )
    for hour, (row, want) in enumerate(zip(cells[1::2], expected, strict=True)):
        actual = None if row[0] == "na" else float(row[0])
        assert actual is not None and abs(actual - want) <= 1e-9, (
            case, hour, want, actual
        )
