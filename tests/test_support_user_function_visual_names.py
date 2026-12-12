"""The support checker respects script functions that share visual names."""

import pytest

from pineforge_codegen.errors import Level
from pineforge_codegen.lexer import Lexer
from pineforge_codegen.parser import Parser
from pineforge_codegen.support_checker import SupportChecker


PRELUDE = '//@version=6\nstrategy("Function value")\n'


def _check(source: str):
    tokens = Lexer(source).tokenize()
    ast = Parser(tokens, source=source).parse()
    return SupportChecker(ast, filename="<test>").check()


def _visual_notes(source: str) -> list[str]:
    diagnostics = _check(source)
    errors = [d.message for d in diagnostics if d.level == Level.ERROR]
    assert not errors, errors
    return [
        d.message for d in diagnostics
        if d.level == Level.NOTE and "has no effect" in d.message
    ]


@pytest.mark.parametrize("name", ["plotbar", "plotarrow"])
def test_bound_call_has_no_visual_note(name):
    source = (
        PRELUDE
        + f"{name}(float amount) => amount + 1.0\n"
        + f"float quantity = {name}(3.0)\n"
        + 'strategy.entry("entry", strategy.long, qty=quantity)\n'
    )
    assert _visual_notes(source) == []


def test_value_wrapper_does_not_hide_an_invalid_constant():
    # A nonexistent constant exposes whether the wrapper's argument was
    # visited in an ordinary value context or given the visual exemption.
    source = (
        PRELUDE
        + "plotbar(float amount) => amount + 1.0\n"
        + "adjust(float amount) => plotbar(amount)\n"
        + "float quantity = adjust(barmerge.gaps_maybe)\n"
        + 'strategy.entry("entry", strategy.long, qty=quantity)\n'
    )
    errors = [d.message for d in _check(source) if d.level == Level.ERROR]
    assert any(
        message.startswith("barmerge.gaps_maybe is not a barmerge constant;")
        for message in errors
    ), errors


@pytest.mark.parametrize(
    "later_definition",
    ["", "plotbar(float amount) => amount + 1.0\n"],
    ids=["absent", "declared-later"],
)
def test_builtin_call_keeps_its_visual_note(later_definition):
    source = PRELUDE + "plotbar(open, high, low, close)\n" + later_definition
    assert _visual_notes(source) == [
        "plotbar(...) has no effect in PineForge backtests (visual only)."
    ]
