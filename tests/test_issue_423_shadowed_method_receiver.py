"""A method receives the variable shadowing a built-in namespace."""

import pytest

from pineforge_codegen import transpile
from tests import _series_sma_oracle as oracle
from tests._compile import compile_cpp, run_emitted_tu


SOURCE = """//@version=6
strategy("user method on a variable named dayofweek")
method double(float this) => this * 2.0
float dayofweek = 3.5
x = dayofweek.double()
plot(x)
"""

COLLECTION = """//@version=6
strategy("built-in method on a variable named dayofweek")
var dayofweek = array.new<float>()
dayofweek.push(close)
plot(dayofweek.size())
"""


def _transpile(source):
    cpp = transpile(source, filename="shadowed-method.pine")
    assert cpp.strip(), "NOT COMPARED: expected a translation unit, got empty C++"
    return cpp


@pytest.mark.parametrize("source", [SOURCE, COLLECTION],
                         ids=["user-method", "collection-method"])
def test_shadowed_method_receiver_transpiles_and_compiles(source):
    compile_cpp(_transpile(source), label="shadowed-method")


@pytest.mark.parametrize(("source", "member", "expected"), [
    pytest.param(SOURCE, "x", [7.0] * oracle.BARS, id="user-method"),
    # A plot has no runtime output. Read its Pine expression into a member
    # after the same push so the driver observes what size() returned.
    pytest.param(COLLECTION + "count = dayofweek.size()\n", "count",
                 range(1, oracle.BARS + 1), id="collection-method"),
])
def test_shadowed_method_receiver_value_on_every_bar(source, member, expected):
    output = run_emitted_tu(
        _transpile(source), oracle.per_bar_driver((member,)),
        opt="-O0", label="shadowed-method",
    )
    rows = [line.split() for line in output.splitlines()]
    assert len(rows) == oracle.BARS and all(len(row) == 1 for row in rows), (
        f"NOT COMPARED {member}: expected {oracle.BARS} single-value rows, "
        f"got {len(rows)}: {rows!r}"
    )
    for bar, ((value,), want) in enumerate(zip(rows, expected, strict=True)):
        assert value != "na" and float(value) == want, (
            f"bar {bar}: expected {member}={want}, got {value}"
        )
