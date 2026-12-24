"""Requested-context TA history with offsets made of inputs.

The TA value and its history must both live on the request.security clock.  A
runtime input offset is legal Pine v6, but it still needs the same declaration,
completion-gated push, and reset lifecycle as a literal positive offset.
Any other offset is worked out on the requested bar.
"""

from __future__ import annotations

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.errors import CompileError, Level, Phase
from tests._compile import compile_cpp, run_emitted_tu
from tests.test_history_on_requested_bars import _hours
from tests.test_requested_loop_state import _bars, _request_run, NA
from tests.test_security_helper_local_var import _compile_and_run


SOURCE = """//@version=6
strategy("security dynamic TA offset")
k = input.int(2, "Offset")
x = request.security(syminfo.tickerid, "60", ta.ema(close, 5)[k], lookahead=barmerge.lookahead_off)
if not na(x) and close > x
    strategy.entry("L", strategy.long)
"""


def _eval_body(cpp: str) -> str:
    start = cpp.index("void _eval_security_0(")
    end = cpp.index("void evaluate_security(", start)
    return cpp[start:end]


def _assert_requested_history_lifetime(cpp: str):
    # A missing chart publication is not a new run.
    clear = cpp.split("void clear_security(int sec_id)", 1)[1].split("\n    }", 1)[0]
    assert "_req_sec_0 = na<double>();" in clear
    assert "_sec0__ta_ema_1_hist" not in clear
    prepare = cpp.split("void prepare_script_run(", 1)[1].split("\n    }", 1)[0]
    assert "this->_sec0__ta_ema_1_hist = " in prepare


def test_input_int_ta_offset_uses_complete_htf_history_and_reset():
    cpp = transpile(SOURCE)
    body = _eval_body(cpp)

    # A: admit the override-aware integer offset and lower 0/current vs past.
    assert 'int _hidx = (int)(get_input_int("Offset", 2));' in body
    # get_input_int can represent Pine's int-na sentinel (INT_MIN) through a
    # host override, so guard it explicitly before ``_hidx - 1`` can overflow.
    assert "if (is_na(_hidx) || _hidx < 0) return na<double>();" in body
    assert "return (_hidx == 0) ? _secval_0 : _sec0__ta_ema_1_hist[_hidx - 1];" in body

    # Existing invariant: read prior history before one completed HTF value is
    # committed.  A chart-bar/tick clock would silently shift every offset.
    assign = body.index("_req_sec_0 = ([&]() -> double")
    guard = body.index("if (is_complete) {", assign)
    push = body.index("_sec0__ta_ema_1_hist.push(_secval_0);", guard)
    assert assign < guard < push
    assert "is_first_tick_" not in body
    assert "_hist_call" not in body

    # B: a dynamic offset keeps TradingView's limit, 5000 bars back and the
    # current one. A source max_bars_back directive is covered separately below.
    assert "Series<double> _sec0__ta_ema_1_hist{5001};" in cpp
    # Derived from the one history rule: a gap clears the published value, not the requested history,
    # as main already does for a foreign symbol; no TradingView reading (probe row :2).
    _assert_requested_history_lifetime(cpp)


def test_input_int_ta_offset_cpp_compiles_against_engine_headers():
    compile_cpp(transpile(SOURCE), label="security_ta_input_history_offset")


