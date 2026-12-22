"""A request for the chart's own symbol and timeframe is a constant if the value it asks for is one.

TradingView runs ``chosen = request.security(syminfo.tickerid, timeframe.period,
strategy.direction.long)`` followed by ``strategy.risk.allow_entry_in(chosen)``
(a probe's tape: every entry is made), although the qualifier table declares
allow_entry_in's parameter simple and every request was typed series; the
script was refused with "Cannot call 'strategy.risk.allow_entry_in' with a
series argument for simple parameter 'value'.".

With an input in the value it asks for, TradingView refuses the same request:
'An argument of "series string" type was used but a "simple string" is
expected.' The rows marked "derived" follow from these two answers and are not
recorded. A request of another symbol or timeframe, and one for a series, keeps
the refusal that TradingView's own series forms are measured to get
(tests/test_allow_entry_in_qualifier.py).
"""

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.analyzer.qualifiers import _RANKS, ParameterQualifiers
from pineforge_codegen.analyzer.value_bindings import ValueBindings
from pineforge_codegen.errors import CompileError
from pineforge_codegen.lexer import Lexer
from pineforge_codegen.parser import Parser

HEADER = '//@version=6\nstrategy("request const direction", initial_capital = 100000)\n'
LONG = "strategy.direction.long"
ALL = "strategy.direction.all"
CALL = "strategy.risk.allow_entry_in"
ENTRY = 'if bar_index > 6 and bar_index % 7 == 3\n    strategy.entry("L", strategy.long)\n'
MESSAGE = "series argument for simple parameter 'value'"


def test_a_chart_context_request_of_a_constant_is_accepted():
    cpp = transpile(
        HEADER
        + f"chosen = request.security(syminfo.tickerid, timeframe.period, {LONG})\n"
        f"{CALL}(chosen)\n" + ENTRY
    )
    assert "set_pine_risk_direction(" in cpp


def test_the_keyword_forms_of_the_same_request_are_accepted():
    cpp = transpile(
        HEADER
        + "chosen = request.security(symbol = syminfo.tickerid, timeframe = timeframe.period, "
        f"expression = {LONG})\n{CALL}(value = chosen)\n" + ENTRY
    )
    assert "set_pine_risk_direction(" in cpp


# Derived, not recorded.
@pytest.mark.parametrize("declarations,request_call", [
    pytest.param(
        f"chartId = syminfo.tickerid\nchartFrame = timeframe.period\nwanted = {LONG}\n",
        "request.security(chartId, chartFrame, wanted)", id="names-in-between"),
    pytest.param("", f'request.security("", "", {LONG})', id="empty-texts"),
    pytest.param(
        "", 'request.security(syminfo.tickerid, timeframe.period, "long")', id="other-constant"),
])
def test_a_request_of_a_constant_counts_as_one(declarations, request_call):
    cpp = transpile(HEADER + declarations + f"chosen = {request_call}\n{CALL}(chosen)\n" + ENTRY)
    assert "set_pine_risk_direction(" in cpp


# TradingView refuses both forms.
@pytest.mark.parametrize("rule", [
    pytest.param(f"chosen = {{}}\n{CALL}(chosen)\n", id="held-in-a-variable"),
    pytest.param(f"{CALL}({{}})\n", id="written-into-the-call"),
])
def test_a_request_with_an_input_in_it_is_a_series(rule):
    request_call = (
        "request.security(syminfo.tickerid, timeframe.period, "
        f'side == "long" ? {LONG} : {ALL})'
    )
    with pytest.raises(CompileError) as raised:
        transpile(HEADER + 'side = input.string("long")\n' + rule.format(request_call) + ENTRY)
    messages = [diagnostic.message for diagnostic in raised.value.diagnostics]
    assert any(MESSAGE in message for message in messages), messages


# Derived, not recorded.
@pytest.mark.parametrize("lines,qualifier", [
    pytest.param(
        'pick(id, frame) => request.security(id, frame, "long")\n'
        "chosen = pick(syminfo.tickerid, timeframe.period)\n",
        "simple", id="helper-parameters"),
    pytest.param(
        'chartFrame = timeframe.period\nchartFrame := "D"\n'
        'chosen = request.security(syminfo.tickerid, chartFrame, "long")\n',
        "series", id="name-written-again"),
    # The converter does not know what strategy.position_size is, so nothing
    # shows that this value is a constant.
    pytest.param(
        "chosen = request.security(syminfo.tickerid, timeframe.period, "
        'strategy.position_size > 0 ? "long" : "all")\n',
        "series", id="unproved-value"),
])
def test_the_parts_of_a_request_count_by_their_value(lines, qualifier):
    source = HEADER + lines
    program = Parser(Lexer(source).tokenize(), source=source).parse()
    bindings = ValueBindings(program, "direction.pine")
    bindings.resolve()
    qualifiers = ParameterQualifiers(
        program, bindings.declaration_bindings, "direction.pine", infer_only=True)
    assert qualifiers.infer(program.body[-1].value, {}) == _RANKS[qualifier]


@pytest.mark.parametrize(
    "request_call",
    [
        pytest.param(
            f"request.security(syminfo.tickerid, timeframe.period, close > open ? {LONG} : {ALL})",
            id="series-expression",
        ),
        pytest.param(
            f'request.security(syminfo.tickerid, "D", {LONG})',
            id="other-timeframe",
        ),
        pytest.param(
            f'request.security("BINANCE:ETHUSDT", timeframe.period, {LONG})',
            id="other-symbol",
        ),
    ],
)
def test_every_other_request_stays_a_series_argument(request_call):
    with pytest.raises(CompileError) as raised:
        transpile(HEADER + f"chosen = {request_call}\n{CALL}(chosen)\n" + ENTRY)
    messages = [diagnostic.message for diagnostic in raised.value.diagnostics]
    assert any(MESSAGE in message for message in messages), messages
