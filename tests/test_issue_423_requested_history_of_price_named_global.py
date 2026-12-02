"""A price-named script variable's history can still be read on a requested clock.

Issue #423 gives a script variable named like a price series its own value.
Its history read where ``request.security`` evaluates must then keep working:
previously the requested bar's price was read there by the name alone, so such
a script transpiled, compiled and ran. Naming the variable apart must keep
that read working on the requested clock by storing the variable's own value.

The rows cover numeric variables named like a price series, bound to a
built-in call that is not a ``ta.*`` call, a constant, or a member read, whose
history is read on a requested clock:

* ``close = math.max(open, low)`` read in a helper the request calls, as the
  request's own expression, and under a built-in call (``nz(close[1])``);
* ``volume = nz(open)`` read in a helper the request calls;
* ``close = 100.5`` and ``volume = syminfo.mintick`` read in a helper.

They assert that each script is not refused, compiles, and (where the request
builder lowers the read itself) reads the variable's own history on the
requested clock rather than the requested bar's field.
"""

from __future__ import annotations

import re

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.errors import CompileError
from tests._compile import compile_cpp


HEADER = '//@version=6\nstrategy("requested history of a script variable")\n'

# The refusal these scripts met when the variable was named apart without
# keeping its history on the requested clock.
REFUSAL_CODE = "PF-E5005"

# How the script reads ``{name}[1]`` on the requested clock.
SHAPES = {
    "helper": (
        "h() =>\n"
        "    back = {name}[1]\n"
        "    back + 0.5\n"
        'v = request.security(syminfo.tickerid, "60", h())\n'
    ),
    "payload": 'v = request.security(syminfo.tickerid, "60", {name}[1])\n',
    "under-builtin": 'v = request.security(syminfo.tickerid, "60", nz({name}[1]))\n',
}

SCRIPTS = [
    pytest.param("close", "math.max(open, low)", "helper", id="C-close-math-max"),
    pytest.param("volume", "nz(open)", "helper", id="D-volume-nz"),
    pytest.param("close", "math.max(open, low)", "payload", id="C-read-in-the-payload"),
    pytest.param("close", "math.max(open, low)", "under-builtin",
                 id="C-read-under-a-builtin-call"),
    # The same read of a variable bound to a constant and to a member read:
    # values that have no series on the requested clock either.
    pytest.param("close", "100.5", "helper", id="E-close-constant"),
    pytest.param("volume", "syminfo.mintick", "helper", id="F-volume-member"),
]
# The rows whose read the request builder lowers itself. Under a built-in
# call the expression visitor renders the read, from the chart's series of
# the variable, as it renders any variable's history there.
BUILDER_LOWERED = [row for row in SCRIPTS if row.values[2] != "under-builtin"]


def _source(name: str, value: str, shape: str) -> str:
    return HEADER + f"{name} = {value}\n" + SHAPES[shape].format(name=name) + "plot(v)\n"


def _transpiled(name: str, value: str, shape: str) -> str:
    """The C++ of the script; a refusal fails the row with its diagnostics."""
    try:
        cpp = transpile(_source(name, value, shape), filename="requested-history.pine")
    except CompileError as error:
        refusals = [(d.code, d.message) for d in error.diagnostics]
        assert REFUSAL_CODE not in [code for code, _message in refusals], refusals
        pytest.fail(f"refused: {refusals}")
    assert cpp.strip()
    return cpp


@pytest.mark.parametrize("name, value, shape", SCRIPTS)
def test_requested_history_of_a_price_named_variable_is_not_refused(name, value, shape):
    _transpiled(name, value, shape)


@pytest.mark.parametrize("name, value, shape", SCRIPTS)
def test_requested_history_of_a_price_named_variable_compiles(name, value, shape):
    compile_cpp(_transpiled(name, value, shape), label=f"requested-history-{name}-{shape}")


@pytest.mark.parametrize("name, value, shape", BUILDER_LOWERED)
def test_requested_history_of_a_price_named_variable_is_its_own(name, value, shape):
    cpp = _transpiled(name, value, shape)
    # The script reads no bar field's history, so no ``_sec0_hist_<field>``
    # Series is kept for it.
    assert f"_sec0_hist_{name}" not in cpp
    # The variable's value is kept on the requested clock instead, one slot
    # per completed requested bar (``_sec<N>_expr_hist_<k>``).
    assert re.search(r"^ {4}Series<double> _sec0_expr_hist_\d+\b", cpp, re.MULTILINE)
