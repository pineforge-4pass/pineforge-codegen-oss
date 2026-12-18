"""VWAP needs trading hours; Pine reads the session kind in the same context."""

from pineforge_codegen import transpile


# Derived from the rule; not measured
VWAP_CLOCK = "PF_VWAP_SESSION_ANCHOR_ARGS(syminfo_.timezone, syminfo_.session_hours())"


def _body(cpp: str, method: str) -> str:
    return cpp[cpp.index(f"void {method}("):].split("\n    }", 1)[0]


def test_requested_vwap_uses_the_active_symbols_hours():
    # The host swaps in the requested symbol's syminfo_ during evaluation.
    cpp = transpile("""//@version=6
strategy("VWAP of a requested symbol", overlay = true)
above = request.security("CME_MINI:ES1!", "15", close > ta.vwap)
if above and not above[1]
    strategy.entry("L", strategy.long)
if above[1] and not above
    strategy.close("L")
""")
    evaluator = _body(cpp, "_eval_security_0")
    for method in ("compute", "recompute"):
        call = evaluator.partition(f"_sec0__ta_vwap_1.{method}(")[2].partition(";")[0]
        call = call.partition(" : ")[0]
        # Derived from the rule; not measured
        assert "bar.volume, bar.timestamp " + VWAP_CLOCK in call


def test_chart_and_requested_bands_keep_the_pine_session_kind():
    # Give both sites a live Pine read as well as a default day anchor.
    cpp = transpile("""//@version=6
strategy("Chart and requested sessions")
[basis, upper, lower] = ta.vwap(close, stdev_mult=2.0)
other = request.security("TEST:OTHER", "15", upper > close and syminfo.session == "regular")
if other and close > basis and syminfo.session == "regular"
    strategy.entry("L", strategy.long)
""")
    for method, bar in (("on_source_bar", "current_bar_"), ("_eval_security_0", "bar")):
        body = _body(cpp, method)
        # Derived from the rule; not measured
        assert f"{bar}.volume, {bar}.timestamp " + VWAP_CLOCK in body
        # Derived from the rule; not measured
        assert 'syminfo_.session_kind == std::string("regular")' in body


def test_requested_tuple_alone_emits_the_vwap_clock():
    cpp = transpile("""//@version=6
strategy("Requested clock")
[price, kind] = request.security("TEST:OTHER", "15", [ta.vwap, syminfo.session])
if close > price and kind == "regular"
    strategy.entry("L", strategy.long)
""")
    evaluator = _body(cpp, "_eval_security_0")
    # Derived from the rule; not measured
    assert VWAP_CLOCK in evaluator
    # Derived from the rule; not measured
    assert "syminfo_.session_kind" in evaluator
    # Derived from the rule; not measured
    assert "#define PF_VWAP_SESSION_ANCHOR_ARGS(tz, sess) , tz, sess" in cpp
