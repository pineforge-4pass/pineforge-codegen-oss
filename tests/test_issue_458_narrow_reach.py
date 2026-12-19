"""Which chart TA member does a single #458 call site receive?"""

import re

import pytest

from pineforge_codegen import transpile


_PREAMBLE = """//@version=6
strategy("conditional extrema")
gate = bar_index % 3 == 0
inputLen = input.int(5, "Length")
simpleLen = syminfo.mintick > 0 ? 5 : 6
seriesLen = time > 0 ? 5 : 6
float result = na
"""


def _assert_member(body, family, expected):
    cpp = transpile(_PREAMBLE + body + "\nplot(result)\n")
    types = re.findall(rf"^    (\w[\w:<>, ]*) _ta_{family}_\d+;$", cpp, re.M)
    assert len(types) == 1, (
        f"NOT COMPARED: ta.{family} members; expected=1, actual={len(types)} {types}"
    )
    assert types[0] == expected
    if "_PFExecutedExtreme" not in expected:
        assert "class _PFExecutedExtreme" not in cpp


def _with_lowest(body):
    """The row's script with its call written out."""
    return re.sub("CALL", "ta.lowest(low, 5)", body)


@pytest.mark.parametrize("body", [
    pytest.param("if gate\n    result := low\nelse\n    result := CALL", id="else"),
    pytest.param("if gate\n    result := low\nelse if close > open\n    result := CALL",
                 id="else-if-body"),
    pytest.param("if gate\n    if close > open\n        result := CALL", id="nested-if-body"),
    # An operand of a store, in an `if` nested in the block. Measured in twin
    # form: the same statement over a seeded source.
    pytest.param("if gate\n    if close > open\n        result := math.min(result, CALL + 0.25)",
                 id="nested-if-operand"),
    pytest.param("result := if gate\n    CALL\nelse\n    close", id="value-if"),
    pytest.param("v = if gate\n    result := CALL\n    result\nelse\n    close\nresult := v",
                 id="value-if-store"),
    pytest.param("if gate\n    result := math.abs(CALL)", id="call-argument"),
    pytest.param("if gate\n    localValue = CALL\n    result := localValue", id="local-declaration"),
    pytest.param("if gate\n    [mid, hi, lo] = ta.bb(CALL, 3, 2)\n    result := mid",
                 id="tuple-declaration"),
    # Measured in twin form: the same statement over a seeded source.
    pytest.param("if gate\n    result += CALL", id="compound-assignment"),
])
def test_if_block_position_keeps_execution_window(body):
    # The class is the execution window of a conditional extreme: wherever an
    # `if` / `else` block alone decides when the call runs, the site counts
    # its own executions, as the direct store does, measured on TradingView
    # with owned scripts (2026-12-07) for every row here
    # (analyzer/call_handlers.py::_mark_execution_window_sites).
    _assert_member(body.replace("CALL", "ta.lowest(low, 5)"), "lowest",
                   "_PFExecutedExtreme<false>")


@pytest.mark.parametrize("body", [
    pytest.param("if gate\n    result := low\nelse if close > CALL\n    result := close",
                 id="else-if-condition"),
    pytest.param("if gate\n    if close > CALL\n        result := close", id="nested-if-condition"),
])
def test_if_condition_keeps_chart_window(body):
    # The condition of an `if` in a block, measured on TradingView with owned
    # scripts (2026-12-07): the `else if` condition follows the chart window,
    # and the nested `if` condition follows the chart window on some rows and
    # its own executions on others. Both keep main's behaviour, the engine's
    # checked fixed-length type
    # (analyzer/call_handlers.py::_conditional_call_ids).
    _assert_member(body.replace("CALL", "ta.lowest(low, 5)"), "lowest",
                   "pineforge::source::PineFixedLowest")


