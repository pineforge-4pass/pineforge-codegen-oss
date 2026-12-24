"""User calls under builtin calls in a ``request.security`` payload read the
requested bar.

``_build_security_expr`` inlines a user function it meets, but a node it has
no case for (``nz(...)``, ``na(...)``, ``str.tostring(...)``, a user method
call) went to the chart's expression visitor whole. Everything below that
node was then lowered on the chart's terms: ``nz(f())`` called the chart
method ``f()``, which reads ``current_bar_``; ``close.g()`` called
``_udt_float_g(bar.close)``, whose body adds the chart bar's ``open``;
``nz(ta.sma(close, 3))`` read the chart's SMA member (its precalculated
series); ``nz(src[1])`` in a helper read the chart's ``_s_close``. The
builder now hands every such node back to itself while the visitor renders
the wrapper, and inlines a typed user method like any helper.

TradingView's tape of ``sec2_payload_udf`` (``fixtures/security2_tv``) reads
each of those shapes on a 60-minute payload: all 265 exit Signals now match;
the build before the lowering matched none of them.

A function or method of several lines runs there too, as TradingView's
recording of one shows on 2,013 of 2,013 chart bars
(``test_requested_function_lines.py``).

A call the evaluator refuses (a helper a bare payload refuses, a method it
cannot inline), or one beside something it cannot read there (``barstate.*``,
history the builder does not own), runs on the requested bar too: the request
gets lines of its own (``pineforge_codegen/requested_lines.py``), which run
there as they run on a chart of that timeframe.
"""

from __future__ import annotations

import re

import pytest

from pineforge_codegen import transpile
from tests import _compile as compile_env
from tests import _series_sma_oracle as oracle
from tests._e2e import Build, reference_codegen, skip_unless_e2e_env
from tests._security_tapes import mismatches, replay, source, tape_exits
from tests.test_history_on_requested_bars import _hours
from tests.test_requested_loop_state import NA

# Codegen main just before the payload lowering this test guards was merged
# (#144); a commit outside main's history never reaches CI.
PRE_FIX = "b0231c38fc5128fae006dbda2c3770cbaa184dce"


def test_payload_calls_read_the_requested_bar_like_the_tape(tmp_path_factory):
    engine = skip_unless_e2e_env()
    base = tmp_path_factory.mktemp("security2_payload_udf")
    builds = {"probe": Build(source("sec2_payload_udf"))}
    legacy = reference_codegen(PRE_FIX)
    assert legacy is not None, f"NOT COMPARED: the codegen before the lowering ({PRE_FIX}) is unavailable"
    builds["pre_fix"] = Build(source("sec2_payload_udf"), codegen=legacy)
    exits = replay(engine, base, builds)
    tape = tape_exits("sec2_payload_udf")
    assert len(tape) == 265
    missed = mismatches(tape, exits["probe"])
    assert not missed, "\n".join(missed[:10])
    # The codegen before the lowering read the chart bar in a1, a3, a4 and a5:
    # not one of its exits spells TradingView's values.
    assert all(exits["pre_fix"].get(ms) != signal for ms, signal in tape.items())
    print(f"payload calls: {len(tape)} of {len(tape)} exit Signals equal TradingView's "
          "(the codegen before the lowering: 0)")


def _eval_body(cpp: str) -> str:
    start = cpp.index("void _eval_security_0(")
    return cpp[start:cpp.index("\n    }\n", start)]


def test_payload_calls_are_inlined_on_the_requested_bar():
    cpp = transpile(source("sec2_payload_udf"))
    evaluators = cpp[cpp.index("void _eval_security_0("):cpp.index("void evaluate_security(")]
    # No chart method, chart TA member or chart close series is reached from
    # an evaluator.
    for chart_read in (r"\bf\(\)", r"\bk_cs\d", r"\b_udt_float_g\(",
                       r"(?<!\w)_ta_sma_1\.", r"\b_precalc_", r"\b_s_close\b"):
        assert not re.search(chart_read, evaluators), chart_read
    assert "is_na(_nz_v) ? (0.0) : _nz_v" in _eval_body(cpp)


def _eval_bodies(cpp: str) -> str:
    return cpp[cpp.index("void _eval_security_0("):cpp.index("void evaluate_security(")]


def _transpiled(src: str) -> dict:
    from pineforge_codegen import transpile_full
    return transpile_full(src)


