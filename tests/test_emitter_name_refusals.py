"""A refused read or call underlines the name, including its qualifiers."""

import ast
from collections import Counter
from pathlib import Path

import pytest

from pineforge_codegen.errors import CompileError, Level, Phase, SourceLocation
from pineforge_codegen.lexer import Lexer
from pineforge_codegen.parser import Parser
from tests.test_codegen_fallthrough_guards import _codegen


def _assert_refusal(name, suffix, code, message):
    # Keep the parser's token positions, but bypass analysis of the bad read.
    source = f'//@version=6\nstrategy("T")\nx = {name}{suffix}\n'
    program = Parser(Lexer(source).tokenize(), source=source, filename="read.pine").parse()
    emitter = _codegen()
    with pytest.raises(CompileError) as caught:
        emitter._visit_expr(program.body[-1].value)
    diagnostic, = caught.value.diagnostics
    assert diagnostic.level is Level.ERROR
    assert diagnostic.phase is Phase.CODEGEN
    assert diagnostic.code == code
    assert diagnostic.message == message
    assert diagnostic.location == SourceLocation("read.pine", 3, 5, 5 + len(name))


@pytest.mark.parametrize("name", [
    "barstate.isfoo", "session.isfoo", "adjustment.foo", "backadjustment.foo",
    "settlement_as_close.foo", "order.foo", "display.foo", "barmerge.foo",
    "color.foo", "size.foo", "position.foo",
    "line.foo", "box.foo", "label.foo", "table.foo", "polyline.foo", "chart.foo",
    "strategy.oca.foo", "strategy.direction.foo", "strategy.commission.foo",
])
def test_undeclared_member_names_the_whole_identifier(name):
    _assert_refusal(name, "", "PF-E5105", f'Undeclared identifier "{name}"')


@pytest.mark.parametrize("name", [
    "dayofweek.foo", "strategy.opentrades.foo", "strategy.closedtrades.foo",
])
def test_unknown_field_names_only_the_field(name):
    _assert_refusal(name, "", "PF-E5106", "Object has no field foo")


@pytest.mark.parametrize("name, arguments, parameter", [
    ("strategy.closedtrades.profit", "()", "trade_num"),
    ("array.covariance", "(id2 = other)", "id1"),
    ("array.covariance", "(id1 = other)", "id2"),
    ("line.delete", "()", "id"),
    ("line.get_price", "(ln)", "x"),
    ("chart.point.copy", "()", "id"),
    ("str.tostring", "()", "value"),
    ("str.format", "()", "formatString"),
    ("str.format_time", "()", "time"),
    ("str.upper", "()", "source"),
    ("str.contains", '("abc")', "str"),
    ("str.substring", '("abc")', "begin_pos"),
    ("str.replace", '("abc", "b")', "replacement"),
    ("str.replace", '(source = "abc", replacement = "b")', "target"),
    ("str.repeat", '("x")', "repeat"),
])
def test_missing_argument_names_the_parameter_and_function(name, arguments, parameter):
    _assert_refusal(name, arguments, "PF-E5107",
                    f'No value assigned to the "{parameter}" parameter in {name}()')


@pytest.mark.parametrize("name", [
    "timeframe.foo", "request.foo", "chart.foo", "display.foo", "size.foo",
    "position.foo", "polyline.foo",
    # Built-in values: none of them is a function.
    "math.pi", "math.e", "math.phi", "math.rphi", "syminfo.mintick",
])
def test_unknown_function_names_the_callee(name):
    _assert_refusal(name, "()", "PF-E5108",
                    f"Could not find function or function reference '{name}'")


def test_visitor_literal_returns_and_value_errors():
    """Count direct returns by their guard so a second identical return fails."""
    codegen = Path(__file__).resolve().parents[1] / "pineforge_codegen" / "codegen"
    found = Counter()
    for filename in ("visit_expr.py", "visit_call.py"):
        tree = ast.parse((codegen / filename).read_text(encoding="utf-8"))
        for parent in ast.walk(tree):
            for node in ast.iter_child_nodes(parent):
                if isinstance(node, ast.Raise):
                    exc = node.exc.func if isinstance(node.exc, ast.Call) else node.exc
                    assert not (isinstance(exc, ast.Name) and exc.id == "ValueError"), (
                        filename, node.lineno)
                if (isinstance(node, ast.Return) and isinstance(node.value, ast.Constant)
                        and node.value.value in {"false", "0", "na<double>()"}):
                    guard = ast.unparse(parent.test) if isinstance(parent, ast.If) else ""
                    found[filename, guard, node.value.value] += 1

    expr, call = "visit_expr.py", "visit_call.py"
    assert found == Counter([
        (expr, "isinstance(node, NaLiteral)", "na<double>()"),  # Literal missing value.
        (expr, "name == 'na'", "na<double>()"),  # Same value read by name.
        (expr, "node.member == 'short'", "false"),  # Short is the false direction.
        (expr, "node.member in ('is_heikinashi', 'is_kagi', 'is_linebreak', "
               "'is_pnf', 'is_range', 'is_renko')", "false"),  # Standard bars only.
        (expr, "node.member in ('fg_color', 'bg_color', 'left_visible_bar_time', "
               "'right_visible_bar_time')", "0"),  # No theme or viewport in batch.
        (expr, "node.member == 'isticks'", "false"),  # No tick charts in batch.
        (expr, "node.member == 'isrealtime'", "false"),  # Historical bars.
        (expr, "node.member == 'none'", "0"),  # No order group action.
        (expr, "node.member == 'percent'", "0"),  # Percentage commission.
        (expr, "sub == 'closedtrades' and node.member == 'first_index'", "0"),  # No trimming.
        (expr, "ns == 'table' and node.member == 'all'", "0"),  # Table snapshots remain open.
        (call, "arg is None", "0"),  # Default time offset.
        (call, "namespace in SKIP_NAMESPACES or namespace in SKIP_VAR_TYPES", "0"),  # Visual handles.
        (call, "func_name in SKIP_FUNC_NAMES and namespace is None", "0"),  # Inert plot handle.
        (call, "func_name == 'max_bars_back' and namespace is None", "0"),  # Directive already applied.
        (call, "func_name in NO_DATA_REQUEST_FUNCS or func_name in "
               "('economic', 'quandl', 'seed')", "na<double>()"),  # No data for this feed.
        (call, "not effects", "0"),  # Unread gradient with no effects.
        (call, "func_name == 'new'", "0"),  # Older library with no transparency argument.
    ])
