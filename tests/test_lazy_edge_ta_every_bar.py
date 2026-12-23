"""A ``ta.*`` call behind a lazy edge, with and without a history mark.

Pinned on a US-listed stock (tapes kept outside this repository):

* ``c = bar_index % 7 == 3 and close > ta.highest(high, 5)[1]``, the same with
  ``ta.sma(close, 5)[1]`` and with ``ta.ema(close, 5)[1]``: a call worked out on
  every bar gives every TradingView entry, one worked out where the right
  operand runs does not.
* ``v = bar_index % 7 == 3 ? ta.highest(high, 5)[1] : na``: worked out on every
  bar it matches more trades than on the bars that take the arm.
* The same calls without ``[1]`` go the other way: they move where they are
  reached.

So the history mark decides, not the function. It makes the call a variable of
the block its statement stands in (codegen/marked_calls.py): the call is written
before the statement, and short-circuiting or selecting gates only the read.
Without a mark a call moves when it is reached, wherever it is written.
``test_marked_calls.py`` plays the recorded scripts of both sentences.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
from pathlib import Path

import pytest

from pineforge_codegen import transpile
from tests import _compile as compile_env


_HEADER = (
    '//@version=6\n'
    'strategy("lazy-edge", initial_capital=1000000000, pyramiding=1, '
    'default_qty_type=strategy.fixed, default_qty_value=1)\n'
)


def _cpp(body: str) -> str:
    return transpile(_HEADER + body + "\n")


def _on_bar(cpp: str) -> str:
    return cpp.split("void on_source_bar(", 1)[1].split("\n    }\n", 1)[0]


def _lines(cpp: str) -> list[str]:
    return cpp.splitlines()


def _stmt(cpp: str, prefix: str) -> str:
    return next(ln for ln in _lines(cpp) if ln.strip().startswith(prefix))


def _index(cpp: str, line: str) -> int:
    return _lines(cpp).index(line)


def _written(cpp: str, n: int) -> list[str]:
    """The two lines that give the history of the script's ``n``-th marked call
    this bar's value: they open the bar's slot, or replace it on a bar that
    runs again."""
    return [_stmt(cpp, f"if (history_advances_new_bar()) _hist_call_{n}.push("),
            _stmt(cpp, f"else _hist_call_{n}.update(")]


# ---------------------------------------------------------------------------
# The four TradingView pins (verbatim strategy.pine bodies) and a setup flag
# ---------------------------------------------------------------------------

PIN_RING_LAZYAND = (
    "// v6 lazy `and`: the RHS ta.highest is only evaluated on bars where the LHS holds\n"
    "c = bar_index % 7 == 3 and close > ta.highest(high, 5)[1]\n"
    "if c\n"
    "    strategy.entry(\"L\", strategy.long)\n"
    "if bar_index % 7 == 4\n"
    "    strategy.close(\"L\")"
)
PIN_LAZYAND_SMA = (
    "c = bar_index % 7 == 3 and close > ta.sma(close, 5)[1]\n"
    "if c\n"
    "    strategy.entry(\"L\", strategy.long)\n"
    "if bar_index % 7 == 4\n"
    "    strategy.close(\"L\")"
)
PIN_LAZYAND_EMA = (
    "c = bar_index % 7 == 3 and close > ta.ema(close, 5)[1]\n"
    "if c\n"
    "    strategy.entry(\"L\", strategy.long)\n"
    "if bar_index % 7 == 4\n"
    "    strategy.close(\"L\")"
)
PIN_RING_TERNARY = (
    "v = bar_index % 7 == 3 ? ta.highest(high, 5)[1] : na\n"
    "if not na(v)\n"
    "    strategy.entry(\"L\", strategy.long, qty=math.round(v*100))\n"
    "if bar_index % 7 == 4\n"
    "    strategy.close(\"L\")"
)
SETUP_FLAG = (
    "var bool setupAlive = false\n"
    "var int dir = 0\n"
    "var bool mssFound = false\n"
    "if bar_index % 5 == 0\n"
    "    setupAlive := true\n"
    "    dir := close > open ? 1 : -1\n"
    "bullMSS = setupAlive and dir == 1 and close > ta.highest(high, 10)[1]\n"
    "bearMSS = setupAlive and dir == -1 and close < ta.lowest(low, 10)[1]\n"
    "if bullMSS or bearMSS\n"
    "    mssFound := true\n"
    "bullBOS = setupAlive and dir == 1 and mssFound and close > ta.highest(high, 20)[1]\n"
    "bearBOS = setupAlive and dir == -1 and mssFound and close < ta.lowest(low, 20)[1]\n"
    "if bullBOS or bearBOS\n"
    "    strategy.entry(\"L\", strategy.long)\n"
    "    mssFound := false"
)


def _assert_written_before(cpp: str, statement: str, n: int, ta_member: str,
                           compute_arg: str, offset: int = 1) -> None:
    """The call of the ``n``-th mark stands right before the line that begins
    with ``statement``, which only reads its history."""
    line = _stmt(cpp, statement)
    at = _index(cpp, line)
    written = _written(cpp, n)
    assert _lines(cpp)[at - 2:at] == written
    for value in written:
        assert value.startswith("        " + value.strip()), value
        assert f"{ta_member}.compute({compute_arg})" in value
        assert f"{ta_member}.recompute({compute_arg})" in value
    assert f"_hist_call_{n}[(int)({offset})]" in line
    assert f"{ta_member}." not in line and ".push(" not in line
    # One of the two lines runs: the indicator takes one sample a bar.
    assert _on_bar(cpp).count(f"{ta_member}.compute(") == 2


@pytest.mark.parametrize("body, statement, member, arg", [
    pytest.param(PIN_RING_LAZYAND, "c = (", "_ta_highest_1", "current_bar_.high",
                 id="and-highest"),
    pytest.param(PIN_LAZYAND_SMA, "c = (", "_ta_sma_1", "current_bar_.close", id="and-sma"),
    pytest.param(PIN_LAZYAND_EMA, "c = (", "_ta_ema_1", "current_bar_.close", id="and-ema"),
    pytest.param(PIN_RING_TERNARY, "v = (", "_ta_highest_1", "current_bar_.high",
                 id="ternary-highest"),
])
def test_a_pinned_history_read_advances_every_bar(body, statement, member, arg):
    _assert_written_before(_cpp(body), statement, 1, member, arg)


def test_the_operand_and_the_arm_still_gate_the_read():
    c_line = _stmt(_cpp(PIN_RING_LAZYAND), "c = (")
    assert "&&" in c_line and "_hist_call_1[(int)(1)]" in c_line
    v_line = _stmt(_cpp(PIN_RING_TERNARY), "v = (")
    assert "? (_hist_call_1[(int)(1)]) : (na<double>())" in v_line


def test_windows_behind_a_setup_flag_advance_every_bar():
    cpp = _cpp(SETUP_FLAG)
    for n, (name, member, arg) in enumerate([
            ("bullMSS", "_ta_highest_1", "current_bar_.high"),
            ("bearMSS", "_ta_lowest_2", "current_bar_.low"),
            ("bullBOS", "_ta_highest_3", "current_bar_.high"),
            ("bearBOS", "_ta_lowest_4", "current_bar_.low")], start=1):
        _assert_written_before(cpp, f"{name} = (", n, member, arg)


def test_a_marked_call_is_independent_of_the_run_mode():
    """A bar magnifier or another script timeframe (``_use_precalc = false``)
    steps the indicator in place on every bar; a batch run reads the values
    worked out before it. Both take the same samples."""
    cpp = _cpp(PIN_RING_LAZYAND)
    for line in _written(cpp, 1):
        assert "_use_precalc ? _precalc__ta_highest_1[bar_index_] :" in line
        assert "history_advances_new_bar() ? _ta_highest_1.compute(current_bar_.high)" in line
    preparation = cpp.split("void prepare_script_run(", 1)[1].split("\n    }", 1)[0]
    assert "this->_use_precalc = false;" in preparation
    assert "if (allow_precalculation) precalculate(bars, n);" in preparation


# ---------------------------------------------------------------------------
# The bare twins on a US-listed stock: without a
# history read TradingView runs the call per execution.
#   Bare lazy-and SMA and EMA: ring matched every trade; every-bar did not.
#   Bare ternary SMA: ring matched every trade; every-bar did not.
#   Bare ternary highest: ring matched more trades than every-bar.
#   Their history-read twins matched every trade on the every-bar clock.
# ---------------------------------------------------------------------------

PIN_LAZYAND_SMA_BARE = (
    "c = bar_index % 7 == 3 and close > ta.sma(close, 5)\n"
    "if c\n"
    "    strategy.entry(\"L\", strategy.long)\n"
    "if bar_index % 7 == 4\n"
    "    strategy.close(\"L\")"
)
PIN_LAZYAND_EMA_BARE = PIN_LAZYAND_SMA_BARE.replace("ta.sma(close, 5)", "ta.ema(close, 5)")
PIN_TERN_SMA_BARE = (
    "v = bar_index % 7 == 3 ? ta.sma(close, 5) : na\n"
    "if not na(v)\n"
    "    strategy.entry(\"L\", strategy.long, qty = math.round(v * 100))\n"
    "if bar_index % 7 == 4\n"
    "    strategy.close(\"L\")"
)
PIN_TERN_HIGHEST_BARE = PIN_TERN_SMA_BARE.replace("ta.sma(close, 5)", "ta.highest(high, 5)")


@pytest.mark.parametrize(
    "label, body, member, arg",
    [
        ("lazyand-sma-bare", PIN_LAZYAND_SMA_BARE, "_ta_sma_1", "current_bar_.close"),
        ("lazyand-ema-bare", PIN_LAZYAND_EMA_BARE, "_ta_ema_1", "current_bar_.close"),
        ("tern-sma-bare", PIN_TERN_SMA_BARE, "_ta_sma_1", "current_bar_.close"),
        ("tern-highest-bare", PIN_TERN_HIGHEST_BARE, "_ta_highest_1", "current_bar_.high"),
    ],
)
def test_bare_pins_keep_the_reached_only_inline_compute(label, body, member, arg):
    cpp = _cpp(body)
    stmt = _stmt(cpp, "c = (") if body.startswith("c =") else _stmt(cpp, "v = (")
    assert f"{member}.compute({arg})" in stmt, label
    assert _on_bar(cpp).count(f"{member}.compute(") == 1, label
    # The reached-only clock holds in a batch run too: no bare pin precalcs,
    # in a ternary arm as on an ``and`` RHS (#58), whatever its family
    # (tests/test_lazy_edge_ta_batch_clock.py runs both modes).
    assert f"_precalc_{member}" not in cpp, label


# ---------------------------------------------------------------------------
# Shapes: or-RHS, ternary arms, nesting depth, if conditions, expression stmts
# ---------------------------------------------------------------------------


def test_or_rhs_and_not_and_nested_comparison_depth():
    cpp = _cpp(
        "pred = close > open\n"
        "a = pred or close > ta.sma(close, 5)[1]\n"
        "b = not (pred and (close > open or ta.lowest(low, 14)[1] < close))\n"
        "c = pred and (bar_index > 5 and (close - ta.ema(close, 9)[2]) > 0)\n"
        "plot(a or b or c ? 1 : 0)"
    )
    _assert_written_before(cpp, "a = ", 1, "_ta_sma_1", "current_bar_.close")
    _assert_written_before(cpp, "b = ", 2, "_ta_lowest_2", "current_bar_.low")
    _assert_written_before(cpp, "c = ", 3, "_ta_ema_3", "current_bar_.close", offset=2)
    assert _stmt(cpp, "b = ").strip().startswith("b = !((pred &&")


def test_both_arms_of_a_ternary_advance_and_its_condition_stays_in_place():
    cpp = _cpp(
        "pred = close > open\n"
        "x = pred ? ta.sma(close, 5)[1] : ta.ema(close, 5)[1]\n"
        "y = ta.rsi(close, 14) > 50 ? close : open\n"
        "plot(x + y)"
    )
    sma, ema = _written(cpp, 1), _written(cpp, 2)
    assert all("_ta_sma_1.compute(" in line for line in sma)
    assert all("_ta_ema_2.compute(" in line for line in ema)
    x_line = _stmt(cpp, "x = (")
    at = _index(cpp, x_line)
    assert sorted(_lines(cpp)[at - 4:at]) == sorted(sma + ema)
    assert "_hist_call_1[(int)(1)]" in x_line and "_hist_call_2[(int)(1)]" in x_line
    assert ".compute(" not in x_line
    # Every bar works the condition out already.
    assert "_ta_rsi_3.compute" in _stmt(cpp, "y = (")


def test_a_mark_inside_an_unmarked_call_moves_alone():
    """``ta.sma(ta.highest(high, 5)[1], 3)``: the mark belongs to the inner call,
    which every bar works out; the outer one has none and moves where it is
    reached."""
    cpp = _cpp(
        "pred = close > open\n"
        "s = pred and ta.sma(ta.highest(high, 5)[1], 3) > close\n"
        "plot(s ? 1 : 0)"
    )
    _assert_written_before(cpp, "s = (", 1, "_ta_highest_1", "current_bar_.high")
    assert "_ta_sma_2.compute(_hist_call_1[(int)(1)])" in _stmt(cpp, "s = (")


def test_a_whole_if_chain_is_one_statement():
    # Recorded: fixtures/call_memory, marked-2 and marked-3, the second place.
    cpp = _cpp(
        "pred = close > open\n"
        "if pred and close > ta.highest(high, 5)[1]\n"
        "    strategy.entry(\"L\", strategy.long)\n"
        "else if pred and close < ta.lowest(low, 5)[1]\n"
        "    strategy.close(\"L\")"
    )
    highest, lowest = _written(cpp, 1), _written(cpp, 2)
    assert all("_ta_highest_1.compute(current_bar_.high)" in line for line in highest)
    assert all("_ta_lowest_2.compute(current_bar_.low)" in line for line in lowest)
    lines = _lines(cpp)
    first, second = [ln for ln in lines if ln.strip().startswith("if ((pred &&")]
    assert "_hist_call_1[(int)(1)]" in first and "_hist_call_2[(int)(1)]" in second
    at = _index(cpp, first)
    assert sorted(lines[at - 4:at]) == sorted(highest + lowest)
    # The chain stays a chain.
    assert lines[_index(cpp, second) - 1].strip() == "} else"


def test_the_argument_of_an_order_is_part_of_its_statement():
    cpp = _cpp(
        "pred = close > open\n"
        "if pred\n"
        "    strategy.entry(\"L\", strategy.long)\n"
        "strategy.close(\"L\", qty_percent = pred and ta.ema(close, 9)[1] > close ? 100 : 50)"
    )
    written = _written(cpp, 1)
    assert all("_ta_ema_1.compute(current_bar_.close)" in line for line in written)
    read = next(ln for ln in _lines(cpp) if "_hist_call_1[(int)(1)]" in ln)
    assert _index(cpp, written[1]) < _index(cpp, read)
    assert _on_bar(cpp).count("_ta_ema_1.compute(") == 2


def test_the_value_of_an_assignment_is_part_of_its_statement():
    cpp = _cpp(
        "pred = close > open\n"
        "x = 0.0\n"
        "x := pred ? ta.sma(close, 5)[1] : x\n"
        "plot(x)"
    )
    _assert_written_before(cpp, "x = ((pred)", 1, "_ta_sma_1", "current_bar_.close")


def test_calls_without_a_mark_keep_inline_lowering():
    """Shapes that were exact while the call moved where it is reached, and
    weak while it moved on every bar. None of them carries a mark."""
    cpp = _cpp(
        "[plusDI, minusDI, adxVal] = ta.dmi(14, 14)\n"
        "isAdxStrong = adxVal > 30 and adxVal > ta.sma(adxVal, 7)\n"
        "isSpring = close > open and (volume < ta.sma(volume, 20))\n"
        "baseLong = ta.mom(close, 20) > 0 and ta.change(ta.sma(close, 50)) > 0\n"
        "emaX = ta.crossover(close, ta.ema(close, 200)) or low <= ta.ema(close, 200) and high >= ta.ema(close, 200)\n"
        "timeExit = bar_index > 3 and ta.highest(high, 10) / close > 1.05\n"
        "plot(isAdxStrong or isSpring or baseLong or emaX or timeExit ? 1 : 0)"
    )
    assert "_ta_sma_" in _stmt(cpp, "isAdxStrong = (") and ".compute(adxVal)" in _stmt(cpp, "isAdxStrong = (")
    assert ".compute(current_bar_.volume)" in _stmt(cpp, "isSpring = (")
    assert ".compute(current_bar_.close)" in _stmt(cpp, "baseLong = (")
    assert _stmt(cpp, "emaX = (").count("_ta_ema_") >= 3
    assert "_ta_highest_" in _stmt(cpp, "timeExit = (")


# ---------------------------------------------------------------------------
# Blocks, functions, a var's first value, and calls without a mark
# ---------------------------------------------------------------------------

def test_a_block_and_a_loop_make_their_calls_where_they_run():
    cpp = _cpp(
        "pred = close > open\n"
        "x = 0.0\n"
        "if pred\n"
        "    x := close > open and close > ta.highest(high, 5)[1] ? 1.0 : 0.0\n"
        "for i = 0 to 1\n"
        "    x += pred and ta.sma(close, 5) > close ? 1.0 : 0.0\n"
        "plot(x)"
    )
    lines = _lines(cpp)
    # The mark's call is a variable of the if's block, right before the
    # statement; a bar that skips the block starts with the value given last.
    written = _stmt(cpp, "_hist_call_1.update(")
    assert written.startswith(" " * 12 + "_hist_call_1") and "_ta_highest_1.compute(" in written
    read = lines[_index(cpp, written) + 1]
    assert read.strip().startswith("x = (") and "_hist_call_1[(int)(1)]" in read
    assert ("        if (history_advances_new_bar()) "
            "_hist_call_1.push(_hist_call_1.current());") in lines
    assert "_ta_sma_2.compute(current_bar_.close)" in _on_bar(cpp)


def test_a_function_makes_its_marked_call_whenever_it_runs():
    cpp = _cpp(
        "f(p) =>\n"
        "    p and close > ta.highest(high, 5)[1]\n"
        "pred = close > open\n"
        "s = f(pred)\n"
        "plot(s ? 1 : 0)"
    )
    returned = _stmt(cpp, "return (p &&")
    at = _index(cpp, returned)
    assert _lines(cpp)[at - 2:at] == _written(cpp, 1)
    assert "_ta_highest_1.compute(current_bar_.high)" in _written(cpp, 1)[0]
    assert "_hist_call_1[(int)(1)]" in returned


def test_the_first_value_of_a_var_keeps_its_calls():
    # It is worked out once in a run, so nothing goes before it.
    cpp = _cpp(
        "pred = close > open\n"
        "var float seed = pred ? ta.sma(close, 5)[1] : close\n"
        "plot(seed)"
    )
    steps = [ln.strip() for ln in _on_bar(cpp).splitlines() if "_ta_sma_1.compute(" in ln]
    assert len(steps) == 1 and steps[0].startswith("seed = ")


# Recorded behind ``and`` and in an arm on a US-listed stock (tapes kept outside
# this repository) and in 18 places over made-up numbers (fixtures/call_memory):
#   roc, change and mom look back in their source by the chart's bars, and a bar
#   that skipped the call shows the value given last;
#   cum, barssince, valuewhen, cross, crossover, rising and math.sum count the
#   bars that reached the call.
# Which of the two a function does is up to its class, the same at every place.


def test_every_function_moves_where_it_is_reached():
    """The call stands in its operand or arm and steps its own class there, in
    a batch run too: a call that a bar can skip is not worked out before the
    run."""
    cpp = _cpp(
        "sma5 = ta.sma(close, 5) + 0\n"
        "gate = bar_index % 7 == 3\n"
        "a = gate ? ta.cum(close) : na\n"
        "b = gate ? ta.barssince(close > sma5) : na\n"
        "c = gate ? ta.valuewhen(close > sma5, close, 0) : na\n"
        "d = gate and ta.crossover(close, sma5)\n"
        "e = gate and ta.cross(close, sma5)\n"
        "f = gate and ta.rising(close, 3)\n"
        "g = gate ? math.sum(close, 3) : na\n"
        "longish = gate and ta.roc(close, 3) > 0\n"
        "ch = gate ? ta.change(close, 3) : na\n"
        "mo = gate or ta.mom(close, 3) > 0\n"
        "rsiUp = gate and ta.rsi(close, 14) > 50\n"
        "atrNow = gate ? ta.atr(14) : na\n"
        "devUp = gate or ta.stdev(close, 20) > 1\n"
        "wmaUp = gate and ta.wma(close, 9) > close\n"
        "plot(a + b + c + g + ch + atrNow + (d or e or f or longish or mo or rsiUp or devUp or wmaUp ? 1 : 0))"
    )
    on_bar = _on_bar(cpp)
    for var, member in (
        ("a", "_ta_cum_2"), ("b", "_ta_barssince_3"), ("c", "_ta_valuewhen_4"),
        ("d", "_ta_crossover_5"), ("e", "_ta_cross_6"), ("f", "_ta_rising_7"),
        ("g", "_ta_sum_8"), ("longish", "_ta_roc_9"), ("ch", "_ta_change_10"),
        ("mo", "_ta_mom_11"), ("rsiUp", "_ta_rsi_12"), ("atrNow", "_ta_atr_13"),
        ("devUp", "_ta_stdev_14"), ("wmaUp", "_ta_wma_15"),
    ):
        line = _stmt(cpp, f"{var} = (")
        assert f"{member}.compute(" in line, (var, line)
        assert on_bar.count(f"{member}.compute(") == 1, var
        assert f"_precalc_{member}" not in cpp, var
    # Every bar reaches sma5, so a batch run works it out before the run.
    assert "std::vector<double> _precalc__ta_sma_1" in cpp
    assert on_bar.count("_ta_sma_1.compute(") == 1


def test_a_request_makes_its_calls_on_its_own_bars():
    cpp = _cpp(
        "pred = close > open\n"
        "htf = request.security(syminfo.tickerid, \"D\", pred and close > ta.sma(close, 5))\n"
        "plot(htf ? 1 : 0)"
    )
    assert "_sec0__ta_sma_1.compute(bar.close)" in cpp


def test_a_marked_call_every_bar_reaches_keeps_its_place():
    cpp = _cpp("h = ta.highest(high, 5)[1]\nplot(h)")
    h_line = _stmt(cpp, "h = (")
    assert "_ta_highest_1.compute(current_bar_.high)" in h_line
    assert "_hist_call_1.push(_hv)" in h_line and "return _hist_call_1[(int)(1)];" in h_line


def test_emission_is_deterministic():
    assert _cpp(SETUP_FLAG) == _cpp(SETUP_FLAG)


# ---------------------------------------------------------------------------
# Compile-only (engine headers) and executable synthetic-bars checks
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "label, body",
    [
        ("ring-lazyand", PIN_RING_LAZYAND),
        ("lazyand-sma", PIN_LAZYAND_SMA),
        ("lazyand-ema", PIN_LAZYAND_EMA),
        ("ring-ternary", PIN_RING_TERNARY),
        ("setup-flag", SETUP_FLAG),
    ],
)
def test_pins_compile_against_engine_headers(label, body):
    compile_env.compile_cpp(_cpp(body), label=f"lazy-edge {label}")


_RUNTIME_PINE = _HEADER + """var int andHits = 0
var int ternaryHits = 0
var int smaHits = 0
c = bar_index % 7 == 3 and close > ta.highest(high, 5)[1]
v = bar_index % 7 == 3 ? ta.highest(high, 5)[1] : na
s = bar_index % 7 == 3 and close > ta.sma(close, 5)[1]
if c
    andHits += 1