def test_requested_rewrite_leaves_bar_text_in_a_literal():
    body = _eval_body(transpile('//@version=6\nstrategy("Text")\n'
        'v = request.security(syminfo.tickerid, "60", str.length("current_bar_.close"))\n'
        'plot(v)\n'))
    assert '"current_bar_.close"' in body


def test_requested_color_method_uses_scalar_binding():
    body = _eval_body(transpile('//@version=6\nstrategy("Color receiver")\n'
        'method value(color c) => close + color.t(c)\n'
        'shade = color.red\n'
        'v = request.security(syminfo.tickerid, "60", shade.value())\nplot(v)\n'))
    assert "bar.close" in body
    assert "_udt_color_value" not in body


@pytest.mark.parametrize("timeframe", [None, "720", "D"], ids=["chart", "same", "daily"])
@pytest.mark.parametrize("declarations,call,chart,daily", [
    # The red channel is the bar number modulo 251 on the chosen timeframe.
    pytest.param(
        "method probeRead(color c) => color.r(c)\n"
        "shade = color.rgb(bar_index % 251, 0, 0, 0)\n",
        "shade.probeRead()", tuple(range(8)), (None, 0, 0, 1, 1, 2, 2, 3),
        id="color",
    ),
    # Each day opens at the previous close. The four days run from 9 to
    # 9.5, 9.5 to 9, 9 to 9 and 9 to 11. A flat day counts as down.
    pytest.param(
        "enum Side\n"
        "    down\n"
        "    up\n"
        "method probeRead(Side s) => s == Side.up ? 1.0 : -1.0\n"
        "side = close > open ? Side.up : Side.down\n",
        "side.probeRead()", (1, -1, -1, 1, 1, -1, -1, 1), (None, 1, 1, -1, -1, -1, -1, 1),
        id="enum",
    ),
])
def test_method_on_a_computed_global_reads_the_selected_bars(
    declarations, call, chart, daily, timeframe,
):
    # Two half-days per day, starting at midnight. With lookahead off the
    # first daily result is missing until the second half-day closes.
    closes = (10, 9.5, 8, 9, 12, 9, 8, 11)
    expression = (call if timeframe is None else
                  f'request.security(syminfo.tickerid, "{timeframe}", {call})')
    source = ('//@version=6\nstrategy("Method on a computed value")\n'
              + declarations + f"observed = {expression}\n")
    cpp = transpile(source)
    driver = oracle.per_bar_driver(("observed",), closes=closes, minutes=720)
    output = compile_env.run_emitted_tu(cpp, driver, opt="-O0", label="computed-receiver")
    rows = [line.split() for line in output.splitlines()]
    expected = daily if timeframe == "D" else chart
    assert len(rows) == len(expected) and all(len(row) == 1 for row in rows), (
        f"NOT COMPARED: expected {len(expected)} single-value rows, got {len(rows)}: {rows!r}"
    )
    assert tuple(None if cell == "na" else float(cell) for cell, in rows) == expected


def test_requested_method_can_read_the_bar_with_an_object_receiver():
    body = _eval_body(transpile("""//@version=6
strategy("Requested method")
type Quote
    float previous
priceFor(Quote source, float price) => price
method current(Quote self) => priceFor(self, close)
quote = Quote.new(open)
v = request.security(syminfo.tickerid, "60", quote.current())
plot(v)
"""))
    assert "_req_sec_0 = bar.close;" in body


def test_bar_index_used_only_in_a_method_gets_a_requested_counter():
    body = _eval_body(transpile('//@version=6\nstrategy("Counter")\n'
        'method positionOf(float x) => bar_index + x\n'
        'v = request.security(syminfo.tickerid, "60", close.positionOf())\nplot(v)\n'))
    assert "_sec0_bar_index_" in body
    assert "pine_bar_index()" not in body


def test_a_method_with_statements_runs_on_the_requested_bar():
    # Recorded on TradingView for a function: each line of its body reads the
    # requested bar. A method is a function with a receiver.
    src = """//@version=6
strategy("method with statements")
method m(float x) =>
    y = x * 2
    y + 1
method e(float x) => x * 2 + 1
v = request.security(syminfo.tickerid, "60", close.m())
w = request.security(syminfo.tickerid, "60", close.e())
plot(v + w)
"""
    result = _transpiled(src)
    body = _eval_bodies(result["cpp"])
    local, = re.findall(r"double (_sec0_float_m_\d+_y) = \(bar\.close \* 2\);", body)
    assert f"_req_sec_0 = ({local} + 1);" in body, body
    assert "_req_sec_1 = ((bar.close * 2) + 1);" in body, body
    assert "_udt_float_m" not in body, body
    assert not any("on the chart's bar" in d.message for d in result["diagnostics"])
    compile_env.compile_cpp(result["cpp"], label="security-method-with-statements")


