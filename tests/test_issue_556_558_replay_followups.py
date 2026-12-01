"""Request.security replay follow-up cases (#556, #558)."""

from __future__ import annotations

import pytest

from pineforge_codegen import transpile, transpile_full
from pineforge_codegen.analyzer import Analyzer
from pineforge_codegen.diagnostic_codes import render
from pineforge_codegen.errors import CompileError, Level
from pineforge_codegen.lexer import Lexer
from pineforge_codegen.parser import Parser
from tests import _series_sma_oracle as oracle
from tests._compile import run_emitted_tu
from tests.test_issue_423_u5_double_lowering import CLOSES
from tests.test_issue_520_requested_string_history import (
    _four_hour_values_after_warmup,
)


def _replayed_names(source: str) -> list[tuple[str, ...]]:
    program = Parser(Lexer(source).tokenize(), source=source).parse()
    return [call.mutable_globals for call in Analyzer(program).analyze().security_calls]


def _replay_warnings(source: str, code: str):
    out = transpile_full(source)
    assert out["cpp"]
    return [d for d in out["diagnostics"] if d.code == code]


_SCRIPT_TUPLE_SERIES_DYNAMIC_LATER_STORE = """\
//@version=6
strategy("tuple series read with history in a later store")
pair() => ["seed", 1]
[a, n] = pair()
a := str.tostring(close)
var string held = ""
v = request.security(syminfo.tickerid, "240", str.length(held[2]))
held := a[1]
plot(v + n)
"""

_SCRIPT_TUPLE_ALIAS_HISTORY_READ = """\
//@version=6
strategy("tuple name aliased and read with history in a request")
pair() => ["seed", 1]
[a, n] = pair()
a := str.tostring(close)
b = a
v = request.security(syminfo.tickerid, "240", str.length(b[1]))
plot(v + n + str.length(a[1]))
"""

_SCRIPT_STRING_EXPR_CONTAINING_USER_CALL = """\
//@version=6
strategy("script-level string expression containing a stateful user call")
f() =>
    float s = ta.sma(close, 2)
    str.tostring(s)
string g = f() + ""
v = request.security(syminfo.tickerid, "240", g[1])
plot(str.length(v))
"""

_SCRIPT_WRAPPED_USER_CALL_IN_AND_OUTSIDE_BRANCH = """\
//@version=6
strategy("requested wrapped user call read inside and outside a helper branch")
g(x) =>
    float s = ta.sma(x, 2)
    s
u = g(open) + 0
f() =>
    float r = 0.0
    if open > low
        r := u
    float x = u
    open > low ? r + x : 0.0
var float acc = 0.0
acc := acc + f()
sample = request.security(syminfo.tickerid, "60", acc)
plot(sample)
"""


def test_tuple_series_later_store_history_fallback_warns_and_pins_chart_values():
    assert _replayed_names(_SCRIPT_TUPLE_SERIES_DYNAMIC_LATER_STORE) == [("held",)]
    warnings = _replay_warnings(_SCRIPT_TUPLE_SERIES_DYNAMIC_LATER_STORE, "PF-W2013")
    assert len(warnings) == 1, warnings
    warning = warnings[0]
    assert warning.level == Level.WARNING
    assert warning.args == {"name": "a"}
    assert "differ from TradingView's" in warning.message
    rendered = render(warning.user_message, warning.args)
    assert rendered is not None and "may differ from TradingView's" in rendered
    values = _four_hour_values_after_warmup(_SCRIPT_TUPLE_SERIES_DYNAMIC_LATER_STORE)
    assert values == [3, 4, 5], (
        f"read {values}; chart-history fallback for a[1] gives [3, 4, 5], "
        "whereas requested-clock replay gives [0, 1, 2] and an unadvanced copy gives [0, 0, 0]"
    )


def test_tuple_alias_history_read_in_request_never_reads_na():
    warnings = _replay_warnings(_SCRIPT_TUPLE_ALIAS_HISTORY_READ, "PF-W2013")
    values = _four_hour_values_after_warmup(_SCRIPT_TUPLE_ALIAS_HISTORY_READ)
    if warnings:
        assert len(warnings) == 1, warnings
        assert warnings[0].level == Level.WARNING
        assert warnings[0].args == {"name": "a"}
        assert all(v > 0 for v in values), (
            f"read {values}; expected chart-history fallback with warning, never na"
        )
    else:
        assert values == [2, 3, 4], (
            f"read {values}; expected requested history [2, 3, 4] or chart fallback "
            "with a warning, never na ([0, 0, 0])"
        )


def test_string_expression_containing_user_call_with_history_refuses_pf_e3048():
    with pytest.raises(CompileError) as exc_info:
        transpile(
            _SCRIPT_STRING_EXPR_CONTAINING_USER_CALL,
            filename="issue-558-string-user-call-expr.pine",
        )
    matches = [d for d in exc_info.value.diagnostics if d.code == "PF-E3048"]
    assert len(matches) == 1, exc_info.value.diagnostics
    assert matches[0].level == Level.ERROR
    assert matches[0].args == {"object_name": "g"}


# A stateless call in a string initializer can be replayed for requested history.
def test_string_expression_containing_stateless_user_call_with_history_compiles():
    source = """\
//@version=6
strategy("requested string history from a stateless call expression")
f() => "x"
string g = f() + ""
v = request.security(syminfo.tickerid, "240", g[1])
plot(str.length(v))
"""
    label = "issue-558-string-stateless-user-call-expr"
    cpp = transpile(source, filename=f"{label}.pine")
    assert cpp.strip(), "NOT COMPARED: expected a translation unit, got empty C++"
    run_emitted_tu(cpp, "int main() { return 0; }", opt="-O0", label=label)


def test_wrapped_user_call_read_in_and_outside_helper_branch_advances_once_per_requested_bar():
    expected = (0, 22, 22, 52, 52)
    cpp = transpile(
        _SCRIPT_WRAPPED_USER_CALL_IN_AND_OUTSIDE_BRANCH,
        filename="issue-558-wrapped-user-call-in-and-outside-branch.pine",
    )
    assert cpp.strip(), "NOT COMPARED: expected a translation unit, got empty C++"
    driver = oracle.per_bar_driver(("sample",), closes=CLOSES, minutes=30)
    output = run_emitted_tu(
        cpp,
        driver,
        opt="-O0",
        label="issue-558-wrapped-user-call-in-and-outside-branch",
    )
    cells = [line.split() for line in output.splitlines()]
    assert len(cells) == 2 * len(expected) and all(len(row) == 1 for row in cells), (
        f"NOT COMPARED: expected {2 * len(expected)} single-value chart rows, "
        f"got {len(cells)}: {cells!r}"
    )
    for hour, (row, want) in enumerate(zip(cells[1::2], expected, strict=True)):
        actual = None if row[0] == "na" else float(row[0])
        assert actual is not None and abs(actual - want) <= 1e-9, (hour, want, actual)
