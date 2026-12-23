"""Only a proven change of kind conflicts with a written scalar type."""

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.diagnostic_codes import render_diagnostic
from pineforge_codegen.errors import CompileError, Phase


HEADER = '//@version=6\nstrategy("Declared values")\n'


def _refusal(body, line=3, col=1):
    with pytest.raises(CompileError) as caught:
        transpile(HEADER + body + "\n")
    diagnostic = caught.value.diagnostics[0]
    assert diagnostic.phase is Phase.ANALYZER
    assert diagnostic.code == "PF-E2107"
    assert (diagnostic.location.line, diagnostic.location.col) == (line, col)
    assert render_diagnostic(diagnostic.code, diagnostic.args) == (
        diagnostic.message, diagnostic.hint,
    )
    return diagnostic.message


@pytest.mark.parametrize("use", ["", "\nfloat total = x + close"], ids=["alone", "sum"])
def test_text_cannot_initialize_a_float(use):
    # TradingView refuses this declaration (CE10173), even without a later read.
    # Two header lines put the start of the declaration at 3:1.
    message = _refusal('float x = "1"' + use)
    assert 'Cannot assign a value of the "literal string" type to the "x" variable.' in message
    assert 'The variable is declared with the "float" type.' in message
    assert 'str.tonumber("1")' in message


# The same declaration rule applies in local scopes and on later writes.
# Point to the first token of the statement, including any qualifier.
@pytest.mark.parametrize("body,line,col", [
    pytest.param('f() =>\n    float x = "1"\n    x\nplot(f())', 4, 5, id="function"),
    pytest.param('if close > open\n    float x = "1"', 4, 5, id="block"),
    pytest.param('var float x = "1"', 3, 1, id="var"),
    pytest.param('varip float x = "1"', 3, 1, id="varip"),
    pytest.param('const float x = "1"', 3, 1, id="const"),
    pytest.param('float x = 0.0\nx := "1"', 4, 1, id="reassign"),
    pytest.param('f() =>\n    float x = na\n    if true\n        x := "1"\n    x\nplot(f())',
                 6, 9, id="nested-write"),
])
def test_declared_type_follows_the_binding(body, line, col):
    assert '"float"' in _refusal(body, line, col)


# Pine v6 manual, Type system / Type casting: only int widens to float.
# The v6 migration guide removes implicit conversion from numbers to bool.
@pytest.mark.parametrize("declared,expression,actual,example", [
    ("string", "1", "int", "str.tostring(x)"),
    ("string", "true", "bool", "str.tostring(x)"),
    ("string", "#336699", "color", "str.tostring(x)"),
    ("string", "color.red", "color", "str.tostring(x)"),
    ("int", '"1"', "string", 'str.tonumber("1")'),
    ("bool", '"true"', "string", "=="),
    ("color", '"red"', "string", "color.red"),
    ("bool", "close", "float", "x != 0"),
    ("float", "close > open", "bool", "?"),
])
def test_incompatible_scalar_kinds(declared, expression, actual, example):
    message = _refusal(f"{declared} x = {expression}")
    assert f'{actual}" type' in message
    assert f'declared with the "{declared}" type' in message
    assert example in message


# TradingView takes no float for a declared bool, whatever gives the float: not
# at the declaration (CE10173), and neither a variable nor a field takes one
# later (CE10083). Recorded on 23 December 2026.
@pytest.mark.parametrize("body,line", [
    pytest.param("bool b = ta.sma(close, 2)", 3, id="declaration"),
    pytest.param("bool b = false\nb := ta.sma(close, 2)", 4, id="variable"),
    pytest.param("type Row\n    bool up\nrow = Row.new(true)\nrow.up := close", 6, id="field"),
])
def test_a_declared_bool_takes_no_float(body, line):
    message = _refusal(body, line)
    assert '"float" type' in message
    assert "Use a value such as x != 0." in message


