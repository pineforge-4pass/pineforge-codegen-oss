"""Regression tests for TA constructor lengths derived from arithmetic over
inputs and from function-local / parameter expressions.

Bug history: when a ``ta.*`` length argument was not a literal or a direct
input alias — i.e. arithmetic over an input/const (``wilderLen = rsiLen*2-1``)
or a function-local / parameter-derived length (``wp = sf*2-1``; a helper
``f(src,_len) => ta.sma(src,_len)``) — the transpiler silently emitted a TA
constructor period of 1 with no overwriting runtime reset. The smoother then
degenerated to a no-op, producing a wrong indicator and wrong signals.

These tests pin the three faithful behaviors:
  1. class-scope arithmetic over an input folds the ctor-init to the literal
     AND emits an override-aware runtime reset;
  2. function-local / parameter-derived lengths (including a length threaded
     through a nested user-function call) resolve to the real input;
  3. a legitimate input that genuinely defaults to 1 stays period 1;
and the guardrail: a genuinely-unresolvable computed length raises instead of
silently emitting period 1.
"""

import math
import re

import pytest

from pineforge_codegen import transpile, transpile_full
from pineforge_codegen.errors import CompileError
from tests import _series_sma_oracle as oracle
from tests._compile import run_emitted_tu
from tests.test_codegen_ta_dynamic_length import _members, _set_up


def _ctor_period(cpp: str, member: str) -> str:
    """Return the ctor-init period for a TA member, e.g. ``_ta_ema_9`` -> '27'."""
    m = re.search(rf"\b{re.escape(member)}\(([^)]*)\)", cpp)
    assert m, f"{member} not found in initializer list"
    return m.group(1).strip()


def _reset_line(cpp: str, member: str) -> str:
    """Return the runtime-reset assignment for a TA member (the line that
    overwrites the ctor placeholder under ``!_ta_initialized_``)."""
    for ln in cpp.splitlines():
        s = ln.strip()
        if s.startswith(f"{member} = ") and s.endswith(";"):
            return s
    return ""


# ---------------------------------------------------------------------------
# 1. Class-scope arithmetic over an input  (wilderLen = rsiLen * 2 - 1)
# ---------------------------------------------------------------------------

def test_class_scope_arithmetic_over_input_length():
    src = """//@version=6
strategy("derived-class-scope")
rsiLen = input.int(14, "RSI Length")
wilderLen = rsiLen * 2 - 1
src = ta.ema(close, wilderLen)
plot(src)
"""
    cpp = transpile(src)
    # Find the EMA member sized by wilderLen.
    members = re.findall(r"(_ta_ema_\d+)\(", cpp)
    assert members, "no EMA member emitted"
    # The wilderLen-sized EMA folds to 14*2-1 = 27 in the init list.
    sized = [m for m in members if _ctor_period(cpp, m) == "27"]
    assert sized, f"expected an EMA with ctor period 27, got {[(_m, _ctor_period(cpp, _m)) for _m in members]}"
    member = sized[0]
    # And the runtime reset re-derives it from the (possibly overridden) input.
    reset = _reset_line(cpp, member)
    assert 'get_input_int("RSI Length", 14)' in reset
    # Reset lowers through the expression visitor, which parenthesizes operands
    # (grouping preserved: ``(rsiLen * 2) - 1``, not a flattened infix string).
    # 32 bits may not hold the product. Recorded on TradingView: a whole number
    # has 64 bits, 100000 * 100000 is exact.
    assert '(static_cast<int64_t>(get_input_int("RSI Length", 14)) * 2) - 1' in reset
    assert "pineforge::source::PineEma(1)" not in reset  # must NOT be the silent no-op


# ---------------------------------------------------------------------------
# 2a. Function-local derived length  (qqeCalc: wp = sf * 2 - 1)
# ---------------------------------------------------------------------------

def test_function_local_derived_length():
    src = """//@version=6
strategy("derived-func-local")
rsiSmooth = input.int(5, "Smooth EMA Length")
qqeCalc(int sf) =>
    wp = sf * 2 - 1
    ta.ema(ta.ema(close, wp), wp)
out = qqeCalc(rsiSmooth)
plot(out)
"""
    cpp = transpile(src)
    members = re.findall(r"(_ta_ema_\d+)\(", cpp)
    # sf = 5 -> wp = 9. The wp-sized EMAs must be period 9, not 1.
    sized = [m for m in members if _ctor_period(cpp, m) == "9"]
    assert len(sized) >= 2, (
        f"expected >=2 EMAs with ctor period 9, got "
        f"{[(_m, _ctor_period(cpp, _m)) for _m in members]}"
    )
    for m in sized:
        reset = _reset_line(cpp, m)
        assert 'get_input_int("Smooth EMA Length", 5)' in reset
        # In 64 bits, as in test_class_scope_arithmetic_over_input_length.
        assert '(static_cast<int64_t>(get_input_int("Smooth EMA Length", 5)) * 2) - 1' in reset
    assert "pineforge::source::PineEma(1)" not in cpp


# ---------------------------------------------------------------------------
# 2b. Length threaded through a NESTED user-function call
#     f_basisMa(src, _len) => ta.sma(src, _len)   called from f_bbwp(_bbwLen)
# ---------------------------------------------------------------------------

