"""Hoisted requested-variable placement keeps every initializer input visible (#513).

A requested variable whose current sample is hoisted ahead of an enclosing block
must see every temporary its initializer reads at the placement point:

* a tuple temporary whose first slot read sits inside a block or while condition;
* a counter-bound ``for`` loop whose end or step reads its own counter, whether
  the first sample read is in the header or the loop body;
* a ``while`` loop condition or body;
* an earlier block whose opener is restored once that block closes;
* a multi-statement user call with a TA call read directly ahead of ``v[0]``
  inside a branch, advancing once per requested bar (#423, #513).
"""

from __future__ import annotations

import pytest

from pineforge_codegen import transpile
from tests import _series_sma_oracle as oracle
from tests._compile import compile_cpp, run_emitted_tu


TUPLE_SIBLING_IN_BRANCH = """//@version=6
strategy("tuple sibling read inside a branch before the first current-sample read")
pair(float value) => [value, value + 0.5]
[close, other] = pair(open)
f(v) =>
    float r = 0.0
    if open > low
        r := other + v[0]
    r
var float acc = 0.0
acc := acc + f(close)
sample = request.security(syminfo.tickerid, "60", acc)
plot(sample)
"""

COUNTER_BOUND_FOR_BODY = """//@version=6
strategy("first current-sample read inside a counter-bound for loop body")
close = math.max(open, low)
f(v) =>
    float r = 0.0
    for i = 0 to (i < 1 ? 1 : 0)
        r := r + v[0]
    r
var float acc = 0.0
acc := acc + f(close)
sample = request.security(syminfo.tickerid, "60", acc)
plot(sample)
"""

COUNTER_BOUND_FOR_END = """//@version=6
strategy("first current-sample read inside a counter-bound for loop end")
close = math.max(open, low)
f(v) =>
    float r = 0.0
    for i = 0 to (i == 0 ? 1 : (v[0] > 12 and i == 1 ? 1 : 0))
        r := r + 1.0
    r
var float acc = 0.0
acc := acc + f(close)
sample = request.security(syminfo.tickerid, "60", acc)
plot(sample)
"""

COUNTER_BOUND_FOR_STEP = """//@version=6
strategy("first current-sample read inside a counter-bound for loop step")
close = math.max(open, low)
f(v) =>
    float r = 0.0
    for i = 0 to 2 by (i == 0 and v[0] > 12 ? 1 : 2)
        r := r + 1.0
    r
var float acc = 0.0
acc := acc + f(close)
sample = request.security(syminfo.tickerid, "60", acc)
plot(sample)
"""

FIRST_READ_IN_WHILE_CONDITION = """//@version=6
strategy("first current-sample read inside a while condition")
close = math.max(open, low)
f(v) =>
    float r = 0.0
    while r < v[0]
        r := r + 5.0
    r
var float acc = 0.0
acc := acc + f(close)
sample = request.security(syminfo.tickerid, "60", acc)
plot(sample)
"""

TUPLE_SIBLING_IN_WHILE_CONDITION = """//@version=6
strategy("tuple sibling and current-sample read inside a while condition")
pair(float value) => [value, value + 0.5]
[close, other] = pair(open)
f(v) =>
    float r = 0.0
    while r < other + v[0]
        r := r + 20.0
    r
var float acc = 0.0
acc := acc + f(close)
sample = request.security(syminfo.tickerid, "60", acc)
plot(sample)
"""

FIRST_READ_IN_WHILE_BODY = """//@version=6
strategy("first current-sample read inside a while body")
close = math.max(open, low)
f(v) =>
    float r = 0.0
    int i = 0
    while i < 1
        r := v[0]
        i += 1
    r
var float acc = 0.0
acc := acc + f(close)
sample = request.security(syminfo.tickerid, "60", acc)
plot(sample)
"""

OPENER_CLEARED_BEFORE_SELECTION = """//@version=6
strategy("block opener cleared before a later selection reading a tuple slot")
pair(float value) => [value, value + 0.5]
[close, other] = pair(open)
f(v) =>
    float r = 0.0
    if open > 0
        r := 1.0
    float s = other
    float t = if open > low
        v[0]
    else
        0.0
    r + s + t
var float acc = 0.0
acc := acc + f(close)
sample = request.security(syminfo.tickerid, "60", acc)
plot(sample)
"""

