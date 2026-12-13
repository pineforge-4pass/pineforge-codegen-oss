"""Callsite-token coverage for authored ``strategy.close`` statements."""

import re

from pineforge_codegen import transpile
from pineforge_codegen.analyzer import Analyzer
from pineforge_codegen.codegen import CodeGen
from pineforge_codegen.lexer import Lexer
from pineforge_codegen.parser import Parser


_CLOSE_TOKEN = re.compile(r"strategy_close\([^;\n]*, ([0-9]+ULL)\)")


def _close_tokens(cpp: str) -> list[str]:
    return _CLOSE_TOKEN.findall(cpp)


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
    expected = ["0ULL", "1ULL", "2ULL"]

    assert first == expected
    assert second == expected


def test_empty_id_closes_count_with_and_without_qty_but_close_all_does_not():
    source = """//@version=6
strategy("T")
strategy.close("")
strategy.close_all()
strategy.close("", qty=2)
"""

    assert re.findall(r"strategy_close\([^;\n]*\);", transpile(source)) == [
        'strategy_close(std::string(""), "", na<double>(), na<double>(), false, 0ULL);',
        'strategy_close("", "", na<double>(), na<double>(), false);',
        'strategy_close(std::string(""), "", 2, na<double>(), false, 1ULL);',
    ]


def test_close_inside_loop_emits_one_literal_for_every_iteration_and_id():
    source = """//@version=6
strategy("T")
for i = 0 to 2
    strategy.close("L" + str.tostring(i))
strategy.close("after")
"""

    tokens = _close_tokens(transpile(source))

    # derived from the rule; the old value had no TradingView reading
    assert tokens == ["0ULL", "1ULL"]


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
    assert 'strategy_close(std::string("skipped"), "", na<double>(), na<double>(), false, 0ULL);' in cpp
    assert sorted(_close_tokens(cpp)) == ["0ULL", "1ULL", "1ULL"]


def test_source_less_synthetic_close_uses_compatibility_token_zero():
    source = """//@version=6
strategy("T")
strategy.close("Long")
"""
    ast = Parser(Lexer(source).tokenize(), source=source).parse()
    close_call = ast.body[-1].expr
    close_call.loc = None

    cpp = CodeGen(Analyzer(ast).analyze()).generate()

    assert _close_tokens(cpp) == ["0ULL"]
