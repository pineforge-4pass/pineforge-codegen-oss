"""A call of a script's own function or method gives each parameter one value.

One that leaves out a parameter without a default, gives a value too many, names
a parameter that isn't there or gives one twice is refused at the call, unless it
stands in a function that nothing calls. A method on an object has its rows in
tests/test_udt_object_identity.py. The constructor of a script's own type is held
to the fields of the type in the same way; it can leave out each of them.
"""

from __future__ import annotations

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.errors import CompileError, Phase
from tests._compile import compile_cpp


HEADER = '//@version=6\nstrategy("own calls")\n'
ADD = "add(float x, float y = 2) => x + y\n"
LIBRARY = """//@version=6
library("Sums")
export add(float x, float y) => x + y
export method times(float x, float factor) => x * factor
"""


def _refusal(body: str, libraries=None):
    with pytest.raises(CompileError) as refused:
        transpile(HEADER + body, libraries=libraries)
    diagnostic, = refused.value.diagnostics
    assert diagnostic.phase is Phase.ANALYZER
    return diagnostic


# Recorded on TradingView: each of these forms is refused.
@pytest.mark.parametrize("body, column, code, message", [
    # "result = " is nine columns wide.
    pytest.param("result = add()\n", 10, "PF-E2025",
                 "add: missing required argument 'x'", id="one-missing"),
    pytest.param("result = add(y = 1)\n", 10, "PF-E2025",
                 "add: missing required argument 'x'", id="one-missing-beside-a-name"),
    pytest.param("result = add(1, 2, 3)\n", 10, "PF-E2026",
                 "add: too many positional arguments (expected 2, got 3)", id="one-too-many"),
    pytest.param("result = add(1, z = 3)\n", 10, "PF-E2027",
                 "add: unknown keyword argument 'z'", id="an-unknown-name"),
    pytest.param("result = add(1, x = 3)\n", 10, "PF-E2024",
                 "add: argument 'x' passed both positionally and by keyword", id="one-twice"),
    # The call stands behind fifty columns.
    pytest.param('result = request.security(syminfo.tickerid, "60", add())\n', 51, "PF-E2025",
                 "add: missing required argument 'x'", id="in-a-request"),
])
def test_a_call_that_does_not_fit_its_function_is_refused(body, column, code, message):
    diagnostic = _refusal(ADD + body)
    assert (diagnostic.code, diagnostic.message) == (code, message)
    assert (diagnostic.location.line, diagnostic.location.col) == (4, column)


# Recorded on TradingView: each of these calls is refused.
@pytest.mark.parametrize("body, column, code, message", [
    # "held = " is seven columns wide.
    pytest.param("held = Held.new(1, 2)\n", 8, "PF-E2026",
                 "Held.new: too many positional arguments (expected 1, got 2)", id="one-too-many"),
    pytest.param("held = Held.new(1, size = 2)\n", 8, "PF-E2027",
                 "Held.new: unknown keyword argument 'size'", id="an-unknown-name"),
    pytest.param("held = Held.new(1, price = 2)\n", 8, "PF-E2024",
                 "Held.new: argument 'price' passed both positionally and by keyword",
                 id="one-twice"),
    # "made() => " is ten columns wide.
    pytest.param("made() => Held.new(1, 2)\nheld = made()\n", 11, "PF-E2026",
                 "Held.new: too many positional arguments (expected 1, got 2)",
                 id="in-a-function-that-is-called"),
])
def test_a_constructor_that_does_not_fit_its_type_is_refused(body, column, code, message):
    diagnostic = _refusal("type Held\n    float price = 0.0\n" + body)
    assert (diagnostic.code, diagnostic.message) == (code, message)
    assert (diagnostic.location.line, diagnostic.location.col) == (5, column)


SCALED = "method scaled(float x, float factor) => x * factor\n"
PUT = "method put(table panel, int row, string words) => panel.cell(0, row, words)\n"


# Recorded on TradingView for the first row: the script runs as if the function weren't there.
@pytest.mark.parametrize("definitions, value", [
    # expectation corrected: PF-E2025 -> converted, as recorded.
    pytest.param(ADD + "leftAlone() => add()\n", "add(1)", id="one-missing"),
    pytest.param(ADD + "leftAlone() => add(1, 2, 3)\n", "add(1)", id="one-too-many"),
    pytest.param("plain(x) => x + 1\nleftAlone() => plain()\n", "plain(1)", id="without-types"),
    # C++ would hold the first one, because the second one calls it.
    pytest.param(ADD + "leftAlone() => add()\nleftAloneToo() => leftAlone() * 2\n", "add(1)",
                 id="called-by-another-one"),
    pytest.param(SCALED + "leftAlone(float x) => x.scaled()\n", "close.scaled(2)", id="a-method"),
    pytest.param(PUT + "leftAlone(table panel) => panel.put(0)\n", "close", id="a-method-of-a-table"),
])
def test_a_function_that_nothing_calls_is_left_out_with_a_call_that_does_not_fit(definitions, value):
    cpp = transpile(HEADER + definitions + f"result = {value}\nplot(result)\n")
    assert "leftAlone" not in cpp
    compile_cpp(cpp, label="a call that does not fit in a function that nothing calls")


# A map has a built-in put(), a table has none: the script's own method is meant.
@pytest.mark.parametrize("call, code, message", [
    pytest.param("panel.put(0)", "PF-E2025", "table.put: missing required argument 'words'",
                 id="one-missing"),
    pytest.param("panel.put(0, 5)", "PF-E2095",
                 "Cannot call 'put' with an argument of type int for string parameter 'words'.",
                 id="a-number-for-a-text"),
])
def test_a_call_that_does_not_fit_a_method_of_a_table_is_refused(call, code, message):
    diagnostic = _refusal(
        PUT + f"var panel = table.new(position.top_right, 1, 1)\n{call}\n")
    assert (diagnostic.code, diagnostic.message) == (code, message)
    assert diagnostic.location.line == 5


@pytest.mark.parametrize("call, message", [
    pytest.param("sums.add(y = 1)", "add: missing required argument 'x'", id="function"),
    pytest.param("close.times()", "float.times: missing required argument 'factor'", id="method"),
])
def test_a_refusal_names_a_parameter_as_its_library_does(call, message):
    body = f"import examples/Sums/1 as sums\nresult = {call}\n"
    assert _refusal(body, {"examples/Sums/1": LIBRARY}).message == message
