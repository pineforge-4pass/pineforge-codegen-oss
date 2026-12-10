"""The emitter refuses, at the construct's location, what it cannot lower.

Its catch-alls used to return a placeholder value (``0``, ``false``, the
profit of a trade) or raise a bare exception for a member or a call that
TradingView does not declare, and for a builtin call that leaves a required
argument out. The support checker refuses most such calls, but it only warns
about what it finds in a switch's non-default arm, and it does not refuse an
unknown member of most builtin namespaces at all: those scripts reached the
emitter and transpiled with a made-up value. Each test below transpiles a
small synthetic v6 script that reaches one family of those catch-alls, with
the analyzer and the support checker in place, and checks the one located
codegen diagnostic the emitter now raises instead.
"""

from __future__ import annotations

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.diagnostic_codes import render_diagnostic
from pineforge_codegen.errors import CompileError, Level, Phase

FILENAME = "refusals.pine"
LIBRARY = "local/Forms/1"


def _script(*body: str) -> str:
    """A v6 strategy whose body starts on line 3."""
    head = ("//@version=6", 'strategy("Emitter refusals")')
    return "\n".join(head + body) + "\n"


def _in_switch_arm(statement: str) -> str:
    """``statement`` as the body of a switch arm, on line 4 from column 21.

    The support checker only warns about what it finds in a switch's
    non-default arm, so a call it refuses elsewhere reaches the emitter."""
    return _script("switch", f"    close > open => {statement}")


def _assert_refused(source: str, code: str, args: dict, line: int, col: int,
                    *, file: str = FILENAME, libraries=None) -> None:
    with pytest.raises(CompileError) as caught:
        transpile(source, filename=FILENAME, libraries=libraries)
    diagnostic, = caught.value.diagnostics
    assert diagnostic.level is Level.ERROR
    assert diagnostic.phase is Phase.CODEGEN
    assert diagnostic.code == code
    assert (diagnostic.message, diagnostic.hint) == render_diagnostic(code, args)
    location = diagnostic.location
    assert (location.file, location.line, location.col) == (file, line, col)


def test_unknown_chart_member_is_refused() -> None:
    """chart.<member> outside the chart variables raised a bare ValueError.

    The read sits inside na(...): a whole statement that only reads the
    chart namespace is a visual omission the emitter drops unvisited."""
    _assert_refused(_script("x = na(chart.nonexistent)"), "PF-E5036",
                    {"name": "chart.nonexistent"}, 3, 8)


def test_unknown_barstate_member_is_refused() -> None:
    """An unknown barstate.* member was lowered to false."""
    _assert_refused(_script("x = barstate.nonexistent"), "PF-E5036",
                    {"name": "barstate.nonexistent"}, 3, 5)


def test_unknown_session_member_is_refused() -> None:
    """An unknown session.* member was lowered to false."""
    _assert_refused(_script("x = session.nonexistent"), "PF-E5036",
                    {"name": "session.nonexistent"}, 3, 5)


def test_unknown_color_member_is_refused() -> None:
    """An unknown color.* constant was lowered to 0."""
    _assert_refused(_script("x = color.nonexistent"), "PF-E5036",
                    {"name": "color.nonexistent"}, 3, 5)


def test_unknown_color_function_is_refused() -> None:
    """An unknown color.* function in a switch arm was lowered to 0."""
    _assert_refused(_in_switch_arm("color.nonexistent()"), "PF-E1053",
                    {"name": "nonexistent"}, 4, 21)


@pytest.mark.parametrize("member", [
    "line.style_nonexistent",
    "box.nonexistent",
    "box.style_dashed",
    "label.style_nonexistent",
    "size.nonexistent",
    "position.nonexistent",
    "table.nonexistent",
])
def test_unknown_drawing_style_or_visual_member_is_refused(member: str) -> None:
    """An unknown member of a drawing or visual namespace was lowered to 0.

    The read sits inside na(...): a whole statement that only reads one of
    these namespaces is a visual omission the emitter drops unvisited."""
    _assert_refused(_script(f"x = na({member})"), "PF-E5036",
                    {"name": member}, 3, 8)


@pytest.mark.parametrize("sub", [
    "oca", "direction", "commission", "closedtrades", "opentrades",
])
def test_unknown_strategy_subnamespace_member_is_refused(sub: str) -> None:
    """strategy.<sub>.<unknown> was lowered to 0."""
    member = f"strategy.{sub}.nonexistent"
    _assert_refused(_script(f"x = {member}"), "PF-E5036",
                    {"name": member}, 3, 5)


