"""The bare ``ta.vwap`` property is the VWAP of hlc3, bound to its own site.

The Pine v6 reference says ``ta.vwap`` "uses hlc3 as its source series".
On a daily bar it equals ``hlc3``, as recorded on TradingView. Using
``close`` instead would make ``close < ta.vwap`` false on that bar.

Each property read has its own state. Inside ``request.security()``,
``security_series_slot_is_new`` advances the request's VWAP once per
requested bar. Sharing the chart's VWAP would mix chart and request updates.
"""

from __future__ import annotations

import re

from pineforge_codegen import transpile


HLC3_CHART = "((current_bar_.high + current_bar_.low + current_bar_.close) / 3.0)"
HLC3_SEC = "((bar.high + bar.low + bar.close) / 3.0)"
SYM_TAIL = "PF_VWAP_SESSION_ANCHOR_ARGS(syminfo_.timezone, syminfo_.session))"


def _pine(body: str) -> str:
    return f'//@version=6\nstrategy("T")\n{body}\nplot(close)\n'


def _calls(cpp: str, symbol: str) -> list[str]:
    return [m.group(0) for m in re.finditer(rf"\b{re.escape(symbol)}\([^;]*", cpp)]


def test_bare_property_reads_hlc3_not_close():
    cpp = transpile(_pine("v = ta.vwap"))
    computes = [c for c in _calls(cpp, "_ta_vwap_1.compute") if "current_bar_" in c]
    assert computes, cpp
    for call in computes:
        assert call.startswith("_ta_vwap_1.compute(" + HLC3_CHART + ", current_bar_.volume, current_bar_.timestamp " + SYM_TAIL), call
        assert "current_bar_.close, current_bar_.volume" not in call, call
    for call in _calls(cpp, "_ta_vwap_1.recompute"):
        assert call.startswith("_ta_vwap_1.recompute(" + HLC3_CHART), call
    # The historical precalculation loop feeds bars[i] with the same source.
    precalc = [c for c in _calls(cpp, "_ta_vwap_1.compute") if "bars[i]" in c]
    assert precalc, cpp
    for call in precalc:
        assert call.startswith("_ta_vwap_1.compute(((bars[i].high + bars[i].low + bars[i].close) / 3.0), bars[i].volume"), call


def test_property_and_explicit_hlc3_call_agree():
    cpp = transpile(_pine("v = ta.vwap\nw = ta.vwap(hlc3)"))
    v_calls = [c for c in _calls(cpp, "_ta_vwap_1.compute") if "current_bar_" in c]
    w_calls = [c for c in _calls(cpp, "_ta_vwap_2.compute") if "current_bar_" in c]
    assert v_calls and w_calls, cpp
    assert v_calls[0].replace("_ta_vwap_1", "X") == w_calls[0].replace("_ta_vwap_2", "X")


def test_two_bare_reads_are_two_sites_each_advanced_once():
    cpp = transpile(_pine("v = ta.vwap\nw = ta.vwap"))
    body = cpp[cpp.index("void on_source_bar("):]
    body = body[: body.index("void precalculate(")] if "void precalculate(" in body else body
    assert len([c for c in _calls(body, "_ta_vwap_1.compute")]) == 1, body
    assert len([c for c in _calls(body, "_ta_vwap_2.compute")]) == 1, body


def test_bare_property_inside_security_binds_to_its_own_evaluator_member():
    cpp = transpile(_pine(
        'v = ta.vwap\n'
        's = request.security(syminfo.tickerid, "D", ta.vwap)\n'
        'if v > s\n'
        '    strategy.entry("L", strategy.long)\n'
    ))
    evaluator = cpp[cpp.index("void _eval_security_0("):]
    evaluator = evaluator[: evaluator.index("}\n")]
    # Its own member, advanced by the requested context's slot rule, fed the
    # requested bar's hlc3 -- never the chart member or the chart tick rule.
    assert "security_series_slot_is_new(0) ? _sec0__ta_vwap_2.compute(" + HLC3_SEC + ", bar.volume, bar.timestamp " + SYM_TAIL in evaluator, evaluator
    assert "_ta_vwap_1" not in evaluator, evaluator
    assert "history_advances_new_bar()" not in evaluator, evaluator
    assert "current_bar_" not in evaluator, evaluator
    assert "ta::VWAP _sec0__ta_vwap_2;" in cpp, cpp
    # The chart read keeps its own member and hlc3 source.
    chart = [c for c in _calls(cpp, "_ta_vwap_1.compute") if "current_bar_" in c]
    assert chart and chart[0].startswith("_ta_vwap_1.compute(" + HLC3_CHART), chart


def test_bare_property_inside_security_same_tf_as_chart():
    # The request needs its own VWAP even on the chart's timeframe.
    cpp = transpile(_pine(
        'vw = request.security(syminfo.tickerid, timeframe.period, ta.vwap, lookahead=barmerge.lookahead_off)\n'
        'if close > vw\n'
        '    strategy.entry("L", strategy.long)\n'
    ))
    evaluator = cpp[cpp.index("void _eval_security_0("):]
    evaluator = evaluator[: evaluator.index("}\n")]
    assert "_sec0__ta_vwap_1.compute(" + HLC3_SEC in evaluator, evaluator
    assert "history_advances_new_bar()" not in evaluator, evaluator


def test_user_declared_vwap_variable_is_not_the_property():
    """The script computes ``vwap`` from its own running sums.

    ``close - vwap`` reads that variable. Only a read of ``ta.vwap`` needs
    the built-in VWAP calculation and its ``ta::VWAP`` member.
    """
    cpp = transpile(_pine(
        "var float sumPV = 0.0\n"
        "var float sumV = 0.0\n"
        "float v = math.max(nz(volume, 0.0), 1.0)\n"
        "sumPV := sumPV + hlc3 * v\n"
        "sumV := sumV + v\n"
        "float vwap = sumV > 0 ? sumPV / sumV : na\n"
        "float z = (close - vwap) / 2.0\n"
        "if z > 2.0\n"
        "    strategy.entry(\"S\", strategy.short)\n"
    ))
    assert "_ta_vwap_" not in cpp, cpp
    assert "ta::VWAP" not in cpp, cpp
    assert "PF_VWAP_SESSION_ANCHOR_ARGS" not in cpp, cpp
    assert "vwap" in cpp  # the user's own variable is what the read resolves to