def test_nested_user_func_param_length():
    src = """//@version=6
strategy("derived-nested-param")
i_bbwLen = input.int(7, "BBW Basis Length")
f_basisMa(float _src, int _len) =>
    ta.sma(_src, _len)
f_bbwp(float _price, int _bbwLen) =>
    f_basisMa(_price, _bbwLen) + ta.stdev(_price, _bbwLen)
out = f_bbwp(close, i_bbwLen)
plot(out)
"""
    cpp = transpile(src)
    # The SMA inside f_basisMa must be sized by the real input (7), not 1.
    sma_members = re.findall(r"(_ta_sma_\d+)\(", cpp)
    assert sma_members
    sized = [m for m in sma_members if _ctor_period(cpp, m) == "7"]
    assert sized, (
        f"nested SMA length not resolved; got "
        f"{[(_m, _ctor_period(cpp, _m)) for _m in sma_members]}"
    )
    reset = _reset_line(cpp, sized[0])
    assert 'get_input_int("BBW Basis Length", 7)' in reset
    assert "PineFixedSma(1)" not in cpp


# ---------------------------------------------------------------------------
# 2c. Length threaded through TWO levels of nested user functions whose
#     call site passes an INLINE input() call (no intermediate var name).
#     Mirrors the quantbyboji DMI/ADX pattern:
#       dirmov(len) => ta.rma(ta.tr, len)
#       adx(dilen, adxlen) => dirmov(dilen); ta.rma(x, adxlen)
#       sig = adx(input(15), input(15))
#     The ctor args must resolve to input-backed reset expressions
#     (get_input_int(..., 15)), never to the bare parameter name ``len``
#     or the unresolved call spelling ``input(15)``.
# ---------------------------------------------------------------------------

def test_nested_user_func_inline_input_length():
    src = """//@version=6
strategy("derived-nested-inline-input")
dirmov(len) =>
    truerange = ta.rma(ta.tr, len)
    plus = ta.rma(close, len) / truerange
adx(dilen, adxlen) =>
    x = dirmov(dilen)
    ta.rma(x, adxlen)
sig = adx(input(15), input(15))
plot(sig)
"""
    cpp = transpile(src)
    rma_members = re.findall(r"(_ta_rma_\d+)\(", cpp)
    assert rma_members, "no RMA member emitted"
    # Every RMA ctor that sizes a buffer must be backed by a runtime reset
    # that reads the input value (override-aware); no bare ``len`` and no
    # unresolved ``input(15)`` spelling may survive in the reset.
    saw_input_backed = False
    for m in rma_members:
        reset = _reset_line(cpp, m)
        if not reset:
            continue
        if "get_input_int(" in reset and "15" in reset:
            saw_input_backed = True
        assert "input(15)" not in reset, (
            f"reset for {m} still carries the unresolved input() spelling: {reset}"
        )
        assert "PineFixedRma(len)" not in reset and "= len;" not in reset, (
            f"reset for {m} references the bare param name: {reset}"
        )
    assert saw_input_backed, (
        "no RMA runtime reset references the input value; ctor args did not "
        f"resolve to input-backed expressions. members: {rma_members}"
    )
    assert "PineFixedRma(len)" not in cpp
    assert "PineFixedRma(input(15))" not in cpp


def test_nested_user_func_untitled_inputs_share_a_key_warning():
    # Both untitled calls are keyed by the declared name ``sig``: one override
    # sets both. The script still transpiles; a warning names the two inputs.
    full = transpile_full("""//@version=6
strategy("derived-nested-inline-input")
dirmov(len) =>
    truerange = ta.rma(ta.tr, len)
    plus = ta.rma(close, len) / truerange
adx(dilen, adxlen) =>
    x = dirmov(dilen)
    ta.rma(x, adxlen)
sig = adx(input(15), input(15))
plot(sig)
""")
    shared = [d.message for d in full["diagnostics"] if d.message.startswith("input key")]
    assert shared == [
        "input key 'sig' is shared by the inputs at 9:11 and 9:22: PineForge sets an "
        "input override by its title, else by the name of the declaration holding it, "
        "so one override sets all of them."]
    assert [e["title"] for e in full["inputs"]] == ["sig", "sig"]


# ---------------------------------------------------------------------------
# 3. Legitimate input that genuinely defaults to 1 stays period 1
# ---------------------------------------------------------------------------

def test_legit_input_default_one_preserved():
    src = """//@version=6
strategy("legit-default-one")
atrLen = input.int(1, "UT Bot ATR Period")
a = ta.atr(atrLen)
plot(a)
"""
    cpp = transpile(src)
    members = re.findall(r"(_ta_atr_\d+)\(", cpp)
    assert members
    m = members[0]
    assert _ctor_period(cpp, m) == "1"
    # The reset is still emitted so an override (e.g. set ATR Period = 10)
    # re-sizes the buffer — the period 1 here is the genuine Pine default.
    reset = _reset_line(cpp, m)
    assert 'get_input_int("UT Bot ATR Period", 1)' in reset


# ---------------------------------------------------------------------------
# Guardrail: a genuinely-unresolvable computed length raises (no silent 1).
# ---------------------------------------------------------------------------

def test_unresolvable_length_raises_loudly():
    # ``barsSince(...)`` is a runtime series, not a const or input — there is
    # no faithful compile-time buffer size and no input to re-derive from.
    src = """//@version=6
strategy("unresolvable-length")
n = ta.barssince(close > open)
v = ta.ema(close, n)
plot(v)
"""
    with pytest.raises(CompileError):
        transpile(src)


