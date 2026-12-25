"""A request for a constant sets the entry direction like the constant itself.

TradingView runs ``chosen = request.security(syminfo.tickerid, timeframe.period,
strategy.direction.long)`` followed by ``strategy.risk.allow_entry_in(chosen)``,
and makes the long entries only. It does the same when the request names
another symbol or another timeframe, and when the constant is one part of a
tuple of constants that the request asks for. All of these are recorded there.
The script was refused with "Cannot call 'strategy.risk.allow_entry_in' with a
series argument for simple parameter 'value'.".

With an input in the value it asks for, TradingView refuses the same request:
'An argument of "series string" type was used but a "simple string" is
expected.' The rows marked "derived" follow from these answers and are not
recorded. A request for a series keeps the refusal that TradingView's own
series forms are measured to get (tests/test_allow_entry_in_qualifier.py).
"""

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.analyzer.qualifiers import _RANKS, ParameterQualifiers
from pineforge_codegen.analyzer.value_bindings import ValueBindings
from pineforge_codegen.errors import CompileError
from pineforge_codegen.lexer import Lexer
from pineforge_codegen.parser import Parser
from tests._compile import compile_cpp, run_emitted_tu
from tests._series_sma_oracle import column, per_bar_driver, per_bar_rows
from tests.test_runtime_var_initialization import _compile_and_run

# Keep position size a count of units when testing the entry direction.
HEADER = ('//@version=6\nstrategy("request const direction", initial_capital = 100000, '
          'default_qty_type = strategy.fixed, default_qty_value = 1)\n')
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


@pytest.mark.parametrize("rule", [
    # Recorded on TradingView: every long entry was made and no short one.
    pytest.param(
        f'chosen = request.security(syminfo.tickerid, "1D", {LONG})\n{CALL}(chosen)\n',
        id="other-timeframe"),
    pytest.param(
        f'chosen = request.security("BINANCE:ETHUSDT", timeframe.period, {LONG})\n'
        f"{CALL}(chosen)\n",
        id="other-symbol"),
    pytest.param(
        f'[chosen, part] = request.security(syminfo.tickerid, "1D", [{LONG}, 3])\n'
        f"{CALL}(chosen)\n",
        id="part-of-a-tuple"),
    # Derived, not recorded.
    pytest.param(
        f'{CALL}(request.security(syminfo.tickerid, "1D", {LONG}))\n',
        id="written-into-the-call"),
    pytest.param(
        f'chosen = request.security(syminfo.tickerid, "1D", {LONG})\n'
        f"both = input.bool(false)\n{CALL}(both ? {ALL} : chosen)\n",
        id="chosen-by-an-input"),
    pytest.param(
        f'daily() => request.security(syminfo.tickerid, "1D", {LONG})\n{CALL}(daily())\n',
        id="out-of-a-function"),
])
def test_the_requested_direction_holds_from_the_first_bar(rule):
    # The short entry comes on the first bar, when no day has closed yet. On
    # TradingView the day before has closed by then. The size is given so that
    # the position does not follow the default share of the equity
    # (tests/test_e2e_strategy_defaults.py).
    cpp = transpile(
        HEADER + rule
        + 'if bar_index == 0\n    strategy.entry("S", strategy.short, qty = 1)\n'
        'if bar_index == 2\n    strategy.entry("L", strategy.long, qty = 1)\n'
    )
    driver = r'''
#include <iostream>

int main() {
    Bar bars[] = {
        Bar{100.0, 100.0, 100.0, 100.0, 1.0, 60000},
        Bar{100.0, 100.0, 100.0, 100.0, 1.0, 120000},
        Bar{100.0, 100.0, 100.0, 100.0, 1.0, 180000},
        Bar{100.0, 100.0, 100.0, 100.0, 1.0, 240000},
    };
    GeneratedStrategy strategy;
    strategy.run(bars, 4, "1", "1");
    std::cout << strategy.last_error() << strategy.trade_count() << " closed, "
              << strategy.live_position_size() << " open\n";
}
'''
    assert _compile_and_run(cpp + driver) == "0 closed, 1 open\n"


def test_a_part_of_another_symbols_tuple_is_a_direction_too():
    # Recorded on TradingView: every long entry was made and no short one, and
    # the other part was 3 in all of them.
    compile_cpp(transpile(
        HEADER
        + f'[part, chosen] = request.security("BINANCE:ETHUSDT", timeframe.period, [3, {LONG}])\n'
        f"rule = chosen\n{CALL}(rule)\nplot(part)\n" + ENTRY
    ))


def test_a_requested_constant_waits_for_no_requested_bar():
    # Recorded on TradingView: on the chart's very first bar a 5 asked of the
    # daily timeframe is 5, and the 3 of a tuple of constants is 3 on the chart's
    # first day. No day has closed yet, so its close is missing.
    cpp = transpile(
        HEADER
        + 'asked = request.security(syminfo.tickerid, "1D", 5)\n'
        f'[chosen, part] = request.security(syminfo.tickerid, "1D", [{LONG}, 3])\n'
        'before = request.security(syminfo.tickerid, "1D", close)\n'
    )
    driver = per_bar_driver(("asked", "part", "before"), closes=(10, 11), minutes=60)
    output = run_emitted_tu(cpp, driver, opt="-O0", label="constants out of a request")
    assert output.splitlines() == ["5 3 na"] * 2


