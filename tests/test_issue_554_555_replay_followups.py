"""Follow-up rows for request.security replay edge cases (#554, #555).

Covers:
1. Pre-call replay fallback when a non-var script-level declaration cannot be
   replayed by the requested evaluator (#554).
2. Top-level loop replay refusing loops that mutate arrays, maps, or UDT
   fields without writing a replay target, emitting PF-W2010 instead of
   omitting the mutation (#555).
3. Analyzer and emitter sharing the same control-flow replay allowance when a
   top-level loop writes both a call-held name and a later-store name (#555).
4. Control row pinning top-level ``if`` replay with a branch-local variable
   (#555).
"""

from __future__ import annotations

from pineforge_codegen import transpile_full
from pineforge_codegen.analyzer import Analyzer
from pineforge_codegen.diagnostic_codes import render
from pineforge_codegen.errors import Level
from pineforge_codegen.lexer import Lexer
from pineforge_codegen.parser import Parser
from tests.test_issue_520_requested_string_history import (
    _four_hour_values_after_warmup,
)


def _analyze(source: str):
    program = Parser(Lexer(source).tokenize(), source=source).parse()
    return Analyzer(program).analyze()


def _replayed_names(source: str) -> list[tuple[str, ...]]:
    return [call.mutable_globals for call in _analyze(source).security_calls]


def _replay_warnings(source: str, code: str = "PF-W2010"):
    out = transpile_full(source)
    assert out["cpp"]
    return out["cpp"], [d for d in out["diagnostics"] if d.code == code]


def _evaluator_body(cpp: str) -> str:
    start = cpp.index("void _eval_security_0(")
    end = cpp.index("void evaluate_security(", start)
    return cpp[start:end]


_SCRIPT_PRE_CALL_REFUSED_DECLARATION = """\
//@version=6
strategy("pre-call declaration refused by requested evaluator")
int len = 3
float acc = ta.ema(close, len)
accAlias = acc
htf = request.security(syminfo.tickerid, "240", accAlias)
len += 1
acc += 1
plot(htf)
"""

_SCRIPT_WHILE_ARRAY_MUTATION = """\
//@version=6
strategy("while loop mutating array with later store")
arr = array.new_float()
string a = "seed"
while array.size(arr) < 3
    array.push(arr, close)
    a := str.tostring(close)
var string held = ""
v = request.security(syminfo.tickerid, "240", str.length(held[2]))
held := a
plot(v)
"""

_SCRIPT_WHILE_MAP_MUTATION = """\
//@version=6
strategy("while loop mutating map with later store")
m = map.new<string, float>()
string a = "seed"
while map.size(m) < 3
    map.put(m, str.tostring(map.size(m)), close)
    a := str.tostring(close)
var string held = ""
v = request.security(syminfo.tickerid, "240", str.length(held[2]))
held := a
plot(v)
"""

_SCRIPT_WHILE_UDT_FIELD_MUTATION = """\
//@version=6
strategy("while loop mutating UDT field with later store")
type Counter
    int n = 0
c = Counter.new(0)
string a = "seed"
while c.n < 3
    c.n += 1
    a := str.tostring(close)
var string held = ""
v = request.security(syminfo.tickerid, "240", str.length(held[2]))
held := a
plot(v)
"""

_SCRIPT_LOOP_SHARED_CALL_HELD_AND_LATER_STORE = """\
//@version=6
strategy("loop writing both call-held string history read and later-store name")
string a = "seed"
string b = "init"
var string held = ""
v = request.security(syminfo.tickerid, "240", str.length(b[1]) + str.length(held[2]))
for i = 0 to 0
    a := str.tostring(close)
    b := "after"
held := a
plot(v)
"""

_SCRIPT_LOOP_SHARED_VAR_HELD_AND_LATER_STORE = """\
//@version=6
strategy("loop writing both var call-held name and later-store name")
var float heldNum = 0.0
string a = "seed"
for i = 0 to 0
    heldNum := close
    a := str.tostring(close)
var string held = ""
v = request.security(syminfo.tickerid, "240", heldNum + str.length(held[2]))
held := a
plot(v)
"""

_SCRIPT_TOP_LEVEL_IF_BRANCH_LOCAL = """\
//@version=6
strategy("top-level if replay with branch-local variable")
float level = 0.0
if close > open
    tmpv = high - low
    level := tmpv
htf = request.security(syminfo.tickerid, "240", level)
expected = request.security(syminfo.tickerid, "240", close > open ? high - low : 0.0)
plot(htf + expected)
"""


def test_pre_call_refused_declaration_falls_back_with_pf_w2011():
    cpp, warnings = _replay_warnings(_SCRIPT_PRE_CALL_REFUSED_DECLARATION, "PF-W2011")
    assert cpp
    assert len(warnings) == 1, warnings
    warning = warnings[0]
    assert warning.level == Level.WARNING
    assert warning.args == {"source": "acc"}
    assert "differ from TradingView's" in warning.message
    rendered = render(warning.user_message, warning.args)
    assert rendered is not None and "may differ from TradingView's" in rendered
    assert warning.location is not None and warning.location.line == 6
    values = _four_hour_values_after_warmup(_SCRIPT_PRE_CALL_REFUSED_DECLARATION)
    assert len(values) == 3


def test_while_loop_mutating_array_warns_pf_w2010_without_watchdog_stop():
    assert _replayed_names(_SCRIPT_WHILE_ARRAY_MUTATION) == [("held",)]
    _, warnings = _replay_warnings(_SCRIPT_WHILE_ARRAY_MUTATION, "PF-W2010")
    assert len(warnings) == 1, warnings
    warning = warnings[0]
    assert warning.level == Level.WARNING
    assert warning.args == {"name": "a", "statement": "while"}
    assert "while" in warning.message
    assert "differ from TradingView's" in warning.message
    assert warning.location is not None and warning.location.line == 5
    values = _four_hour_values_after_warmup(_SCRIPT_WHILE_ARRAY_MUTATION)
    assert values == [3, 4, 5], (
        f"read {values}; while loop with array mutation cannot be replayed so "
        "held reads the chart value ([3, 4, 5]) without a loop watchdog stop"
    )