# ---------------------------------------------------------------------------
# Determinism: transpiling the same source twice is byte-identical.
# ---------------------------------------------------------------------------

def test_derived_length_transpile_is_deterministic():
    src = """//@version=6
strategy("determinism")
rsiLen = input.int(14, "RSI Length")
wilderLen = rsiLen * 2 - 1
x = ta.ema(close, wilderLen)
plot(x)
"""
    assert transpile(src) == transpile(src)


# ---------------------------------------------------------------------------
# 4. Stable timeframe-ternary length
#    fastPeriod = isM5 ? math.max(1, int(maPeriodFastInput / 5))
#                     : maPeriodFastInput
#    where isM5 = timeframe.isminutes and timeframe.multiplier == 5
#    All operands are stable per-run scalars (an input + timeframe.*) so the
#    ctor guard must accept it and the reset must render to valid C++ that
#    references no undeclared locals.
# ---------------------------------------------------------------------------

def test_stable_timeframe_ternary_length():
    src = """//@version=6
strategy("stable-timeframe-ternary")
maPeriodFastInput = input.int(60, "Fast SMA Period")
isM5 = timeframe.isminutes and timeframe.multiplier == 5
fastPeriod = isM5 ? math.max(1, int(maPeriodFastInput / 5)) : maPeriodFastInput
fastMA = ta.sma(close, fastPeriod)
plot(fastMA)
"""
    cpp = transpile(src)
    members = re.findall(r"(_ta_sma_\d+)\(", cpp)
    assert members, "no SMA member emitted"
    member = members[0]
    # ctor-init list uses a safe placeholder (1); the runtime reset
    # overwrites it on the first bar.
    assert _ctor_period(cpp, member) == "1"
    reset = _reset_line(cpp, member)
    assert reset, "no runtime reset emitted for stable-timeframe length"
    # Override-aware: the input read appears in the reset.
    assert 'get_input_int("Fast SMA Period", 60)' in reset
    # The timeframe condition renders to the engine's tf_* helpers, NOT to
    # the bare Pine ``timeframe.isminutes`` / a dangling ``isM5`` local.
    assert "tf_is_intraday(script_tf_)" in reset
    assert "tf_multiplier(script_tf_)" in reset
    assert "timeframe.isminutes" not in reset
    assert " isM5 " not in reset
    # Pine ``and`` must be lowered to C++ ``&&``.
    assert " && " in reset
    # Ternary preserved as a C++ ternary.
    assert " ? " in reset and " : " in reset
    # math.max / int(...) cast lowered to valid C++.
    assert "std::max" in reset


def test_stable_ternary_length_separates_not_operator():
    src = """//@version=6
strategy("stable-not-ternary")
flag = input.bool(false, "Flag")
length = not flag ? 9 : 3
plot(ta.sma(close, length))
"""
    cpp = transpile(src)
    members = re.findall(r"(_ta_sma_\d+)\(", cpp)
    assert members, "no SMA member emitted"
    reset = _reset_line(cpp, members[0])
    assert reset, "no runtime reset emitted for stable-not length"
    # Pine's word operator must remain separate from its operand when the
    # stable-length spelling is reparsed for the runtime reset.
    assert '!(get_input_bool("Flag", false))' in reset
    assert "notflag" not in reset
    assert "PineFixedSma(1)" not in reset


# ---------------------------------------------------------------------------
# 5. Function-local math-derived length over input-derived parameters
#    filterLen = math.max(1, int(math.round(2 / a)))   inside AIFilter(data,a,p)
#    where alpha/beta/pi are class-scope stable scalars derived from inputs.
# ---------------------------------------------------------------------------

def test_function_local_math_derived_length():
    src = """//@version=6
strategy("func-local-math-length")
period = input.int(144, "Period")
poles = input.int(4, "Poles")
pi    = math.asin(1) * 2
beta  = (1 - math.cos(2 * pi / period)) / (math.pow(1.414, 2 / poles) - 1)
alpha = -beta + math.sqrt(beta * beta + 2 * beta)
AIFilter(data, a, p) =>
    filterLen = math.max(1, int(math.round(2 / a)))
    ta.ema(data, filterLen)
out = AIFilter(close, alpha, poles)
plot(out)
"""
    cpp = transpile(src)
    members = re.findall(r"(_ta_ema_\d+)\(", cpp)
    assert members, "no EMA member emitted"
    member = members[0]
    # ctor placeholder; reset overwrites it.
    assert _ctor_period(cpp, member) == "1"
    reset = _reset_line(cpp, member)
    assert reset, "no runtime reset emitted for function-local math length"
    # The reset references BOTH inputs (period, poles) override-aware.
    assert 'get_input_int("Period", 144)' in reset
    assert 'get_input_int("Poles", 4)' in reset
    # math.* and the int() cast lower to valid C++; no Pine-namespace leak.
    # expectation corrected: std::asin -> 3.141592653589793, because TradingView works
    # a function of constants out before the script runs (recorded on 2026-12-23).
    assert "3.141592653589793" in reset
    assert "std::cos" in reset
    assert "std::sqrt" in reset
    assert "std::pow" in reset
    assert "std::round" in reset
    assert "std::max" in reset
    assert "math.asin" not in reset
    assert "math.cos" not in reset
    # No dangling function-local identifier (``alpha`` / ``filterLen``)
    # should survive — they must be fully expanded to input reads + math.
    assert "alpha" not in reset
    assert "filterLen" not in reset


