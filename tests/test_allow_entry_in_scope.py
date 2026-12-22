"""TradingView CE10188: the strategy.risk rules require global scope."""

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.analyzer import Analyzer
from pineforge_codegen.errors import CompileError, Level, Phase
from pineforge_codegen.lexer import Lexer
from pineforge_codegen.parser import Parser


HEADER = '//@version=6\nstrategy("Local risk rule")\n'
# Each rule with its arguments written in order and by name.
RULES = {
    "strategy.risk.allow_entry_in": (
        "strategy.direction.long", "value = strategy.direction.short",
    ),
    "strategy.risk.max_cons_loss_days": ("3", "count = 3"),
    "strategy.risk.max_drawdown": (
        "100, strategy.cash", "value = 5, type = strategy.percent_of_equity",
    ),
    "strategy.risk.max_intraday_filled_orders": ("2", "count = 2"),
    "strategy.risk.max_intraday_loss": (
        "5, strategy.percent_of_equity", "value = 500, type = strategy.cash",
    ),
    "strategy.risk.max_position_size": ("10", "contracts = 10"),
}
# Each local scope: the script below the header, and the call's line and column.
SCOPES = {
    "function": ("risk() =>\n    {call}({args})\nrisk()\n", 4, 5),
    "method": (
        "method risk(float self) =>\n    {call}({args})\n    self\n"
        "x = close\ny = x.risk()\n", 4, 5,
    ),
    "if-named-argument": ("if close > open\n    {call}({named})\n", 4, 5),
    "loop": ("for i = 1 to 2\n    {call}({args})\n", 4, 5),
    "switch-arm": ("switch\n    close > open =>\n        {call}({args})\n", 5, 9),
}


def _source(call, scope):
    text, line, col = SCOPES[scope]
    args, named = RULES[call]
    return HEADER + text.format(call=call, args=args, named=named), line, col


def _assert_scope_error(error, call, line, col):
    diagnostic, = error.diagnostics
    assert diagnostic.level is Level.ERROR
    assert diagnostic.phase is Phase.ANALYZER
    assert diagnostic.code == "PF-E2097"
    assert diagnostic.args == {"function_name": call}
    assert diagnostic.message == f"Cannot use '{call}' in local scope."
    assert diagnostic.location.file == "local-risk.pine"
    assert (diagnostic.location.line, diagnostic.location.col) == (line, col)


@pytest.mark.parametrize("scope", SCOPES)
@pytest.mark.parametrize("call", RULES)
def test_risk_rule_is_refused_in_a_local_scope(call, scope):
    source, line, col = _source(call, scope)
    with pytest.raises(CompileError) as caught:
        transpile(source, filename="local-risk.pine")
    _assert_scope_error(caught.value, call, line, col)


@pytest.mark.parametrize("call", RULES)
def test_risk_rule_scope_does_not_depend_on_the_support_check(call):
    source, line, col = _source(call, "function")
    with pytest.raises(CompileError) as caught:
        transpile(source, filename="local-risk.pine", check_support=False)
    _assert_scope_error(caught.value, call, line, col)


@pytest.mark.parametrize("call", RULES)
def test_direct_analyzer_refuses_a_risk_rule_in_an_unused_method(call):
    source = (
        HEADER + "method restrict(float self) =>\n"
        f"    {call}({RULES[call][0]})\n"
        "    self\n"
    )
    ast = Parser(
        Lexer(source).tokenize(), source=source, filename="local-risk.pine",
    ).parse()
    with pytest.raises(CompileError) as caught:
        Analyzer(ast, filename="local-risk.pine").analyze()
    _assert_scope_error(caught.value, call, 4, 5)
