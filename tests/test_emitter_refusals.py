"""Located emitter refusals and their source order in synthetic v6 scripts."""

from __future__ import annotations

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.diagnostic_codes import UNCATALOGUED, render_diagnostic
from pineforge_codegen.errors import CompileError, Level, Phase
from pineforge_codegen.support_checker import BUILTIN_NAMESPACE_MEMBERS

FILENAME = "refusals.pine"
# Every group of built-in names, and the two inside another group that hold
# functions.
GROUPS = sorted({*BUILTIN_NAMESPACE_MEMBERS, "chart.point", "strategy.risk"})


def _script(*body: str) -> str:
    """A v6 strategy whose body starts on line 3."""
    head = ("//@version=6", 'strategy("Emitter refusals")')
    return "\n".join(head + body) + "\n"


def _in_switch_arm(statement: str) -> str:
    """``statement`` as the body of a switch arm, on line 4 from column 21."""
    return _script("switch", f"    close > open => {statement}")


def _assert_refused(source: str, code: str, args: dict, line: int, col: int,
                    *, check_support: bool = True) -> None:
    """The emitter's own refusal. A call the support checker refuses first
    reaches the emitter only with ``check_support=False``."""
    with pytest.raises(CompileError) as caught:
        transpile(source, filename=FILENAME, check_support=check_support)
    diagnostic, = caught.value.diagnostics
    assert diagnostic.level is Level.ERROR
    assert diagnostic.phase is Phase.CODEGEN
    assert diagnostic.code == code
    assert (diagnostic.message, diagnostic.hint) == render_diagnostic(code, args)
    location = diagnostic.location
    assert (location.file, location.line, location.col) == (FILENAME, line, col)


def _assert_name_refused(name: str, *body: str, check_support: bool = True) -> None:
    """The first error, whichever pass reports it, has a code of its own and
    points at ``name`` in the last line of ``body``."""
    with pytest.raises(CompileError) as caught:
        transpile(_script(*body), filename=FILENAME, check_support=check_support)
    refusal = next(d for d in caught.value.diagnostics if d.level is Level.ERROR)
    assert refusal.code not in UNCATALOGUED.values(), refusal
    first = body[-1].index(name) + 1
    assert refusal.location.line == 2 + len(body), refusal
    assert first <= refusal.location.col <= first + len(name), refusal


@pytest.mark.parametrize("check_support", [True, False], ids=["checked", "emitter"])
@pytest.mark.parametrize("use", ["x = {}", "x = {}(close)", "{}(close)"],
                         ids=["read", "called", "statement"])
@pytest.mark.parametrize("group", GROUPS)
def test_a_name_that_its_group_does_not_have_is_refused(
        group: str, use: str, check_support: bool) -> None:
    """One rule for all groups, also for those whose calls only draw. A read
    became a text of the name, and a call of a drawing group was left out."""
    name = f"{group}.no_such_name"
    _assert_name_refused(name, use.format(name), check_support=check_support)


# ``dayofweek`` is a variable, too, and ``color`` still reads as black.
@pytest.mark.parametrize("group", [name for name in GROUPS if name not in ("color", "dayofweek")])
def test_the_name_of_a_group_is_no_value(group: str) -> None:
    """One rule for all groups. The name went into the program as it stands,
    where C++ does not know it."""
    _assert_name_refused(group, f"x = {group}")


@pytest.mark.parametrize("name, body", [
    ("strategy", ["x = strategy"]),
    ("Point", ["type Point", "    float level", "x = Point"]),
    ("Kind", ["enum Kind", "    first", "x = Kind"]),
    ("twice", ["twice(float v) => v * 2", "y = twice(close)", "x = twice"]),
    ("ta", ["x = close + ta"]),
], ids=["group", "type", "enum", "function", "operand"])
def test_a_name_without_a_value_is_refused(name: str, body: list[str]) -> None:
    """What the name stands for has no value, whatever it is."""
    _assert_refused(_script(*body), "PF-E2152", {"name": name},
                    2 + len(body), body[-1].index(name) + 1)


@pytest.mark.parametrize("made, method", [
    # The call on a table was left out, a line answered with 0, and a point
    # stopped the converter without a message.
    ("table.new(position.top_right, 1, 1)", "no_such_name"),
    ("line.new(0, 1.0, 2, 3.0)", "get_left"),
    ("chart.point.now(close)", "get_left"),
], ids=["table", "line", "chart.point"])
def test_a_method_that_a_drawing_does_not_have_is_refused(made: str, method: str) -> None:
    name = f"mark.{method}"
    _assert_name_refused(name, f"mark = {made}", f"{name}()")


