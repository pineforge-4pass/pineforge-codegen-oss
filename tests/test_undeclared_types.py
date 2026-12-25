"""An array of a type that neither Pine nor the script has is refused.

TradingView refuses it at the word itself (CE10149), as recorded for a variable, for a parameter,
also of a function that nothing calls, and for a field. The mark ``^`` stands in front of the word.
"""

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.errors import CompileError
from pineforge_codegen.lexer import Lexer
from pineforge_codegen.parser import Parser

HEAD = '//@version=6\nstrategy("Undeclared types")\n'


@pytest.mark.parametrize("lines", [
    pytest.param("array<^foo> xs = array.new<float>(1, 5.0)", id="a-variable"),
    pytest.param("if close > open\n    var array<^foo> xs = na", id="a-variable-of-a-block"),
    pytest.param("count(array<^foo> xs) => xs.size()", id="a-parameter"),
    pytest.param("method count(array<^foo> xs) => xs.size()", id="a-receiver"),
    pytest.param("type Held\n    float n\n    array<^foo> xs", id="a-field"),
])
def test_an_array_of_a_type_that_nobody_declares_is_refused(lines):
    before, after = f"{HEAD}{lines}\n".split("^")
    with pytest.raises(CompileError) as refused:
        transpile(before + after)
    diagnostic, = refused.value.diagnostics
    above = before.split("\n")
    assert (diagnostic.code, diagnostic.message) == (
        "PF-E0050", '"foo" is not a valid type keyword.')
    assert (diagnostic.location.line, diagnostic.location.col) == (len(above), len(above[-1]) + 1)


SHAPES = {"example/Shapes/1": (
    '//@version=6\nlibrary("Shapes")\nexport type Frame\n    float n = 1.0\n')}


@pytest.mark.parametrize("word", [
    "Kept", "Side", "shapes.Frame", "chart.point", "line", "label", "box", "linefill", "polyline",
    "table",
])
def test_a_type_that_somebody_declares_can_be_written(word):
    # Kept and Side stand below their uses, and Frame comes out of a library.
    assert transpile(HEAD + f"""import example/Shapes/1 as shapes
type Held
    array<{word}> items
array<{word}> listed = array.new<{word}>()
map<string, {word}> named = map.new<string, {word}>()
matrix<{word}> grid = matrix.new<{word}>(0, 0)
count(array<{word}> items) => items.size()
held = Held.new(listed)
plot(count(held.items) + named.size() + grid.rows())
type Kept
    float n
enum Side
    up
    down
""", libraries=SHAPES)


def test_a_published_library_is_not_refused_for_a_word_in_its_types():
    source = '//@version=6\nlibrary("Shapes")\nexport count(array<foo> xs) => xs.size()\n'
    assert len(Parser(Lexer(source).tokenize(), library=True).parse().body) == 2