def test_dynamic_offsets_match_literal_offsets_on_requested_context_clock():
    src = """//@version=6
strategy("dynamic versus literal requested-context offsets")
k0 = input.int(0, "K0")
k1 = input.int(1, "K1")
k2 = input.int(2, "K2")
d0 = request.security(syminfo.tickerid, "2", ta.ema(close, 5)[k0])
l0 = request.security(syminfo.tickerid, "2", ta.ema(close, 5)[0])
d1 = request.security(syminfo.tickerid, "2", ta.ema(close, 5)[k1])
l1 = request.security(syminfo.tickerid, "2", ta.ema(close, 5)[1])
d2 = request.security(syminfo.tickerid, "2", ta.ema(close, 5)[k2])
l2 = request.security(syminfo.tickerid, "2", ta.ema(close, 5)[2])
outD0 = d0
outL0 = l0
outD1 = d1
outL1 = l1
outD2 = d2
outL2 = l2
plot(outD0)
"""
    driver = r"""
#include <iomanip>
#include <iostream>
int main() {
    GeneratedStrategy strategy;
    // 16 bars give 8 requested bars; TradingView's EMA(5) is na until 5 requested samples (engine #1192) and the offsets read up to 2 back.
    Bar bars[] = {
        Bar{1.0, 1.0, 1.0, 1.0, 1.0, 0},
        Bar{2.0, 2.0, 2.0, 2.0, 1.0, 60000},
        Bar{4.0, 4.0, 4.0, 4.0, 1.0, 120000},
        Bar{8.0, 8.0, 8.0, 8.0, 1.0, 180000},
        Bar{16.0, 16.0, 16.0, 16.0, 1.0, 240000},
        Bar{32.0, 32.0, 32.0, 32.0, 1.0, 300000},
        Bar{64.0, 64.0, 64.0, 64.0, 1.0, 360000},
        Bar{128.0, 128.0, 128.0, 128.0, 1.0, 420000},
        Bar{256.0, 256.0, 256.0, 256.0, 1.0, 480000},
        Bar{512.0, 512.0, 512.0, 512.0, 1.0, 540000},
        Bar{1024.0, 1024.0, 1024.0, 1024.0, 1.0, 600000},
        Bar{2048.0, 2048.0, 2048.0, 2048.0, 1.0, 660000},
        Bar{4096.0, 4096.0, 4096.0, 4096.0, 1.0, 720000},
        Bar{8192.0, 8192.0, 8192.0, 8192.0, 1.0, 780000},
        Bar{16384.0, 16384.0, 16384.0, 16384.0, 1.0, 840000},
        Bar{32768.0, 32768.0, 32768.0, 32768.0, 1.0, 900000},
    };
    strategy.run(bars, 16, "1", "1");
    std::cout << std::setprecision(17)
              << strategy.outD0 << " " << strategy.outL0 << " "
              << strategy.outD1 << " " << strategy.outL1 << " "
              << strategy.outD2 << " " << strategy.outL2 << "\n";
    return 0;
}
"""
    values = tuple(
        float(value)
        for value in _compile_and_run(transpile(src) + driver).split()
    )
    assert values[0] == values[1]
    assert values[2] == values[3]
    assert values[4] == values[5]


@pytest.mark.parametrize("offset, slots", [
    # A directive adds bars to a written offset and takes none from a dynamic one.
    ("2", 2048),
    ("k", 5001),
])
def test_ta_offset_beside_an_explicit_max_bars_back_over_500(offset, slots):
    cpp = transpile(SOURCE.replace(
        'strategy("security dynamic TA offset")',
        'strategy("security dynamic TA offset", max_bars_back=2048)',
    ).replace("[k]", f"[{offset}]"))
    assert f"Series<double> _sec0__ta_ema_1_hist{{{slots}}};" in cpp


def test_input_int_ta_offset_follows_immutable_alias_chain():
    cpp = transpile(SOURCE.replace(
        'x = request.security(syminfo.tickerid, "60", ta.ema(close, 5)[k],',
        'offsetAlias = k\n'
        'x = request.security(syminfo.tickerid, "60", ta.ema(close, 5)[offsetAlias],',
    ))
    body = _eval_body(cpp)
    assert 'get_input_int("Offset", 2)' in body
    assert "_sec0__ta_ema_1_hist[_hidx - 1]" in body


def test_input_int_ta_offset_inside_helper_gets_full_history_lifecycle():
    # A+B+C compose: runtime admission, dynamic registration, and helper reach.
    src = """//@version=6
strategy("helper dynamic TA offset")
requestedEma(int idx) =>
    ta.ema(close, 5)[idx]
k = input.int(2, "Offset")
x = request.security(syminfo.tickerid, "60", requestedEma(k))
plot(x)
"""
    cpp = transpile(src)
    body = _eval_body(cpp)
    assert "Series<double> _sec0__ta_ema_1_hist{5001};" in cpp
    assert 'int _hidx = get_input_int("Offset", 2);' in body
    assert "_sec0__ta_ema_1_hist.push(_secval_0);" in body
    # Derived from the one history rule: a gap clears the published value, not the requested history,
    # as main already does for a foreign symbol; no TradingView reading (probe row :3).
    _assert_requested_history_lifetime(cpp)


