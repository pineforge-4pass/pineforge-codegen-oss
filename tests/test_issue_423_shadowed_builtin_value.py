"""A script variable named like a built-in variable is read as the variable.

Issue #423: a script-level variable named ``open``, ``high``, ``low``,
``close``, ``volume``, ``hl2``, ``hlc3``, ``ohlc4``, ``hlcc4`` or
``dayofweek`` read the built-in's value. ``hl2 = close * 2`` then
``out = hl2`` gave the bar's ``hl2``.

``dayofweek`` is a namespace as well (``dayofweek.monday``). A plain read of a
script variable of that name returned the bar's weekday, also where the
variable holds a string (issue #467's shape, ``held = first + dayofweek``);
``dayofweek.<day>`` below such a variable is still the namespace's constant.

The first group of tests reads the emitted C++ and needs no engine. The
second group runs the scripts and compares each value with what the script's
own text computes from the bars.
"""

from __future__ import annotations

import math
import re
from pathlib import Path

import pytest

from pineforge_codegen import transpile
from tests import _series_sma_oracle as oracle
from tests._compile import run_emitted_tu
from tests.test_builtin_style_values import HEADER as STYLE_HEADER
from tests.test_builtin_style_values import STRING_DRIVER


HEADER = '//@version=6\nstrategy("example")\n'
SCOPE_FIXTURE = (Path(__file__).parent / "fixtures" / "lexical_scope"
                 / "block_scope" / "accept_outer_restore.pine")
# The ten names of issue #423.
NAMES = ["open", "high", "low", "close", "volume", "hl2", "hlc3", "ohlc4",
         "hlcc4", "dayofweek"]
# Calendar built-ins whose lowering is a call the emitted C++ spells.
CALENDAR = ["hour", "minute", "second", "dayofmonth", "dayofweek", "month",
            "year", "weekofyear"]

RAMP = "var float ramp = 0.0\nramp += 1.25\n"
OWN = [2.5 * (bar + 1) for bar in range(oracle.BARS)]

# The script of tests/test_builtin_style_values.py's nested style functions
# (``first = outer("Dashed")``, ``second = outer("Solid")``, ``held = first +
# second``), with the second result under the name ``{name}``.
STYLE_RESULTS = (
    "styleOf(string choice) =>\n"
    "    average = ta.sma(close, 2)\n"
    '    choice == "Dashed" ? line.style_dashed : line.style_solid\n'
    "outer(string choice) => styleOf(choice)\n"
    'first = outer("Dashed")\n{name} = outer("Solid")\n'
    "held = first + {name}\n"
)


def _assignments(cpp: str, target: str) -> list[str]:
    lines = [line.strip() for line in cpp.splitlines()
             if line.strip().startswith(f"{target} = ")]
    assert lines, f"no assignment to {target}"
    return lines


def _reads_a_builtin(line: str) -> bool:
    # A price name is lowered to a read of the current bar's fields, and
    # ``dayofweek`` to the engine's ``pine_dayofweek`` of the bar's time.
    return "current_bar_" in line or "pine_dayofweek(" in line


@pytest.mark.parametrize("name", NAMES)
def test_plain_read_is_not_lowered_to_the_builtin(name):
    cpp = transpile(HEADER + f"{name} = bar_index * 2.5\nout = {name}\n")
    assert not any(_reads_a_builtin(line) for line in _assignments(cpp, "out"))


@pytest.mark.parametrize("name", NAMES)
def test_block_declaration_read_is_not_lowered_to_the_builtin(name):
    cpp = transpile(
        HEADER + "float out = na\nif bar_index >= 0\n"
        f"    {name} = bar_index * 2.5\n    out := {name}\n")
    assert not any(_reads_a_builtin(line) for line in _assignments(cpp, "out"))


@pytest.mark.parametrize("name", CALENDAR)
def test_history_of_a_variable_does_not_push_the_calendar_field(name):
    # Issue #491 in the emitted text: the script never reads the built-in, so
    # nothing may compute it, and nothing may push it into the variable's
    # history.
    cpp = transpile(HEADER + f"{name} = bar_index * 2.5\nx = {name}[1]\n")
    assert f"pine_{name}(" not in cpp


@pytest.mark.parametrize("body, member", [
    pytest.param("low = close * 2\nout = low\n", "double low", id="price-name"),
    pytest.param("second = close * 2\nx = second[1]\n", "Series<double> second",
                 id="calendar-name-with-history"),
])
def test_script_variable_keeps_the_member_of_its_name(body, member):
    # A host reads a script variable's member by the name the script wrote
    # (``strategy.low``, ``generated->second[0]``:
    # tests/test_array_checked_access.py, tests/test_duplicate_input_titles.py).
    # The private spelling the analysis gives such a variable is not the
    # member's. A member is declared at the class's indentation:
    # ``    double low = 0.0;``, ``    Series<double> second;``.
    cpp = transpile(HEADER + body)
    assert re.search(rf"^ {{4}}{re.escape(member)}\b[^\n]*;$", cpp, re.MULTILINE), member


def test_string_results_concatenate_the_declared_dayofweek():
    # Issue #467's shape: the right operand is the script's string variable,
    # not the bar's weekday.
    cpp = transpile(STYLE_HEADER + STYLE_RESULTS.format(name="dayofweek"))
    joins = [line for line in _assignments(cpp, "held") if "first" in line]
    assert len(joins) == 1, joins
    assert "pine_dayofweek(" not in joins[0]
    assert re.fullmatch(r"held = \(first \+ dayofweek\w*\);", joins[0]), joins[0]


