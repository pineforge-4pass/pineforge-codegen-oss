"""A field name such as ``earnings.actual`` is a string like any other
(tests/test_constants_are_values.py). The variables that hold the data itself
are refused: PineForge has no source for them.
"""
import pytest
from pineforge_codegen import transpile
from pineforge_codegen.lexer import Lexer
from pineforge_codegen.parser import Parser
from pineforge_codegen.support_checker import SupportChecker
from pineforge_codegen.errors import CompileError


@pytest.mark.parametrize("ref", [
    "dividends.gross", "dividends.net",
    "earnings.actual", "earnings.estimate", "earnings.standardized",
    "splits.numerator", "splits.denominator",
])
def test_request_field_names_are_strings(ref):
    # TradingView lets a variable hold the field name without making a request.
    cpp = transpile(f'//@version=6\nstrategy("Fields")\nstring fieldName = {ref}\n')
    assert f'fieldName = std::string("{ref.split(".")[1]}");' in cpp


@pytest.mark.parametrize("ref", [
    "dividends.future_amount",
    "earnings.future_eps",
    "earnings.eps",
    "earnings.revenue",
    "splits.unknown",
])
def test_fundamental_data_refs_rejected(ref):
    src = f'''//@version=6
strategy("t")
x = {ref}
'''
    tokens = Lexer(src).tokenize()
    ast = Parser(tokens).parse()
    ns = ref.split(".")[0]
    with pytest.raises(CompileError, match=ns):
        SupportChecker(ast).check_or_raise()