# ---------------------------------------------------------------------------
# A length chosen between two inputs by a condition that changes from bar to
# bar is a series length: Highest/Lowest read it on every bar.
# ---------------------------------------------------------------------------

def test_series_dependent_choice_of_an_extrema_length_is_read_on_every_bar():
    src = """//@version=6
strategy("series-dep-ternary")
normalSwingLookback = input.int(10, "Normal", minval=1)
highVolSwingLookback = input.int(20, "High Vol", minval=1)
highVolThreshold = input.float(2.0, "Threshold")
volatilityRatio = ta.atr(14) / ta.atr(20)
activeSwingLookback = volatilityRatio >= highVolThreshold ? highVolSwingLookback : normalSwingLookback
x = ta.lowest(low, activeSwingLookback)
plot(x)
"""
    cpp = transpile(src)
    # The engine header pine_ta_length.hpp: "A series length re-windows every
    # call: SeriesHighest, SeriesLowest, ...".
    assert "pineforge::source::SeriesLowest " in cpp
    assert "ta_number(activeSwingLookback)" in cpp


# ---------------------------------------------------------------------------
# Guardrail (negative): a reassigned series-dependent length stays rejected.
# ---------------------------------------------------------------------------

def test_series_reassigned_length_rejected():
    src = """//@version=6
strategy("series-reassigned")
n = ta.barssince(close > open)
v = ta.ema(close, n)
plot(v)
"""
    with pytest.raises(CompileError):
        transpile(src)


# ---------------------------------------------------------------------------
# 6. Stable REASSIGNED class-scope scalar length.
#    effectiveSwingSize = swingSize                       (initial: input)
#    if autoSwingSize                                    (cond: input bool)
#        if timeframe.isdaily                            (cond: stable)
#            effectiveSwingSize := math.max(swingSize, 3)
#        else if timeframe.in_seconds() >= 3600          (cond: stable)
#            effectiveSwingSize := math.max(swingSize, 2)
#    pivHi = ta.pivothigh(high, effectiveSwingSize, effectiveSwingSize)
#
#    Stable per run because every condition and assignment uses only
#    inputs / timeframe.* / math.*. The ctor guard must accept it and the
#    reset must render to valid C++ that references the input reads.
# ---------------------------------------------------------------------------

def test_stable_reassigned_class_scope_length():
    src = """//@version=6
strategy("stable-reassigned-scalar")
swingSize = input.int(1, "Pivot Lookback")
autoSwingSize = input.bool(true, "Auto")
effectiveSwingSize = swingSize
if autoSwingSize
    if timeframe.isdaily
        effectiveSwingSize := math.max(swingSize, 3)
    else if timeframe.in_seconds() >= 3600
        effectiveSwingSize := math.max(swingSize, 2)
pivHi = ta.pivothigh(high, effectiveSwingSize, effectiveSwingSize)
plot(pivHi)
"""
    cpp = transpile(src)
    members = re.findall(r"(_ta_pivothigh_\d+)\(", cpp)
    assert members, "no PivotHigh member emitted"
    member = members[0]
    # ctor placeholder; reset overwrites it on the first bar.
    assert _ctor_period(cpp, member) in ("1", "1, 1"), (
        f"expected ctor placeholder, got {_ctor_period(cpp, member)}"
    )
    reset = _reset_line(cpp, member)
    assert reset, "no runtime reset emitted for reassigned scalar length"
    # Override-aware: both inputs appear in the reset.
    assert 'get_input_int("Pivot Lookback", 1)' in reset
    assert 'get_input_bool("Auto", true)' in reset
    # timeframe.* renders to the engine's tf_* helpers, not bare Pine.
    assert "tf_is_daily(script_tf_)" in reset
    assert "tf_to_seconds(script_tf_)" in reset
    assert "timeframe.isdaily" not in reset
    assert "timeframe.in_seconds" not in reset
    # math.max lowered to std::max.
    assert "std::max" in reset
    # No dangling local name survives — it must be fully expanded.
    assert "effectiveSwingSize" not in reset
    assert "autoSwingSize" not in reset


# ---------------------------------------------------------------------------
# A genuinely reassigned scalar whose value depends on a series is a series
# length too.
# ---------------------------------------------------------------------------

def test_series_reassigned_ternary_length_takes_the_series_route():
    src = """//@version=6
strategy("series-reassigned-ternary")
normalSwingLookback = input.int(10, "Normal")
highVolSwingLookback = input.int(20, "High Vol")
highVolThreshold = input.float(2.0, "Threshold")
volatilityRatio = ta.rma(close, 14) / ta.atr(14)
activeSwingLookback = normalSwingLookback
if volatilityRatio >= highVolThreshold
    activeSwingLookback := highVolSwingLookback
x = ta.lowest(low, activeSwingLookback)
plot(x)
"""
    # A length reassigned on a series condition is a series length: it used
    # to be refused, and now re-windows every bar as TradingView does
    # (tests/test_e2e_ta_dynamic_length.py).
    cpp = transpile(src)
    assert "pineforge::source::SeriesLowest " in cpp
    assert "ta_number(activeSwingLookback)" in cpp


