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
