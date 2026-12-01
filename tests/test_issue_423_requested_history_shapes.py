"""A price-named script variable keeps working on a requested clock, whatever it is bound to.

Issue #423 gives a script variable named like a price or volume series its
own value. Previously, wherever ``request.security`` evaluated such a name,
the requested bar's field was read by spelling alone, so every script here
transpiled and compiled regardless of what the variable was bound to. Naming
the variable apart must preserve that outcome: the requested clock keeps the
history of the variable's own value.

``tests/test_issue_423_requested_history_of_price_named_global.py`` holds the
variable bound to a built-in call, a constant and a member read. The shapes
below cover the other bindings: an alias of a built-in call or operator
expression, an ``if`` or ``switch`` value, a reassigned or ``var`` variable,
a subscript value read with or without history of its own, a helper parameter,
and a helper the request calls twice.

Every row asserts that the script is not refused, its C++ compiles, and where
the request builder lowers the variable's own history, no ``_sec0_hist_<name>``
bar-field history is emitted.
"""

from __future__ import annotations

import re

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.errors import CompileError
from tests._compile import compile_cpp


HEADER = """//@version=6
strategy("issue 423 requested-history shape")
"""

REFUSAL_CODE = "PF-E5005"

SHAPES = {
    "alias": """src = math.max(open, low)
{name} = src
read_value() =>
    {name}[1]
sample = request.security(syminfo.tickerid, "60", read_value())
""",
    "if-value": """condition = open > low
{name} = if condition
    1.0
else
    2.0
read_value() =>
    {name}[1]
sample = request.security(syminfo.tickerid, "60", read_value())
""",
    "reassigned": """float {name} = na
{name} := open
read_value() =>
    {name}[1]
sample = request.security(syminfo.tickerid, "60", read_value())
""",
    "var": """var float {name} = open
read_value() =>
    {name}[1]
sample = request.security(syminfo.tickerid, "60", read_value())
""",
    "subscript-value": """x = math.max(open, low)
{name} = x[2]
read_value() =>
    {name}[1]
sample = request.security(syminfo.tickerid, "60", read_value())
""",
    "helper-param": """f(v) =>
    v[1]
sample = request.security(syminfo.tickerid, "60", f({name}))
""",
}

EXTRA_SHAPES = {
    "alias-of-expression": """spread = high - low
{name} = spread
read_value() =>
    {name}[1]
sample = request.security(syminfo.tickerid, "60", read_value())
""",
    "switch-value": """condition = open > low
{name} = switch
    condition => 1.0
    => 2.0
read_value() =>
    {name}[1]
sample = request.security(syminfo.tickerid, "60", read_value())
""",
    "subscript-value-read-directly": """x = math.max(open, low)
{name} = x[2]
sample = request.security(syminfo.tickerid, "60", {name})
""",
    "helper-called-twice": """{name} = math.max(open, low)
read_value() =>
    {name}[1]
sample = request.security(syminfo.tickerid, "60", read_value() + read_value())
""",
}

ALL_SHAPES = {**SHAPES, **EXTRA_SHAPES}
NAMES = ("close", "volume")


def _rows(shapes) -> list:
    return [
        pytest.param(shape_id, name, id=f"{shape_id}-{name}")
        for shape_id in shapes
        for name in NAMES
    ]


ROWS = _rows(SHAPES)
EXTRA_ROWS = _rows(EXTRA_SHAPES)
# The shapes whose read the request builder lowers as the history of the
# variable's own value. A reassigned or ``var`` variable is state the
# evaluator keeps under its own name, the helper-param script declares no
# variable, and the directly read one reads no history of its own.
OWN_HISTORY_ROWS = _rows([
    "alias", "if-value", "subscript-value",
    "alias-of-expression", "switch-value", "helper-called-twice",
])


def _source(shape_id: str, name: str) -> str:
    return HEADER + ALL_SHAPES[shape_id].format(name=name) + "plot(sample)\n"


def _transpiled(shape_id: str, name: str) -> str:
    """The C++ of the script; a refusal fails the row with its diagnostics."""
    try:
        cpp = transpile(_source(shape_id, name),
                        filename=f"issue-423-{shape_id}-{name}.pine")
    except CompileError as error:
        refusals = [(d.code, d.message) for d in error.diagnostics]
        assert REFUSAL_CODE not in [code for code, _message in refusals], refusals
        pytest.fail(f"refused: {refusals}")
    assert cpp.strip()
    return cpp


@pytest.mark.parametrize("shape_id, name", ROWS)
def test_requested_history_shape_is_not_refused(shape_id, name):
    _transpiled(shape_id, name)


@pytest.mark.parametrize("shape_id, name", ROWS)
def test_requested_history_shape_compiles(shape_id, name):
    compile_cpp(_transpiled(shape_id, name), label=f"issue-423-{shape_id}-{name}")


@pytest.mark.parametrize("shape_id, name", EXTRA_ROWS)
def test_extra_requested_history_shape_is_not_refused(shape_id, name):
    _transpiled(shape_id, name)


@pytest.mark.parametrize("shape_id, name", EXTRA_ROWS)
def test_extra_requested_history_shape_compiles(shape_id, name):
    compile_cpp(_transpiled(shape_id, name), label=f"issue-423-{shape_id}-{name}")


@pytest.mark.parametrize("shape_id, name", OWN_HISTORY_ROWS)
def test_requested_history_shape_is_the_variables_own(shape_id, name):
    cpp = _transpiled(shape_id, name)
    # The script reads no bar field's history, so no ``_sec0_hist_<field>``
    # Series is kept for it.
    assert f"_sec0_hist_{name}" not in cpp
    # The variable's value is kept on the requested clock instead, one slot
    # per completed requested bar (``_sec<N>_expr_hist_<k>``).
    assert re.search(r"^ {4}Series<double> _sec0_expr_hist_\d+\b", cpp, re.MULTILINE)
