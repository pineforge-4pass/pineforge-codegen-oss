"""Located refusals for source forms TradingView rejects."""

from __future__ import annotations

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.errors import CompileError, Level, Phase
from tests import _series_sma_oracle as oracle
from tests._compile import compile_cpp
from tests.test_variables_named_like_namespaces import rows


HEADER = '//@version=6\nstrategy("syntax checks")\n'


def _assert_refusal(
    source: str,
    code: str,
    message: str,
    arguments: dict,
    phase: Phase,
    line: int,
    column: int,
) -> None:
    with pytest.raises(CompileError) as caught:
        transpile(source, filename="syntax_checks.pine")
    assert len(caught.value.diagnostics) == 1
    diagnostic = caught.value.diagnostics[0]
    assert diagnostic.level is Level.ERROR
    assert diagnostic.phase is phase
    assert diagnostic.code == code
    assert diagnostic.message == message
    assert diagnostic.args == arguments
    assert diagnostic.location.file == "syntax_checks.pine"
    assert (diagnostic.location.line, diagnostic.location.col) == (line, column)


REFUSALS = [
    pytest.param(
        HEADER + "value = #abc\n",
        "PF-E0043",
        "Syntax error at input '#abc'",
        {"value": "#abc"},
        Phase.LEXER,
        3,
        9,  # The short color begins after "value = ".
        id="short-color",
    ),
    pytest.param(
        HEADER + "value = ٢.0\n",
        "PF-E0044",
        "no viable alternative at character '٢'",
        # The lexer interpolates ch, the non-ASCII digit.
        {"ch": "٢"},
        Phase.LEXER,
        3,
        9,  # The non-ASCII digit begins after "value = ".
        id="unicode-digit",
    ),
    pytest.param(
        HEADER + "float π = close - open\n",
        "PF-E0044",
        "no viable alternative at character 'π'",
        # The lexer interpolates ch, the non-ASCII identifier character.
        {"ch": "π"},
        Phase.LEXER,
        3,
        7,  # The non-ASCII identifier begins after "float ".
        id="unicode-identifier",
    ),
    pytest.param(
        (
            HEADER
            + "float gate = 2.0\n"
            + "while gate\n"
            + "    gate -= 1.0\n"
        ),
        "PF-E2062",
        'The condition of the "while" statement must evaluate to a "bool" value.',
        # The complete condition message is literal text.
        {},
        Phase.ANALYZER,
        4,
        7,  # gate is the condition after "while ".
        id="numeric-while-condition",
    ),
    pytest.param(
        (
            HEADER
            + "int remaining = 2\n"
            + "while remaining\n"
            + "    remaining -= 1\n"
        ),
        "PF-E2062",
        'The condition of the "while" statement must evaluate to a "bool" value.',
        # The complete condition message is literal text.
        {},
        Phase.ANALYZER,
        4,
        7,  # remaining stays int after reassignment and starts after "while ".
        id="reassigned-integer-while-condition",
    ),
    pytest.param(
        (
            HEADER
            + "value = switch true\n"
            + "    => 1.0\n"
            + "    false => 2.0\n"
        ),
        "PF-E0045",
        "Mismatched input '=>' expecting set 'a case expression'.",
        # Both the arrow and the expected case text are literal.
        {},
        Phase.PARSER,
        4,
        5,  # The default arrow is the first arm after four spaces.
        id="default-arm-first",
    ),
    pytest.param(
        (
            HEADER
            + "value = switch true\n"
            + '    true => "one"\n'
            + "    => close - open\n"
        ),
        "PF-E2063",
        'Return type of one of the "if" or "switch" blocks is not compatible '
        "with return type of other block(s) (string, float).",
        # The first arm is string; the later incompatible arm is float.
        {"first_type": "string", "certain_type": "float"},
        Phase.ANALYZER,
        5,
        8,  # close is the second arm's proven numeric return expression.
        id="mixed-switch-return-types",
    ),
    pytest.param(
        # TradingView refuses an if with true in one block and a price in the
        # other as a variable's first value (CE10235), recorded on
        # 23 December 2026.
        (
            HEADER
            + "value = if close > open\n"
            + "    true\n"
            + "else\n"
            + "    close - open\n"
        ),
        "PF-E2063",
        'Return type of one of the "if" or "switch" blocks is not compatible '
        "with return type of other block(s) (bool, float).",
        {"first_type": "bool", "certain_type": "float"},
        Phase.ANALYZER,
        6,
        5,  # close starts the value of the second block after four spaces.
        id="mixed-if-return-types",
    ),
    pytest.param(
        # The blocks behind an else if count as well.
        (
            HEADER
            + "float price = close - open\n"
            + "value = if price > 1\n"
            + "    price\n"
            + "else if price > 0\n"
            + "    price * 2\n"
            + "else\n"
            + "    false\n"
        ),
        "PF-E2063",
        'Return type of one of the "if" or "switch" blocks is not compatible '
        "with return type of other block(s) (float, bool).",
        {"first_type": "float", "certain_type": "bool"},
        Phase.ANALYZER,
        9,
        5,  # false is the value of the last block after four spaces.
        id="mixed-else-if-return-types",
    ),
    pytest.param(
        (
            HEADER
            + "prices = array.from(1.0)\n"
            + "value = if close > open\n"
            + "    prices\n"
            + "else\n"
            + "    0\n"
        ),
        "PF-E2063",
        'Return type of one of the "if" or "switch" blocks is not compatible '
        "with return type of other block(s) (array<float>, int).",
        # The first arm is the list, the second one a whole number.
        {"first_type": "array<float>", "certain_type": "int"},
        Phase.CODEGEN,
        7,
        5,  # 0 is the second arm's value after four spaces.
        id="list-beside-a-number",
    ),
    pytest.param(
        (
            HEADER
            + "value = switch bar_index\n"
            + "    0 => close * 2\n"
            + "    => array.from(1.0)\n"
        ),
        "PF-E2063",
        'Return type of one of the "if" or "switch" blocks is not compatible '
        "with return type of other block(s) (float, array<float>).",
        # The first arm is a decimal, the second one a list.
        {"first_type": "float", "certain_type": "array<float>"},
        Phase.CODEGEN,
        5,
        8,  # array begins after "    => ".
        id="number-beside-a-list",
    ),
    pytest.param(
        (
            HEADER
            + "type TextBox\n"
            + "    string value\n"
            + "method text(TextBox self) => self.value\n"
            + 'holder = TextBox.new("ok")\n'
            + "condition = close > open\n"
            + 'string result = condition ? holder.text() : "fallback"\n'
        ),
        "PF-E2064",
        '"text" cannot be used as a variable or function name.',
        # The method declaration's node.name is text.
        {"name": "text"},
        Phase.ANALYZER,
        5,
        1,  # Two header lines and two type-declaration lines precede the method.
        id="reserved-method-name",
    ),
]


