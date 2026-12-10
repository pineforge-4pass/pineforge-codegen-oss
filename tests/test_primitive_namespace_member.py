"""A primitive input has no record fields to hide a namespace member."""

from pineforge_codegen import transpile
from tests._compile import compile_cpp


def test_session_input_keeps_builtin_market_predicate():
    cpp = transpile("""//@version=6
strategy("Session input")
session = input.session("0900-1700")
bool active = session.ismarket
plot(active ? 1 : 0)
""")
    assert ("(script_tf_.empty() ? _pf_session_market_(syminfo_.session, "
            "syminfo_.timezone, script_tf_, current_bar_.timestamp) "
            ": session_ismarket_)") in cpp
    compile_cpp(cpp, label="session_input_market_predicate")


def test_chart_point_keeps_host_field_and_namespace_lookup():
    # Pins main's lookup order as a regression guard; not a TradingView reading.
    cpp = transpile("""//@version=6
strategy("Point member lookup")
scalePrice(chart.point samplePoint, chart.point timeframe) =>
    samplePoint.price * timeframe.multiplier
p = chart.point.now(close)
scaled = scalePrice(p, p)
plot(scaled)
""")
    assert any("samplePoint.price" in line and "tf_multiplier(script_tf_)" in line
               for line in cpp.splitlines())
    compile_cpp(cpp, label="chart_point_member_lookup")
