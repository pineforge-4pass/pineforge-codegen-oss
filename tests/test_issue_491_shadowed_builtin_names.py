"""Under every built-in variable's name a script variable keeps its own history.

Issue #491 beyond the calendar names of
tests/test_issue_491_shadowed_builtin_history.py and
tests/test_issue_491_history_follows_binding.py: the price series, the derived
prices, the counters and the epoch readings (issue #423's names among them),
and the forms those files do not hold: a reassigned variable, a function that
reads the variable's history, a price name in a block and in a block's tuple.

The variable's name must not change what the script computes, so every row
runs the script twice: once with the built-in's name and once with a name no
built-in has, on the same bars, and compares the two outputs. The values of
the ordinary name are also written out by hand from the bars, so two equal but
wrong outputs fail. The variable holds a value with a fraction, which an
integer history would cut off.

A read written before the declaration (``before = close[0]``) is the
built-in's by Pine's lexical rule. Its rows assert that it has a value from
its offset on and does not follow the later variable.
"""

from __future__ import annotations

import math

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.analyzer.tables import BUILTIN_VARS
from pineforge_codegen.errors import CompileError
from tests import _series_sma_oracle as oracle
from tests._compile import run_emitted_tu


HEADER = (
    '//@version=6\nstrategy("shadowed built-in history")\n'
    # 1.25, 2.5, 3.75, ... through the bars: a value no bar field, counter or
    # calendar reading takes, with a fraction an integer buffer would cut off.
    "var float ramp = 0.0\n"
    "ramp += 1.25\n"
)
CONTROL = "pf_plain_name"
BUILTIN_NAMES = sorted(set(BUILTIN_VARS) - {"na"})

# The variable holds ramp * 2 on every bar: 2.5 on the first, 5.0 on the next.
OWN = [2.5 * (bar + 1) for bar in range(oracle.BARS)]
OWN_PREVIOUS = [None] + OWN[:-1]
OWN_TWO_BACK = [None, None] + OWN[:-2]

TOP_LEVEL = "{name} = ramp * 2\nx = {name}[1]\ny = {name}\n"
BLOCK = (
    "float observed = na\n"
    "if ramp > 0\n"
    "    {name} = ramp * 2\n"
    "    observed := {name}[1]\n"
)
BLOCK_TUPLE = (
    "pair(float value) => [value, value + 0.5]\n"
    "float observed = na\n"
    "if ramp > 0\n"
    "    [{name}, other] = pair(ramp * 2)\n"
    "    observed := {name}[1]\n"
)
FUNCTION_READER = (
    "{name} = ramp * 2\n"
    "reader() => {name}[2]\n"
    "x = reader()\n"
)
REASSIGNED = (
    "float {name} = na\n"
    "{name} := ramp * 2\n"
    "x = {name}[1]\n"
)
BEFORE_DECLARATION = (
    "float before = na\n"
    "if ramp > 0\n"
    "    before := {name}[0]\n"
    "{name} = ramp * 2\n"
    "after = {name}[1]\n"
)
BEFORE_BLOCK_DECLARATION = (
    "before = {name}[1]\n"
    "float after = na\n"
    "if ramp > 0\n"
    "    {name} = ramp * 2\n"
    "    after := {name}[1]\n"
)

_CONTROLS: dict = {}


def _outcome(body: str, members: tuple[str, ...], label: str):
    """The per-bar values of ``members``, na as None; or the diagnostic
    codes of a refusal."""
    try:
        cpp = transpile(HEADER + body, filename="issue-491.pine")
    except CompileError as error:
        return "refused", [diagnostic.code for diagnostic in error.diagnostics]
    rows = oracle.per_bar_rows(
        run_emitted_tu(cpp, oracle.per_bar_driver(members), opt="-O0", label=label),
        len(members),
    )
    return "rows", [
        [None if math.isnan(value) else value for value in row] for row in rows
    ]


def _control(template: str, members: tuple[str, ...]):
    """The outcome of ``template`` under a name no built-in has, run once."""
    key = (template, members)
    if key not in _CONTROLS:
        _CONTROLS[key] = _outcome(
            template.format(name=CONTROL), members, "issue 491: ordinary name")
    return _CONTROLS[key]


