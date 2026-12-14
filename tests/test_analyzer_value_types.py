"""Type evidence retained by the analyzer after a callable's scope closes."""

from pineforge_codegen.analyzer import Analyzer
from pineforge_codegen.lexer import Lexer
from pineforge_codegen.parser import Parser
from pineforge_codegen.symbols import PineType, TypeSpec


def _program(body):
    source = '//@version=6\nstrategy("Types")\n' + body
    return Parser(Lexer(source).tokenize(), source=source).parse()


def test_terminal_array_read_keeps_numeric_promotion_after_refresh():
    analyzer = Analyzer(_program(
        "readValue() => array.from(1, 2.5).get(1)\n"
        "plot(readValue())\n"
    ))
    analyzer.analyze()
    assert analyzer._func_return_types["readValue"] == PineType.FLOAT
    assert analyzer._func_return_type_specs["readValue"] == TypeSpec.primitive("float")
