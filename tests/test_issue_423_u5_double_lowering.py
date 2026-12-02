"""Requested user-call direct read ahead of ``v[0]``, inside/outside a branch, and tuple-sibling placement (#423, #513).

A global bound to a multi-statement user call with a ``ta.*`` call has one
evaluator-scope sample per requested bar: reading the global directly inside a
helper branch ahead of ``v[0]``, or reading an ordinary global inside a helper
branch and again outside that branch, must not lower the call a second time and
advance its TA state twice on that bar.

A tuple sibling read inside the same branch ahead of ``v[0]`` must also hoist
its tuple temporary to the evaluator scope so the hoisted current-sample
initializer sees the temporary in scope.
"""

from __future__ import annotations

from pineforge_codegen import transpile
from tests import _series_sma_oracle as oracle
from tests._compile import compile_cpp, run_emitted_tu


# Ten half-hours from midnight UTC (hourly O = 9, 13, 11, 19, 12;
# hourly L = 9, 11, 11, 12, 12; hourly C = 13, 11, 19, 12, 17).
# open > low holds in hours 1 and 3 only.
CLOSES = (10, 13, 12, 11, 16, 19, 14, 12, 18, 17)

USER_CALL_IN_BRANCH = """//@version=6
strategy("requested user call read ahead of v[0] in a helper branch")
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

USER_CALL_READ_IN_AND_OUTSIDE_BRANCH = """//@version=6
strategy("requested user call read inside and outside a helper branch")
g(x) =>
    float s = ta.sma(x, 2)
    s
u = g(open)
f() =>
    float r = 0.0
    if open > low
        r := u
    float x = u
    open > low ? r + x : 0.0
var float acc = 0.0
acc := acc + f()
sample = request.security(syminfo.tickerid, "60", acc)
plot(sample)
"""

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


def test_user_call_read_in_helper_branch_advances_once_per_requested_bar():
    expected = (0, 22, 22, 52, 52)
    cpp = transpile(USER_CALL_IN_BRANCH, filename="issue-423-user-call-branch.pine")
    assert cpp.strip(), "NOT COMPARED: expected a translation unit, got empty C++"
    driver = oracle.per_bar_driver(("sample",), closes=CLOSES, minutes=30)
    output = run_emitted_tu(cpp, driver, opt="-O0", label="issue-423-user-call-branch")
    cells = [line.split() for line in output.splitlines()]
    assert len(cells) == 2 * len(expected) and all(len(row) == 1 for row in cells), (
        f"NOT COMPARED: expected {2 * len(expected)} single-value chart rows, "
        f"got {len(cells)}: {cells!r}"
    )
    for hour, (row, want) in enumerate(zip(cells[1::2], expected, strict=True)):
        actual = None if row[0] == "na" else float(row[0])
        assert actual is not None and abs(actual - want) <= 1e-9, (hour, want, actual)


def test_user_call_read_in_and_outside_helper_branch_advances_once_per_requested_bar():
    # One TA advance per requested bar gives (0, 22, 22, 52, 52); lowering
    # u = g(open) inside the branch and again outside advances ta.sma(x, 2)
    # twice on hours 1 and 3 and gives (0, 24, 24, 58, 58).
    expected = (0, 22, 22, 52, 52)
    cpp = transpile(
        USER_CALL_READ_IN_AND_OUTSIDE_BRANCH,
        filename="issue-423-user-call-in-and-outside-branch.pine",
    )
    assert cpp.strip(), "NOT COMPARED: expected a translation unit, got empty C++"
    driver = oracle.per_bar_driver(("sample",), closes=CLOSES, minutes=30)
    output = run_emitted_tu(
        cpp, driver, opt="-O0", label="issue-423-user-call-in-and-outside-branch",
    )
    cells = [line.split() for line in output.splitlines()]
    assert len(cells) == 2 * len(expected) and all(len(row) == 1 for row in cells), (
        f"NOT COMPARED: expected {2 * len(expected)} single-value chart rows, "
        f"got {len(cells)}: {cells!r}"
    )
    for hour, (row, want) in enumerate(zip(cells[1::2], expected, strict=True)):
        actual = None if row[0] == "na" else float(row[0])
        assert actual is not None and abs(actual - want) <= 1e-9, (hour, want, actual)


def test_script_p_transpiles_and_compiles():
    cpp = transpile(TUPLE_SIBLING_IN_BRANCH, filename="issue-423-script-p.pine")
    assert cpp.strip(), "NOT COMPARED: expected a translation unit, got empty C++"
    compile_cpp(cpp, label="issue-423-script-p")
