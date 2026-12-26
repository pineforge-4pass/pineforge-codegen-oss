"""request.security has no adjustment of its own, whatever value it is given.

``backadjustment``, ``settlement_as_close`` and ``adjustment`` are arguments of
``ticker.new()``. TradingView's compiler refuses them in a request, the values
that change nothing included: 'The "request.security" function does not have an
argument with the name "backadjustment"'.
"""
import pytest

from pineforge_codegen.lexer import Lexer
from pineforge_codegen.parser import Parser
from pineforge_codegen.support_checker import SupportChecker
from pineforge_codegen.errors import CompileError


@pytest.mark.parametrize("name,value", [
    ("backadjustment", "on"), ("backadjustment", "off"),
    ("settlement_as_close", "on"), ("settlement_as_close", "inherit"),
    ("adjustment", "splits"), ("adjustment", "none"),
])
def test_a_request_has_no_adjustment(name, value):
    source = ('//@version=6\nstrategy("t")\n'
              f'x = request.security(syminfo.tickerid, "D", close, {name}={name}.{value})\n')
    with pytest.raises(CompileError) as refused:
        SupportChecker(Parser(Lexer(source).tokenize()).parse()).check_or_raise()
    diagnostic, = refused.value.diagnostics
    assert diagnostic.code == "PF-E1088"
    assert f"request.security has no parameter '{name}'" in diagnostic.message