def test_a_method_with_a_loop_runs_on_the_requested_bar():
    # The same rule: the loop adds the closes of three requested days.
    src = """//@version=6
strategy("method loop")
method sumBack(float src, int n) =>
    s = 0.0
    for i = 0 to n - 1
        s += src[i]
    s
v = request.security(syminfo.tickerid, "D", close.sumBack(3))
plot(v)
"""
    result = _transpiled(src)
    body = _eval_bodies(result["cpp"])
    assert "_sec0_hist_close" in body, body
    assert "_udt_float_sumBack" not in body, body
    assert not any("on the chart's bar" in d.message for d in result["diagnostics"])
    compile_env.compile_cpp(result["cpp"], label="security-method-loop")


@pytest.mark.parametrize("definition, call", [
    ("method g", "close.g()"), ("g", "g(close)"),
], ids=["method", "function"])
def test_method_default_binds_in_the_declaration_scope(definition, call):
    # expectation corrected: LEN = 3 -> const int LEN = 3 here and below, because TradingView
    # refuses any other variable as a default (CE10132).
    src = f"""//@version=6
strategy("method default")
const int LEN = 3
{definition}(float x, int n = LEN) => x * n
f(float LEN) => {call} + LEN * 0
v = request.security(syminfo.tickerid, "60", f(10))
plot(v)
"""
    # The parameter is a float, so the 10 it is given is one.
    assert "_req_sec_0 = ((bar.close * 3) + ((double)(10) * 0));" in _eval_bodies(transpile(src))


def test_method_integer_default_keeps_its_type_under_a_local_shadow():
    src = """//@version=6
strategy("method default local shadow")
const int LEN = 3
method g(float x, int n = LEN) => x * n
f() =>
    float LEN = 10.0
    close.g()
v = request.security(syminfo.tickerid, "60", f())
plot(v)
"""
    cpp = transpile(src)
    # The omitted n uses the global integer 3, so the requested close is multiplied by 3.
    assert "_req_sec_0 = (bar.close * 3);" in _eval_bodies(cpp)
    compile_env.compile_cpp(cpp, label="security-method-default-local-shadow")


@pytest.mark.parametrize("name, src", [
    ("compound history", """//@version=6
strategy("global history")
x = high - low
a = request.security(syminfo.tickerid, "60", nz(x[1]))
plot(a)
"""),
    ("switch and if values", """//@version=6
strategy("global selection")
x = switch
    close > open => 1.0
    => -1.0
y = if close > open
    2.0
else
    3.0
v = request.security(syminfo.tickerid, "60", nz(x) + nz(y))
plot(v)
"""),
    ("tuple and request bindings", """//@version=6
strategy("global tuple")
d = request.security(syminfo.tickerid, "D", close)
w = request.security(syminfo.tickerid, "W", nz(d))
[a, b] = request.security(syminfo.tickerid, "D", [close, open])
w2 = request.security(syminfo.tickerid, "W", nz(a))
plot(w + w2)
"""),
])
def test_globals_the_builder_cannot_redraw_keep_the_chart_member(name, src):
    # All these forms compiled before the evaluator could lower global history.
    compile_env.compile_cpp(transpile(src), label=f"security-chart-global-{name.replace(' ', '-')}")


def test_a_builtin_rendering_an_argument_twice_emits_the_helper_once():
    src = """//@version=6
strategy("format helper")
f() => ta.sma(close, 3) * 2
x = request.security(syminfo.tickerid, "60", str.format("{0}", f()))
plot(close)
"""
    body = _eval_bodies(transpile(src))
    assert body.count(".compute(bar.close)") == 1, body
    assert not re.search(r"\bf(_cs\d+)?\(\)", body), body