@pytest.mark.parametrize("body", [
    pytest.param("if gate\n    result := close > open ? CALL : close", id="if-block-arm"),
    pytest.param("if gate\n    result := close > open ? close : CALL", id="if-block-third-operand"),
    pytest.param("if gate\n    result := close > open ? (high > low ? CALL : low) : close",
                 id="if-block-nested-arm"),
    # The shape TradingView's current output was read from: a declaration in
    # the then-body of an `if`, the call in the second operand and a history
    # read in the third.
    pytest.param("if gate\n    float picked = inputLen > 0 ? CALL : low[2]\n    result := picked",
                 id="if-block-declaration-arm"),
])
def test_ternary_arm_keeps_execution_window(body):
    # In an `if` block only the chosen arm of `?:` runs, so a call in an arm
    # is skipped on the bars that choose the other arm, as it is on the bars
    # where the block does not run. The site counts its own executions,
    # measured on TradingView with owned scripts (2026-12-07) for every row
    # here (analyzer/call_handlers.py::_conditional_call_ids).
    _assert_member(_with_lowest(body), "lowest", "_PFExecutedExtreme<false>")


@pytest.mark.parametrize("body", [
    pytest.param("result := CALL", id="top-level-store"),
    pytest.param("result := CALL < close ? low : high", id="ternary-condition"),
    # Outside every block a call whose own history is read runs on every bar
    # (codegen/ta.py::_lazy_edge_ta_hoist_plan), and its arguments with it.
    pytest.param("result := gate ? CALL[1] : close", id="arm-history-read"),
    pytest.param("result := gate ? ta.sma(CALL, 3)[1] : close",
                 id="arm-history-read-argument"),
])
def test_every_bar_site_keeps_chart_window(body):
    # A call that runs on every bar has no bar to skip: the condition of a
    # `?:` runs whenever the `?:` does.
    _assert_member(_with_lowest(body), "lowest", "pineforge::source::PineFixedLowest")


@pytest.mark.parametrize("body", [
    pytest.param("bool ok = false\nif gate\n    ok := gate and close > CALL\nresult := ok ? low : high",
                 id="and-operand"),
    pytest.param("bool ok = false\nif gate\n    ok := gate or close > CALL\nresult := ok ? low : high",
                 id="or-operand"),
    pytest.param("bool ok = gate and close > CALL\nresult := ok ? low : high",
                 id="top-level-and-operand"),
    # In a block, where an arm of `?:` marks its call: a lazy operand around
    # the arm, and a lazy operand in the arm, stay held.
    pytest.param("bool ok = false\nif gate\n    ok := gate and (close > open ? CALL : low) < close\n"
                 "result := ok ? low : high", id="arm-in-and-operand"),
    pytest.param("bool ok = false\nif gate\n    ok := close > open ? gate and close > CALL : false\n"
                 "result := ok ? low : high", id="and-operand-in-arm"),
    # Held: an arm of `?:` in a statement outside every `if`. Only the chosen
    # arm runs there too, but TradingView's current output is read only for
    # an arm inside an `if` block.
    pytest.param("float picked = gate ? CALL : na\nresult := picked",
                 id="held-top-level-ternary-arm"),
    pytest.param("result := gate ? CALL : close", id="top-level-second-operand"),
    pytest.param("result := gate ? close : CALL", id="top-level-third-operand"),
    pytest.param("result := gate ? (close > open ? CALL : low) : close",
                 id="top-level-nested-arm"),
    pytest.param("if (gate ? CALL : low) < close\n    result := low", id="if-head-arm"),
])
def test_unprobed_position_keeps_chart_window(body):
    # Held positions: each can skip the call on a bar, and no TradingView
    # reading relates its window to its own executions. A lazy operand has a
    # clock of its own, in an arm of `?:` or around one too; an arm of `?:`
    # outside every `if` has no reading of its own. Such a site is declared
    # as every other site of the call is: for a constant or input length,
    # with the engine's checked fixed-length type
    # (tests/test_ta_fixed_length_checks.py).
    _assert_member(body.replace("CALL", "ta.lowest(low, 5)"), "lowest",
                   "pineforge::source::PineFixedLowest")