if not na(v) and close > v
    ternaryHits += 1
if s
    smaHits += 1
"""

# 30 synthetic bars (high == close). Under the every-bar model the lazy RHS
# windows are fully warm at every ``bar_index % 7 == 3`` bar from 10 on:
#   bar 10: close 120 > highest/sma(bars 5..9)  -> hit
#   bar 17: close 100 < highest/sma(bars 12..16) -> no hit
#   bar 24: close 101 > highest/sma(bars 19..23) = 100 -> hit
# so every counter is 2. Under the per-call model the indicator has seen at
# most four samples (bars 3, 10, 17, 24) and ``[1]`` is still na: 0 hits.
_RUNTIME_CLOSES = (
    [100.0] * 5
    + [110.0, 111.0, 112.0, 113.0, 114.0]
    + [120.0]
    + [130.0, 129.0, 128.0, 127.0, 126.0, 125.0]
    + [100.0]
    + [100.0] * 6
    + [101.0]
    + [100.0] * 5
)
assert len(_RUNTIME_CLOSES) == 30

_RUNTIME_DRIVER = r"""
#include <iostream>

static Bar make_bar(double close, int64_t timestamp) {
    return Bar{close, close, close, close, 1.0, timestamp};
}

int main() {
    const double closes[] = {%(closes)s};
    const int n = sizeof(closes) / sizeof(closes[0]);
    Bar bars[30];
    for (int i = 0; i < n; ++i) {
        bars[i] = make_bar(closes[i], 1000 + static_cast<int64_t>(i) * 60000);
    }

    GeneratedStrategy precalc;
    precalc.run(bars, n);                 // static mode: _use_precalc path

    GeneratedStrategy dynamic;
    dynamic.run(bars, n, "1", "1");       // dynamic mode: inline every-bar step

    std::cout << precalc.andHits << ' ' << precalc.ternaryHits << ' '
              << precalc.smaHits << ' ' << dynamic.andHits << ' '
              << dynamic.ternaryHits << ' ' << dynamic.smaHits << '\n';
    return 0;
}
"""


def _find_engine_library() -> Path | None:
    explicit = os.environ.get("PINEFORGE_ENGINE_LIB")
    if explicit:
        path = Path(explicit).expanduser().resolve()
        return path if path.is_file() else None
    engine_inc = compile_env._ENGINE_INC
    if engine_inc is None:
        return None
    candidates: list[Path] = []
    for pattern in ("build*/lib/libpineforge.a", "build*/lib/libpineforge.dylib"):
        candidates.extend(sorted(engine_inc.parent.glob(pattern)))
    return candidates[0].resolve() if candidates else None


def _compile_and_run(source: str) -> str:
    compile_env.skip_if_no_compile_env()
    engine_lib = _find_engine_library()
    if engine_lib is None:
        pytest.skip("set PINEFORGE_ENGINE_LIB to a built PineForge engine library")
    compiler = compile_env._COMPILER
    engine_inc = compile_env._ENGINE_INC
    eigen_inc = compile_env._EIGEN_INC
    assert compiler is not None and engine_inc is not None and eigen_inc is not None
    with tempfile.TemporaryDirectory(prefix="pineforge-lazy-edge-") as tmp:
        cpp = Path(tmp) / "lazy_edge.cpp"
        exe = Path(tmp) / "lazy_edge"
        cpp.write_text(source)
        command = [compiler, "-std=c++17", "-O0",
                   *compile_env.STRATEGY_FP_FLAGS, "-I", str(engine_inc), "-I", str(eigen_inc)]
        if compile_env._GENERATED_INC is not None:
            command += ["-I", str(compile_env._GENERATED_INC)]
        command += [str(cpp), str(engine_lib), "-pthread", "-o", str(exe)]
        built = subprocess.run(command, capture_output=True, text=True)
        if built.returncode != 0:
            raise AssertionError(built.stderr or built.stdout)
        ran = subprocess.run([str(exe)], capture_output=True, text=True)
        if ran.returncode != 0:
            raise AssertionError(ran.stderr or ran.stdout)
        return ran.stdout.strip()


def test_synthetic_bars_lazy_edge_windows_are_every_bar_in_both_run_modes():
    """Executable check on synthetic bars (no feed): the per-call model would
    print ``0 0 0 0 0 0``; the every-bar rule gives 2 hits per shape in the
    precalc run and in the dynamic (input_tf/script_tf) run alike."""
    driver = _RUNTIME_DRIVER % {
        "closes": ", ".join(f"{c:.1f}" for c in _RUNTIME_CLOSES)
    }
    assert _compile_and_run(transpile(_RUNTIME_PINE) + driver) == "2 2 2 2 2 2"