def _assert_column(rows, index: int, expected, what: str) -> None:
    actual = [row[index] for row in rows]
    assert len(actual) == len(expected) == oracle.BARS, (what, actual)
    for bar, (value, want) in enumerate(zip(actual, expected)):
        if want is None:
            assert value is None, f"{what}: bar {bar} is {value!r}; na is expected"
        else:
            assert value is not None and abs(value - want) <= 1e-9, (
                f"{what}: bar {bar} is {value!r}; {want!r} is expected")


@pytest.mark.parametrize("name", BUILTIN_NAMES)
def test_top_level_variable_keeps_only_its_own_history(name):
    members = ("x", "y")
    control = _control(TOP_LEVEL, members)
    assert control[0] == "rows", control
    _assert_column(control[1], 0, OWN_PREVIOUS, "ordinary name, x")
    _assert_column(control[1], 1, OWN, "ordinary name, y")
    assert _outcome(TOP_LEVEL.format(name=name), members,
                    f"issue 491: top-level {name}") == control


@pytest.mark.parametrize("template, member, name", [
    pytest.param(BLOCK, "observed", "dayofweek", id="block-dayofweek"),
    pytest.param(BLOCK, "observed", "close", id="block-close"),
    pytest.param(REASSIGNED, "x", "hour", id="reassigned-hour"),
    pytest.param(REASSIGNED, "x", "close", id="reassigned-close"),
])
def test_declaration_keeps_only_its_own_history(template, member, name):
    control = _control(template, (member,))
    assert control[0] == "rows", control
    _assert_column(control[1], 0, OWN_PREVIOUS, "ordinary name")
    assert _outcome(template.format(name=name), (member,),
                    f"issue 491: {name}") == control


def test_block_tuple_price_name_keeps_only_its_own_history():
    # A price name as an element of a tuple a top-level block declares. The
    # built-in's name must give what the ordinary name gives, and the ordinary
    # name must run: two refusals would compare equal with no value checked.
    members = ("observed",)
    control = _control(BLOCK_TUPLE, members)
    assert control[0] == "rows", control
    _assert_column(control[1], 0, OWN_PREVIOUS, "ordinary name")
    assert _outcome(BLOCK_TUPLE.format(name="close"), members,
                    "issue 491: block tuple close") == control


@pytest.mark.parametrize("name", ["high", "hour"])
def test_function_reads_the_script_variables_history(name):
    # ``reader()`` is written after the declaration, so its ``name[2]`` is the
    # script variable's, two calls back; it runs once on every bar.
    members = ("x",)
    control = _control(FUNCTION_READER, members)
    assert control[0] == "rows", control
    _assert_column(control[1], 0, OWN_TWO_BACK, "ordinary name")
    assert _outcome(FUNCTION_READER.format(name=name), members,
                    f"issue 491: function reader {name}") == control


def _follows_the_variable(column) -> bool:
    """Whether ``column`` is what the variable held some bars back, as it is
    or cut to an integer, on every bar that far in."""
    for shift in range(4):
        if all(
            value is not None
            and min(abs(value - OWN[bar - shift]),
                    abs(value - int(OWN[bar - shift]))) <= 1e-9
            for bar, value in enumerate(column) if bar > shift
        ):
            return True
    return False


@pytest.mark.parametrize("template, offset", [
    # expectation corrected: a read among the script's own lines -> one in a block, because
    # TradingView refuses a variable named like a built-in that such a line above it has
    # read (CE10190), and so does PF-E2116 (tests/test_builtin_name_shadow.py).
    pytest.param(BEFORE_DECLARATION, 0, id="read-in-a-block"),
    pytest.param(BEFORE_BLOCK_DECLARATION, 1, id="declared-in-a-block"),
])
def test_price_read_before_the_declaration_is_not_the_variable(template, offset):
    # A price name read before a later declaration of it. The calendar names
    # of this form are rows of tests/test_issue_491_history_follows_binding.py.
    kind, rows = _outcome(template.format(name="close"), ("before", "after"),
                          "issue 491: read before the declaration of close")
    assert kind == "rows", rows
    _assert_column(rows, 1, OWN_PREVIOUS, "after")
    before = [row[0] for row in rows]
    assert all(value is not None for value in before[offset:]), before
    assert not _follows_the_variable(before), before