def _rows(body: str, members: tuple[str, ...], label: str):
    cpp = transpile(HEADER + body, filename="issue-423.pine")
    return oracle.per_bar_rows(
        run_emitted_tu(cpp, oracle.per_bar_driver(members), opt="-O0", label=label),
        len(members),
    )


def _assert_values(actual, expected, what: str) -> None:
    assert len(actual) == len(expected) == oracle.BARS, (what, actual)
    for bar, (value, want) in enumerate(zip(actual, expected)):
        assert not math.isnan(value) and abs(value - want) <= 1e-9, (
            f"{what}: bar {bar} is {value!r}; {want!r} is expected")


def test_filed_script_reads_twice_the_close():
    # The script of issue #423, as filed.
    rows = _rows("hl2 = close * 2\nout = hl2\n", ("out",),
                 "issue 423: the filed script")
    _assert_values(oracle.column(rows), [2.0 * close for close in oracle.CLOSES], "out")


@pytest.mark.parametrize("name", NAMES)
def test_constant_under_a_builtin_name_is_read_back(name):
    # "close = 123.5 followed by reading close returns the bar's close."
    rows = _rows(f"{name} = 123.5\nout = {name}\n", ("out",),
                 f"issue 423: constant named {name}")
    _assert_values(oracle.column(rows), [123.5] * oracle.BARS, "out")


@pytest.mark.parametrize("name", ["close", "hl2", "dayofweek"])
@pytest.mark.parametrize("body", [
    pytest.param("{name} = ramp * 2\nout = {name}\n", id="declared"),
    pytest.param("float {name} = na\n{name} := ramp * 2\nout = {name}\n",
                 id="reassigned"),
    pytest.param(
        "float out = na\nif ramp > 0\n    {name} = ramp * 2\n    out := {name}\n",
        id="block"),
])
def test_value_under_a_builtin_name_is_read_back(name, body):
    rows = _rows(RAMP + body.format(name=name), ("out",),
                 f"issue 423: value named {name}")
    _assert_values(oracle.column(rows), OWN, "out")


def test_dayofweek_variable_holds_the_value_of_its_call():
    # ``d`` is what the script assigned, ten more than the weekday, and not
    # the bar's weekday itself. ``direct`` is the same expression under a
    # name no built-in has; a weekday is 1 to 7, so it is 11 to 17 whatever
    # day the bars fall on.
    rows = _rows("direct = dayofweek(time) + 10\n"
                 "dayofweek = dayofweek(time) + 10\n"
                 "d = dayofweek\n",
                 ("direct", "d"), "issue 423: dayofweek variable")
    direct = oracle.column(rows, 0)
    assert all(11 <= value <= 17 for value in direct), direct
    _assert_values(oracle.column(rows, 1), direct, "d")


def test_dayofweek_constant_below_a_dayofweek_variable():
    # The variable holds 3 on every bar and ``dayofweek.tuesday`` is the
    # namespace's constant 3 (Sunday is 1), so the comparison holds on every
    # bar, whatever weekday the bars fall on. The bars of the oracle start on
    # Monday 2024-01-01, weekday 2: comparing the bar's weekday does not hold.
    rows = _rows("dayofweek = 3\n"
                 "flag = dayofweek == dayofweek.tuesday ? 1.0 : 0.0\n",
                 ("flag",), "issue 423: dayofweek constant below the variable")
    _assert_values(oracle.column(rows), [1.0] * oracle.BARS, "flag")


def test_scope_fixture_reads_its_block_local_close():
    # tests/fixtures/lexical_scope/block_scope/accept_outer_restore.pine
    # declares ``float close = 1.0`` in a block and reads it there
    # (``signalValue := close + outerValue``); after the block ``close`` is
    # the bar's again. The value is compared with the same script whose block
    # variable has a name no built-in has: the block's other variable,
    # ``outerValue``, is lowered alike in both, so the comparison rests on
    # the variable named ``close`` alone.
    source = SCOPE_FIXTURE.read_text()
    declaration = "    float close = 1.0\n"
    read = "    signalValue := close + outerValue\n"
    assert source.count(declaration) == 1 and source.count(read) == 1, source
    control = (
        source
        .replace(declaration, declaration.replace("close", "pf_plain_close"))
        .replace(read, read.replace("close", "pf_plain_close"))
    )
    values = {}
    for label, text in (("fixture", source), ("ordinary name", control)):
        rows = oracle.per_bar_rows(
            run_emitted_tu(
                transpile(text, filename="accept_outer_restore.pine"),
                oracle.per_bar_driver(("signalValue",)), opt="-O0",
                label=f"issue 423: scope fixture, {label}"),
            1,
        )
        values[label] = oracle.column(rows)
    _assert_values(values["fixture"], values["ordinary name"], "signalValue")
    # The bar's close is 10 or more on every bar of the oracle, never the
    # block's 1.0: reading it in the block adds at least 9 to the value.
    assert min(oracle.CLOSES) >= 10


def test_string_results_under_the_name_dayofweek_run():
    # The output tests/test_builtin_style_values.py expects of the same
    # script with the second result named ``second``: the name of a variable
    # does not change what the script computes.
    cpp = transpile(STYLE_HEADER + STYLE_RESULTS.format(name="dayofweek"))
    assert run_emitted_tu(cpp, STRING_DRIVER, opt="-O0",
                          label="issue 467: string results named dayofweek") == (
        "6:dshsol\n6:dshsol\n6:dshsol\n")
