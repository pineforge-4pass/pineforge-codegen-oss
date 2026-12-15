"""Expression storage follows the declaration visible at the use site."""

import pytest

from pineforge_codegen.analyzer import Analyzer
from pineforge_codegen.ast_nodes import Identifier, NumberLiteral, Subscript
from pineforge_codegen.codegen import CodeGen
from pineforge_codegen.lexer import Lexer
from pineforge_codegen.parser import Parser


def _generator(body):
    source = '//@version=6\nstrategy("Expression storage")\n' + body
    program = Parser(Lexer(source).tokenize(), source=source).parse()
    return CodeGen(Analyzer(program).analyze())


def test_scalar_destination_does_not_take_a_callable_history_width():
    # Derived from the general path (no special case); no TradingView reading; internal: no visible output
    gen = _generator(
        "prior() =>\n    stamp = time\n    stamp[1]\n"
        "previous = prior()\n"
        "picked = close > open ? 42 : na\n"
    )
    value = gen.ctx.ast.body[-1].value
    # A scalar in the current block hides the callable's wide series.
    gen._lexical_series_bindings["stamp"] = False
    assert gen._visit_rhs_value(value, "stamp") == gen._visit_expr(value)


@pytest.mark.parametrize("name, decl, use", [
    ("held", "var float held = 0.0", "held"),
    ("sample", "sample = close", "sample[1]"),
    ("item", "item = Cell.new(close)", "item.value"),
])
def test_callable_storage_does_not_declare_a_name_at_script_scope(name, decl, use):
    # Derived from the general path (no special case); no TradingView reading; internal: no visible output
    gen = _generator(
        "type Cell\n    float value\n"
        f"read() =>\n    {decl}\n    {use}\n"
        "observed = read()\n"
    )
    assert gen._ident_is_resolvable("observed")
    assert not gen._ident_is_resolvable(name)


@pytest.mark.parametrize("body", [
    "    sample = close\n    sample[1]\n",
    "    var float sample = 0.0\n    sample\n",
])
def test_a_scalar_does_not_index_a_different_scopes_storage(body):
    # Derived from the general path (no special case); no TradingView reading; internal: no visible output
    gen = _generator("read() =>\n" + body + "observed = read()\n")
    receiver = Identifier(name="sample")
    read = Subscript(object=receiver, index=NumberLiteral(value=1))
    # A scalar tombstone hides storage outside this block. Only a series
    # binding gives the subscript a buffer to index.
    gen._lexical_series_bindings["sample"] = False
    assert gen._visit_subscript(read) == gen._visit_ident(receiver)
    gen._lexical_series_bindings["sample"] = True
    assert gen._visit_subscript(read) == f"{gen._safe_name('sample')}[1]"