# Nor does a bool parameter take a number, or a bool field in the constructor
# (CE10123). Recorded on 23 December 2026 with a float and with 1.
@pytest.mark.parametrize("value,kind", [("price", "float"), ("1", "int")])
@pytest.mark.parametrize("script,called", [
    pytest.param("takes(bool up) => up\nx = takes(VALUE)", "takes", id="function"),
    pytest.param("takes(bool up) => up\nx = takes(up = VALUE)", "takes", id="by-name"),
    pytest.param("method takes(float self, bool up) => up\nx = price.takes(VALUE)", "takes",
                 id="method"),
    pytest.param("type Row\n    bool up\nx = Row.new(VALUE)", "Row.new", id="constructor"),
    pytest.param("type Row\n    bool up\nx = Row.new(up = VALUE)", "Row.new",
                 id="constructor-by-name"),
    # A field of an enum in front of it does not shift its place.
    pytest.param("enum Side\n    buy\ntype Row\n    Side side\n    bool up\n"
                 "x = Row.new(Side.buy, VALUE)", "Row.new", id="behind-an-enum"),
])
def test_a_number_is_no_bool_argument(script, called, value, kind):
    lines = (HEADER + "float price = close\n" + script.replace("VALUE", value)).split("\n")
    with pytest.raises(CompileError) as caught:
        transpile("\n".join(lines) + "\n")
    (diagnostic,) = caught.value.diagnostics
    assert (diagnostic.code, diagnostic.message) == (
        "PF-E2095",
        f"Cannot call '{called}' with an argument of type {kind} for bool parameter 'up'.",
    )
    # The value stands last on the last line.
    assert (diagnostic.location.line, diagnostic.location.col) == (
        len(lines), lines[-1].rindex(value) + 1)


# What TradingView says to these is not recorded, so they are taken as before.
@pytest.mark.parametrize("body", [
    pytest.param("takes(bool up = 1) => up\nx = takes()", id="default-of-a-parameter"),
    pytest.param("type Row\n    bool up = 1\nx = Row.new()", id="default-of-a-field"),
    pytest.param("type Row\n    bool up\nrow = Row.new(true)\nrow.up := 1", id="int-to-a-field"),
    pytest.param("x = if close > open\n    true\nelse\n    1", id="bool-and-int-in-an-if"),
    pytest.param("x = false\nx := if close > open\n    true\nelse\n    close",
                 id="bool-and-float-in-a-later-if"),
])
def test_a_number_for_a_bool_that_is_not_recorded_is_taken(body):
    transpile(HEADER + body + "\n")


# Pine v6 manual, Conditional structures: each block returns its final value.
@pytest.mark.parametrize("body,line", [
    pytest.param('float x = if close > open\n    n = 1\n    "up"\nelse\n    "down"',
                 3, id="if"),
    pytest.param('float labelText = 0.0\nfloat x = if close > open\n'
                 '    string labelText = "up"\n    labelText\nelse\n    "down"',
                 4, id="local-result"),
    pytest.param('color x = na\nx := switch\n    close > open => 1\n    => 2.5',
                 4, id="switch-write"),
])
def test_selection_uses_each_arms_last_value(body, line):
    _refusal(body, line)


# Keep Pine's numeric promotion, typed na and explicit conversions. A call
# whose result the scalar proof cannot establish is not a type mismatch.
@pytest.mark.parametrize("body", [
    pytest.param("float x = 1", id="widen"),
    pytest.param("int x = na", id="typed-na"),
    pytest.param("float x = nz(na)", id="nz"),
    pytest.param("string s = str.tostring(1)", id="format"),
    pytest.param("bool b = close > open", id="comparison"),
    pytest.param("color c = #336699\nc := color.red", id="color"),
    # Two ints give an int there. A price in it makes a float, which an int
    # does not take (tests/test_float_written_to_an_int.py).
    pytest.param("int x = 1\nx := x / 2", id="quotient"),
    pytest.param("f() => close\nfloat x = f()", id="function"),
    # A value named math can have a method. Its name does not prove a number.
    pytest.param("method positive(float self) => self > 0\n"
                 "float math = close\nbool b = math.positive()", id="method"),
    pytest.param('float x = request.security(syminfo.tickerid, "D", close)', id="request"),
    pytest.param('f() => "text"\nstring x = if close > open\n    "up"\nelse\n    f()',
                 id="unknown-arm"),
    pytest.param('string x = if close > open\n    t = "up"\n    t\nelse\n    t = 1\n    na',
                 id="one-name-in-two-arms"),
    pytest.param('float x = 0\nif close > open\n    string x = "up"\n    x := "down"\nx := 1',
                 id="shadow"),
])
def test_compatible_or_unproven_values_still_transpile(body):
    transpile(HEADER + body + "\n")
