"""Replay a later store's writer inside a top-level for, while or switch (#528).

Uses the five-group four-hour feed from tests/test_issue_520_requested_string_history.py
(hourly children closing at start, start + 1, start + 2 and four-hour closes
7, 42, 316, 2024, 5):

- Requested clock values produce [1, 2, 3] ("7", "42", "316").
- Falling back to the chart value produces [3, 4, 5] ("102", "1002", "10002").

Top-level ``for``, ``while`` and ``switch`` writers (including their control
flow and plain locals) now replay on the requested clock without PF-W2010.
Shapes that still cannot be replayed (``for...in`` loops, or a loop/switch
that relies on a persistent ``var`` local) keep PF-W2010 (noting that the
requested value may differ from TradingView's) and read the chart value.
"""

from __future__ import annotations

from pineforge_codegen import diagnostics_catalog, transpile_full
from pineforge_codegen.analyzer import Analyzer
from pineforge_codegen.errors import Level
from pineforge_codegen.lexer import Lexer
from pineforge_codegen.parser import Parser
from tests.test_issue_520_requested_string_history import (
    _four_hour_values_after_warmup,
)


def _replayed_names(source: str) -> list[tuple[str, ...]]:
    program = Parser(Lexer(source).tokenize(), source=source).parse()
    return [call.mutable_globals for call in Analyzer(program).analyze().security_calls]


def _transpile_and_warnings(source: str):
    out = transpile_full(source)
    assert out["cpp"]
    warnings = [d for d in out["diagnostics"] if d.code == "PF-W2010"]
    return out["cpp"], warnings


def _evaluator_body(cpp: str) -> str:
    start = cpp.index("void _eval_security_0(")
    end = cpp.index("void evaluate_security(", start)
    return cpp[start:end]


_SCRIPT_FOR_LOCAL_BREAK = """\
//@version=6
strategy("for writer with local and break")
string a = "seed"
for i = 0 to 3
    tmp = str.tostring(close)
    if i == 1
        a := tmp
        break
var string held = ""
v = request.security(syminfo.tickerid, "240", str.length(held[2]))
held := a
plot(v)
"""

_SCRIPT_WHILE_LOCAL = """\
//@version=6
strategy("while writer with local")
string a = "seed"
int k = 0
while k < 2
    int step = k + 1
    tmp = str.tostring(close)
    if step == 2
        a := tmp
    k := step
var string held = ""
v = request.security(syminfo.tickerid, "240", str.length(held[2]))
held := a
plot(v)
"""

_SCRIPT_SWITCH_SELECTOR_LOCAL = """\
//@version=6
strategy("switch writer with selector and local")
string a = "seed"
int mode = 0
if close > open
    mode := 1
switch mode
    0 => a := "zero"
    1 =>
        tmp = str.tostring(close)
        a := tmp
    => a := "other"
var string held = ""
v = request.security(syminfo.tickerid, "240", str.length(held[2]))
held := a
plot(v)
"""


def test_for_writer_with_local_and_break_replays_requested_clock():
    assert _replayed_names(_SCRIPT_FOR_LOCAL_BREAK) == [("a", "held")]
    cpp, warnings = _transpile_and_warnings(_SCRIPT_FOR_LOCAL_BREAK)
    assert warnings == []
    evaluator = _evaluator_body(cpp)
    assert "for (" in evaluator and "break;" in evaluator
    values = _four_hour_values_after_warmup(_SCRIPT_FOR_LOCAL_BREAK)
    print(f"Top-level for with local and break read {values}")
    assert values == [1, 2, 3], (
        f"read {values}; top-level for writer must replay on the requested clock ([1, 2, 3])"
    )


def test_while_writer_with_local_replays_requested_clock():
    assert _replayed_names(_SCRIPT_WHILE_LOCAL) == [("a", "held", "k")]
    cpp, warnings = _transpile_and_warnings(_SCRIPT_WHILE_LOCAL)
    assert warnings == []
    evaluator = _evaluator_body(cpp)
    assert "while (" in evaluator
    values = _four_hour_values_after_warmup(_SCRIPT_WHILE_LOCAL)
    print(f"Top-level while with local read {values}")
    assert values == [1, 2, 3], (
        f"read {values}; top-level while writer must replay on the requested clock ([1, 2, 3])"
    )


def test_switch_writer_with_selector_and_local_replays_requested_clock():
    assert _replayed_names(_SCRIPT_SWITCH_SELECTOR_LOCAL) == [("a", "held", "mode")]
    cpp, warnings = _transpile_and_warnings(_SCRIPT_SWITCH_SELECTOR_LOCAL)
    assert warnings == []
    evaluator = _evaluator_body(cpp)
    assert "_rebind_" in evaluator and "else if" in evaluator
    values = _four_hour_values_after_warmup(_SCRIPT_SWITCH_SELECTOR_LOCAL)
    print(f"Top-level selector switch with local read {values}")
    assert values == [1, 2, 3], (
        f"read {values}; top-level switch writer must replay on the requested clock ([1, 2, 3])"
    )


_SCRIPT_CONDITION_SWITCH = """\
//@version=6
strategy("condition switch writer")
string a = "seed"
switch
    close < 0 => a := "neg"
    close > open =>
        tmp = str.tostring(close)
        a := tmp
    => a := "other"
var string held = ""
v = request.security(syminfo.tickerid, "240", str.length(held[2]))
held := a
plot(v)
"""

