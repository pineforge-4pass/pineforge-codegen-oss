"""Callsite-token coverage for authored ``strategy.close`` statements."""

import re

from pineforge_codegen import transpile
from pineforge_codegen.analyzer import Analyzer
from pineforge_codegen.ast_nodes import ExprStmt, FuncCall, Identifier, MemberAccess, StringLiteral
from pineforge_codegen.codegen import CodeGen
from pineforge_codegen.lexer import Lexer
from pineforge_codegen.parser import Parser


def _close_calls(cpp: str) -> list[str]:
    calls = re.findall(r"strategy_close\([^;\n]*\);", cpp)
    assert not any(call.endswith(", 0ULL);") for call in calls), calls
    return calls


def _close_tokens(cpp: str) -> list[str]:
    return [call.removesuffix(");").rsplit(", ", 1)[-1] for call in _close_calls(cpp)]


def test_direct_close_sites_count_in_text_order_even_when_the_second_runs_first():
    source = """//@version=6
strategy("T")
if bar_index == 2
    strategy.close("A")
if bar_index == 1
    strategy.close("B")
    strategy.close("A")
"""

    first = _close_tokens(transpile(source))
    second = _close_tokens(transpile(source))
    # derived from the rule; the old value had no TradingView reading
    expected = ["1ULL", "2ULL", "3ULL"]

    assert first == expected
    assert second == expected


def test_empty_id_closes_count_with_and_without_qty_but_close_all_does_not():
    source = """//@version=6
strategy("T")
strategy.close("")
strategy.close_all()
strategy.close("", qty=2)
"""

    cpp = transpile(source)
    assert _close_calls(cpp) == [
        # derived from the rule; the old value had no TradingView reading
        'strategy_close(std::string(""), "", na<double>(), na<double>(), false, 1ULL);',
        # derived from the rule; the old value had no TradingView reading
        'strategy_close(std::string(""), "", 2, na<double>(), false, 2ULL);',
    ]
    # pine_strategy_host.hpp: strategy_close_all(comment, immediately)
    assert 'strategy_close_all("", false);' in cpp


def test_close_inside_loop_emits_one_literal_for_every_iteration_and_id():
    source = """//@version=6
strategy("T")
for i = 0 to 2
    strategy.close("L" + str.tostring(i))
strategy.close("after")
"""

    tokens = _close_tokens(transpile(source))

    # derived from the rule; the old value had no TradingView reading
    assert tokens == ["1ULL", "2ULL"]


def test_close_inside_shared_udf_clones_keeps_one_inner_site_token():
    source = """//@version=6
strategy("T")
if false
    strategy.close("skipped")
close_one(string id) =>
    avg = ta.sma(close, 2)
    strategy.close(id)
    avg
if bar_index == 2
    close_one("A")
    close_one("B")
"""

    cpp = transpile(source)

    # The never-taken branch precedes both emitted copies of the helper in Pine.
    # derived from the rule; the old value had no TradingView reading
    assert 'strategy_close(std::string("skipped"), "", na<double>(), na<double>(), false, 1ULL);' in cpp
    # derived from the rule; the old value had no TradingView reading
    assert sorted(_close_tokens(cpp)) == ["1ULL", "2ULL", "2ULL"]


def _emit_with_first_close_unlocated(source: str) -> list[str]:
    ast = Parser(Lexer(source).tokenize(), source=source).parse()
    ast.body[1].expr.loc = None
    cpp = CodeGen(Analyzer(ast).analyze()).generate()
    return _close_calls(cpp)


def test_close_without_a_position_gets_the_first_site_when_alone():
    source = """//@version=6
strategy("T")
strategy.close("Long")
"""
    assert _emit_with_first_close_unlocated(source) == [
        'strategy_close(std::string("Long"), "", na<double>(), na<double>(), false, 1ULL);',
    ]


def test_unlocated_close_leaves_one_for_the_first_written_close():
    source = """//@version=6
strategy("T")
strategy.close("Long")
strategy.close("Long")
"""
    assert _emit_with_first_close_unlocated(source) == [
        'strategy_close(std::string("Long"), "", na<double>(), na<double>(), false, 2ULL);',
        # derived from the rule; the old value had no TradingView reading
        'strategy_close(std::string("Long"), "", na<double>(), na<double>(), false, 1ULL);',
    ]


def test_closes_without_positions_share_the_site_after_the_parsed_close():
    source = """//@version=6
strategy("T")
strategy.close("Long")
"""
    ast = Parser(Lexer(source).tokenize(), source=source).parse()
    for entry_id in ("A", "B"):
        call = FuncCall(
            loc=None,
            callee=MemberAccess(object=Identifier(name="strategy"), member="close"),
            args=[StringLiteral(value=entry_id)],
        )
        ast.body.append(ExprStmt(expr=call))

    cpp = CodeGen(Analyzer(ast).analyze()).generate()

    assert _close_tokens(cpp) == ["1ULL", "2ULL", "2ULL"]