def test_helper_literal_ta_offset_gets_full_history_lifecycle_and_compiles():
    # C is independently useful even with A/B off: the old declaration prepass
    # did not enter helper bodies, so this already-supported literal form
    # transpiled to an undeclared ``_hist`` member and failed native compile.
    src = """//@version=6
strategy("helper literal TA offset")
requestedEma() =>
    ta.ema(close, 5)[1]
x = request.security(syminfo.tickerid, "60", requestedEma())
plot(x)
"""
    cpp = transpile(src)
    body = _eval_body(cpp)
    assert "Series<double> _sec0__ta_ema_1_hist;" in cpp
    assert "_req_sec_0 = _sec0__ta_ema_1_hist[0];" in body
    assert "_sec0__ta_ema_1_hist.push(_secval_0);" in body
    # Derived from the one history rule: a gap clears the published value, not the requested history,
    # as main already does for a foreign symbol; no TradingView reading (probe row :4).
    _assert_requested_history_lifetime(cpp)
    compile_cpp(cpp, label="security_helper_literal_ta_history_offset")


def test_input_int_ta_offset_through_global_expression_alias_gets_storage():
    src = """//@version=6
strategy("global expression dynamic TA offset")
k = input.int(2, "Offset")
shifted = ta.ema(close, 5)[k]
x = request.security(syminfo.tickerid, "60", shifted)
plot(x)
"""
    cpp = transpile(src)
    body = _eval_body(cpp)
    assert "Series<double> _sec0__ta_ema_1_hist{5001};" in cpp
    assert "_sec0__ta_ema_1_hist[_hidx - 1]" in body
    assert "_sec0__ta_ema_1_hist.push(_secval_0);" in body


def test_helper_literal_zero_does_not_allocate_unused_history():
    src = """//@version=6
strategy("helper zero TA offset")
requestedEma(int idx) =>
    ta.ema(close, 5)[idx]
x = request.security(syminfo.tickerid, "60", requestedEma(0))
plot(x)
"""
    cpp = transpile(src)
    body = _eval_body(cpp)
    assert "_req_sec_0 = _secval_0;" in body
    assert "_sec0__ta_ema_1_hist" not in cpp


def test_global_alias_is_not_captured_by_same_named_helper_parameter():
    src = """//@version=6
strategy("global alias lexical provenance")
k = input.int(2, "Offset")
offsetAlias = k
requestedEma(int k) =>
    ta.ema(close, 5)[offsetAlias]
x = request.security(syminfo.tickerid, "60", requestedEma(0))
plot(x)
"""
    cpp = transpile(src)
    body = _eval_body(cpp)
    assert 'int _hidx = (int)(get_input_int("Offset", 2));' in body
    assert "_sec0__ta_ema_1_hist[_hidx - 1]" in body
    assert "_sec0__ta_ema_1_hist.push(_secval_0);" in body


def test_global_ta_expression_is_not_captured_by_helper_parameter():
    src = """//@version=6
strategy("global TA expression lexical provenance")
k = input.int(2, "Offset")
shifted = ta.ema(close, 5)[k]
requested(int k) =>
    shifted
x = request.security(syminfo.tickerid, "60", requested(0))
plot(x)
"""
    cpp = transpile(src)
    body = _eval_body(cpp)
    assert 'int _hidx = (int)(get_input_int("Offset", 2));' in body
    assert "_sec0__ta_ema_1_hist[_hidx - 1]" in body
    assert "_sec0__ta_ema_1_hist.push(_secval_0);" in body
    compile_cpp(cpp, label="security_global_ta_expr_lexical_provenance")


def test_nested_helper_global_input_is_not_captured_by_outer_parameter():
    src = """//@version=6
strategy("nested helper lexical provenance")
k = input.int(2, "Offset")
inner() =>
    ta.ema(close, 5)[k]
outer(int k) =>
    inner()
x = request.security(syminfo.tickerid, "60", outer(0))
plot(x)
"""
    cpp = transpile(src)
    body = _eval_body(cpp)
    assert 'int _hidx = (int)(get_input_int("Offset", 2));' in body
    assert "_sec0__ta_ema_1_hist[_hidx - 1]" in body
    assert "_sec0__ta_ema_1_hist.push(_secval_0);" in body
    compile_cpp(cpp, label="security_nested_helper_global_input_provenance")


