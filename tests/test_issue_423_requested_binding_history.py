"""History of a declared price series reached by parameter, alias or tuple slot."""

import pytest

from pineforge_codegen import transpile
from tests import _series_sma_oracle as oracle
from tests._compile import compile_cpp, run_emitted_tu


G = """//@version=6
strategy("helper argument")
close = math.max(open, low)
f(v) =>
    back = v[1]
    back + 0.5
sample = request.security(syminfo.tickerid, "60", f(close))
plot(sample)
"""

H = """//@version=6
strategy("alias of the variable")
close = math.max(open, low)
x = close
read_value() =>
    x[1]
sample = request.security(syminfo.tickerid, "60", read_value())
plot(sample)
"""

I = """//@version=6
strategy("tuple element")
pair(float value) => [value, value + 0.5]
[close, other] = pair(open)
sample = request.security(syminfo.tickerid, "60", close[1])
plot(sample)
"""

CURRENT_IN_SMA = """//@version=6
strategy("helper argument at offset zero in a TA call")
close = math.max(open, low)
f(v) => ta.sma(v[0], 3)
sample = request.security(syminfo.tickerid, "60", f(close))
plot(sample)
"""
VARIABLE_OFFSET_IN_SMA = CURRENT_IN_SMA.replace("v[0]", "v[open > low ? 1 : 0]")

# The current sample is read after another value its own initializer reuses
# (a tuple slot's sibling, the variable's own multi-statement call), or first
# inside a block of a helper that a replayed assignment inlines.
TUPLE_SIBLING_IN_SMA = """//@version=6
strategy("tuple sibling read before the parameter in one TA argument")
pair(float value) => [value, value + 0.5]
[close, other] = pair(open)
f(v) => ta.sma(other + v[0], 3)
sample = request.security(syminfo.tickerid, "60", f(close))
plot(sample)
"""
SHARED_CALL_IN_SMA = """//@version=6
strategy("direct read before the parameter in one TA argument")
g(x) =>
    y = x + 1.0
    y * 2.0
close = g(open)
f(v) => ta.sma(close + v[0], 3)
sample = request.security(syminfo.tickerid, "60", f(close))
plot(sample)
"""
FIRST_READ_IN_BRANCH = """//@version=6
strategy("first current-sample read inside a helper branch of a replayed assignment")
close = math.max(open, low)
f(v) =>
    float r = 0.0
    if open > low
        r := v[0]
    r
var float acc = 0.0
acc := acc + f(close)
sample = request.security(syminfo.tickerid, "60", acc)
plot(sample)
"""

# Keep the helper body to one expression in these variants so the
# derived-argument check reaches its int-width / bool diagnostics.
G_INT = """//@version=6
strategy("integer helper argument")
int volume = int(open) + 20
f(v) => v[1] + 0.5
sample = request.security(syminfo.tickerid, "60", f(volume))
plot(sample)
"""
G_BOOL = """//@version=6
strategy("boolean helper argument")
bool close = close > open
f(v) => v[1]
sample = request.security(syminfo.tickerid, "60", f(close))
plot(bool(sample) ? 1.0 : 0.0)
"""

# Two half-hours per hour, starting at midnight UTC. Each chart bar opens
# at the preceding close (the first at 9). Hourly O = 9,13,11,19,12 and
# C = 13,11,19,12,17. The result sampled on each closing child is public
# Pine member `sample`, after the request and chart code have both run.
CLOSES = (10, 13, 12, 11, 16, 19, 14, 12, 18, 17)
ROWS = {
    "G": (G, (None, 9.5, 13.5, 11.5, 19.5)),
    "G-int": (G_INT, (None, 29.5, 33.5, 31.5, 39.5)),
    "G-bool": (G_BOOL, (0, 1, 0, 1, 0)),
    "H": (H, (None, 9, 13, 11, 19)),
    "I": (I, (None, 9, 13, 11, 19)),
    # max(open, low) is the hourly open. Average three hourly samples.
    "current-in-sma": (CURRENT_IN_SMA, (
        None, None, 11, pytest.approx(43 / 3, abs=1e-12), 14,
    )),
    # Only hours two and four trade below their open. Reading the preceding
    # open in those hours gives the SMA inputs 9, 9, 11, 11, 12.
    "variable-offset-in-sma": (VARIABLE_OFFSET_IN_SMA, (
        None, None, *(pytest.approx(total / 3, abs=1e-12) for total in (29, 31, 34)),
    )),
    # The slots are the hourly open and that plus 0.5, so the SMA inputs
    # are 18.5, 26.5, 22.5, 38.5, 24.5.
    "tuple-sibling-in-sma": (TUPLE_SIBLING_IN_SMA, (
        None, None, 22.5, pytest.approx(87.5 / 3, abs=1e-12), 28.5,
    )),
    # g(open) is 20, 28, 24, 40, 26 and is added to itself.
    "shared-call-in-sma": (SHARED_CALL_IN_SMA, (
        None, None, 48, pytest.approx(184 / 3, abs=1e-12), 60,
    )),
    # Hours two and four trade below their open and add it: 13, then 19.
    "first-read-in-branch": (FIRST_READ_IN_BRANCH, (0, 13, 13, 32, 32)),
}


@pytest.mark.parametrize("case", ROWS)
def test_requested_binding_history_transpiles_and_compiles(case):
    cpp = transpile(ROWS[case][0], filename=f"requested-{case}.pine")
    assert cpp.strip(), f"NOT COMPARED {case}: expected a translation unit, got empty C++"
    compile_cpp(cpp, label=f"requested-{case}")


@pytest.mark.parametrize("case", ROWS)
def test_requested_binding_history_value(case):
    source, expected = ROWS[case]
    cpp = transpile(source, filename=f"requested-{case}.pine")
    driver = oracle.per_bar_driver(("sample",), closes=CLOSES, minutes=30)
    output = run_emitted_tu(cpp, driver, opt="-O0", label=f"requested-{case}")
    cells = [line.split() for line in output.splitlines()]
    assert len(cells) == 2 * len(expected) and all(len(row) == 1 for row in cells), (
        f"NOT COMPARED {case}: expected {2 * len(expected)} single-value chart rows, "
        f"got {len(cells)}: {cells!r}"
    )
    for hour, (row, want) in enumerate(zip(cells[1::2], expected, strict=True)):
        actual = None if row[0] == "na" else float(row[0])
        assert actual == want, (case, hour, want, actual)