@pytest.mark.parametrize("name, call", [
    # It placed the order of strategy.entry.
    ("strategy.oca.entry", 'strategy.oca.entry("L", strategy.long)'),
    ("strategy.risk.entry", 'strategy.risk.entry("L", strategy.long)'),
    ("math.none.abs", "x = math.none.abs(close)"),
])
def test_a_function_is_not_found_behind_another_name(name: str, call: str) -> None:
    """The name in the middle counts: only the group itself has the function."""
    _assert_refused(_script(call), "PF-E5108", {"name": name}, 3, call.index(name) + 1)


@pytest.mark.parametrize("line", [
    "x = Kind.missing", "x = input.enum(Kind.missing)", "var x = input.enum(Kind.missing)",
    "x = input.enum(Kind.missing) == Kind.first",
], ids=["read", "input", "held-input", "input-in-an-expression"])
def test_a_member_that_an_enum_does_not_have_is_refused(line: str) -> None:
    """The input stopped the converter with a bare ValueError, or got a text."""
    _assert_refused(_script("enum Kind", "    first", line), "PF-E5105",
                    {"name": "Kind.missing"}, 5, line.index("Kind.missing") + 1)


def test_a_ticker_without_its_symbol_is_refused() -> None:
    """It gave an empty symbol, which a request reads as the chart's own."""
    _assert_refused(_script("x = ticker.inherit()"), "PF-E5107",
                    {"key": "ticker.inherit", "name": "from_tickerid"}, 3, 5)


def test_unknown_chart_member_is_refused() -> None:
    """chart.<member> outside the chart variables raised a bare ValueError."""
    _assert_refused(_script("x = na(chart.nonexistent)"), "PF-E5105",
                    {"name": "chart.nonexistent"}, 3, 8)


@pytest.mark.parametrize("arguments", [
    'timeframe.unlisted, "Frame"',
    '"D", "Frame", options=["D", timeframe.unlisted]',
], ids=["default", "option"])
def test_string_input_reports_the_member_refusal(arguments: str) -> None:
    declaration = f"choice = input.string({arguments})"
    _assert_refused(_script(declaration), "PF-E5036", {"name": "timeframe.unlisted"},
                    3, declaration.index("timeframe.") + 1)


@pytest.mark.parametrize("read, code, name, col", [
    ("barstate.unlisted", "PF-E5105", "barstate.unlisted", 13),
    ("session.unlisted", "PF-E5105", "session.unlisted", 13),
    ("backadjustment.unlisted", "PF-E5105", "backadjustment.unlisted", 13),
    ("settlement_as_close.unlisted", "PF-E5105", "settlement_as_close.unlisted", 13),
    ("adjustment.unlisted", "PF-E5105", "adjustment.unlisted", 13),
    ("dayofweek.unlisted", "PF-E5106", "unlisted", 13),
    ("na(line.unlisted)", "PF-E5105", "line.unlisted", 16),
    ("na(box.unlisted)", "PF-E5105", "box.unlisted", 16),
    ("na(label.unlisted)", "PF-E5105", "label.unlisted", 16),
    ("na(table.unlisted)", "PF-E5105", "table.unlisted", 16),
    ("strategy.oca.unlisted", "PF-E5105", "strategy.oca.unlisted", 13),
    ("strategy.direction.unlisted", "PF-E5105", "strategy.direction.unlisted", 13),
    ("strategy.commission.unlisted", "PF-E5105", "strategy.commission.unlisted", 13),
    ("strategy.closedtrades.unlisted", "PF-E5106", "unlisted", 13),
    ("strategy.opentrades.unlisted", "PF-E5106", "unlisted", 13),
])
def test_unlisted_read_is_refused_before_a_later_chart_error(
        read: str, code: str, name: str, col: int) -> None:
    _assert_refused(_script(f"firstRead = {read}", "x = na(chart.nonexistent)"),
                    code, {"name": name}, 3, col)


def test_table_collection_does_not_mask_a_later_chart_error() -> None:
    _assert_refused(_script("firstRead = table.all", "x = na(chart.nonexistent)"),
                    "PF-E5105", {"name": "chart.nonexistent"}, 4, 8)


@pytest.mark.parametrize("argument", ["box.style_dashed", "style=box.style_dashed"])
def test_unknown_style_is_refused_at_the_string_argument(argument: str) -> None:
    call = f"held = echoStyle({argument})"
    _assert_refused(_script("echoStyle(string style) => style", call),
                    "PF-E5105", {"name": "box.style_dashed"}, 4, call.index("box.") + 1)