def test_while_loop_mutating_map_warns_pf_w2010_without_watchdog_stop():
    assert _replayed_names(_SCRIPT_WHILE_MAP_MUTATION) == [("held",)]
    _, warnings = _replay_warnings(_SCRIPT_WHILE_MAP_MUTATION, "PF-W2010")
    assert len(warnings) == 1, warnings
    warning = warnings[0]
    assert warning.level == Level.WARNING
    assert warning.args == {"name": "a", "statement": "while"}
    assert "while" in warning.message
    assert "differ from TradingView's" in warning.message
    assert warning.location is not None and warning.location.line == 5
    values = _four_hour_values_after_warmup(_SCRIPT_WHILE_MAP_MUTATION)
    assert values == [3, 4, 5], (
        f"read {values}; while loop with map mutation cannot be replayed so "
        "held reads the chart value ([3, 4, 5]) without a loop watchdog stop"
    )


def test_while_loop_mutating_udt_field_warns_pf_w2010_without_watchdog_stop():
    assert _replayed_names(_SCRIPT_WHILE_UDT_FIELD_MUTATION) == [("held",)]
    _, warnings = _replay_warnings(_SCRIPT_WHILE_UDT_FIELD_MUTATION, "PF-W2010")
    assert len(warnings) == 1, warnings
    warning = warnings[0]
    assert warning.level == Level.WARNING
    assert warning.args == {"name": "a", "statement": "while"}
    assert "while" in warning.message
    assert "differ from TradingView's" in warning.message
    assert warning.location is not None and warning.location.line == 7
    values = _four_hour_values_after_warmup(_SCRIPT_WHILE_UDT_FIELD_MUTATION)
    assert values == [3, 4, 5], (
        f"read {values}; while loop with UDT field mutation cannot be replayed "
        "so held reads the chart value ([3, 4, 5]) without a loop watchdog stop"
    )


# A getter in a chart-only store does not block the loop's requested store.
def test_for_loop_reading_array_replays_later_store_without_pf_w2010():
    source = """\
//@version=6
strategy("for loop reading array with later store")
arr = array.from(1.0, 2.0, 3.0)
float b = 0.0
string a = "seed"
for i = 0 to 2
    b := b + array.get(arr, i)
    a := str.tostring(close)
var string held = ""
v = request.security(syminfo.tickerid, "240", str.length(held[2]))
held := a
plot(v)
plot(b)
"""
    _, warnings = _replay_warnings(source)
    assert warnings == []
    expected = [1, 2, 3]
    values = _four_hour_values_after_warmup(source)
    assert len(values) == len(expected), (
        f"NOT COMPARED: expected {len(expected)} samples, got {len(values)}: {values}"
    )
    assert values == expected


def test_loop_writing_call_held_and_later_store_shares_one_replay_plan():
    ctx = _analyze(_SCRIPT_LOOP_SHARED_CALL_HELD_AND_LATER_STORE)
    call = ctx.security_calls[0]
    assert call.mutable_globals == ("a", "b", "held")
    assert call.later_store_mutable_globals == ("a",)
    assert call.pre_call_globals == ("b",)
    cpp, warnings = _replay_warnings(_SCRIPT_LOOP_SHARED_CALL_HELD_AND_LATER_STORE, "PF-W2010")
    assert warnings == []
    assert "for (" in _evaluator_body(cpp)
    values = _four_hour_values_after_warmup(_SCRIPT_LOOP_SHARED_CALL_HELD_AND_LATER_STORE)
    assert values == [5, 6, 7], (
        f"read {values}; single replay plan replays a on the requested clock "
        "(4 + [1, 2, 3] == [5, 6, 7]) instead of falling back silently"
    )


def test_analyzer_warns_pf_w2010_when_loop_writes_var_call_held_and_later_store():
    ctx = _analyze(_SCRIPT_LOOP_SHARED_VAR_HELD_AND_LATER_STORE)
    call = ctx.security_calls[0]
    assert call.mutable_globals == ("held", "heldNum")
    assert call.later_store_mutable_globals == ()
    warnings = [d for d in ctx.diagnostics if d.code == "PF-W2010"]
    assert len(warnings) == 1, warnings
    warning = warnings[0]
    assert warning.level == Level.WARNING
    assert warning.args == {"name": "a", "statement": "for"}
    assert warning.location is not None and warning.location.line == 5


def test_top_level_if_replay_includes_branch_local_variable():
    assert _replayed_names(_SCRIPT_TOP_LEVEL_IF_BRANCH_LOCAL) == [("level",), ()]
    cpp, warnings = _replay_warnings(_SCRIPT_TOP_LEVEL_IF_BRANCH_LOCAL, "PF-W2010")
    assert warnings == []
    assert "_rebind_" in _evaluator_body(cpp)
    htf_values = _four_hour_values_after_warmup(_SCRIPT_TOP_LEVEL_IF_BRANCH_LOCAL, sec_id=0)
    expected_values = _four_hour_values_after_warmup(_SCRIPT_TOP_LEVEL_IF_BRANCH_LOCAL, sec_id=1)
    assert htf_values == expected_values, (
        f"read {htf_values}; top-level if replay must evaluate branch-local "
        f"tmpv to match requested high - low ({expected_values})"
    )
    assert any(v > 0 for v in htf_values)