def test_nested_helper_global_ta_series_is_not_captured_by_outer_parameter():
    src = """//@version=6
strategy("nested helper global TA series provenance")
v = ta.ema(close, 5)
inner() =>
    v[1]
outer(float v) =>
    inner()
x = request.security(syminfo.tickerid, "60", outer(close))
plot(x)
"""
    cpp = transpile(src)
    body = _eval_body(cpp)
    assert "_req_sec_0 = _sec0__ta_ema_1_hist[0];" in body
    assert "_sec0__ta_ema_1_hist.push(_secval_0);" in body
    assert "_req_sec_0 = _sec_close_hist_0[0];" not in body
    compile_cpp(cpp, label="security_nested_helper_global_ta_provenance")


def test_global_ta_alias_keeps_helper_local_index_lifecycle():
    src = """//@version=6
strategy("global TA alias helper-local offset")
v = ta.ema(close, 5)
requested(int idx) =>
    v[idx]
chartControl = requested(1)
k = input.int(2, "Offset")
x = request.security(syminfo.tickerid, "60", requested(k))
plot(x + chartControl)
"""
    cpp = transpile(src)
    body = _eval_body(cpp)
    assert 'int _hidx = get_input_int("Offset", 2);' in body
    assert "_sec0__ta_ema_1_hist[_hidx - 1]" in body
    assert "_sec0__ta_ema_1_hist.push(_secval_0);" in body
    compile_cpp(cpp, label="security_global_ta_alias_helper_local_offset")


def test_nested_helper_global_scalar_is_not_captured_by_outer_parameter():
    src = """//@version=6
strategy("nested helper global scalar provenance")
g = 7
inner() =>
    g
outer(float g) =>
    inner()
x = request.security(syminfo.tickerid, "60", outer(close))
plot(x)
"""
    body = _eval_body(transpile(src))
    assert "_req_sec_0 = 7;" in body
    assert "_req_sec_0 = bar.close;" not in body


def test_containing_udf_parameter_cannot_capture_same_named_global_input():
    # The offset is the number of the hour, so each hour reads the first
    # one's close. The script's k would read two hours back: na, na, 7, 3, 9.
    src = """//@version=6
strategy("containing helper parameter shadow")
k = input.int(2, "Global offset")
requested(int k) =>
    request.security(syminfo.tickerid, "60", ta.sma(close, 1)[k])
x = requested(bar_index)
plot(x)
"""
    assert _hours(src, "security_containing_udf_offset_beside_a_global") == [7, 7, 7, 7, 7]


# The request uses the caller's input directly.
# expectation corrected: (int)(get_input_int(...)) -> get_input_int(...) in three tests,
# because an input is never missing, so its whole number is taken as it is
# (docs/reference/known-codegen-quirks.md, 9).
def test_containing_udf_parameter_resolves_unique_input_callsite():
    src = """//@version=6
strategy("containing helper input offset")
requested(int idx) =>
    request.security(syminfo.tickerid, "60", ta.ema(close, 5)[idx])
k = input.int(2, "Offset")
x = requested(k)
plot(x)
"""
    cpp = transpile(src)
    body = _eval_body(cpp)
    assert 'int _hidx = get_input_int("Offset", 2);' in body
    assert body.count('get_input_int("Offset", 2)') == 1
    assert "_sec0__ta_ema_1_hist[_hidx - 1]" in body
    assert "_sec0__ta_ema_1_hist.push(_secval_0);" in body
    compile_cpp(cpp, label="security_containing_udf_input_history_offset")


def test_containing_udf_parameter_resolves_uniform_input_callsites():
    src = """//@version=6
strategy("uniform containing helper input offset")
requested(int idx) =>
    request.security(syminfo.tickerid, "60", ta.ema(close, 5)[idx])
k = input.int(2, "Offset")
x = requested(k)
y = requested(k)
plot(x + y)
"""
    cpp = transpile(src)
    assert cpp.count('get_input_int("Offset", 2)') >= 2
    assert "_sec0__ta_ema_1_hist[_hidx - 1]" in cpp
    compile_cpp(cpp, label="security_uniform_udf_input_history_offset")