# ---------------------------------------------------------------------------
# 7. Cloned no-ctor TA sites (ta.change) referenced by a cloned function
#    variant MUST be declared + initialized even when the clone is minted
#    while visiting a DEAD user function's body.
#
#    Shape (mirrors quantbyboji-nq-hma-midday DMI):
#      dirmov(len) => uses ta.change (no-ctor) + ta.rma(len) (ctor)
#      adx(dilen, adxlen) => calls dirmov(dilen); ta.rma(adxlen)
#      adx_dead(dilen, adxlen) => calls dirmov(dilen); ta.rma(adxlen)
#      sig = adx(input(15), input(15))   # adx_dead is NEVER called
#
#    The analyzer registers dirmov's cs0 clones while visiting adx's body,
#    and dirmov's cs1 clones while visiting adx_dead's body. adx_dead's
#    TA range therefore INCLUDES dirmov's cs1 clones; when adx_dead is
#    classified dead (zero call sites), the dead-code pass must NOT mark
#    those clones dead -- they belong to dirmov (a LIVE callee), and
#    dirmov_cs1's emitted body references them by name
#    (``_ta_change_<n>_cs1``, ``_ta_rma_<n>_cs1``).  Previously the pass
#    keyed dead-ness off the dead function's TA-range slice and dropped
#    the clone declarations, producing
#    ``error: use of undeclared identifier '_ta_change_<n>_cs1'``.
# ---------------------------------------------------------------------------

def test_cloned_no_ctor_ta_sites_declared_through_dead_caller():
    src = """//@version=6
strategy("cs1-clone-through-dead-fn")
diLen = input.int(15, "DI Length")
adxLen = input.int(15, "ADX Length")
dirmov(len) =>
    up = ta.change(high)
    down = -ta.change(low)
    plusDM = na(up) ? na : up > down and up > 0 ? up : 0
    minusDM = na(down) ? na : down > up and down > 0 ? down : 0
    truerange = ta.rma(ta.tr, len)
    plus = fixnan(100 * ta.rma(plusDM, len) / truerange)
    minus = fixnan(100 * ta.rma(minusDM, len) / truerange)
    [plus, minus]
adx() =>
    [plus, minus] = dirmov(diLen)
    sum = plus + minus
    adx_val = 100 * ta.rma(math.abs(plus - minus) / (sum == 0 ? 1 : sum), adxLen)
    adx_val
adx_dead() =>
    [plus, minus] = dirmov(diLen)
    sum = plus + minus
    adx_val = 100 * ta.rma(math.abs(plus - minus) / (sum == 0 ? 1 : sum), adxLen)
    adx_val
sig = adx()
plot(sig)
"""
    cpp = transpile(src)

    # Every _ta_* identifier referenced in the emitted C++ MUST have a
    # corresponding ``ta::<Class> <name>;`` declaration (ta.rma's class is
    # its checked fixed-length type, ``pineforge::source::PineFixedRma``).
    # This catches the exact regression: ``_ta_change_<n>_cs1`` /
    # ``_ta_rma_<n>_cs1`` referenced by the cloned ``dirmov_cs1`` body but
    # dropped from the member list by the dead-code pass.
    #
    # The scan reads the code, not the preprocessor lines: a script with
    # ta.rma includes <pineforge/source/pine_ta_length.hpp>, and that file
    # name spells ``_ta_length.`` without naming a member.
    code = "\n".join(
        line for line in cpp.splitlines() if not line.lstrip().startswith("#")
    )
    declared = set(re.findall(r"(?:ta::|pineforge::source::)\w+\s+(\w+)\s*;", code))
    referenced = set()
    for m in re.finditer(r"(_ta_\w+)\s*(?:\.|=)", code):
        referenced.add(m.group(1))
    referenced |= set(re.findall(r"(_ta_\w+)\s*\.", code))
    # Exclude internal bookkeeping flags (``_ta_initialized_``) -- those are
    # declared as ``bool _ta_initialized_ = false;`` separately, not as TA
    # members; they are not part of this regression.
    referenced.discard("_ta_initialized_")

    missing = referenced - declared
    assert not missing, (
        f"TA members referenced in emitted C++ but never declared: "
        f"{sorted(missing)}"
    )

    # The no-ctor ``ta.change`` clones specifically must be present
    # (this is the exact class that regressed -- it has no ctor arg so the
    # old codegen never even tried to recover it via the reset path).
    change_clones = re.findall(r"ta::Change\s+(_ta_change_\w+)\s*;", cpp)
    assert any("_cs1" in n for n in change_clones), (
        f"expected at least one _ta_change_*_cs1 declaration; got {change_clones}"
    )

    # And at least one ``dirmov_cs1`` body must be emitted (i.e. we did not
    # silently drop the clone -- it compiles against the now-declared members).
    assert re.search(r"\bdirmov_cs1\s*\(", cpp), (
        "dirmov_cs1 clone body not emitted"
    )

    # Sanity: the genuinely-dead adx_dead function is still skipped.
    assert not re.search(r"\badx_dead\b\s*\(", cpp), (
        "dead adx_dead body should not be emitted"
    )


