"""An effect belongs to the resolved call, not the receiver's name."""

import pytest

from pineforge_codegen import _generate, transpile, transpile_full
from pineforge_codegen.ast_nodes import BoolLiteral, ForStmt, VarDecl
from pineforge_codegen.codegen.timeframe_values import TimeframeValues
from pineforge_codegen.security_contexts import plan_security_rebind_stmt


HEAD = '//@version=6\nstrategy("call effects")\n'
FINANCIAL = 'request.financial(syminfo.tickerid, "TOTAL_SHARES_OUTSTANDING", "FQ")'


def _translate(body, *, check_support=False):
    # Retain the analyzed tree and the emitter to observe the individual
    # planning passes, including decisions which have the same C++ fallback.
    gen, _, cpp, _, _ = _generate(HEAD + body, check_support, "effects.pine")
    assert cpp.strip(), "NOT COMPARED: expected a translation unit, got empty C++"
    return gen


def _value(gen, name):
    value, = (stmt.value for stmt in gen.ctx.ast.body
              if isinstance(stmt, VarDecl) and stmt.name == name)
    return value


def test_collection_history_method_argument():
    def history(receiver):
        cpp = transpile(HEAD + f"""\
method countPast(float base, array<float> past) => base + past.size()
float {receiver} = open
samples = array.from(close)
result = {receiver}.countPast(samples[1])
plot(result)
""", check_support=False)
        # expectation corrected: value(1), a copy that is empty where there is no earlier array ->
        # reference(1), because the method gets the earlier array itself, as on TradingView
        # (fixtures/array_history_tv, ahist_param_push), and on the first bar that is na (issue #832).
        return cpp.count("_pf_collection_hist_samples.reference(1)")

    assert history("math") == history("price") == 1


def _financial_diagnostic(body):
    output = transpile_full(HEAD + body)
    messages = [d.message for d in output["diagnostics"]
                if d.message.startswith("request.financial(")]
    assert len(messages) == 1, f"NOT COMPARED: expected one financial diagnostic, got {messages}"
    return messages[0]


def _assert_series_warning(left, right):
    assert left == right
    assert "records under" in left


# Recorded on TradingView: an own method ``abs`` called on a variable ``math`` is
# refused, "math.abs() constructs cannot shadow existing built-in functions". The
# methods with an argument below have names that no namespace has.
def test_tainted_math_method_argument():
    def diagnostic(receiver):
        return _financial_diagnostic(f"""\
method above(float base, float change) =>
    if change > base
        runtime.error("high")
    base - change
float {receiver} = close
other = {FINANCIAL}
plot({receiver}.above(other))
""")

    _assert_series_warning(diagnostic("math"), diagnostic("price"))


def test_tainted_str_length_receiver():
    def diagnostic(receiver):
        return _financial_diagnostic(f"""\
method length(float sample) =>
    if sample < 0
        runtime.error("negative")
    int(sample)
float {receiver} = {FINANCIAL}
plot({receiver}.length())
""")

    _assert_series_warning(diagnostic("str"), diagnostic("sampleValue"))


def test_tainted_str_method_keyword():
    def diagnostic(receiver):
        return _financial_diagnostic(f"""\
method holds(float limit, float sample) =>
    if sample > limit
        runtime.error("outside")
    sample <= limit
float {receiver} = high
other = {FINANCIAL}
plot({receiver}.holds(sample = other) ? 1 : 0)
""")

    _assert_series_warning(diagnostic("str"), diagnostic("bound"))


def test_guarded_ticker_method():
    def diagnostic(receiver):
        return _financial_diagnostic(f"""\
method standard(float sample) =>
    if sample > 0
        runtime.error("positive")
    sample
float {receiver} = close
other = {FINANCIAL}
if other > 0
    {receiver}.standard()
plot(close)
""")

    _assert_series_warning(diagnostic("ticker"), diagnostic("price"))


def test_absent_predicate_uses_resolved_result():
    def missing(predicate):
        gen = _translate(f"""\
found = request.security("SYNTH:OTHER", "60", {predicate})
plot(found ? 1 : 0)
""", check_support=True)
        value = _value(gen, "found")
        return type(value), value.value

    call = 'str.contains(syminfo.ticker, "CPB")'
    assert missing(call) == missing(f"{call} == true") == (BoolLiteral, False)


def _loop_replays(setup, unused):
    gen = _translate(setup + f"""\
float total = 0.0
for i = 0 to 2
    ignored = {unused}
    total += close
plot(total)
""")
    loop, = (stmt for stmt in gen.ctx.ast.body if isinstance(stmt, ForStmt))
    return plan_security_rebind_stmt(
        loop, {"total"}, gen.ctx.identifier_binding_scopes,
    ).can_replay


