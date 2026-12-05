"""Equal conditions repeated in one computed timeframe take one side together.

``str.tostring(c % 2 == 0 ? 1 : 240) + (c % 2 == 0 ? "D" : "")`` is "1D" or
"240" on every bar: both ternaries read the same condition in one evaluation.
Codegen registers one requested context per declared value and the engine
checks every registered value before the first bar, so a declared "1" that no
bar requests stops a 15-minute run. Different conditions stay independent and
keep every combination.
"""

import re

from pineforge_codegen import _generate, transpile
from pineforge_codegen.ast_nodes import VarDecl
from pineforge_codegen.codegen.timeframe_values import TimeframeValues


HEADER = '//@version=6\nstrategy("Repeated timeframe condition", currency = currency.NONE)\n'
COUNTER = "int c = bar_index\n"


def registered_timeframes(cpp):
    """The timeframe string of every register_security_eval call."""
    calls = re.findall(r"^\s*register_security_eval\((.*)\);$", cpp, re.MULTILINE)
    matches = [re.fullmatch(r'\d+, "([^"]*)", input_tf_, .*', call) for call in calls]
    assert calls and all(matches), calls
    return {match.group(1) for match in matches}


def declared_values(pine, name):
    """The value set the timeframe inventory proves for declaration ``name``."""
    emitter, ctx, _cpp, _diagnostics, _sites = _generate(
        pine, check_support=True, filename="<repeated-condition>")
    declaration = next(stmt for stmt in ctx.ast.body
                       if isinstance(stmt, VarDecl) and stmt.name == name)
    return {node.value for node in TimeframeValues(emitter).strings(declaration.value)}


def test_one_condition_in_two_ternaries_registers_only_the_reached_pairs():
    pine = (HEADER + COUNTER
            + 'tf = str.tostring(c % 2 == 0 ? 1 : 240) + (c % 2 == 0 ? "D" : "")\n'
            "a = request.security(syminfo.tickerid, tf, bar_index)\n"
            "b = request.security(syminfo.tickerid, tf, ta.cum(1.0))\n"
            "plot(a)\nplot(b)\n")
    # The product of the two ternaries also gave "1" and "240D", which no bar
    # requests; "1" is finer than a 15-minute chart.
    assert registered_timeframes(transpile(pine)) == {"1D", "240"}


def test_two_different_conditions_keep_every_combination():
    pine = (HEADER + COUNTER
            + 'tf = str.tostring(c % 2 == 0 ? 1 : 240) + (c % 3 == 0 ? "D" : "")\n'
            "a = request.security(syminfo.tickerid, tf, bar_index)\n"
            "plot(a)\n")
    assert declared_values(pine, "tf") == {"1D", "1", "240D", "240"}


def test_a_reached_finer_value_stays_registered():
    # The reversed pairing reaches "1" whenever the condition holds, so the
    # engine must still see it and refuse it on a 15-minute chart.
    pine = (HEADER + COUNTER
            + 'tf = (c % 2 == 0 ? "1" : "240") + (c % 2 == 0 ? "" : "D")\n'
            "a = request.security(syminfo.tickerid, tf, bar_index)\n"
            "plot(a)\n")
    assert "1" in registered_timeframes(transpile(pine))


def test_a_var_counter_condition_in_two_ternaries_registers_only_the_reached_pairs():
    pine = (HEADER
            + "var int cnt = 0\n"
            "cnt += 1\n"
            'string tfPair = str.tostring(cnt % 2 == 0 ? 1 : 240) + (cnt % 2 == 0 ? "D" : "")\n'
            "x = request.security(syminfo.tickerid, tfPair, bar_index)\n"
            "y = request.security(syminfo.tickerid, tfPair, ta.cum(1.0))\n"
            "plot(x)\nplot(y)\n")
    # The counter changes between bars, never between the two conditions of
    # one evaluation of the declaration.
    assert registered_timeframes(transpile(pine)) == {"1D", "240"}


def test_a_stateful_call_in_a_repeated_condition_keeps_every_combination():
    pine = (HEADER + COUNTER
            + 'tf = (c % 2 == 0 ? (math.sum(c, 2) % 2 == 0 ? "1" : "240") : "60")'
            ' + (math.sum(c, 2) % 2 == 0 ? "D" : "")\n'
            "a = request.security(syminfo.tickerid, tf, bar_index)\n"
            "plot(a)\n")
    # Each math.sum call keeps its own window, and the inner one advances only
    # on the bars where c is even: it sums the last two even values of c, an
    # even number, while the outer one sums c + (c - 1), an odd one. On every
    # even bar after the first the inner condition holds and the outer one
    # does not, so the bar requests "1".
    assert declared_values(pine, "tf") == {"1", "1D", "240", "240D", "60", "60D"}


def test_an_argument_only_call_in_a_repeated_condition_takes_one_side():
    pine = (HEADER + COUNTER
            + 'tf = (c % 2 == 0 ? (math.abs(c) % 2 == 0 ? "1" : "240") : "60")'
            ' + (math.abs(c) % 2 == 0 ? "D" : "")\n'
            "a = request.security(syminfo.tickerid, tf, bar_index)\n"
            "plot(a)\n")
    # math.abs depends on its argument alone, so its two conditions take one
    # side on every bar: no bar requests "1" or "240D".
    assert declared_values(pine, "tf") == {"1D", "240", "60D", "60"}