# A named argument gives the request the same input as a positional one.
def test_containing_udf_parameter_resolves_keyword_input_callsite():
    src = """//@version=6
strategy("keyword containing helper input offset")
requested(int idx) =>
    request.security(syminfo.tickerid, "60", ta.ema(close, 5)[idx])
k = input.int(2, "Offset")
x = requested(idx=k)
plot(x)
"""
    cpp = transpile(src)
    body = _eval_body(cpp)
    assert 'int _hidx = get_input_int("Offset", 2);' in body
    assert body.count('get_input_int("Offset", 2)') == 1
    compile_cpp(cpp, label="security_keyword_udf_input_history_offset")


@pytest.mark.parametrize("calls", [
    "x = requested(k + 1)\n",
    "n = math.round(k * 1.5)\nx = requested(n)\n",
    "x = requested(k + 1)\ny = requested(k + 1)\n",
], ids=["sum", "named-rounded-product", "one-sum-at-two-calls"])
def test_containing_udf_parameter_takes_any_int_made_of_inputs(calls: str):
    # k is 1, so each call passes 2. An average of one close is that close:
    # the hours end at 7, 3, 9, 4 and 10.
    src = f'''//@version=6
strategy("containing helper computed offset")
requested(int idx) =>
    request.security(syminfo.tickerid, "60", ta.sma(close, 1)[idx])
k = input.int(1, "Offset")
{calls}plot(x)
'''
    output = _request_run(src, "closed", "security_containing_udf_computed_history_offset")
    evaluations = [line.split() for line in output.splitlines()]
    assert [
        float(value) for run, _time, complete, _close, value in evaluations
        if (run, complete) == ("closed", "1")
    ] == pytest.approx([NA, NA, 7.0, 3.0, 9.0], nan_ok=True)


def test_containing_udf_mixed_callsites_get_a_request_each():
    # Each call's offset reaches a request of its own (security_contexts),
    # the input declared after the helper too: it was refused, as the
    # analyzer's one binding of the parameter cannot hold both.
    src = """//@version=6
strategy("mixed containing helper input offset")
requested(int idx) =>
    request.security(syminfo.tickerid, "60", ta.ema(close, 5)[idx])
k = input.int(2, "Offset")
x = requested(k)
y = requested(1)
plot(x + y)
"""
    cpp = transpile(src)
    assert 'int _hidx = get_input_int("Offset", 2);' in _eval_body(cpp)
    second = cpp[cpp.index("void _eval_security_1("):cpp.index("void evaluate_security(")]
    assert "_req_sec_1 = _sec1__ta_ema_2_hist[0];" in second
    compile_cpp(cpp, label="security_mixed_udf_input_history_offset")


@pytest.mark.parametrize(
    "reassignment",
    ["idx := 1", "idx := int(close)"],
    ids=["literal-reassignment", "series-reassignment"],
)
def test_containing_udf_offset_rejects_parameter_reassignment(
    reassignment: str,
):
    src = f'''//@version=6
strategy("reassigned containing helper offset")
requested(int idx) =>
    {reassignment}
    request.security(syminfo.tickerid, "60", ta.ema(close, 5)[idx])
k = input.int(2, "Offset")
x = requested(k)
plot(x)
'''
    with pytest.raises(CompileError) as caught:
        transpile(src, filename="reassigned-offset.pine")
    assert len(caught.value.diagnostics) == 1
    diagnostic = caught.value.diagnostics[0]
    assert diagnostic.code == "PF-E2059"
    assert diagnostic.message == "Function parameter 'idx' cannot be reassigned."
    assert diagnostic.level is Level.ERROR
    assert diagnostic.phase is Phase.ANALYZER
    assert diagnostic.location.file == "reassigned-offset.pine"
    # Two header lines and the signature precede idx after four spaces.
    assert (diagnostic.location.line, diagnostic.location.col) == (4, 5)