@pytest.mark.parametrize("lines, payload, values", [
    pytest.param("""type Acc
    float total = 0.0
method value(Acc this) => this.total
acc = Acc.new()
acc.total := close
""", "acc.value()", [7, 3, 9, 4, 10], id="a method on an object"),
    # The close and the closes so far: 7, 10, 19, 23 and 33.
    pytest.param("""var float acc = 0.0
acc += close
method m(float x) => x + acc
""", "close.m()", [14, 13, 28, 27, 43], id="a method that reads a variable"),
    pytest.param("""grid = matrix.new<float>(1, 1, 1.0)
first(matrix<float> a) => matrix.get(a, 0, 0)
""", "nz(first(grid)) + close * 10", [71, 31, 91, 41, 101], id="collection argument"),
    # The script's array on the requested bar. Its first bar is hour 0.
    pytest.param("""arr = array.from(close, open)
first(array<float> a) => barstate.isfirst ? 0.0 : a.get(0)
outer(array<float> b) => nz(first(b))
""", "outer(arr)", [0, 3, 9, 4, 10], id="an array handed on"),
    # The averages are na, 5, 6, 6.5 and 7.
    pytest.param("""f() =>
    s = ta.sma(close, 2)
    s - ta.sma(close, 2)[1]
""", "nz(f())", [0, 0, 1, 0.5, 0.5], id="TA history in a multi-statement helper"),
    # Those of the hours 0, 0, 2, 2 and 4.
    pytest.param("g(float x, int k) => ta.sma(x, 2)[k]\n", "nz(g(close, bar_index % 2))",
                 [0, 0, 6, 6, 7], id="series TA history index"),
    pytest.param("""f() =>
    var a = array.new<float>(3, 1.0)
    n = a.size()
    n * close
""", "nz(f())", [21, 9, 27, 12, 30], id="collection var state"),
    pytest.param("f(x) => x * 3\n", "nz(f(f(close)))", [63, 27, 81, 36, 90],
                 id="a call in its own argument"),
    pytest.param("""method m2(float x) =>
    s = ta.sma(x, 2)
    s - ta.sma(x, 2)[1]
""", "close.m2()", [NA, NA, 1, 0.5, 0.5], id="method TA history"),
    pytest.param("method lagged(float x, int k) => ta.sma(x, 2)[k]\n",
                 "close.lagged(bar_index % 2)", [NA, NA, 6, 6, 7], id="method series TA index"),
    pytest.param("method sc(float x, int n = 3) => x * n\n", "close.sc().sc()",
                 [63, 27, 81, 36, 90], id="chained method"),
    # ``g`` runs for the first value alone, and gives 1 there.
    pytest.param("""g() =>
    var int c = 0
    c += 1
    c
method m1(float x) =>
    var float first = g()
    x + first
""", "close.m1()", [8, 4, 10, 5, 11], id="method var initializer"),
    # The timeframe and the first bar are the request's: 60 minutes, and hour 0.
    pytest.param("tfm = timeframe.multiplier * 1\nf(x) => x * 2\n", "nz(f(close) * tfm)",
                 [840, 360, 1080, 480, 1200], id="a call beside a timeframe"),
    pytest.param("f(x) => x * 2\n", "nz(f(close) * (barstate.isfirst ? 1 : 0))",
                 [14, 0, 0, 0, 0], id="a call beside the first bar"),
    # ``strategy.equity`` keeps ``nz`` on the chart. The parameter beside it is
    # still the requested value, and ``g`` still the script's variable, not the
    # local of that name in the calling function.
    pytest.param("f(float x) => nz(x, strategy.equity)\n", "f(close)", [7, 3, 9, 4, 10],
                 id="a parameter beside a chart read"),
    pytest.param("""g = input.float(5.0)
inner() => nz(g, strategy.equity)
outer() =>
    g = close
    inner() + g
""", "outer()", [12, 8, 14, 9, 15], id="a global below a caller's local of its name"),
])
def test_calls_the_evaluator_refuses_run_on_the_requested_bar(lines, payload, values):
    # The hours end at 7, 3, 9, 4 and 10. A bare payload refuses these calls, or
    # they stand beside something that the evaluator cannot read there.
    src = f"""//@version=6
strategy("calls that need lines of their own")
{lines}v = request.security(syminfo.tickerid, "60", {payload})
plot(v)
"""
    assert _hours(src, "security-calls-with-lines") == pytest.approx(values, nan_ok=True)


def _assert_previous_body(evaluator, name):
    """The prior close minus open comes from the last completed requested bar."""
    assert "double _hv = ((bar.close - bar.open));" in evaluator, evaluator
    assert "int _hidx = (int)(1);" in evaluator, evaluator
    assert "_sec0_expr_hist_0[_hidx - 1]" in evaluator, evaluator
    assert evaluator.count("_sec0_expr_hist_0.push(") == 1, evaluator
    assert f"{name}[1]" not in evaluator, evaluator