# ---------------------------------------------------------------------------
# Regression: the stable-runtime-length reset re-materializes the length by
# re-parsing the expanded expression and lowering it through the SAME
# expression visitor the statement path uses. Two Pine semantics MUST survive:
#   (1) operator grouping (a parenthesized +/- subexpression under a division),
#   (2) float division of two int operands (Pine `/` never truncates).
# Both used to be destroyed by the old lossy AST->infix serializer +
# token-substitution renderer (grouping flattened, int/int stayed integer
# division), collapsing a derived TA length to 1 and trading zero times.
# ---------------------------------------------------------------------------

def test_reset_preserves_grouping_across_division():
    # length = int(round((a + b) / (a - b))). Pine groups the sum over the
    # difference: (10+3)/(10-3) = 13/7 ≈ 1.857 → 2. If the serializer drops the
    # parentheses the string reassociates under C++ precedence to
    # `a + b / a - b` = 10 + 0.3 - 3 ≈ 7.3 → 7 — a different length. The reset
    # must emit the difference as one grouped divisor, coerced to double.
    src = """//@version=6
strategy("grp")
a = input.int(10, "A")
b = input.int(3, "B")
lenv = int(math.round((a + b) / (a - b)))
plot(ta.ema(close, lenv))
"""
    cpp = transpile(src)
    members = re.findall(r"(_ta_ema_\d+)\(", cpp)
    assert members, "no EMA member emitted"
    reset = _reset_line(cpp, members[0])
    assert reset, "no runtime reset emitted for grouped-division length"
    # Pine `/` is float division → both operands coerced to double.
    assert "(double)(" in reset
    # The difference (a - b) survives as one grouped divisor unit — NOT
    # reassociated so that `+ b` and `- b` become sibling additive terms.
    # Both are worked out in 64 bits, as in test_class_scope_arithmetic_over_input_length.
    assert '(static_cast<int64_t>(get_input_int("A", 10)) - get_input_int("B", 3))' in reset
    assert '(static_cast<int64_t>(get_input_int("A", 10)) + get_input_int("B", 3))' in reset
    # The pre-fix flattened form would place the sum's `+ ... /` and a trailing
    # `- get_input_int("B", 3)` as siblings of the top-level division.
    assert '+ get_input_int("B", 3) /' not in reset
    assert "pineforge::source::PineEma(1)" not in reset  # must NOT collapse to the silent no-op


def test_reset_uses_float_division_for_two_int_operands():
    # 2 / poles must be FLOAT division (Pine semantics): 2/4 = 0.5, so
    # pow(2, 0.5) = 1.414…, *10 → 14.1 → round 14. Integer division would give
    # 2/4 = 0 → pow(2, 0) = 1 → *10 → round 10 — the discriminant/length
    # collapse behind the adxae zero-trades bug.
    src = """//@version=6
strategy("fdiv")
poles = input.int(4, "Poles")
lenv = int(math.round(10 * math.pow(2.0, 2 / poles)))
plot(ta.ema(close, lenv))
"""
    cpp = transpile(src)
    members = re.findall(r"(_ta_ema_\d+)\(", cpp)
    assert members, "no EMA member emitted"
    reset = _reset_line(cpp, members[0])
    assert reset, "no runtime reset emitted for float-division length"
    # The int input operand is coerced to double for the division; the bare
    # `2 / get_input_int(...)` integer-division form (the bug) must be gone.
    assert '(double)(get_input_int("Poles", 4))' in reset
    assert '2 / get_input_int("Poles", 4)' not in reset
    assert "std::pow" in reset
    assert "pineforge::source::PineEma(1)" not in reset


# ===========================================================================
# 8. UDF-wrapped stable lengths + never-reassigned ``var`` scalar lengths.
#
# Two false-positive shapes were hard-rejected by the stable-length guard even
# though the length is a bar-invariant scalar (gonzowiththewind-sisyphus):
#   GAP-1  a user function over stable args
#          (``swingBars = f_bars(swingMinutes)``,
#           ``f_bars(m) => math.max(1, math.round(m*60.0/_tfSec))``) — the UDF
#          boundary blocked length-stability analysis.
#   GAP-2  a ``var`` scalar initialized once from a stable per-run expression
#          and NEVER reassigned (``var int _tfSec = timeframe.in_seconds()``)
#          was treated as mutable persistent state.
#
# Arbitrary series-dynamic lengths still stay rejected here, where the function
# takes a simple length; Highest/Lowest read theirs on every bar (covered above
# and in ``test_codegen_ta_finite_choice_length``).
# Reassigned-series, UDF-over-series, and reassigned-var-body guards below keep
# the broader constructor boundary intact. A function of any number of lines is
# asked one question (does any part of it take a bar?), and its fixed value is
# worked out by calling it once, when the run is set up.
# ---------------------------------------------------------------------------


# R1 — UDF-wrapped stable length (isolates GAP-1: no var involved).
def test_udf_wrapped_stable_length_transpiles():
    src = """//@version=6
strategy("udf-stable-len")
swingInput = input.int(7, "Swing Bars")
f_len(int m) => math.max(1, m * 2)
n = f_len(swingInput)
plot(ta.ema(close, n))
"""
    cpp = transpile(src)
    members = re.findall(r"(_ta_ema_\d+)\(", cpp)
    assert members, "no EMA member emitted"
    member = members[0]
    # ctor placeholder; the runtime reset overwrites it on the first bar.
    assert _ctor_period(cpp, member) == "1"
    # The run's set-up calls the function with the override-aware input read,
    # and the reset takes its answer: not the silent no-op of a period 1. (The
    # text moved with the rule, no value did: the function's body used to be
    # written into the reset.)
    set_up = _set_up(cpp)
    assert 'get_input_int("Swing Bars", 7)' in set_up
    assert re.search(r"\bf_len\w*\(", set_up)
    assert _reset_line(cpp, member) == (
        f"{member} = pineforge::source::PineEma(_pf_ta_arg0{member});")