def test_containing_udf_offset_rejects_parameter_reassignment_after_request():
    src = """//@version=6
strategy("post-use reassigned containing helper offset")
requested(int idx) =>
    out = request.security(syminfo.tickerid, "60", ta.ema(close, 5)[idx])
    idx := 1
    out
k = input.int(2, "Offset")
x = requested(k)
plot(x)
"""
    with pytest.raises(CompileError) as caught:
        transpile(src, filename="post-use-offset.pine")
    assert len(caught.value.diagnostics) == 1
    diagnostic = caught.value.diagnostics[0]
    assert diagnostic.code == "PF-E2059"
    assert diagnostic.message == "Function parameter 'idx' cannot be reassigned."
    assert diagnostic.level is Level.ERROR
    assert diagnostic.phase is Phase.ANALYZER
    assert diagnostic.location.file == "post-use-offset.pine"
    # The request occupies line 4; the following write has four leading spaces.
    assert (diagnostic.location.line, diagnostic.location.col) == (5, 5)


@pytest.mark.parametrize(
    "shadow",
    [
        "int idx = 1",
        "[idx, other] = if true\n            [1, 2]\n        else\n            [2, 1]",
    ],
    ids=["block-local", "tuple-local"],
)
def test_containing_udf_parameter_cannot_capture_a_name_of_the_block(shadow: str):
    # The block's own name reads one hour back, the argument would read two. An
    # average of one close is that close: 7, 3, 9, 4 and 10.
    src = f'''//@version=6
strategy("shadowed containing helper offset")
requested(int idx) =>
    float out = na
    if close > open
        {shadow}
        out := request.security(syminfo.tickerid, "60", ta.sma(close, 1)[idx])
    out
k = input.int(2, "Offset")
x = requested(k)
plot(x)
'''
    assert _hours(src, "security_shadowed_udf_offset") == pytest.approx(
        [NA, 7, 3, 9, 4], nan_ok=True)


def test_a_name_of_a_block_cannot_capture_same_named_global_input():
    # The number of the hour reads the first hour's close, the input would read
    # two hours back.
    src = """//@version=6
strategy("local offset shadow")
k = input.int(2, "Global offset")
float x = na
if close > open
    k = bar_index
    x := request.security(syminfo.tickerid, "60", ta.sma(close, 1)[k])
plot(x)
"""
    assert _hours(src, "security_block_offset_beside_a_global") == [7, 7, 7, 7, 7]


def test_a_loop_counter_cannot_capture_same_named_global_input():
    # expectation corrected: "TA history index must be a literal integer" -> PF-E3130, because
    # TradingView refuses the counter in the expression of a request (recorded on 2026-12-24,
    # CE10052).
    src = """//@version=6
strategy("local offset shadow")
k = input.int(2, "Global offset")
for k = 0 to 1
    x = request.security(syminfo.tickerid, "60", ta.ema(close, 5)[k])
"""
    with pytest.raises(CompileError) as refused:
        transpile(src)
    [found] = refused.value.diagnostics
    assert (found.code, found.args, found.location.line) == ("PF-E3130", {"name": "k"}, 5)


@pytest.mark.parametrize("index, values", [
    ("idx", [NA, NA, 7, 3, 9]), ("1", [NA, 7, 3, 9, 4]),
], ids=["dynamic", "literal"])
def test_multistatement_helper_keeps_its_ta_history(index: str, values: list[float]):
    # An average of one close is that close: 7, 3, 9, 4 and 10.
    src = f'''//@version=6
strategy("linear helper TA history")
requestedSma(int idx) =>
    unrelated = 1
    ta.sma(close, 1)[{index}]
k = input.int(2, "Offset")
x = request.security(syminfo.tickerid, "60", requestedSma(k))
plot(x)
'''
    assert _hours(src, "security_linear_helper_ta_history") == pytest.approx(values, nan_ok=True)


@pytest.mark.parametrize(
    "declaration,index,values",
    [
        # The number of the hour: always the first one.
        ("", "bar_index", [7, 7, 7, 7, 7]),
        # The fraction of an offset is cut off, as TradingView's recorded
        # trades show (tests/fixtures/open_items_tv/README.md, "A history
        # read at a fractional index").
        ('k = input.float(2.9, "Offset")', "k", [NA, NA, 7, 3, 9]),
        ('var int k = input.int(2, "Offset")', "k", [NA, NA, 7, 3, 9]),
        ('k = input.int(2, "Offset")\nk := 3', "k", [NA, NA, NA, 7, 3]),
    ],
)
def test_nonliteral_ta_offset_is_worked_out_on_the_requested_bar(
    declaration: str, index: str, values: list[float],
):
    # An average of one close is that close: 7, 3, 9, 4 and 10.
    src = f'''//@version=6
strategy("dynamic TA offset")
{declaration}
x = request.security(syminfo.tickerid, "60", ta.sma(close, 1)[{index}])
plot(x)
'''
    assert _hours(src, "security_nonliteral_ta_offset") == pytest.approx(values, nan_ok=True)