def test_a_global_and_its_history_stay_on_one_clock():
    # TradingView reading e2d057c3, recorded 12-14: mom - mom[1] subtracts the previous requested day's body from today's.
    src = """//@version=6
strategy("one clock")
mom = close - open
a = request.security(syminfo.tickerid, "D", nz(mom - mom[1]))
b = request.security(syminfo.tickerid, "D", nz(ta.sma(close, 5)[1]))
x = ta.sma(close, 5)
k = bar_index % 3
c = request.security(syminfo.tickerid, "D", nz(x[k]))
plot(a + b + c)
"""
    cpp = transpile(src)
    body = _eval_bodies(cpp)
    first = body[:body.index("void _eval_security_1(")]
    _assert_previous_body(first, "mom")
    assert "(bar.close - bar.open) - " in first and "mom[0]" not in first, first
    second = body[body.index("void _eval_security_1("):body.index("void _eval_security_2(")]
    assert "_sec1__ta_sma_1_hist[0]" in second and "_hist_call" not in second
    compile_env.compile_cpp(cpp, label="security-one-clock")


def test_a_call_beside_global_history_reads_the_requested_bar():
    # TradingView reading e2d057c3, recorded 12-14: f(g) - g[1] uses twice the current hourly body minus the previous hour's body.
    src = """//@version=6
strategy("call beside a global")
g = close - open
f(x) => x * 2
a = request.security(syminfo.tickerid, "60", nz(f(g) - g[1]))
b = request.security(syminfo.tickerid, "60", nz(f(g)))
c = request.security(syminfo.tickerid, "60", nz(f(g) - g))
plot(a + b + c)
"""
    result = _transpiled(src)
    body = _eval_bodies(result["cpp"])
    first = body[:body.index("void _eval_security_1(")]
    second = body[body.index("void _eval_security_1("):body.index("void _eval_security_2(")]
    third = body[body.index("void _eval_security_2("):]
    _assert_previous_body(first, "g")
    assert "((bar.close - bar.open) * 2) - " in first, first
    assert "((bar.close - bar.open) * 2)" in second, second
    assert "((bar.close - bar.open) * 2) - (bar.close - bar.open)" in third, third
    assert not any("on the chart's bar" in d.message for d in result["diagnostics"])
    compile_env.compile_cpp(result["cpp"], label="security-call-beside-global")


def test_a_refused_call_leaves_no_minted_site_behind():
    # Rendering an attempt mints ids and names (each place that calls
    # ``math.random`` has a number, where its stream begins without a seed); a
    # refused attempt gives them back, so the numbers have no gap.
    src = """//@version=6
strategy("refused attempt ids")
f() =>
    r = math.random(0, 1, 7)
    s = ta.sma(close, 5)
    r + s - ta.sma(close, 5)[1]
v = request.security(syminfo.tickerid, "60", nz(f()))
w = request.security(syminfo.tickerid, "60", math.random(0, 1, 42))
plot(v + w)
"""
    cpp = transpile(src)
    # The last argument of ``math::RandomStream::draw`` (the engine's ``math.hpp``).
    places = {int(m) for m in re.findall(r"\.draw\(.*?, (\d+)u\)", cpp)}
    assert len(places) > 1 and places == set(range(len(places))), places
    compile_env.compile_cpp(cpp, label="security-refused-attempt-ids")


def test_a_call_multiplied_by_requested_history():
    # TradingView reading e2d057c3, recorded 12-14: g[1] multiplies f(close) by the previous requested hour's body.
    result = _transpiled("""//@version=6
strategy("history beside a call")
g = close - open
f(x) => x * 2
v = request.security(syminfo.tickerid, "60", nz(f(close) * g[1]))
plot(v)
""")
    body = _eval_body(result["cpp"])
    _assert_previous_body(body, "g")
    assert "(bar.close * 2) * " in body, body
    assert not any("on the chart's bar" in d.message for d in result["diagnostics"])
    compile_env.compile_cpp(result["cpp"], label="security-history-beside-call")


def test_a_draw_leaves_the_call_beside_it_on_the_requested_bar():
    # A request takes its random numbers on the requested bars (the engine's
    # docs/coverage.md, "The numbers of `math.random`"), so f(close) stays there.
    result = _transpiled("""//@version=6
strategy("draw beside a call")
f(x) => x * 2
v = request.security(syminfo.tickerid, "60", nz(f(close) * math.random(0, 1, 3)))
plot(v)
""")
    body = _eval_body(result["cpp"])
    assert "(bar.close * 2) * " in body, body
    assert "_sec0_random_streams[0].draw(" in body, body
    assert not any("on the chart's bar" in d.message for d in result["diagnostics"])
    compile_env.compile_cpp(result["cpp"], label="security-draw-beside-call")