def test_the_declaration_statement_has_no_value() -> None:
    """strategy() declares the script and is no function a value can come from.
    Its use as one was written as a comment, which C++ does not compile."""
    _assert_refused(_script('x = strategy("again")'), "PF-E5034",
                    {"func_name": "strategy"}, 3, 13)


@pytest.mark.parametrize("value", ["close", "array.from(1, 2)"])
def test_names_declared_from_no_tuple_are_refused(value: str) -> None:
    """The declaration was written as a comment, and both names stayed 0."""
    # expectation corrected: PF-E5083 -> PF-E2151, because that row says of itself
    # that it is for a defect of the converter, and here the script is wrong.
    _assert_refused(_script(f"[a, b] = {value}"), "PF-E2151",
                    {"names": 2, "values": 1}, 3, 1)


@pytest.mark.parametrize("line, names, values", [
    ("[a, b] = ta.sma(close, 14)", 2, 1),
    ("[a, b] = one(close)", 2, 1),
    ("[a, b] = close.twice()", 2, 1),
    ('[a, b] = request.security(syminfo.tickerid, "60", close)', 2, 1),
    ('[a, b] = request.security_lower_tf(syminfo.tickerid, "1", close)', 2, 1),
    ("[a, b, c] = pair(close)", 3, 2),
    ("[a, b, c, d] = ta.macd(close, 12, 26, 9)", 4, 3),
    ("[a] = pair(close)", 1, 2),
    ("a = pair(close)", 1, 2),
    ("var a = pair(close)", 1, 2),
    ("a = ta.macd(close, 12, 26, 9)", 1, 3),
    ('a = request.security(syminfo.tickerid, "60", [open, close])', 1, 2),
    ("held := pair(close)", 1, 2),
], ids=["indicator", "function", "method", "request", "finer-request", "third-name", "fourth-name",
        "one-name-in-brackets", "one-name", "held-name", "one-name-for-an-indicator",
        "one-name-for-a-request", "new-value"])
def test_a_call_needs_one_name_for_each_value(line: str, names: int, values: int) -> None:
    """Such a script became C++ that does not compile, or left a name empty."""
    _assert_refused(_script("one(float v) => v * 2", "method twice(float v) => v * 2",
                            "pair(float v) => [v, v * 2]", "held = 0.0", line),
                    "PF-E2151", {"names": names, "values": values}, 7, 1)


def test_unknown_color_function_is_refused() -> None:
    """An unknown color.* function in a switch arm was lowered to 0."""
    _assert_refused(_in_switch_arm("color.nonexistent()"), "PF-E1053",
                    {"name": "nonexistent"}, 4, 21, check_support=False)


def test_unknown_map_function_is_refused() -> None:
    """An unknown map.* function in a switch arm was lowered to 0."""
    _assert_refused(_in_switch_arm("map.nonexistent()"), "PF-E1057",
                    {"name": "nonexistent"}, 4, 21, check_support=False)


def test_unknown_array_function_is_refused() -> None:
    """An unknown array.* function in a switch arm was lowered to 0."""
    _assert_refused(_in_switch_arm("array.nonexistent()"), "PF-E1056",
                    {"name": "nonexistent"}, 4, 21, check_support=False)


@pytest.mark.parametrize("name", ["nonexistent"])
def test_matrix_function_without_a_lowering_is_refused(name: str) -> None:
    """A matrix function with no lowering is refused in a switch arm too: the
    arm never takes 0.0 in its place."""
    source = _script("m = matrix.new<float>(2, 2, 1.0)", "x = switch",
                     f"    close > open => matrix.{name}(m)", "    => 0.0", "plot(x)")
    _assert_refused(source, "PF-E1063", {"name": name}, 5, 21, check_support=False)


@pytest.mark.parametrize("element, value", [("bool", "true"), ("string", '"a"')])
@pytest.mark.parametrize("call", ["matrix.median(m)", "m.median()"])
def test_median_of_a_matrix_without_numbers_is_refused(
        element: str, value: str, call: str) -> None:
    """Only a matrix of int or float has a median."""
    source = _script(f"m = matrix.new<{element}>(1, 1, {value})", f"x = {call}")
    _assert_refused(source, "PF-E1063", {"name": "median"}, 4, 5)


def test_array_function_without_its_array_is_refused() -> None:
    """The emitter names the missing id argument at the array.size() call."""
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
    _assert_refused(_in_switch_arm("timeframe.nonexistent()"), "PF-E5108",
                    {"name": "timeframe.nonexistent"}, 4, 21, check_support=False)