def test_input_arithmetic_ta_offset_is_lowered_in_the_requested_context():
    # A bar-invariant int over an input is a legal Pine history offset
    # (tests/test_e2e_security_history_index.py replays TradingView's tape).
    src = """//@version=6
strategy("input arithmetic TA offset")
k = input.int(2, "Offset")
x = request.security(syminfo.tickerid, "60", ta.ema(close, 5)[k + 1])
plot(x)
"""
    cpp = transpile(src)
    body = _eval_body(cpp)
    # 32 bits may not hold a setting plus 1. Recorded on TradingView: a whole
    # number has 64 bits, in a request too.
    assert '(static_cast<int64_t>(get_input_int("Offset", 2)) + 1)' in body
    assert "_sec0__ta_ema_1_hist[_hidx - 1]" in body
    assert "_sec0__ta_ema_1_hist.push(_secval_0);" in body
    compile_cpp(cpp, label="security_input_arithmetic_history_offset")


def test_negative_literal_ta_offset_is_rejected_loudly():
    # The TA history diagnostic names the read that would look ahead.
    src = """//@version=6
strategy("negative TA offset")
x = request.security(syminfo.tickerid, "60", ta.ema(close, 5)[-1])
plot(x)
"""
    with pytest.raises(CompileError, match=r"request\.security\(\) TA history index must be non-negative"):
        transpile(src)


@pytest.mark.parametrize("declaration, read", [
    ("lag = -1", "close[lag]"),
    ("total = high + low", "total[true ? -1 : 1]"),
    ("past() =>\n    total = high + low\n    total[-1]", "past()"),
    ("past(float value, int lag) => value[lag]", "past(close * 2.0, -1)"),
], ids=["bar-field", "variable", "local", "parameter"])
def test_known_negative_requested_offset_is_rejected(declaration, read):
    # Each read asks for the next bar, even when a name stands for the offset.
    src = f"""//@version=6
strategy("Requested history")
{declaration}
x = request.security(syminfo.tickerid, "60", {read})
plot(x)
"""
    with pytest.raises(
        CompileError, match=r"request\.security\(\) bar-field history index must be non-negative",
    ):
        transpile(src)


@pytest.mark.parametrize("choose_first", ["false", "true"])
def test_requested_offset_checks_only_the_selected_arm(choose_first):
    src = f"""//@version=6
strategy("Choosing an offset")
requested(int lag) => request.security(syminfo.tickerid, "60", ta.ema(close, 5)[lag])
x = requested({choose_first} ? 1 : -1)
plot(x)
"""
    # One bar back reads the last completed value; the other arm looks ahead.
    if choose_first == "true":
        assert "_sec0__ta_ema_1_hist[0]" in _eval_body(transpile(src))
    else:
        with pytest.raises(
            CompileError, match=r"request\.security\(\) TA history index must be non-negative",
        ):
            transpile(src)


def test_requested_offset_chosen_on_the_bar_keeps_the_range_check():
    src = """//@version=6
strategy("Offset chosen on the bar")
x = request.security(syminfo.tickerid, "60", close[barstate.isrealtime ? -1 : 1])
plot(x)
"""
    body = _eval_body(transpile(src))
    # Only a live read chooses -1. Check the chosen value before indexing the past.
    choice = body.index("stream_is_realtime()")
    guard = body.index('pine_runtime_error(std::string("History reference at line 3:', choice)
    assert guard < body.index("_sec0_hist_close[_hidx - 1]")