@pytest.mark.parametrize("read", [
    "(session.isfirstbar ? 1 : 0)",
    "(time < timestamp(2024, 1, 1) ? 1 : 0)",
])
def test_the_requested_bars_clock_leaves_the_call_beside_it_there(read):
    # A flag of the session means the bar that is read, as ``time`` does, and
    # ``timestamp`` only what it is given (the values of other words of the
    # clock are in tests/test_requested_function_lines.py).
    result = _transpiled(f"""//@version=6
strategy("clock beside a call")
f(x) => x * 2
v = request.security(syminfo.tickerid, "60", nz(f(close) * {read}))
plot(v)
""")
    body = _eval_body(result["cpp"])
    assert "(bar.close * 2)" in body and not re.search(r"\bf(_cs0)?\(", body), body
    assert not any("on the chart's bar" in d.message for d in result["diagnostics"])
    compile_env.compile_cpp(result["cpp"], label="security-clock-beside-call")


def test_a_method_and_global_history_use_requested_bars():
    # TradingView reading e2d057c3, recorded 12-14: g.m() uses this hour's g and nz(g[1]) uses the previous requested hour's g.
    src = """//@version=6
strategy("mixed evaluator")
float g = close - open
method m(float x) => x * 2
v = request.security(syminfo.tickerid, "60", g.m() - nz(g[1]))
w = request.security(syminfo.tickerid, "60", g.m() - g)
plot(v + w)
"""
    result = _transpiled(src)
    body = _eval_bodies(result["cpp"])
    first = body[:body.index("void _eval_security_1(")]
    second = body[body.index("void _eval_security_1("):]
    _assert_previous_body(first, "g")
    assert "((bar.close - bar.open) * 2) - " in first and "_nz_v" in first, first
    assert "((bar.close - bar.open) * 2) - (bar.close - bar.open)" in second, second
    assert not any("on the chart's bar" in d.message for d in result["diagnostics"])
    compile_env.compile_cpp(result["cpp"], label="security-mixed-evaluator")


@pytest.mark.parametrize(
    "chart_declaration",
    ("", "source = open", "source = open + 10000.0"),
    ids=("no-chart-name", "chart-open", "chart-open-offset"),
)
def test_a_helper_local_named_source_is_not_the_charts_source(chart_declaration):
    # The hours have ranges of 6, 6, 5, 7 and 6 and move by 4, -5, 4, -7 and 5.
    # From each range goes the move of the hour before; hour 0 has none, and
    # takes 1 for it. (TradingView reading e2d057c3, recorded 12-14: g[1] is the
    # previous requested bar's.)
    src = f"""//@version=6
strategy("reserved helper local")
{chart_declaration}
float g = close - open
h() =>
    source = high - low
    nz(source) - nz(g[1], barstate.isfirst ? 1.0 : 0.0)
v = request.security(syminfo.tickerid, "60", h())
plot(v)
"""
    assert _hours(src, "security-source-local") == [5, 2, 10, 3, 13]


def test_ta_tuple_elements_read_their_field_of_the_requested_result():
    src = """//@version=6
strategy("TA tuple element")
[macdLine, signalLine, histLine] = ta.macd(close, 12, 26, 9)
macdBias() => macdLine > signalLine ? 1.0 : -1.0
v = request.security(syminfo.tickerid, "D", nz(macdBias()))
plot(v)
"""
    cpp = transpile(src)
    body = _eval_bodies(cpp)
    assert ".macd" in body and ".signal" in body, body
    compile_env.compile_cpp(cpp, label="security-ta-tuple-element")


@pytest.mark.parametrize("name, payload", [
    ("method beside the helper", "f() * 2 - f() + nz(close.m()) * 0 + bar_index * 0"),
    ("method", "f() * 2 - f() + nz(close.m()) * 0"),
    ("plain helper", "f() * 2 - f() + g()"),
])
def test_a_ta_site_a_helper_also_computes_is_computed_once(name, payload):
    # A multi-statement helper computes its TA where it is inlined; the same
    # site read elsewhere in the payload is computed once in the prologue, not
    # once per read (every earlier build fed the SMA twice per requested bar
    # for the plain helper).
    src = f"""//@version=6
strategy("TA computed once")
f() => ta.sma(close, 5)
g() =>
    y = close + f()
    y
method m(float x) =>
    y = x + f()
    y
v = request.security(syminfo.tickerid, "60", {payload})
plot(v)
"""
    cpp = transpile(src)
    body = _eval_bodies(cpp)
    prologue = re.findall(r"auto (_secval_\w+) = security_series_slot_is_new\(0\) \? (\w+)\.compute", body)
    assert prologue, body
    value, member = prologue[0]
    assert body.count(f"{member}.compute(") == 1, body
    assert f"(({value} * 2) - {value})" in body, body
    compile_env.compile_cpp(cpp, label=f"security-ta-once-{name.replace(' ', '-')}")