OPENER_CLEARED_BEFORE_REBIND_IF = """//@version=6
strategy("block opener cleared before a later top-level rebind if")
pair(float value) => [value, value + 0.5]
[close, other] = pair(open)
h1() =>
    float t = 0.0
    if open > 0
        t := 1.0
    t
f(v) =>
    float r = 0.0
    if open > low
        r := v[0]
    r
var float acc = 0.0
acc := acc + h1()
acc := acc + other
if open > low
    acc := acc + f(close)
sample = request.security(syminfo.tickerid, "60", acc)
plot(sample)
"""

USER_CALL_WITH_TA_IN_BRANCH = """//@version=6
strategy("requested user call with a TA call read directly ahead of v[0] in a branch")
g(x) =>
    float s = ta.sma(x, 2)
    s
close = g(open)
f(v) =>
    float r = 0.0
    if open > low
        r := close + v[0]
    r
var float acc = 0.0
acc := acc + f(close)
sample = request.security(syminfo.tickerid, "60", acc)
plot(sample)
"""

USER_CALL_WITH_INLINE_TA_IN_BRANCH = """//@version=6
strategy("requested user call with an inline TA call read directly ahead of v[0] in a branch")
g(x) =>
    float y = x + 1.0
    float s = ta.sma(y, 2)
    s
close = g(open)
f(v) =>
    float r = 0.0
    if open > low
        r := close + v[0]
    r
var float acc = 0.0
acc := acc + f(close)
sample = request.security(syminfo.tickerid, "60", acc)
plot(sample)
"""

# Ten half-hours from midnight UTC (hourly O = 9, 13, 11, 19, 12;
# hourly L = 9, 11, 11, 12, 12; hourly C = 13, 11, 19, 12, 17).
# open > low holds in hours 1 and 3 only.
CLOSES = (10, 13, 12, 11, 16, 19, 14, 12, 18, 17)
ROWS = {
    "tuple-sibling-in-branch": (TUPLE_SIBLING_IN_BRANCH, (0, 26.5, 26.5, 65.0, 65.0)),
    "counter-bound-for-body": (COUNTER_BOUND_FOR_BODY, (9, 22, 33, 52, 64)),
    "counter-bound-for-end": (COUNTER_BOUND_FOR_END, (1, 3, 4, 6, 7)),
    "counter-bound-for-step": (COUNTER_BOUND_FOR_STEP, (2, 5, 7, 10, 12)),
    "first-read-in-while-condition": (FIRST_READ_IN_WHILE_CONDITION, (10, 25, 40, 60, 75)),
    "tuple-sibling-in-while-condition": (
        TUPLE_SIBLING_IN_WHILE_CONDITION, (20, 60, 100, 140, 180),
    ),
    "first-read-in-while-body": (FIRST_READ_IN_WHILE_BODY, (9, 22, 33, 52, 64)),
    "opener-cleared-before-selection": (
        OPENER_CLEARED_BEFORE_SELECTION, (10.5, 38.0, 50.5, 90.0, 103.5),
    ),
    "opener-cleared-before-rebind-if": (
        OPENER_CLEARED_BEFORE_REBIND_IF, (10.5, 38.0, 50.5, 90.0, 103.5),
    ),
    "user-call-with-ta-in-branch": (USER_CALL_WITH_TA_IN_BRANCH, (0, 22, 22, 52, 52)),
    "user-call-with-inline-ta-in-branch": (
        USER_CALL_WITH_INLINE_TA_IN_BRANCH, (0, 24, 24, 56, 56),
    ),
}


@pytest.mark.parametrize("case", ROWS)
def test_requested_placement_transpiles_and_compiles(case):
    cpp = transpile(ROWS[case][0], filename=f"issue-513-{case}.pine")
    assert cpp.strip(), f"NOT COMPARED {case}: expected a translation unit, got empty C++"
    compile_cpp(cpp, label=f"issue-513-{case}")


@pytest.mark.parametrize("case", ROWS)
def test_requested_placement_value(case):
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