def _hour_ends(source):
    """Read the chart's result at the same hour ends in a backtest and live."""
    # Four chart bars per hour. Warm up through three hours at 8, so the
    # first EMA(3) is 8 and each later step halves the distance to the close.
    bars = _bars([close for close in (8, 8, 8, 12, 16, 20) for _ in range(4)], 15)
    driver = r"""
#include <iostream>
int main() {
    const Bar bars[] = {@BARS@};
    GeneratedStrategy live;
    if (!live.stream_begin(bars, 12, "15", "15")) return 1;
    for (int i = 12; i < 24; ++i) {
        if (!live.stream_push_bar(bars[i])) return 2;
        if ((i + 1) % 4 != 0) continue;
        GeneratedStrategy history;
        history.run(bars, i + 1, "15", "15");
        if (!history.last_error().empty()) return 3;
        std::cout << history.observed << ' ' << live.observed << '\n';
    }
    return live.stream_end() && live.last_error().empty() ? 0 : 4;
}
"""
    output = run_emitted_tu(transpile(source), driver.replace("@BARS@", bars),
                            opt="-O0", label="hourly history offsets")
    return [tuple(map(float, line.split())) for line in output.splitlines()]


@pytest.mark.parametrize("offset", ["barstate.isrealtime ? 1 : 0", "barstate.ishistory ? 0 : 1"])
@pytest.mark.parametrize("value, expected", [
    # Each pair is this hour's value over history and the previous hour's live.
    ("close", [(12, 8), (16, 12), (20, 16)]),
    # Starting at 8: (8 + 12) / 2 = 10, (10 + 16) / 2 = 13, then 16.5.
    ("ta.ema(close, 3)", [(10, 8), (13, 10), (16.5, 13)]),
])
def test_requested_offset_follows_the_run(offset, value, expected):
    src = f"""//@version=6
strategy("Hourly history")
x = request.security(syminfo.tickerid, "60", {value}[{offset}])
observed = x
plot(observed)
"""
    assert _hour_ends(src) == expected


def test_requested_and_chart_offsets_in_a_function_follow_the_run():
    src = """//@version=6
strategy("Two history offsets")
average(string tf, int length, int requestedBack, int chartBack) =>
    request.security(syminfo.tickerid, tf, ta.ema(close, length)[requestedBack])[chartBack]
hourBack = barstate.isrealtime ? 1 : 0
barBack = barstate.isrealtime ? 0 : 1
period = input.timeframe("60", "Timeframe")
lengthInput = input.int(3, "Length")
observed = average(period, lengthInput, hourBack, barBack)
plot(observed)
"""
    # At each hour end, [0] in the request and [1] on the chart still see
    # the previous hour's EMA. Live, [1] in the request and [0] on the chart
    # read that same EMA directly: 8, then (8 + 12) / 2, then (10 + 16) / 2.
    assert _hour_ends(src) == [(8, 8), (10, 10), (13, 13)]


@pytest.mark.parametrize("value, history", [
    ("close", "_sec0_hist_close"),
    ("ta.ema(close, 5)", "_sec0__ta_ema_1_hist"),
])
def test_requested_offset_keeps_the_larger_branch_through_a_parameter(value, history):
    src = f"""//@version=6
strategy("History for both offsets")
readAt(int i) => request.security(syminfo.tickerid, "60", {value}[i])
x = readAt(barstate.ishistory ? 0 : 600)
plot(x)
"""
    cpp = transpile(src)
    # The live branch needs 600 past slots plus the current one, even when
    # the historical branch reads only the current value.
    assert f"Series<double> {history}{{601}};" in cpp
    assert "stream_is_realtime()" in _eval_body(cpp)


@pytest.mark.parametrize("value", ["twice()", "part", "total"])
def test_requested_value_keeps_both_offsets(value):
    src = f"""//@version=6
strategy("Past values")
twice() => close * 2.0
pair() => [close, open]
[part, _] = pair()
total = high + low
past = barstate.isrealtime ? 600 : 1
x = request.security(syminfo.tickerid, "60", {value}[past])
plot(x)
"""
    cpp = transpile(src)
    # All three expressions need the current slot and the 600 before it.
    assert "Series<double> _sec0_expr_hist_0{601};" in cpp
    assert "stream_is_realtime()" in _eval_body(cpp)


def test_a_requested_argument_keeps_the_previous_live_value():
    src = """//@version=6
strategy("An argument on the requested bars")
past(float value) => value[barstate.isrealtime ? 1 : 0]
x = request.security(syminfo.tickerid, "60", past(close * 2.0))
observed = x
plot(observed)
"""
    # The argument is twice the hourly close: 16 at warmup, then 24, 32 and 40.
    assert _hour_ends(src) == [(24, 16), (32, 24), (40, 32)]