@pytest.mark.parametrize("body", [
    pytest.param("float picked = switch\n    gate => CALL\n    => close\nresult := picked",
                 id="switch-arm"),
    pytest.param("float picked = switch\n    gate => close > open ? CALL : low\n    => close\n"
                 "result := picked", id="arm-in-switch-arm"),
    pytest.param("float total = 0.0\nfor i = 1 to 2\n    total += CALL\nresult := total",
                 id="loop-body"),
    pytest.param("float total = 0.0\nfor i = 1 to 2\n    total += gate ? CALL : low\n"
                 "result := total", id="arm-in-loop-body"),
    pytest.param("pick(bool on) =>\n    on ? CALL : close\nresult := pick(gate)",
                 id="arm-in-function-body"),
    pytest.param("pick() =>\n    CALL\nif gate\n    result := pick()",
                 id="function-called-in-if"),
])
def test_unmeasured_context_has_no_execution_window(body):
    # A `switch` arm, a loop body and a function body can each skip the call
    # on a bar too, but no TradingView reading shows the window of a call
    # there, and an arm of `?:` inside one stays with it. No site of the
    # script is marked: the execution-window class is not written.
    cpp = transpile(_PREAMBLE + _with_lowest(body) + "\nplot(result)\n")
    assert "_ta_lowest_" in cpp, "NOT COMPARED: ta.lowest members; expected at least 1, actual=0"
    assert "class _PFExecutedExtreme" not in cpp


@pytest.mark.parametrize(("family", "source", "kernel"), [
    ("lowest", "low", "_PFExecutedExtreme<false>"),
    ("highest", "high", "_PFExecutedExtreme<true>"),
])
@pytest.mark.parametrize("length", ["5", "inputLen", "simpleLen", "seriesLen"])
def test_probe_458_value_windows(family, source, kernel, length):
    expected = f"pineforge::source::FirstCallBound<{kernel}>" if length == "simpleLen" else kernel
    _assert_member(f"if gate\n    result := ta.{family}({source}, {length})", family, expected)


@pytest.mark.parametrize(("family", "source", "length", "expected"), [
    ("highestbars", "high", "simpleLen", "pineforge::source::FirstCallBound<_PFExecutedExtreme<true, true>>"),
    ("highestbars", "high", "seriesLen", "_PFExecutedExtreme<true, true>"),
    ("highestbars", "high", "5", "pineforge::source::PineFixedHighestBars"),
    ("highestbars", "high", "inputLen", "pineforge::source::PineFixedHighestBars"),
    ("lowestbars", "low", "5", "pineforge::source::PineFixedLowestBars"),
    ("lowestbars", "low", "inputLen", "pineforge::source::PineFixedLowestBars"),
    ("lowestbars", "low", "simpleLen",
     "pineforge::source::FirstCallBound<pineforge::source::PineFixedLowestBars>"),
    ("lowestbars", "low", "seriesLen", "pineforge::source::SeriesLowestBars"),
], ids=["sw3-simple", "sw3-series", "highestbars-literal", "highestbars-input",
        "lowestbars-literal", "lowestbars-input", "lowestbars-simple", "lowestbars-series"])
def test_offset_window_by_function_and_length(family, source, length, expected):
    _assert_member(f"if gate\n    result := ta.{family}({source}, {length})", family, expected)


@pytest.mark.parametrize(("call", "family", "expected"), [
    # Both spellings are one call (the one-argument form is high- / low-sourced); differs from earlier main.
    ("ta.highest(5)", "highest", "_PFExecutedExtreme<true>"),
    # Both spellings are one call (the one-argument form is high- / low-sourced); differs from earlier main.
    ("ta.lowest(length=5)", "lowest", "_PFExecutedExtreme<false>"),
    ("ta.highestbars(seriesLen)", "highestbars", "pineforge::source::SeriesHighestBars"),
])
def test_implicit_source_uses_family_window(call, family, expected):
    _assert_member(f"if gate\n    result := {call}", family, expected)


@pytest.mark.parametrize(("declaration", "kernel"), [
    ("const int n = 5", "pineforge::source::PineFixedHighestBars"),
    ("n = inputLen + 1", "pineforge::source::PineFixedHighestBars"),
    ("simple int n = 5", "_PFExecutedExtreme<true, true>"),
    ("series int n = 5", "_PFExecutedExtreme<true, true>"),
])
def test_highestbars_uses_the_bound_qualifier(declaration, kernel):
    # Each length fits the ordinary constructor. Only the bound Pine
    # qualifier distinguishes these sites for SW3's window.
    _assert_member(declaration + "\nif gate\n    result := ta.highestbars(high, n)",
                   "highestbars", kernel)