def test_box_object_keeps_its_history():
    # Recorded on TradingView: box.value and the previous object's value
    # give 1/1 once a previous object exists.
    source = HEADER + """type Item
    float value
box = Item.new(1.0)
previous = box[1]
float current = box.value
float prior = na(previous) ? 0.0 : previous.value
if bar_index == 1
    strategy.entry("L", strategy.long, qty = current, comment = str.tostring(prior))
"""
    assert rows(source, "current", "prior") == [(1, 0)] + [(1, 1)] * (oracle.BARS - 1)


@pytest.mark.parametrize(
    "name, field, body, line, column",
    [
        # Recorded on TradingView: an object can't have the name of a namespace
        # that the script uses. The refusal points to the object, even if the
        # call is outside its scope.
        pytest.param("math", "value", "math = Cell.new(1)\nx = math.abs(-2)\n",
                     5, 1, id="same-scope"),
        pytest.param("math", "value", "if close > open\n    math = Cell.new(1)\n"
                     "x = math.abs(-2)\n", 6, 5, id="after-block"),
        pytest.param("str", "value", "read() =>\n    str = Cell.new(1)\n    str.value\n"
                     "s = str.tostring(read())\n", 6, 5, id="outside-function"),
        # A call in a parameter default is part of the same script.
        pytest.param("math", "value", "math = Cell.new(1)\n"
                     "read(int n = math.abs(-2)) => n\n", 5, 1, id="default"),
        pytest.param("math", "value", "cells = array.from(Cell.new(1))\n"
                     "for math in cells\n    x = math.abs(-2)\n", 6, 5, id="loop-call"),
        # The namespace box has a function new as well, so this counts as its call.
        pytest.param("box", "value", "type box\n    int top\nbox = box.new(1)\n",
                     7, 1, id="type-named-alike"),
        # A constant or a variable of the namespace counts like a call, whether
        # the object has a field of that name or not.
        pytest.param("math", "pi", "math = Cell.new(1)\nx = math.pi\n",
                     5, 1, id="math-constant"),
        pytest.param("format", "price", "format = Cell.new(1)\nx = format.price\n",
                     5, 1, id="format-constant"),
        pytest.param("syminfo", "mintick", "syminfo = Cell.new(1)\nx = syminfo.mintick\n",
                     5, 1, id="builtin-variable"),
        pytest.param("size", "value", "size = Cell.new(1)\nx = size.small\n",
                     5, 1, id="no-such-field"),
        pytest.param("syminfo", "value", "x = syminfo.mintick\nsyminfo = Cell.new(1)\n",
                     6, 1, id="read-above"),
        # ta.vwap is a property as well as a function, and earnings.actual
        # names a request field even outside a call.
        pytest.param("ta", "vwap", "ta = Cell.new(1)\nx = ta.vwap\n",
                     5, 1, id="indicator-property"),
        pytest.param("earnings", "actual", "earnings = Cell.new(1)\nx = earnings.actual\n",
                     5, 1, id="request-field"),
        pytest.param("size", "small", "cells = array.from(Cell.new(1))\n"
                     "for [i, size] in cells\n    x = size.small\n", 6, 9, id="loop-field"),
        # The four display variables of chart have an inventory of their own.
        pytest.param("chart", "bg_color", "chart = Cell.new(1)\nx = chart.bg_color\n",
                     5, 1, id="display-variable"),
        pytest.param("chart", "value", "chart = Cell.new(1)\n"
                     "corner = chart.point.now(1.0)\n", 5, 1, id="chart-point"),
        # Not recorded, and refused as before.
        pytest.param("strategy", "value", "strategy = Cell.new(1)\n", 5, 1, id="strategy"),
    ],
)
def test_namespace_object_conflict(name, field, body, line, column):
    _assert_refusal(
        HEADER + f"type Cell\n    int {field}\n" + body,
        "PF-E2065",
        f"Invalid object name: {name}. Namespaces of built-ins cannot be used.",
        {"name": name}, Phase.ANALYZER, line, column,
    )