def test_unknown_ticker_function_is_refused() -> None:
    """An unknown ticker.* function was lowered to an empty symbol, which a
    request reads as the chart's own."""
    _assert_refused(_script("x = ticker.nonexistent(syminfo.tickerid)"), "PF-E5108",
                    {"name": "ticker.nonexistent"}, 3, 5)


@pytest.mark.parametrize("side", ["closedtrades", "opentrades"])
def test_unknown_trade_accessor_is_refused(side: str) -> None:
    """An unknown trade accessor in a switch arm read the trade's profit."""
    _assert_refused(_in_switch_arm(f"strategy.{side}.nonexistent(0)"),
                    "PF-E1045", {"name": f"{side}.nonexistent"}, 4, 21, check_support=False)


@pytest.mark.parametrize("accessor, suffix", [
    ("strategy.closedtrades.profit", ""),
    ("strategy.opentrades.entry_price", ""),
    ("strategy.closedtrades.entry_id", ' == "entry"'),
])
def test_trade_accessor_requires_its_trade_number(accessor: str, suffix: str) -> None:
    """A getter and a direct text comparison both need a trade number."""
    _assert_refused(_script(f"x = {accessor}(){suffix}"), "PF-E5107",
                    {"key": accessor, "name": "trade_num"}, 3, 5, check_support=False)


def test_unknown_strategy_risk_function_is_refused() -> None:
    """An unknown strategy.risk.* function in a switch arm, which the risk
    statement lowering does not take, is refused with its sub-namespace in
    the name."""
    _assert_refused(_in_switch_arm("strategy.risk.nonexistent()"),
                    "PF-E1045", {"name": "risk.nonexistent"}, 4, 21)


def test_a_call_of_the_risk_namespace_itself_is_refused() -> None:
    """strategy.risk holds functions and is no function itself."""
    _assert_refused(_in_switch_arm("strategy.risk(5)"),
                    "PF-E1045", {"name": "risk"}, 4, 21, check_support=False)


def test_a_constant_called_in_a_requested_expression_is_refused() -> None:
    """The expression of a request has a lowering of its own for math calls. It
    refuses the call of a constant as the chart's lowering does."""
    call = 'x = request.security(syminfo.tickerid, "60", close * math.pi())'
    # The support check now catches the call before the request is lowered.
    _assert_refused(_script(call), "PF-E5108", {"name": "math.pi"},
                    3, call.index("math.") + 1, check_support=False)


def test_an_unknown_function_in_a_requested_expression_is_refused() -> None:
    """A request's own lowering of math calls knows the names Pine has, too."""
    call = 'x = request.security(syminfo.tickerid, "60", math.nonexistent(close))'
    _assert_refused(_script(call), "PF-E5108", {"name": "math.nonexistent"},
                    3, call.index("math.") + 1, check_support=False)


def test_an_unknown_name_in_a_requested_expression_is_refused() -> None:
    """A request's lowering leaves the names it does not know to the chart's."""
    _assert_name_refused(
        "str.no_such_name",
        'x = request.security(syminfo.tickerid, "60", str.no_such_name)')


@pytest.mark.parametrize("name", [
    "exit_price", "exit_time", "exit_bar_index", "exit_comment", "exit_id",
])
def test_open_trade_exit_accessor_is_refused(name: str) -> None:
    """The emitter's diagnostic names the accessor and points to closedtrades."""
    hint = (f"strategy.opentrades has no '{name}' accessor in Pine v6 "
            "(it only exists on strategy.closedtrades).")
    _assert_refused(_in_switch_arm(f"strategy.opentrades.{name}(0)"),
                    "PF-E1044",
                    {"full": f"strategy.opentrades.{name}", "hint": hint},
                    4, 21, check_support=False)


@pytest.mark.parametrize("call, key, parameter", [
    ("color.new(transp = 50)", "color.new", "color"),
    ("color.rgb(255, 0)", "color.rgb", "blue"),
    ("color.r()", "color.r", "color"),
    ("color.from_gradient(close, 0, 100, color.red)",
     "color.from_gradient", "top_color"),
    ("color()", "color", "x"),
    ("color.new(color.red)", "color.new", "transp"),
])
def test_color_builder_without_a_required_argument_is_refused(
        call: str, key: str, parameter: str) -> None:
    """A color builder or cast that leaves a required parameter without an
    argument was lowered to 0."""
    # expectation corrected: PF-E2025 with the support check -> without it, because that check
    # refuses a color function without a needed argument first, with PF-E1088.
    _assert_refused(_script(f"c = {call}"), "PF-E2025",
                    {"key": key, "name": parameter}, 3, 5, check_support=False)