@pytest.mark.parametrize("namespace", [
    "backadjustment", "settlement_as_close", "adjustment", "dayofweek",
])
def test_unknown_adjustment_or_weekday_member_is_refused(namespace: str) -> None:
    """An unknown member of these constant namespaces took a default value
    (inherit, none, 0)."""
    member = f"{namespace}.nonexistent"
    _assert_refused(_script(f"x = {member}"), "PF-E5036",
                    {"name": member}, 3, 5)


def test_unknown_map_function_is_refused() -> None:
    """An unknown map.* function in a switch arm was lowered to 0."""
    _assert_refused(_in_switch_arm("map.nonexistent()"), "PF-E1057",
                    {"name": "nonexistent"}, 4, 21)


def test_unknown_array_function_is_refused() -> None:
    """An unknown array.* function in a switch arm was lowered to 0."""
    _assert_refused(_in_switch_arm("array.nonexistent()"), "PF-E1056",
                    {"name": "nonexistent"}, 4, 21)


def test_array_function_without_its_array_is_refused() -> None:
    """array.size() names no array: TradingView requires its id argument,
    and the emitter lowered the call to 0."""
    _assert_refused(_script("array.size()"), "PF-E2025",
                    {"key": "array.size", "name": "id"}, 3, 1)


def test_two_array_function_without_its_arrays_is_refused() -> None:
    """array.covariance() in a switch arm names neither array: the refusal
    names its first parameter, id1, where a one-array function names id."""
    _assert_refused(_in_switch_arm("array.covariance()"), "PF-E2025",
                    {"key": "array.covariance", "name": "id1"}, 4, 21)


def test_unknown_timeframe_function_is_refused() -> None:
    """An unknown timeframe.* function in a switch arm raised a bare
    ValueError."""
    _assert_refused(_in_switch_arm("timeframe.nonexistent()"), "PF-E1052",
                    {"name": "nonexistent"}, 4, 21)


@pytest.mark.parametrize("side", ["closedtrades", "opentrades"])
def test_unknown_trade_accessor_is_refused(side: str) -> None:
    """An unknown trade accessor in a switch arm read the trade's profit."""
    _assert_refused(_in_switch_arm(f"strategy.{side}.nonexistent(0)"),
                    "PF-E1045", {"name": f"{side}.nonexistent"}, 4, 21)


def test_unknown_strategy_risk_function_is_refused() -> None:
    """An unknown strategy.risk.* function in a switch arm, which the risk
    statement lowering does not take, is refused with its sub-namespace in
    the name."""
    _assert_refused(_in_switch_arm("strategy.risk.nonexistent()"),
                    "PF-E1045", {"name": "risk.nonexistent"}, 4, 21)


@pytest.mark.parametrize("name", [
    "exit_price", "exit_time", "exit_bar_index", "exit_comment", "exit_id",
])
def test_open_trade_exit_accessor_is_refused(name: str) -> None:
    """strategy.opentrades has no exit accessors in Pine v6; in a switch
    arm each was lowered to a placeholder (0, na or an empty string)."""
    hint = (f"strategy.opentrades has no '{name}' accessor in Pine v6 "
            "(it only exists on strategy.closedtrades).")
    _assert_refused(_in_switch_arm(f"strategy.opentrades.{name}(0)"),
                    "PF-E1044",
                    {"full": f"strategy.opentrades.{name}", "hint": hint},
                    4, 21)


@pytest.mark.parametrize("call, key, parameter", [
    ("color.new(transp = 50)", "color.new", "color"),
    ("color.rgb(255, 0)", "color.rgb", "blue"),
    ("color.r()", "color.r", "color"),
    ("color.from_gradient(close, 0, 100, color.red)",
     "color.from_gradient", "top_color"),
    ("color()", "color", "x"),
])
def test_color_builder_without_a_required_argument_is_refused(
        call: str, key: str, parameter: str) -> None:
    """A color builder or cast that leaves a required parameter without an
    argument was lowered to 0."""
    _assert_refused(_script(f"c = {call}"), "PF-E2025",
                    {"key": key, "name": parameter}, 3, 5)


def test_malformed_color_literal_of_an_older_library_is_refused() -> None:
    """A v5 library's color literal with five hex digits was lowered to 0.

    The lexer refuses such a literal only in a v6 source, so an imported
    v5 library function is the path that reaches the emitter. The location
    is the literal in the library text."""
    library = ("//@version=5\nlibrary(\"Older forms\")\n"
               "export value(float x) =>\n"
               "    x > 0 ? #12345 : color.red\n")
    caller = _script(f"import {LIBRARY} as forms", "y = forms.value(close)")
    _assert_refused(caller, "PF-E0043", {"value": "#12345"}, 4, 13,
                    file=LIBRARY, libraries={LIBRARY: library})