def test_unemitted_loop_method_effect():
    def replay(receiver):
        return _loop_replays(f"""\
method observe(float sample) =>
    if sample > 0
        runtime.error("positive")
    sample
float {receiver} = close
""", f"{receiver}.observe()")

    assert replay("math") == replay("price") == False


@pytest.mark.parametrize(("setup", "method", "function"), [
    ("a = array.from(close)\n", "a.size()", "array.size(a)"),
    ("a = map.new<int, float>()\n", "a.contains(i)", "map.contains(a, i)"),
])
def test_unemitted_loop_collection_read(setup, method, function):
    assert _loop_replays(setup, method) == _loop_replays(setup, function) == True


def test_timeframe_condition_call_identity():
    def timeframes(receiver):
        gen = _translate(f"""\
method choose(float sample) => sample > open
float {receiver} = close
choice = ({receiver}.choose() ? "1" : "2") + ({receiver}.choose() ? "0" : "5")
plot(close)
""")
        return {item.value for item in TimeframeValues(gen).strings(_value(gen, "choice"))}

    # Even a pure user method has separate written call sites. Only proven
    # same-value conditions may rule out crossed arms in the inventory.
    assert timeframes("str") == timeframes("price") == {"10", "15", "20", "25"}


def test_security_argument_inventory_impure_calls():
    def inventory(receiver):
        gen = _translate(f"""\
limitFor(float sample) => sample - 1.0
method shift(float sample, float delta) => sample + delta
tf = "60"
draw = math.random(limitFor(open), high, 7)
float {receiver} = close
adjusted = {receiver}.shift(limitFor(low))
direct = limitFor(high)
plot(draw + adjusted + direct)
""")
        return tuple(len(gen._security_argument_inventory({
            "tf_node": _value(gen, "tf"), "expr_node": _value(gen, name),
        })) for name in ("draw", "adjusted", "direct"))

    assert inventory("math") == inventory("price") == (0, 0, 1)


def test_security_timeframe_replay_method_receiver():
    def replay(receiver):
        gen = _translate(f"""\
method periodFor(float sample) => sample > 0 ? "60" : "240"
float {receiver} = close
choice = {receiver}.periodFor()
plot(close)
""")
        return gen._security_tf_replay_reads(_value(gen, "choice"), set())

    assert replay("str") == replay("price") == False


def test_discarded_gradient_argument_method_effect():
    def discarded(receiver):
        cpp = transpile(HEAD + f"""\
method touch(float sample) =>
    if sample < 0
        runtime.error("negative")
    sample
float {receiver} = close
shade = color.from_gradient({receiver}.touch(), 0, 1, color.red, color.green)
plot(close, color = shade)
""", check_support=False)
        return cpp

    import re
    from pineforge_codegen.codegen.helpers import cpp_code_only

    math_cpp, price_cpp = discarded("math"), discarded("price")
    # docs/reference/pipeline.md gives a value a private spelling where a method
    # of it would read as a call of a namespace.
    for cpp, receiver in ((math_cpp, "math__pfvar1"), (price_cpp, "price")):
        code = cpp_code_only(cpp)
        # Exclude the method definition with its double parameter.
        calls = re.findall(r"\b(_udt_float_touch\w*)\s*\((?!\s*double\b)", code)
        assert len(calls) == 1, calls
        assert f"_pf_gradient_v = ({calls[0]}({receiver}));" in code

    assert re.sub(r"\bmath__pfvar1\b", "price", math_cpp) == price_cpp


def test_mutable_method_read_precedes_writer():
    def staged(receiver):
        cpp = transpile(HEAD + f"""\
var samples = array.from(0.0)
method readAt(float offset) => samples.get(0) + offset
writeSample() =>
    samples.set(0, close)
    close
float {receiver} = open
result = {receiver}.readAt() + writeSample()
plot(result)
""", check_support=False)
        return any("__pf_binop_lhs_" in line and "readAt" in line and "writeSample" in line
                   for line in cpp.splitlines())

    assert staged("str") == staged("price") == True


def test_endless_for_collection_read_liveness():
    def kept(read):
        cpp = transpile(HEAD + f"""\
samples = array.from(close)
int total = 0
for i = 0 to i
    total += {read}
    if total > 10
        break
plot(close)
""")
        return "_for_start_" in cpp

    # TradingView leaves out unread loops with a break and with a call
    # (dead_counter_with_break and moving_end_call_in_update in fixtures/endless_for).
    assert kept("samples.size()") == kept("array.size(samples)") == False