def test_a_method_reads_a_ta_length_that_changes_on_the_requested_bar():
    # ``k`` is read with its history, so it has a value of each requested bar.
    # docs/reference/support-contracts.md: a length that changes counts, on
    # each call, for that call, over the bars of the context it stands in, and
    # a method that a payload calls runs on the requested bar.
    src = """//@version=6
strategy("method unstable length")
method sm(float x, int n) =>
    k = n * 2
    d = k[1]
    ta.sma(x, k) + nz(d)
v = request.security(syminfo.tickerid, "60", close.sm(5))
plot(v)
"""
    result = _transpiled(src)
    body = _eval_bodies(result["cpp"])
    assert re.search(r"\b_sec0__ta_sma\w*\.compute\(", body), body
    assert "_udt_float_sm" not in body, body
    assert not any("on the chart's bar" in d.message for d in result["diagnostics"])
    compile_env.compile_cpp(result["cpp"], label="security-method-changing-length")


@pytest.mark.parametrize("declaration, element", [
    ("pair() => [close, open]\n[a, b] = pair()", "a"),
    ("[a, b, c] = ta.macd(close, 12, 26, 9)", "a"),
    ('[a, b] = request.security(syminfo.tickerid, "D", [close, open])', "a"),
])
def test_bare_tuple_element_history_samples_the_slot(declaration, element):
    src = f"""//@version=6
strategy("tuple element history")
{declaration}
x = request.security(syminfo.tickerid, "60", {element}[1])
plot(x)
"""
    cpp = transpile(src)
    body = _eval_bodies(cpp)
    slot, = re.findall(r"^    Series<double> (_sec\d+_expr_hist_\d+)\b", cpp, re.M)
    assert f"{slot}[_hidx - 1]" in body
    assert body.count(f"{slot}.push(") == 1
    compile_env.compile_cpp(cpp, label="requested-tuple-element-history")


PAIR = "pair() => [close, open]\n[a, b] = pair()\n"
# The middle of a band over one close is that close.
BAND = "[a, b, c] = ta.bb(close, 1, 2)\n"


@pytest.mark.parametrize("lines, payload, values", [
    (PAIR, "nz(a[1])", [0, 7, 3, 9, 4]),
    (BAND, "nz(a[1])", [0, 7, 3, 9, 4]),
    (PAIR + "h = a[1]\n", "nz(h)", [0, 7, 3, 9, 4]),
    (BAND + "h = a[1] * 2\nh2 = h + 1\n", "nz(h2)", [0, 15, 7, 19, 9]),
    (BAND + "f2(x) =>\n    y = x + 1\n    y * 2\n", "nz(f2(a[1]))", [0, 16, 8, 20, 10]),
    (BAND + "f() =>\n    y = nz(a[1])\n    y\n", "f()", [0, 7, 3, 9, 4]),
    # The first bar of the request is hour 0.
    (PAIR, "nz(a[1], barstate.isfirst ? 1.0 : 0.0)", [1, 7, 3, 9, 4]),
    (BAND, "nz(a[1], barstate.isfirst ? 1.0 : 0.0)", [1, 7, 3, 9, 4]),
])
def test_tuple_element_history_under_a_builtin_is_the_requested_one(lines, payload, values):
    # The hours end at 7, 3, 9, 4 and 10. A builtin call around it doesn't
    # change which past of a global is read: the requested hour before
    # (TradingView reading e2d057c3, recorded 12-14, for nz(g[1])).
    src = f"""//@version=6
strategy("tuple element history under a builtin")
{lines}x = request.security(syminfo.tickerid, "60", {payload})
plot(x)
"""
    assert _hours(src, "security-tuple-history-under-a-builtin") == values