@pytest.mark.parametrize(
    "source, code, message, arguments, phase, line, column",
    REFUSALS,
)
def test_refused_forms_have_one_located_diagnostic(
    source: str,
    code: str,
    message: str,
    arguments: dict,
    phase: Phase,
    line: int,
    column: int,
) -> None:
    _assert_refusal(source, code, message, arguments, phase, line, column)


CONTROLS = [
    pytest.param(
        "valid-six-digit-color",
        HEADER + "value = #aabbcc\n",
        # Six hexadecimal digits replace the refused three-digit spelling.
        id="six-digit-color",
    ),
    pytest.param(
        "valid-eight-digit-color",
        HEADER + "value = #aabbccdd\n",
        # Eight hexadecimal digits are the other valid color-literal length.
        id="eight-digit-color",
    ),
    pytest.param(
        "ascii-digit",
        HEADER + "value = 2.0\n",
        # The ASCII digit keeps the same numeric expression valid.
        id="ascii-digit",
    ),
    pytest.param(
        "integer-digit",
        HEADER + "value = 2\n",
        # An integer ASCII digit is the other nearest accepted number spelling.
        id="integer-digit",
    ),
    pytest.param(
        "ascii-identifier",
        HEADER + "float value = close - open\n",
        # An ASCII identifier replaces the refused Unicode identifier.
        id="ascii-identifier",
    ),
    pytest.param(
        "ascii-price-identifier",
        HEADER + "float price = close - open\n",
        # A second ordinary identifier keeps the identifier rule non-specific.
        id="ascii-price-identifier",
    ),
    pytest.param(
        "numeric-comparison-while",
        (
            HEADER
            + "float gate = 2.0\n"
            + "while gate > 0\n"
            + "    gate -= 1.0\n"
        ),
        # A comparison supplies the bool condition required by while.
        id="numeric-comparison-while",
    ),
    pytest.param(
        "series-comparison-while",
        (
            HEADER
            + "float gate = 2.0\n"
            + "while close > open\n"
            + "    gate -= 1.0\n"
        ),
        # A comparison of chart series is also a bool condition.
        id="series-comparison-while",
    ),
    pytest.param(
        "default-after-false-case",
        (
            HEADER
            + "value = switch true\n"
            + "    false => 2.0\n"
            + "    => 1.0\n"
        ),
        # Moving the default below a case produces the accepted switch order.
        id="default-after-false-case",
    ),
    pytest.param(
        "default-after-true-case",
        (
            HEADER
            + "value = switch true\n"
            + "    true => 1.0\n"
            + "    => 2.0\n"
        ),
        # A true case followed by the default is the nearest valid ordering.
        id="default-after-true-case",
    ),
    pytest.param(
        "matching-string-arms",
        (
            HEADER
            + "value = switch true\n"
            + '    true => "one"\n'
            + '    => "two"\n'
        ),
        # Both arms return strings, so the selection has one proven type.
        id="matching-string-arms",
    ),
    pytest.param(
        "matching-number-arms",
        (
            HEADER
            + "value = switch true\n"
            + "    true => close - open\n"
            + "    => open - close\n"
        ),
        # Both arms return numeric expressions, so the selection remains valid.
        id="matching-number-arms",
    ),
    pytest.param(
        "renamed-method",
        (
            HEADER
            + "type TextBox\n"
            + "    string value\n"
            + "method renderText(TextBox self) => self.value\n"
            + 'holder = TextBox.new("ok")\n'
            + "condition = close > open\n"
            + 'string result = condition ? holder.renderText() : "fallback"\n'
        ),
        # A user method name outside the built-in namespace remains accepted.
        id="renamed-method",
    ),
    pytest.param(
        "another-renamed-method",
        (
            HEADER
            + "type TextBox\n"
            + "    string value\n"
            + "method formatText(TextBox self) => self.value\n"
            + 'holder = TextBox.new("ok")\n'
            + "condition = close > open\n"
            + 'string result = condition ? holder.formatText() : "fallback"\n'
        ),
        # A different ordinary method name keeps the same receiver shape valid.
        id="another-renamed-method",
    ),
    pytest.param(
        "renamed-object",
        (
            HEADER
            + "type Item\n"
            + "    float value\n"
            + "item = Item.new(close - open)\n"
            + "previous = item[1]\n"
            + "value = na(previous) ? 0.0 : previous.value\n"
        ),
        # An ordinary name also supports object history.
        id="renamed-object",
    ),
    pytest.param(
        "scalar-namespace-name",
        HEADER + "box = 1.0\nvalue = box[1]\n",
        # A scalar named box is outside the object-name restriction.
        id="scalar-namespace-name",
    ),
]


