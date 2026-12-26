"""Tests for the ``// @pf-trace name=expr`` transpiler pragma.

The pragma adds a per-bar instrumentation hook: each occurrence binds a
label to a Pine expression and the codegen emits, at the bottom of every
``on_source_bar()``, a ``trace(label, value)`` call wrapped in
``if (trace_enabled_) { ... }`` so cost is zero when tracing is off.
The engine API (``trace`` overloads + ``trace_enabled_`` flag) is owned
by a parallel runtime patch — these tests therefore assert only on the
SHAPE of the generated C++, not on linkability/runtime behaviour.
"""

from __future__ import annotations

import re

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.errors import CompileError, SourceLocation
from pineforge_codegen.pragmas import (
    PfTracePragma,
    extract_pf_trace_pragmas,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _on_bar_body(cpp: str) -> str:
    """Slice the generated C++ between the ``on_source_bar(...)`` opener and the
    matching closing ``}``. Used so assertions about ordering / scoping
    aren't fooled by other top-level emissions in the file."""
    m = re.search(r"void on_source_bar\(const Bar& bar\) override \{(.*?)\n    \}", cpp, re.DOTALL)
    assert m is not None, f"could not locate on_source_bar() in generated C++:\n{cpp[:600]}"
    return m.group(1)


# ---------------------------------------------------------------------------
# Pragma extractor — direct unit coverage
# ---------------------------------------------------------------------------


def test_extract_pragmas_returns_source_order():
    src = """//@version=6
strategy("T")
// @pf-trace alpha=close
// @pf-trace beta=open
x = 1
// @pf-trace gamma=high
"""
    pragmas = extract_pf_trace_pragmas(src)
    assert [p.name for p in pragmas] == ["alpha", "beta", "gamma"]
    assert [p.expr_source for p in pragmas] == ["close", "open", "high"]
    assert all(isinstance(p, PfTracePragma) for p in pragmas)
    assert [p.line for p in pragmas] == [3, 4, 6]


def test_extract_pragmas_ignores_block_comments_and_normal_line_comments():
    """Block comments and ordinary ``//`` line comments must be left
    untouched — only the explicit ``// @pf-trace`` form counts."""
    src = """//@version=6
strategy("T")
/* @pf-trace block_form=close */
// just a normal comment
//@pf-trace no_space=close
// @pf-trace yes_space=open
x = 1
"""
    pragmas = extract_pf_trace_pragmas(src)
    assert [p.name for p in pragmas] == ["yes_space"]


def test_extract_pragmas_rejects_trailing_inline_pragma():
    """Pragmas occupying part of a code line (after real Pine tokens) are
    NOT recognised — the spec restricts them to comment-only lines for
    grep-friendliness and unambiguous parsing."""
    src = """//@version=6
strategy("T")
x = 1  // @pf-trace inline=x
"""
    pragmas = extract_pf_trace_pragmas(src)
    assert pragmas == []


def test_extract_pragmas_handles_complex_expressions():
    """The expression body is parsed via the full Pine expression parser
    so member access / function calls / logical-and-not all work."""
    src = """//@version=6
strategy("T")
// @pf-trace mix=close > open and not (high == low)
"""
    pragmas = extract_pf_trace_pragmas(src)
    assert len(pragmas) == 1
    assert pragmas[0].name == "mix"
    assert pragmas[0].expr_source == "close > open and not (high == low)"
    # The expr parser reports a non-trivial AST (BinOp etc.); we don't
    # pin the exact node shape here — visit_expr is exercised by the
    # transpile-level tests below.
    assert pragmas[0].expr_node is not None


# ---------------------------------------------------------------------------
# End-to-end transpile() — emission shape and ordering
# ---------------------------------------------------------------------------


def test_transpile_emits_trace_calls_in_source_order():
    src = """//@version=6
strategy("Trace")
bull_qualified = close > open
bear_qualified = close < open
adxValue = close
structureSignal = high - low
// @pf-trace bull_qualified=bull_qualified
// @pf-trace adx_value=adxValue
// @pf-trace structure_signal=structureSignal
"""
    cpp = transpile(src, check_support=False)
    body = _on_bar_body(cpp)

    # Guard block opens once, closes once, and contains all three calls.
    assert "if (trace_enabled_) {" in body
    assert body.count("if (trace_enabled_) {") == 1

    # Each pragma -> one trace call with matching label and (double) cast.
    assert 'trace(std::string("bull_qualified"), (double)(bull_qualified));' in body
    assert 'trace(std::string("adx_value"), (double)(adxValue));' in body
    assert 'trace(std::string("structure_signal"), (double)(structureSignal));' in body

    # Order matches the source order of the pragmas (not the declaration
    # order of the underlying Pine vars).
    idx_bull = body.index('"bull_qualified"')
    idx_adx = body.index('"adx_value"')
    idx_struct = body.index('"structure_signal"')
    assert idx_bull < idx_adx < idx_struct


def test_transpile_zero_pragmas_emits_zero_overhead():
    """Strategies without ``// @pf-trace`` annotations must produce no
    trace() calls and no ``trace_enabled_`` references — this is the
    legacy-script zero-overhead guarantee."""
    src = """//@version=6
strategy("Plain")
x = 14
y = close > open
"""
    cpp = transpile(src, check_support=False)
    assert "trace_enabled_" not in cpp
    assert "trace(" not in cpp


def test_transpile_pragma_block_is_at_on_bar_tail():
    """The trace block must come AFTER all user-emitted statement code so
    the values it captures reflect the bar's finalized state."""
    src = """//@version=6
strategy("Order")
x = 0
x := close > open ? 1 : 0
// @pf-trace x_value=x
"""
    cpp = transpile(src, check_support=False)
    body = _on_bar_body(cpp)
    # Find the user assignment and the trace call inside on_bar.
    assign_idx = body.rfind("x =")
    trace_idx = body.index("if (trace_enabled_)")
    assert assign_idx < trace_idx, (
        "pf_trace block must be emitted after the user code in on_bar; "
        "got assign_idx={} >= trace_idx={}\n---body:---\n{}".format(
            assign_idx, trace_idx, body
        )
    )


def test_transpile_logical_and_not_lower_correctly_inside_pragma_expr():
    """Pragma expressions reuse the standard Pine -> C++ expression
    visitor, so ``and`` / ``or`` lower to ``&&`` / ``||`` and ``not``
    lowers to ``!`` — same rules as any other expression context."""
    src = """//@version=6
strategy("Logic")
a = close > open
b = high > low
// @pf-trace combined=a and not b
"""
    cpp = transpile(src, check_support=False)
    body = _on_bar_body(cpp)
    assert (
        'trace(std::string("combined"), (double)((a && !(b))));' in body
    ), body


def test_transpile_pragma_expression_with_function_call():
    """Pine function calls inside the expression go through the same
    call dispatcher as everywhere else — math.* in particular maps to
    std::* identifiers."""
    src = """//@version=6
strategy("FCall")
val = close
// @pf-trace abs_val=math.abs(val)
"""
    cpp = transpile(src, check_support=False)
    body = _on_bar_body(cpp)
    # The exact function lowering uses runtime helpers (e.g. std::abs);
    # we just assert the call shows up inside the trace cast.
    assert 'trace(std::string("abs_val"), (double)(' in body
    assert "abs_val" in body


def test_trace_only_change_binds_its_source_and_length():
    cpp = transpile("""//@version=6
strategy("Trace change")
// @pf-trace delta=ta.change(source=close[1], length=2)
""")
    body = _on_bar_body(cpp)
    before, trace = body.split("if (trace_enabled_)", 1)
    assert "unsupported: ta.change" not in trace
    (member,) = re.findall(r"ta::Change (_ta_change_\d+);", cpp)
    assert f"{member}." not in before
    assert f"{member}.compute(_s_close[1], 2)" in trace
    assert f"{member}.recompute(_s_close[1], 2)" in trace
    assert "Series<double> _s_close;" in cpp


def test_trace_change_uses_the_helper_body_of_each_call():
    cpp = transpile("""//@version=6
strategy("Trace arguments")
twice(x) => x * 2
// @pf-trace whole=ta.change(twice(2))
// @pf-trace fraction=ta.change(twice(0.75))
""")
    trace = _on_bar_body(cpp).split("if (trace_enabled_)", 1)[1]
    assert "twice_cs0(2)" in trace and "twice_cs1(0.75)" in trace
    # expectation corrected: int64_t -> double for the body that gets 2, because one
    # parameter has one kind of number, and 0.75 has a fraction
    # (docs/reference/known-codegen-quirks.md, 9).
    assert "twice_cs0(double x)" in cpp
    assert "twice_cs1(double x)" in cpp


def test_trace_only_sum_has_a_window_of_its_own():
    cpp = transpile("""//@version=6
strategy("Trace sum")
// @pf-trace total=math.sum(close, 5)
""")
    before, trace = _on_bar_body(cpp).split("if (trace_enabled_)", 1)
    (member,) = re.findall(r"PineFixedMathSum\s+(_ta_sum_\w+);", cpp)
    assert f"{member}." not in before
    assert f"{member}.compute(" in trace and f"{member}.recompute(" in trace


def _trace_refusal(expression):
    with pytest.raises(CompileError) as caught:
        transpile(f'//@version=6\nstrategy("Trace refusal")\n// @pf-trace wrong={expression}\n',
                  filename="trace.pine")
    diagnostic, = caught.value.diagnostics
    return diagnostic


def test_trace_of_an_unknown_function_names_it():
    diagnostic = _trace_refusal("ta.smaa(close, 3)")
    assert diagnostic.code == "PF-E5108"
    assert diagnostic.message == "Could not find function or function reference 'ta.smaa'"
    # 19 characters stand before the name, which has 7.
    assert diagnostic.location == SourceLocation("trace.pine", 3, 20, 27)


HOURLY = 'request.security(syminfo.tickerid, "60", close)'


# expectation corrected: "Internal error: no value lowering for AST node" -> PF-E3135, because the
# head of pineforge_codegen/pragmas.py calls such a request an error and says what to trace instead.
# The requests for recorded data gave na without a word.
@pytest.mark.parametrize("expression", [
    pytest.param(HOURLY, id="security"),
    pytest.param(f"{HOURLY} + 1", id="in-a-sum"),
    pytest.param(f"nz({HOURLY})", id="in-nz"),
    pytest.param(f"{HOURLY}[1]", id="an-earlier-value"),
    pytest.param('array.size(request.security_lower_tf(syminfo.tickerid, "1", close))',
                 id="security_lower_tf"),
    pytest.param("request.dividends(syminfo.tickerid)", id="dividends"),
    pytest.param("request.earnings(syminfo.tickerid)", id="earnings"),
    pytest.param("request.splits(syminfo.tickerid, splits.numerator)", id="splits"),
    pytest.param('request.financial(syminfo.tickerid, "TOTAL_REVENUE", "FQ")', id="financial"),
    pytest.param("ta.sma(request.dividends(syminfo.tickerid), 3)", id="dividends-in-an-indicator"),
])
def test_trace_of_a_request_without_a_value_there_is_refused(expression):
    diagnostic = _trace_refusal(expression)
    assert (diagnostic.code, diagnostic.message, diagnostic.hint) == (
        "PF-E3135", "This request can't stand in a @pf-trace comment.",
        "Give the request a variable in the script and trace that variable.")
    # 19 characters stand before the expression.
    start, end = re.search(r"request\.\w+", expression).span()
    assert diagnostic.location == SourceLocation("trace.pine", 3, 20 + start, 20 + end)


@pytest.mark.parametrize("lines, expression, read", [
    pytest.param("", f"ta.sma({HOURLY}, 3)", "_req_sec_0", id="in-an-indicator"),
    pytest.param("", f"ta.change({HOURLY})", "_req_sec_0", id="in-a-change"),
    pytest.param("twice(x) => x * 2\n", f"twice({HOURLY})", "_req_sec_0", id="in-a-function"),
    pytest.param("before(x) => x[1]\n", f"before({HOURLY})", "_req_sec_0",
                 id="in-a-function-with-a-past"),
    pytest.param("", 'request.currency_rate("USD", "USD")', "request_currency_rate(",
                 id="a-currency-rate"),
    pytest.param(f"hourly = {HOURLY}\n", "hourly", "hourly", id="a-variable-that-holds-it"),
])
def test_trace_of_a_request_with_its_value_is_taken(lines, expression, read):
    cpp = transpile(f'//@version=6\nstrategy("Trace")\n{lines}// @pf-trace traced={expression}\n')
    trace = _on_bar_body(cpp).split("if (trace_enabled_)", 1)[1]
    assert read in trace, trace


def test_transpile_pragma_time_call_defines_its_session_day_shim():
    """A ``time(tf)`` / ``time_close(tf)`` read only inside a pragma lowers
    to ``pine_time`` / ``pine_time_close`` with the
    ``PF_PINE_TIME_SESSION_DAY_ARGS`` tail, so the prelude defines that
    macro even when the script body calls neither (#602). Left undefined,
    the tail is a bare identifier and the C++ fails with ``expected ')'``.
    """
    src = """//@version=6
strategy("PragmaTime")
x = close
// @pf-trace d_open=time("D")
// @pf-trace h_close=time_close("240")
"""
    cpp = transpile(src, check_support=False)
    body = _on_bar_body(cpp)
    assert "PF_PINE_TIME_SESSION_DAY_ARGS(syminfo_.timezone, syminfo_.session)" in body, body
    assert "#define PF_PINE_TIME_SESSION_DAY_ARGS(tz, sess) , tz, sess" in cpp, cpp[:2000]


def test_transpile_is_deterministic_across_runs():
    """Same source -> same generated trace block (no hashing /
    iteration-order surprises). Catches accidental dict ordering bugs
    in the pragma pipeline."""
    src = """//@version=6
strategy("Det")
// @pf-trace one=close
// @pf-trace two=open
// @pf-trace three=high
"""
    a = transpile(src, check_support=False)
    b = transpile(src, check_support=False)
    assert a == b
