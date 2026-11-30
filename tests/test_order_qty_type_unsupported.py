"""Tests for the unsupported strategy.order qty_type warning."""

from __future__ import annotations

from pineforge_codegen.errors import Level
from pineforge_codegen.lexer import Lexer
from pineforge_codegen.parser import Parser
from pineforge_codegen.support_checker import SupportChecker


PRELUDE = '//@version=6\nstrategy("T")\n'


def _check(src: str):
    tokens = Lexer(src).tokenize()
    ast = Parser(tokens, source=src).parse()
    return SupportChecker(ast, filename="<test>").check()


def _errors(src: str):
    return [d for d in _check(src) if d.level == Level.ERROR]


def _warnings(src: str):
    return [d for d in _check(src) if d.level == Level.WARNING]


def test_strategy_order_qty_type_warns_unsupported() -> None:
    src = (
        PRELUDE
        + 'strategy.order("L", strategy.long, qty = 1, qty_type = strategy.cash)\n'
    )
    assert _errors(src) == []
    warns = _warnings(src)
    assert any(
        d.message
        == "strategy.order parameter 'qty_type' is not supported by PineForge and is ignored."
        for d in warns
    )
