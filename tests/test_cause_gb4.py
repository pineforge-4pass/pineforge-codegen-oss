"""Admission owns the exit level requirement (TradingView CE10042)."""

import pytest

from pineforge_codegen.analyzer import Analyzer
from pineforge_codegen.errors import CompileError
from pineforge_codegen.lexer import Lexer
from pineforge_codegen.parser import Parser
from tests.test_codegen_fallthrough_guards import _codegen


def _lower_refused_exit(call):
    source = f'//@version=6\nstrategy("T")\n{call}\n'
    program = Parser(Lexer(source).tokenize(), source=source).parse()
    with pytest.raises(CompileError, match="CE10042"):
        Analyzer(program).analyze()

    # Neither call reaches codegen through Pine admission. Isolate the emitter.
    emitter = _codegen()
    cpp = emitter._visit_strategy_call("exit", program.body[-1].expr)
    order, = emitter._order_shape_calls.values()
    return cpp, order.form


def test_exit_level_requirement_belongs_to_admission():
    """Compare the C++ call and order form, excluding diagnostic wording and runtime."""
    omitted = _lower_refused_exit('strategy.exit("X")')
    unpaired = _lower_refused_exit('strategy.exit("X", trail_offset=na)')
    assert omitted == unpaired
    cpp, form = omitted
    assert cpp.startswith("strategy_exit(")
    assert form == "levels"