def test_a_call_reading_a_global_a_multi_statement_helper_computes_shares_its_value():
    # The payload reads gv in f0 and beside it: g0's lines, and its SMA, run
    # once for each requested bar.
    src = """//@version=6
strategy("global computed by a helper")
g0(float x) =>
    y = ta.sma(x, 4) + 1
    y
gv = g0(close)
f0() => gv * 2
v = request.security(syminfo.tickerid, "60", nz(f0()) + gv)
plot(v)
"""
    result = _transpiled(src)
    body = _eval_bodies(result["cpp"])
    assert not re.search(r"\bf0(_cs\d+)?\(\)", body), body
    assert len(re.findall(r"_ta_sma_\w+\.compute\(", body)) == 1, body
    assert not any("on the chart's bar" in d.message for d in result["diagnostics"])
    compile_env.compile_cpp(result["cpp"], label="security-global-helper-value")


# Two half hours make one requested bar. Give both averages more than ten closes.
_HALF_HOURS = oracle.CLOSES * 2


def _half_hour_values(source, members=("b", "hour")):
    driver = oracle.per_bar_driver(members, closes=_HALF_HOURS, minutes=30)
    output = compile_env.run_emitted_tu(
        transpile(source), driver, opt="-O0", label="state in a requested call")
    rows = oracle.per_bar_rows(output, len(members), bars=len(_HALF_HOURS))
    return tuple(oracle.column(rows, i) for i in range(len(members)))


def test_requesting_a_method_result_does_not_step_the_chart_average_twice():
    chart = """//@version=6
strategy("A method with an indicator")
type Average
    float held = 0
method sm(Average this) =>
    this.held := ta.ema(close, 10)
    this.held
var foo = Average.new()
b = foo.sm()
"""
    request = """hour = request.security(syminfo.tickerid, "60", {payload})
if b > hour
    strategy.entry("L", strategy.long)
"""
    # The chart has just its own call. On the hour the field holds exactly
    # the result of calling the same EMA directly on hourly closes.
    chart_only, = _half_hour_values(chart + "plot(b)\n", ("b",))
    _, direct = _half_hour_values(chart + request.format(payload="ta.ema(close, 10)"))
    b, hour = _half_hour_values(chart + request.format(payload="b"))
    # Both references have warmed up on positive prices by the final bar.
    assert chart_only[-1] > 0 and direct[-1] > 0, (
        f"NOT COMPARED: expected positive chart and hourly EMAs, got {chart_only[-1]}, {direct[-1]}")
    assert b == pytest.approx(chart_only, rel=0, abs=0, nan_ok=True)
    assert hour == pytest.approx(direct, rel=0, abs=0, nan_ok=True)


@pytest.mark.parametrize("definition", [
    """type Counter
    float held = 0
method tick(Counter this) =>
    var float calls = 0
    calls += 1
    this.held := calls
    this.held
var counter = Counter.new()
b = counter.tick()
""",
    # The flag read in the function and beside it belongs to the same bar.
    """tick() =>
    var float calls = 0
    calls += 1
    calls + (session.isfirstbar ? 0.5 : 0.0)
b = tick() - (session.isfirstbar ? 0.5 : 0.0)
""",
], ids=["method", "function-reading-the-session"])
def test_requesting_a_call_result_counts_once_per_bar_on_each_timeframe(definition):
    b, hour = _half_hour_values(
        '//@version=6\nstrategy("Calls on two timeframes")\n' + definition
        + 'hour = request.security(syminfo.tickerid, "60", b)\nplot(b + hour)\n')
    # One increment per call. The first hour closes at chart bar 1.
    assert b == list(range(1, len(b) + 1))
    assert hour[1::2] == list(range(1, len(b) // 2 + 1))


def test_requested_method_cannot_fill_in_a_skipped_chart_call():
    b, hour = _half_hour_values("""//@version=6
strategy("History between calls")
type Sample
    float held = 0
gv = close + 1.0
method previous(Sample this) =>
    this.held := nz(gv[1], 0.0)
    this.held
var sample = Sample.new()
b = bar_index % 3 == 0 ? sample.previous() : -1.0
hour = request.security(syminfo.tickerid, "60", b)
plot(b + hour)
""")
    # Each call site keeps the last gv it saw across the two skipped bars.
    # At chart bar 7 the hour calls the method but the chart skips it, so
    # chart bar 9 must still read bar 6. Before the first call nz gives zero.
    def expected(closes):
        return [0 if i == 0 else -1 if i % 3 else closes[i - 3] + 1
                for i in range(len(closes))]

    assert b == expected(_HALF_HOURS)
    assert hour[1::2] == expected(_HALF_HOURS[1::2])