@pytest.mark.parametrize("label, source", CONTROLS)
def test_nearest_valid_forms_compile(label: str, source: str) -> None:
    compile_cpp(transpile(source, filename=f"{label}.pine"), label=label)


V5_CASES = [
    pytest.param(
        "export choose() => #abc\n",
        "legacy.choose()",
        # The v5 library keeps its existing color-literal behavior.
        id="v5-short-color",
    ),
    pytest.param(
        "export choose() => ٢.0\n",
        "legacy.choose()",
        # The v5 library keeps its existing Unicode-digit behavior.
        id="v5-unicode-digit",
    ),
    pytest.param(
        "export choose(float π) => π\n",
        "legacy.choose(2.0)",
        # The v5 library keeps its existing Unicode-identifier behavior.
        id="v5-unicode-identifier",
    ),
    pytest.param(
        (
            "export choose(float gate) =>\n"
            "    while gate\n"
            "        gate -= 1.0\n"
            "    gate\n"
        ),
        "legacy.choose(2.0)",
        # v5 keeps numeric truthiness in a library while condition.
        id="v5-numeric-while",
    ),
    pytest.param(
        (
            "export choose(bool flag) =>\n"
            "    switch flag\n"
            "        => 1.0\n"
            "        true => 2.0\n"
        ),
        "legacy.choose(true)",
        # v5 keeps the library's accepted default-first switch lowering.
        id="v5-default-first",
    ),
    pytest.param(
        (
            "export choose(bool flag) =>\n"
            '    switch flag\n'
            '        true => "one"\n'
            "        => close - open\n"
        ),
        "legacy.choose(close > open)",
        # v5 keeps the library's existing mixed-arm lowering.
        id="v5-mixed-switch",
    ),
    pytest.param(
        "export method text(string self) => self\n",
        '"legacy".text()',
        # v5 keeps a library method whose name is reserved in v6.
        id="v5-reserved-method",
    ),
    pytest.param(
        (
            "type Item\n"
            "    float value\n"
            "export make() =>\n"
            "    box = Item.new(close - open)\n"
            "    previous = box[1]\n"
            "    previous.value\n"
        ),
        "legacy.make()",
        # v5 keeps the library object name and historical field access.
        id="v5-reserved-object",
    ),
]


@pytest.mark.parametrize("library_body, call", V5_CASES)
def test_imported_v5_definitions_keep_their_existing_lowering(
    library_body: str, call: str,
) -> None:
    source = (
        HEADER
        + "import local/Legacy/1 as legacy\n"
        + f"result = {call}\n"
    )
    library = (
        '//@version=5\n'
        'library("Legacy")\n'
        + library_body
    )
    cpp = transpile(
        source,
        filename="v5_import.pine",
        libraries={"local/Legacy/1": library},
    )
    assert cpp