# R2 — never-reassigned ``var`` scalar stable-init used in a length (isolates
# GAP-2: no UDF involved).
def test_never_reassigned_var_scalar_length_transpiles():
    src = """//@version=6
strategy("var-scalar-len")
barsPerHour = input.int(60, "Bars Per Hour")
var int _tfSec = timeframe.in_seconds()
lenv = math.max(1, math.round(barsPerHour * 60.0 / _tfSec))
plot(ta.sma(close, lenv))
"""
    cpp = transpile(src)
    members = re.findall(r"(_ta_sma_\d+)\(", cpp)
    assert members, "no SMA member emitted"
    member = members[0]
    assert _ctor_period(cpp, member) == "1"
    reset = _reset_line(cpp, member)
    assert reset, "no runtime reset emitted for var-scalar length"
    # Input read + timeframe helper both render into the reset.
    assert 'get_input_int("Bars Per Hour", 60)' in reset
    assert "tf_to_seconds(script_tf_)" in reset
    assert "std::max" in reset
    assert "std::round" in reset
    # The stable var must be fully expanded; no bare ``_tfSec`` symbol leaks.
    assert "_tfSec" not in reset
    assert "timeframe.in_seconds" not in reset
    assert "PineFixedSma(1)" not in reset


# R3 — combined shape: the exact gonzowiththewind-sisyphus reduction (both
# gaps at once — a single-expr UDF whose body reads a never-reassigned var).
def test_udf_over_var_scalar_length_transpiles():
    src = """//@version=6
strategy("udf-over-var-len")
swingMinutes = input.float(3.0, "Swing Minutes", minval=0.5)
var int _tfSec = timeframe.in_seconds()
f_bars(float minutes) =>
    math.max(1, math.round(minutes * 60.0 / _tfSec))
swingBars = f_bars(swingMinutes)
recentLow = ta.lowest(low[1], swingBars)
plot(recentLow)
"""
    cpp = transpile(src)
    members = re.findall(r"(_ta_lowest_\d+)\(", cpp)
    assert members, "no Lowest member emitted"
    member = members[0]
    assert _ctor_period(cpp, member) == "1"
    # The run's set-up reads the input (the UDF arg) and gives the script's own
    # variable its timeframe value before it calls the function that reads it.
    # (Pine ``float`` inputs lower to the engine's ``get_input_double``
    # accessor. The text moved with the rule, no value did: the function's body
    # used to be written into the reset.)
    set_up = _set_up(cpp)
    assert 'get_input_double("Swing Minutes", 3' in set_up
    stored = set_up.index("this->_tfSec = ", set_up.index("tf_to_seconds(script_tf_)"))
    assert re.search(r"\bf_bars\w*\(", set_up[stored:])
    assert _reset_line(cpp, member) == (
        f"{member} = pineforge::source::PineFixedLowest(_pf_ta_arg0{member});")


# TradingView requires a simple EMA length even when a function supplies it.
_SERIES_LENGTH = "'ta.ema' with a series argument for simple parameter 'length'"


def test_udf_over_series_arg_length_rejected():
    src = """//@version=6
strategy("udf-series-arg")
f_len(int m) => math.max(1, m)
n = f_len(int(ta.atr(14)))
plot(ta.ema(close, n))
"""
    with pytest.raises(CompileError) as ei:
        transpile(src)
    assert _SERIES_LENGTH in str(ei.value)


# G2 — a single-expr UDF whose body reads a REASSIGNED var (genuinely mutable
# persistent state) stays rejected.
def test_udf_over_reassigned_var_body_length_rejected():
    src = """//@version=6
strategy("udf-reassigned-var")
inp = input.int(5, "Len")
var int _acc = 0
_acc := _acc + 1
f_bad(int m) => math.max(1, m + _acc)
n = f_bad(inp)
plot(ta.ema(close, n))
"""
    with pytest.raises(CompileError) as ei:
        transpile(src)
    assert "Unsupported TA constructor length" in str(ei.value)


# G3 — a self-recursive UDF is refused without hanging (Pine forbids recursion;
# the walk must break the cycle and reject rather than loop forever).
def test_recursive_udf_length_refused_without_hang():
    src = """//@version=6
strategy("udf-recursive")
inp = input.int(5, "Len")
f_rec(int m) => f_rec(m) + 1
n = f_rec(inp)
plot(ta.ema(close, n))
"""
    with pytest.raises(CompileError):
        transpile(src)


# G4 — a function of several lines fixes a length for the run as a one-line
# one does, and the same way (R1). The source is the engine's
# pine_ta_length.hpp: "A simple length is fixed for the whole run: TradingView
# answers exactly the const-length call".
def test_multi_statement_udf_length_is_worked_out_when_the_run_is_set_up():
    src = """//@version=6
strategy("udf-multi-stmt")
inp = input.int(5, "Len")
f_multi(int m) =>
    x = m * 2
    x + 1
n = f_multi(inp)
plot(ta.ema(close, n))
"""
    cpp = transpile(src)
    # The text moved with the rule, no value did: the length used to be read
    # on the call's first execution.
    set_up = _set_up(cpp)
    assert 'get_input_int("Len", 5)' in set_up
    assert re.search(r"\bf_multi\w*\(", set_up)
    assert _reset_line(cpp, "_ta_ema_1") == (
        "_ta_ema_1 = pineforge::source::PineEma(_pf_ta_arg0_ta_ema_1);")