_SCRIPT_CONTROL_PLAIN = """\
//@version=6
strategy("control plain writer")
string a = "seed"
a := str.tostring(close)
var string held = ""
v = request.security(syminfo.tickerid, "240", str.length(held[2]))
held := a
plot(v)
"""

_SCRIPT_CONTROL_IF = """\
//@version=6
strategy("control if writer")
string a = "seed"
if close > open
    a := str.tostring(close)
var string held = ""
v = request.security(syminfo.tickerid, "240", str.length(held[2]))
held := a
plot(v)
"""

_SCRIPT_FOR_IN = """\
//@version=6
strategy("for-in writer keeps PF-W2010")
arr = array.from(1)
string a = "seed"
for x in arr
    a := str.tostring(close)
var string held = ""
v = request.security(syminfo.tickerid, "240", str.length(held[2]))
held := a
plot(v)
"""

_SCRIPT_SWITCH_VAR_LOCAL = """\
//@version=6
strategy("switch writer with var local keeps PF-W2010")
string a = "seed"
switch 1
    1 =>
        var string s = "init"
        s := str.tostring(close)
        a := s
var string held = ""
v = request.security(syminfo.tickerid, "240", str.length(held[2]))
held := a
plot(v)
"""

_SCRIPT_SWITCH_REASSIGNED_PLAIN_LOCAL = """\
//@version=6
strategy("switch writer with reassigned plain local")
string a = "seed"
switch 1
    1 =>
        string s = "init"
        s := str.tostring(close)
        a := s
var string held = ""
v = request.security(syminfo.tickerid, "240", str.length(held[2]))
held := a
plot(v)
"""


def test_condition_switch_writer_replays_requested_clock():
    assert _replayed_names(_SCRIPT_CONDITION_SWITCH) == [("a", "held")]
    cpp, warnings = _transpile_and_warnings(_SCRIPT_CONDITION_SWITCH)
    assert warnings == []
    assert "else if" in _evaluator_body(cpp)
    values = _four_hour_values_after_warmup(_SCRIPT_CONDITION_SWITCH)
    print(f"Top-level condition switch read {values}")
    assert values == [1, 2, 3], (
        f"read {values}; condition switch writer must replay on the requested clock ([1, 2, 3])"
    )


def test_control_plain_and_if_writers_unchanged():
    for label, script in (("plain", _SCRIPT_CONTROL_PLAIN), ("if", _SCRIPT_CONTROL_IF)):
        assert _replayed_names(script) == [("a", "held")], label
        _, warnings = _transpile_and_warnings(script)
        assert warnings == [], label
        values = _four_hour_values_after_warmup(script)
        print(f"Control {label} writer read {values}")
        assert values == [1, 2, 3], f"{label} control read {values}, expected [1, 2, 3]"


def test_for_in_writer_keeps_pf_w2010_and_reads_chart_value():
    assert _replayed_names(_SCRIPT_FOR_IN) == [("held",)]
    _, warnings = _transpile_and_warnings(_SCRIPT_FOR_IN)
    assert len(warnings) == 1, warnings
    warning = warnings[0]
    assert warning.level == Level.WARNING
    assert warning.args == {"name": "a", "statement": "for...in"}
    assert "for...in" in warning.message
    assert "differ from TradingView's" in warning.message
    assert (
        "differ from TradingView's"
        in diagnostics_catalog()["codes"]["PF-W2010"]["explanation"]
    )
    assert warning.location is not None and warning.location.line == 5
    values = _four_hour_values_after_warmup(_SCRIPT_FOR_IN)
    print(f"Top-level for...in writer read {values}")
    assert values == [3, 4, 5], (
        f"read {values}; top-level for...in cannot be replayed so held's store "
        "reads the chart value ([3, 4, 5])"
    )


def test_switch_writer_with_var_local_keeps_pf_w2010_and_reads_chart_value():
    assert _replayed_names(_SCRIPT_SWITCH_VAR_LOCAL) == [("held",)]
    _, warnings = _transpile_and_warnings(_SCRIPT_SWITCH_VAR_LOCAL)
    assert len(warnings) == 1, warnings
    warning = warnings[0]
    assert warning.level == Level.WARNING
    assert warning.args == {"name": "a", "statement": "switch"}
    assert "switch" in warning.message
    assert "differ from TradingView's" in warning.message
    assert warning.location is not None and warning.location.line == 4
    values = _four_hour_values_after_warmup(_SCRIPT_SWITCH_VAR_LOCAL)
    print(f"Top-level switch with var local read {values}")
    assert values == [3, 4, 5], (
        f"read {values}; switch depending on a persistent var local cannot be "
        "replayed so held's store reads the chart value ([3, 4, 5])"
    )


def test_switch_writer_with_reassigned_plain_local_replays_requested_clock():
    assert _replayed_names(_SCRIPT_SWITCH_REASSIGNED_PLAIN_LOCAL) == [("a", "held")]
    cpp, warnings = _transpile_and_warnings(_SCRIPT_SWITCH_REASSIGNED_PLAIN_LOCAL)
    assert warnings == []
    evaluator = _evaluator_body(cpp)
    assert "_rebind_" in evaluator
    values = _four_hour_values_after_warmup(_SCRIPT_SWITCH_REASSIGNED_PLAIN_LOCAL)
    print(f"Top-level switch with reassigned plain local read {values}")
    assert values == [1, 2, 3], (
        f"read {values}; switch with reassigned plain local must replay on the "
        "requested clock ([1, 2, 3])"
    )