def test_a_requested_name_waits_only_where_its_value_can_differ():
    # Recorded on TradingView, on a chart of 15 minutes that asks for "1D" and for
    # "1W": a name for a number or a text that no other line writes, with const or
    # without it, and a function that gives a number have their value from the
    # chart's first bar on. An input, a sum with one in it and a name that an if
    # could write have none until the first requested bar has closed.
    cpp = transpile(HEADER + """
plain = 10
const int stated = 10
gives() => 7
word = "ten"
chosen = input.float(5.0)
moved = 10.0
if close < 0
    moved := 20.0
a = request.security(syminfo.tickerid, "1D", plain)
b = request.security(syminfo.tickerid, "1D", stated)
c = request.security(syminfo.tickerid, "1D", gives())
d = request.security(syminfo.tickerid, "1D", word) == "ten" ? 1 : 0
e = request.security(syminfo.tickerid, "1D", chosen)
f = request.security(syminfo.tickerid, "1D", plain + chosen)
g = request.security(syminfo.tickerid, "1D", moved)
""")
    driver = per_bar_driver("abcdefg", closes=(10, 11), minutes=60)
    output = run_emitted_tu(cpp, driver, opt="-O0", label="names out of a request")
    assert output.splitlines() == ["10 10 7 1 na na na"] * 2


def test_a_requested_constant_that_nobody_has_recorded_waits_as_before():
    # From which bar on a request has these values on TradingView is not recorded.
    # So they keep what earlier versions gave: na until the first requested bar has
    # closed, and false for a bool.
    cpp = transpile(HEADER + """
plain = 10
const int stated = 10
says() => "ten"
a = na(request.security(syminfo.tickerid, "1D", "ten")) ? 1 : 0
b = request.security(syminfo.tickerid, "1D", true) ? 1 : 0
c = na(request.security(syminfo.tickerid, "1D", plain + stated)) ? 1 : 0
d = na(request.security(syminfo.tickerid, "1D", math.pi)) ? 1 : 0
e = na(request.security(syminfo.tickerid, "1D", says())) ? 1 : 0
[named, written] = request.security(syminfo.tickerid, "1D", [plain, 3])
f = na(named) and na(written) ? 1 : 0
""")
    driver = per_bar_driver("abcdef", closes=(10, 11), minutes=60)
    output = run_emitted_tu(cpp, driver, opt="-O0", label="other constants out of a request")
    assert output.splitlines() == ["1 0 1 1 1 1"] * 2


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


@pytest.mark.parametrize("context", [
    pytest.param("syminfo.tickerid, timeframe.period", id="own"),
    pytest.param('syminfo.tickerid, "D"', id="other-timeframe"),
    pytest.param('"BINANCE:ETHUSDT", timeframe.period', id="other-symbol"),
])
def test_a_request_for_a_series_stays_a_series_argument(context):
    request_call = f"request.security({context}, close > open ? {LONG} : {ALL})"
    with pytest.raises(CompileError) as raised:
        transpile(HEADER + f"chosen = {request_call}\n{CALL}(chosen)\n" + ENTRY)
    messages = [diagnostic.message for diagnostic in raised.value.diagnostics]
    assert any(MESSAGE in message for message in messages), messages


# That only longs trade is recorded on TradingView for another symbol and for
# another timeframe. The last row is derived.
@pytest.mark.parametrize("declarations,request_call", [
    pytest.param(
        "", f'request.security("PF:OTHER", timeframe.period, {LONG})', id="other-symbol"),
    pytest.param(
        "", f'request.security(syminfo.tickerid, "1D", {LONG})', id="other-timeframe"),
    pytest.param(
        f"pick(id, frame) => request.security(id, frame, {LONG})\n",
        'pick(syminfo.tickerid, "1D")', id="in-a-function"),
])
def test_a_constant_from_any_request_holds_from_the_first_order_on(declarations, request_call):
    """The short comes on the first bar. No day has closed by then, and the
    other symbol has no bars at all."""
    cpp = transpile(
        HEADER + declarations + f"chosen = {request_call}\n{CALL}(chosen)\n"
        'if bar_index == 0\n    strategy.entry("S", strategy.short, qty = 1)\n'
        'if bar_index == 2\n    strategy.entry("L", strategy.long, qty = 1)\n'
        "held = strategy.position_size\n"
    )
    driver = per_bar_driver(("held",), closes=(10, 11, 12, 13, 14), minutes=60)
    output = run_emitted_tu(cpp, driver, opt="-O2", label="direction out of a request")
    assert column(per_bar_rows(output, 1, 5)) == [0, 0, 0, 1, 1]