# Prices and history make the result a series. The analyzer cannot tell that
# the local counter changes, so the generator still refuses that length.
@pytest.mark.parametrize("body, call, message", [
    ("    x = m + int(close)\n    x + 1\n", "f_multi(inp)", _SERIES_LENGTH),
    ("    x = m * 2\n    x + 1\n", "f_multi(int(close))", _SERIES_LENGTH),
    ("    var int x = 0\n    x := x + m\n    x\n", "f_multi(inp)",
     "Unsupported TA constructor length"),
    ("    x = m * 2\n    nz(x[1]) + 1\n", "f_multi(inp)", _SERIES_LENGTH),
], ids=["price-in-the-body", "price-as-argument", "kept-local", "earlier-bar"])
def test_multi_statement_udf_that_takes_a_bar_length_rejected(body, call, message):
    src = f"""//@version=6
strategy("udf-multi-stmt-bar")
inp = input.int(5, "Len")
f_multi(int m) =>
{body}n = {call}
plot(ta.ema(close, n))
"""
    with pytest.raises(CompileError) as ei:
        transpile(src)
    assert message in str(ei.value)


# G6 — a length kept in a local of a function or of a block is the length it
# holds, however the script makes it. Each of these keeps three times the input
# in ``n`` before the call that takes it.
_KEPT_HEAD = """//@version=6
strategy("kept-len")
inp = input.int(1, "Len")
tripled(int m) =>
    x = m * 2
    x + m
"""
_KEPT_LENGTHS = {
    "called": """ofCalled(int m) =>
    n = tripled(m)
    ta.ema(close, n)
called = ofCalled(inp)
""",
    "filled": """ofFilled(int m) =>
    n = nz(m, 1) * 3
    ta.ema(close, n)
filled = ofFilled(inp)
""",
    "chosen": """ofChosen(int m) =>
    n = if m > 1
        m * 3
    else
        3
    ta.ema(close, n)
chosen = ofChosen(inp)
""",
    "switched": """ofSwitched(int m) =>
    n = switch m
        1 => 3
        => m * 3
    ta.ema(close, n)
switched = ofSwitched(inp)
""",
    "paired": """ofPaired(int m) =>
    [n, same] = if m > 1
        [m * 3, m]
    else
        [3, 1]
    ta.ema(close, n)
paired = ofPaired(inp)
""",
    "nested": """ofNested(int m) =>
    float seen = na
    if m > 0
        n = tripled(m)
        seen := ta.ema(close, n)
    seen
nested = ofNested(inp)
""",
    "gated": """float gated = na
if inp > 0
    n = tripled(inp)
    gated := ta.ema(close, n)
""",
}


@pytest.mark.parametrize("kept", _KEPT_LENGTHS)
def test_a_length_kept_in_a_local_takes_the_class_of_a_constant_one(kept):
    # docs/reference/support-contracts.md, the row on lengths: "A length that
    # never changes answers the fixed-length call's values". These used to be
    # refused: the constructor saw a name and not what it holds.
    cpp = transpile(_KEPT_HEAD + _KEPT_LENGTHS[kept])
    assert len(_members(cpp, "pineforge::source::PineEma")) == 1


@pytest.mark.parametrize("inputs, length", [
    ((), 3),  # 1 * 3
    ((("Len", "2"),), 6),  # 2 * 3
], ids=["default", "override"])
def test_a_length_kept_in_a_local_gives_the_values_of_that_length(inputs, length):
    members = tuple(_KEPT_LENGTHS)
    rows = oracle.per_bar_rows(
        run_emitted_tu(transpile(_KEPT_HEAD + "".join(_KEPT_LENGTHS.values())),
                       oracle.per_bar_driver(members, inputs),
                       opt="-O0", label="kept_lengths"),
        len(members))
    # docs/reference/support-contracts.md, "Chart EMA warmup": na for the first
    # ``length - 1`` bars, then the average of the first ``length`` closes, and
    # the recursion from there.
    average = sum(oracle.CLOSES[:length]) / length
    expected = [math.nan] * (length - 1) + [average]
    for close in oracle.CLOSES[length:]:
        average += (close - average) * 2 / (length + 1)
        expected.append(average)
    for index, member in enumerate(members):
        assert oracle.column(rows, index) == pytest.approx(expected, nan_ok=True), member


def test_a_local_declared_series_holds_no_constant_length():
    # The same row of support-contracts.md: "a value declared ``series`` is
    # series". A window takes such a length on every call, and ta.ema, which
    # needs a simple one, is refused.
    source = _KEPT_HEAD + """ofSeries(int m) =>
    series int n = m * 2
    {}
out = ofSeries(inp)
"""
    assert _members(transpile(source.format("ta.sma(close, n)")), "_PFSeriesSma")
    with pytest.raises(CompileError) as caught:
        transpile(source.format("ta.ema(close, n)"))
    assert _SERIES_LENGTH in str(caught.value)
