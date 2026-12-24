"""One ``request.security`` context per symbol and timeframe reaching a helper.

A request's timeframe is registered before the first bar. When it reaches the
request through helper parameters (``h(tf) => g(tf)``, ``g(tf) =>
request.security(..., tf, ...)``), the analyzer resolved it from the
arguments of the innermost helper's own call sites only, and the codegen
registered the chart timeframe (``input_tf_``) with no diagnostic: two calls
of ``h`` with 60 and 240 lowered to one chart-timeframe context. A helper
called with two inputs registered their defaults, so an override was
ignored. ``security_contexts`` now resolves the context along every call
path, one context per distinct value. Same-symbol closed per-bar timeframes
select among registered streams; an input registers as its getter.
TradingView's tapes of the nested shapes are replayed in
``test_e2e_security_nested_contexts.py``.
"""

from __future__ import annotations

import hashlib
import re

import pytest

from pineforge_codegen import _generate, transpile, transpile_full
from pineforge_codegen.analyzer.value_bindings import ValueBindings
from pineforge_codegen.errors import CompileError, Level
from pineforge_codegen.lexer import Lexer
from pineforge_codegen.parser import Parser
from pineforge_codegen.security_contexts import (
    CONTEXT_ANNOTATION, ScriptIndex, specialize_security_contexts,
)
from tests._compile import compile_cpp, run_emitted_tu
from tests.test_computed_request_timeframe import HOUR, _assert_rows


HEAD = (
    '//@version=6\nstrategy("contexts", overlay=true)\n'
    'tfA = input.timeframe("60", "A")\ntfB = input.timeframe("240", "B")\n'
)
TAIL = 'if a > b\n    strategy.entry("L", strategy.long)\n'


def _registrations(cpp: str) -> list[str]:
    return re.findall(r"register_security(?:_lower_tf)?_eval\((.*)\);", cpp)


def _program(body):
    pine = HEAD + body
    return Parser(Lexer(pine).tokenize(), source=pine).parse()


@pytest.mark.parametrize("calls", [
    'a = h9("60")\n',
    "".join(f'a{i} = h0("60")\n' for i in range(513)),
])
def test_repeated_helper_paths_share_a_plan(calls):
    program = _program(
        'g(tf) => request.security(syminfo.tickerid, tf, close)\n'
        'h0(tf) => g(tf)\n'
        + "".join(f'h{i}(tf) => h{i-1}(tf) + h{i-1}(tf)\n' for i in range(1, 10))
        + calls)
    specialized = ScriptIndex(specialize_security_contexts(program))
    request, = specialized.requests["g"]
    assert request.annotations[CONTEXT_ANNOTATION]["timeframe"].value == "60"


def test_keyword_and_positional_timeframes_bind_the_same_requests():
    # Before analysis, the hourly and four-hour calls must lead to separate
    # requests whether the second call names its argument or not.
    for second in ('tf="240"', '"240"'):
        program = specialize_security_contexts(_program(
            'f(tf) => request.security(syminfo.tickerid, tf, close)\n'
            'a = f("60")\n'
            f'b = f({second})\n'))
        index = ScriptIndex(program)
        first, last = (stmt.value.callee.name for stmt in program.body[-2:])
        assert first != last
        hourly, = index.requests[first]
        four_hourly, = index.requests[last]
        assert hourly.args[2] is not four_hourly.args[2]
        assert hourly.annotations[CONTEXT_ANNOTATION]["timeframe"].value == "60"
        assert four_hourly.annotations[CONTEXT_ANNOTATION]["timeframe"].value == "240"


def test_equal_length_names_in_sibling_blocks_require_specialization():
    program = specialize_security_contexts(_program(
        'f(n) => request.security(syminfo.tickerid, "D", ta.sma(close, n))\n'
        'if close > open\n    n = 2\n    a = f(n)\n'
        'else\n    n = 3\n    b = f(n)\n'))
    index = ScriptIndex(program)
    branch = program.body[-1]
    # The two declarations of n bind 2 in the first block and 3 in the other.
    for block, length in ((branch.body, 2), (branch.else_body, 3)):
        request, = index.requests[block[-1].value.callee.name]
        assert request.args[2].args[1].value == length


def test_registered_timeframe_uses_the_bound_name_before_bar_fields():
    index = ScriptIndex(_program(
        'close = input.timeframe("60")\na = request.security("PF:A", close, open)\n'))
    request, = index.requests[None]
    assert index.registers_timeframe(request.args[1])


@pytest.mark.parametrize("clock", ["hour", "last_bar_time", "dayofweek"])
def test_calendar_series_cannot_select_a_feed_before_the_first_bar(clock):
    index = ScriptIndex(_program(
        f'period = {clock} > 0 ? "60" : "D"\n'
        'a = request.security("PF:A", period, open)\n'))
    request, = index.requests[None]
    assert not index.registers_timeframe(request.args[1])


def test_registration_uses_the_qualifier_of_the_input_default():
    index = ScriptIndex(_program(
        'enum Side\n    up\n    down\n'
        'side = input.enum(Side.up)\n'
        'tone = input.color(color.green)\n'
        'price = input.source(close)\n'))
    side, tone, price = index.program.body[-3:]
    assert index.registration_value(side.value)
    assert index.registration_value(tone.value)
    assert not index.registration_value(price.value)


def test_bound_receiver_is_not_a_pure_namespace():
    gen, ctx, *_ = _generate(
        HEAD + "type Cell\n    float value\nmath = Cell.new(close)\nx = math.value\n",
        True, "<input>")
    read = ctx.global_expr_map["x"]
    assert gen._security_root_chart_read(read, (), 0, set()) is not None


def test_chart_dependency_follows_the_declared_value_of_a_bar_name():
    gen, ctx, *_ = _generate(HEAD + "hour = close\nx = hour\nplot(x)\n", True, "<input>")
    read = ctx.global_expr_map["x"]
    assert gen._security_root_chart_read(read, (), 0, set()) is not None


@pytest.mark.parametrize("selection", [False, True])
def test_bound_closing_time_does_not_read_the_requested_timestamp(selection):
    gen, ctx, *_ = _generate(
        HEAD + "var int time_close = 7\nx = time_close\nplot(x)\n", True, "<input>")
    read = ctx.global_expr_map["x"]
    if selection:
        gen._security_selection_context = {"reads": {}}
        gen._security_requested_calls = False
        assert not gen._security_fallback_owns(read, (), 0)
    else:
        assert not gen._security_fallback_owns_name(read, ())


@pytest.mark.parametrize("value", [
    "close", "time_close", 'input.float(2.0, "Scale")', 'input.source(open, "Price")',
])
def test_requested_fields_and_inputs_share_name_ownership(value):
    gen, ctx, *_ = _generate(
        HEAD + f"original = {value}\ncopyOfValue = original\nplot(copyOfValue)\n",
        True, "<input>")
    read = ctx.global_expr_map["copyOfValue"]
    assert gen._security_fallback_owns_name(read, ())


def test_requested_input_ownership_distinguishes_a_bound_receiver():
    program = _program(
        "type input\n    float value\n"
        "method price(input self, float amount) => self.value + amount\n"
        "builtinPrice = input.price(2.0)\n"
        "input = input.new(1.0)\n"
        "methodPrice = input.price(2.0)\n")
    ValueBindings(program, "<input>").resolve()
    builtin, _, method = program.body[-3:]
    gen, ctx, *_ = _generate(HEAD + "original = close\nalias = original\nplot(alias)\n",
                             True, "<input>")
    read = ctx.global_expr_map["alias"]
    ctx.global_expr_map["original"] = builtin.value
    assert gen._security_fallback_owns_name(read, ())
    ctx.global_expr_map["original"] = method.value
    assert not gen._security_fallback_owns_name(read, ())


def test_wrapped_scalar_input_reads_its_getter_in_the_evaluator():
    cpp = transpile(HEAD + (
        'factorInput = input.float(2.0, "Scale")\n'
        'factor = factorInput\n'
        'a = request.security(syminfo.tickerid, "60", nz(factor))\n'
        'b = close\n') + TAIL)
    evaluator = cpp.split("void _eval_security_0(", 1)[1].split("\n    }", 1)[0]
    assert 'get_input_double("Scale", 2.0)' in evaluator


@pytest.mark.parametrize("condition", [
    'input.timeframe("60") == "60"',
    'input.int(1) == 1',
    'input.color(color.green, "First") == input.color(color.red, "Second")',
    '2 > 1',
    '-1 == 0',
])
def test_fixed_symbol_expressions_use_prebar_operands(condition):
    result = transpile(HEAD + (
        f'sym = {condition} ? "PF:A" : "PF:B"\n'
        'a = request.security(sym, "60", close)\nb = close\n') + TAIL)
    assert "register_security_eval(0, _pf_symbol," in result


def test_nested_helper_with_one_timeframe_registers_it():
    cpp = transpile(HEAD + (
        'g(tf) => request.security(syminfo.tickerid, tf, close)\n'
        'h(tf) => g(tf)\n'
        'a = h("60")\nb = h("60")\n') + TAIL)
    assert _registrations(cpp) == ['0, "60", input_tf_, false, false']
    assert "__pfctx" not in cpp
    compile_cpp(cpp, label="nested-one-context")


def test_nested_helper_with_two_timeframes_gets_two_contexts():
    cpp = transpile(HEAD + (
        'g(tf) => request.security(syminfo.tickerid, tf, close)\n'
        'h(tf) => g(tf)\n'
        'a = h("60")\nb = h("240")\n') + TAIL)
    assert _registrations(cpp) == ['0, "60", input_tf_, false, false',
                                   '1, "240", input_tf_, false, false']
    # One copy of each helper per context: h__pfctx1 calls g__pfctx1.
    assert "a = h(std::string(\"60\"));" in cpp
    assert "b = h__pfctx1(std::string(\"240\"));" in cpp
    assert re.search(r"h__pfctx1\(std::string tf\) \{\s*return g__pfctx1\(tf\);", cpp)
    compile_cpp(cpp, label="nested-two-contexts")


def test_nested_helper_inputs_register_their_getters():
    """Inputs forwarded through two helper levels register their getters."""
    cpp = transpile(HEAD + (
        'g(tf) => request.security(syminfo.tickerid, tf, close, lookahead=barmerge.lookahead_on)\n'
        'h(tf) => g(tf)\n'
        'a = h(tfA)\nb = h(tfB)\n') + TAIL)
    assert _registrations(cpp) == [
        '0, get_input_string("A", std::string("60")), input_tf_, true, false',
        '1, get_input_string("B", std::string("240")), input_tf_, true, false',
    ]
    compile_cpp(cpp, label="nested-inputs")


@pytest.mark.parametrize("expression", ["close", "close[1]"])
def test_issue_694_case_5_registers_like_every_other_request(expression):
    """The engine hands every request with lookahead on a period's final bar."""
    cpp = transpile(
        '//@version=6\nstrategy("issue 694 case 5")\n'
        f'daily = request.security(syminfo.tickerid, "D", {expression}, '
        'lookahead = barmerge.lookahead_on)\n'
        'plot(daily)\n'
    )
    assert "class GeneratedStrategy : public pineforge::source::PineStrategyHost {" in cpp
    assert _registrations(cpp) == ['0, "D", input_tf_, true, false']
    assert "daily = _req_sec_0;" in cpp
    compile_cpp(cpp, label="issue-694-case-5-registration")


def test_issue_694_case_5_publishes_the_final_daily_close_on_every_hour(monkeypatch):
    cpp = transpile(
        '//@version=6\nstrategy("issue 694 case 5 values")\n'
        'daily = request.security(syminfo.tickerid, "D", close, '
        'lookahead = barmerge.lookahead_on)\n'
        'plot(daily)\n'
    )
    # Keep the real batch scheduler; observe the Pine value after each chart body.
    driver = r"""
#include <iomanip>
#include <iostream>
#include <vector>

struct DailyCloseCapture : GeneratedStrategy {
    int first_hour = 0;

    void on_source_bar(const pineforge::Bar& bar) override {
        GeneratedStrategy::on_source_bar(bar);
        std::cout << first_hour << ' ' << bar.timestamp << ' ' << bar.close << ' '
                  << static_cast<double>(daily) << '\n';
    }
};

int main() {
    std::vector<pineforge::Bar> bars(73);
    for (int i = 0; i < 73; ++i) {
        auto& bar = bars[i];
        bar.timestamp = 1704067200000LL + i * 3600000LL;  // 2024-01-01 00:00 UTC
        bar.close = 100.0 + (i * 17 % 73) + 0x1p-30;
        bar.open = bar.close - 0.25;
        bar.high = bar.close + 0.5;
        bar.low = bar.close - 0.75;
        bar.volume = 1.0;
    }
    std::cout << std::setprecision(17);
    for (int first_hour : {0, 12}) {
        DailyCloseCapture strategy;
        strategy.first_hour = first_hour;
        strategy.set_syminfo_session("24x7");  // The engine's default timezone is UTC.
        const int stop_hour = first_hour == 0 ? 73 : 62;
        strategy.run(bars.data() + first_hour, stop_hour - first_hour, "60", "60");
        if (!strategy.last_error().empty()) {
            std::cerr << "NOT COMPARED: starting hour " << first_hour
                      << ", expected no engine error, got " << strategy.last_error() << '\n';
            return 1;
        }
    }
}
"""
    monkeypatch.setenv("TZ", "EST5")  # A process-local midnight is 05:00 UTC.
    output = run_emitted_tu(cpp, driver, opt="-O0", label="issue-694-case-5-values")
    rows = [line.split() for line in output.splitlines()]
    offset = 2.0 ** -30
    # The last supplied close in each UTC day, including both truncated tails.
    windows = ((0, 73, (126, 169, 139, 156)), (12, 62, (126, 169, 115)))
    expected_rows = [
        (start, hour, closes[hour // 24] + offset)
        for start, stop, closes in windows for hour in range(start, stop)
    ]
    assert len(rows) == len(expected_rows), (
        f"NOT COMPARED: expected {len(expected_rows)} hourly chart callbacks "
        f"(73 from midnight, 50 from noon), got {len(rows)}"
    )
    observed_closes = []
    for (start, hour, _), row in zip(expected_rows, rows, strict=True):
        expected_chart = (
            start, 1704067200000 + hour * 3600000, 100.0 + hour * 17 % 73 + offset
        )
        assert len(row) == 4, f"NOT COMPARED: expected 4 fields for {expected_chart}, got {row!r}"
        try:
            actual_chart = (int(row[0]), int(row[1]), float(row[2]))
            observed_closes.append((actual_chart[2], float(row[3])))
        except ValueError:
            pytest.fail(f"NOT COMPARED: expected chart {expected_chart}, got {row!r}")
        assert actual_chart == expected_chart, (
            f"NOT COMPARED: expected chart {expected_chart}, got {actual_chart}"
        )
    for (start, hour, expected), (_, actual) in zip(expected_rows, observed_closes, strict=True):
        assert actual == expected, (
            f"starting hour {start}, chart hour {hour}: expected daily close {expected}, got {actual}"
        )
    assert [
        (start, hour)
        for (start, hour, _), (chart, daily) in zip(expected_rows, observed_closes, strict=True)
        if daily == chart
    ] == [(0, 23), (0, 47), (0, 71), (0, 72), (12, 23), (12, 47), (12, 61)]


def _close_request(timeframe='"W"', expression="close", *, symbol="syminfo.tickerid",
                   merge="lookahead = barmerge.lookahead_on", target="weekly_close"):
    return f"{target} = request.security({symbol}, {timeframe}, {expression}, {merge})"


def _weekly_close_source(request):
    return f'//@version=6\nstrategy("Weekly close")\n{request}\nplot(weekly_close)\n'


@pytest.mark.parametrize("timeframe, symbol", [("W", "syminfo.tickerid"), ("1W", "syminfo.ticker")])
def test_weekly_close_registers_its_period_as_written(timeframe, symbol):
    cpp = transpile(_weekly_close_source(_close_request(f'"{timeframe}"', symbol=symbol)))
    assert _registrations(cpp) == [f'0, "{timeframe}", input_tf_, true, false']
    assert "_req_sec_0 = bar.close;" in cpp
    assert "weekly_close = _req_sec_0;" in cpp
    compile_cpp(cpp, label=f"weekly-close-{timeframe}")


def _two_week_feed(bars_per_day):
    monday = 1704067200000  # 2024-01-01 00:00 UTC
    step = 86_400_000 // bars_per_day
    count = 14 * bars_per_day
    return [(monday + i * step, 100.25 + i * 17 % count) for i in range(count)]


def _weekly_close_values(cpp, chart_tf, feed):
    return [value for value, in _chart_values(cpp, chart_tf, feed, ["weekly_close"])]


def _chart_values(cpp, chart_tf, feed, fields):
    driver = r"""
#include <iomanip>
#include <iostream>
#include <vector>

struct WeeklyCloseCapture : GeneratedStrategy {
    void on_source_bar(const pineforge::Bar& bar) override {
        GeneratedStrategy::on_source_bar(bar);
        std::cout << bar.timestamp << ' ' << bar.close @VALUES@ << '\n';
    }
};

int main() {
    const struct { long long timestamp; double close; } feed[] = {@FEED@};
    std::vector<pineforge::Bar> bars;
    for (const auto& price : feed) {
        pineforge::Bar bar{};
        bar.timestamp = price.timestamp;
        bar.open = price.close - 0.25;
        bar.high = price.close + 0.5;
        bar.low = price.close - 0.75;
        bar.close = price.close;
        bar.volume = 1.0;
        bars.push_back(bar);
    }
    std::cout << std::setprecision(17);
    WeeklyCloseCapture strategy;
    strategy.set_syminfo_session("24x7");
    strategy.run(bars.data(), bars.size(), "@TF@", "@TF@");
    if (!strategy.last_error().empty()) {
        std::cerr << "NOT COMPARED: expected no engine error, got " << strategy.last_error() << '\n';
        return 1;
    }
}
"""
    prices = ", ".join(f"{{{time}LL, {close}}}" for time, close in feed)
    driver = driver.replace("@VALUES@", "".join(
        f"<< ' ' << static_cast<double>({field})" for field in fields))
    output = run_emitted_tu(cpp, driver.replace("@FEED@", prices).replace("@TF@", chart_tf),
                            opt="-O0", label=f"weekly-close-chart-{chart_tf}")
    rows = [line.split() for line in output.splitlines()]
    assert len(rows) == len(feed), f"NOT COMPARED: expected {len(feed)} chart bars, got {len(rows)}"
    values = []
    for bar, row in zip(feed, rows, strict=True):
        assert len(row) == 2 + len(fields), (
            f"NOT COMPARED: expected chart {bar} and {fields}, got {row!r}")
        try:
            chart = int(row[0]), float(row[1])
            value = tuple(map(float, row[2:]))
        except ValueError:
            pytest.fail(f"NOT COMPARED: expected chart {bar} and {fields}, got {row!r}")
        assert chart == bar, f"NOT COMPARED: expected chart {bar}, got {chart}"
        values.append(value)
    return values


def test_weekly_close_reads_sundays_close_on_each_daily_bar():
    # measured on TradingView with owned scripts (2026-12-03)
    feed = _two_week_feed(1)
    cpp = transpile(_weekly_close_source(_close_request()))
    values = _weekly_close_values(cpp, "1D", feed)
    assert values == [feed[day - day % 7 + 6][1] for day in range(len(feed))]


@pytest.mark.parametrize("family", ["lookahead", "gaps"])
@pytest.mark.parametrize("body, choices", [
    pytest.param("a(simple bool x) => {direct}\n"
                 "firstValue = a(true)\nsecondValue = a(false)\ninputValue = a(pick)",
                 ("on", "off", "on"), id="parameter"),
    pytest.param("method b(float v, simple bool x) => v * 0 + {direct}\n"
                 "firstValue = close.b(true)\nsecondValue = close.b(false)",
                 ("on", "off"), id="method"),
    pytest.param("mode = {choice}\nfirstValue = {named}", ("on",), id="global"),
    pytest.param("var mode = {choice}\nfirstValue = {named}", ("on",), id="persistent"),
    pytest.param("e(simple bool x) =>\n    mode = {local}\n    {named}\n"
                 "firstValue = e(true)\nsecondValue = e(false)", ("on", "off"), id="local"),
    pytest.param("option(simple bool x) => {local}\nfirstValue = {returned}",
                 ("on",), id="returned"),
    pytest.param("a(simple bool x) => {direct}\nfirstValue = a(true)\nsecondValue = a(false)",
                 ("on", "off"), id="two-calls"),
])
def test_simple_merge_values_match_literal_requests(family, body, choices):
    def request(value):
        return f'request.security(syminfo.tickerid, "D", close, {family} = {value})'

    def select(name):
        return f"{name} ? barmerge.{family}_on : barmerge.{family}_off"

    fields = ["firstValue", "secondValue", "inputValue"][:len(choices)]
    src = (
        '//@version=6\nstrategy("Merge values")\npick = input.bool(true, "Choose on")\n'
        + body.format(direct=request(select("x")), choice=select("pick"), local=select("x"),
                      named=request("mode"), returned=request("option(pick)"))
        + "\nref_on = " + request(f"barmerge.{family}_on")
        + "\nref_off = " + request(f"barmerge.{family}_off")
        + "\nplot(" + " + ".join(fields + ["ref_on", "ref_off"]) + ")\n")
    result = transpile_full(src)
    # Only the literal on request and the selection can expose future values.
    assert sum(d.code == "PF-W1524" for d in result["diagnostics"]) == (
        2 if family == "lookahead" else 0)
    rows = _chart_values(result["cpp"], "360", _two_week_feed(4), ["ref_on", "ref_off", *fields])
    on, off, *actual = zip(*rows, strict=True)
    # Compare against both literal requests on the same bars, including missing closes.
    assert on != pytest.approx(off, nan_ok=True), (
        f"NOT COMPARED: the feed must distinguish {family}_on {on} from {family}_off {off}")
    for values, choice in zip(actual, choices, strict=True):
        expected = on if choice == "on" else off
        assert values == pytest.approx(expected, rel=0, abs=0, nan_ok=True)


def test_forwarded_merge_settings_distinguish_registration_contexts():
    cpp = transpile(HEAD
                    + 'read(simple bool x) =>\n'
                    '    holes = x ? barmerge.gaps_off : barmerge.gaps_on\n'
                    '    ahead = x ? barmerge.lookahead_on : barmerge.lookahead_off\n'
                    '    request.security(syminfo.tickerid, "D", close, holes, ahead)\n'
                    'forward(simple bool x) => read(x)\n'
                    'a = forward(true)\nb = forward(false)\n' + TAIL)
    # The registration takes lookahead before gaps, the reverse of Pine's order.
    assert _registrations(cpp) == [
        '0, "D", input_tf_, true, false',
        '1, "D", input_tf_, false, true',
    ]


def test_equal_merge_defaults_keep_distinct_input_getters():
    cpp = transpile(HEAD
                    + 'leftPick = input.bool(true)\nrightPick = input.bool(true)\n'
                    'read(simple bool x) => request.security(syminfo.tickerid, "D", close, '
                    'lookahead = x ? barmerge.lookahead_on : barmerge.lookahead_off)\n'
                    'a = read(leftPick)\nb = read(rightPick)\n' + TAIL)
    # Without titles, the two declarations name independently editable inputs.
    left, right = _registrations(cpp)
    assert 'get_input_bool("leftPick", true)' in left
    assert 'get_input_bool("rightPick", true)' in right


def test_a_forwarded_enum_keeps_the_group_of_each_call():
    result = transpile_full(
        HEAD + 'passOn(value) => value\n'
        'a = request.security(syminfo.tickerid, "D", close, '
        'passOn(barmerge.gaps_on), passOn(barmerge.lookahead_off))\nb = close\n' + TAIL)
    # Only gaps are on. The other call cannot enable lookahead.
    assert not [d for d in result["diagnostics"] if d.code == "PF-W1524"]
    compile_cpp(result["cpp"], label="forwarded merge settings")


@pytest.mark.parametrize("request_body", [
    _close_request('"M"'),
    _close_request('"60"'),
    'tf = "W"\n' + _close_request("tf"),
    'read_close(tf) => request.security(syminfo.tickerid, tf, close, lookahead = barmerge.lookahead_on)\n'
    'weekly_close = read_close("W")',
    'sym = syminfo.tickerid\n' + _close_request(symbol="sym"),
    _close_request(merge="gaps = barmerge.gaps_off, lookahead = barmerge.lookahead_on"),
    "mode = barmerge.lookahead_on\n" + _close_request(merge="lookahead = mode"),
])
def test_equivalent_close_requests_read_their_evaluator(request_body):
    cpp = transpile(_weekly_close_source(request_body))
    assert len(_registrations(cpp)) == 1
    assert re.search(r"(?:weekly_close =|return) _req_sec_0;", cpp)


def test_selected_timeframes_have_one_evaluator_each():
    cpp = transpile(_weekly_close_source(
        'period = close > open ? "D" : "W"\n' + _close_request("period", "close + 0")))
    assert len(_registrations(cpp)) == 2
    for site in (0, 1):
        assert f"return _req_sec_{site};" in cpp
    compile_cpp(cpp, label="selected chart expression")


def test_helper_locals_have_one_evaluator_for_each_request():
    source = (
        '//@version=6\nstrategy("Requested values")\n'
        'price = close\n'
        'distance(float value) =>\n'
        '    delta = value - open\n'
        '    math.abs(delta)\n'
        'prior = close[1]\n'
        + _close_request('"D"', "distance(price)", target="current") + "\n"
        + _close_request('"D"', "distance(prior)", target="previous") + "\n"
        'plot(current - previous)\n'
    )
    cpp = transpile(source)
    assert _registrations(cpp) == [
        '0, "D", input_tf_, true, false',
        '1, "D", input_tf_, true, false',
    ]
    compile_cpp(cpp, label="requested helper dependencies")


def test_weekly_close_on_hourly_chart_uses_the_same_weekly_buckets_as_daily():
    source = _weekly_close_source(_close_request())
    feed = _two_week_feed(24)
    actual = _weekly_close_values(transpile(source), "60", feed)
    week = 7 * 24
    assert actual == [feed[hour - hour % week + week - 1][1] for hour in range(len(feed))]


@pytest.mark.parametrize("price", ["close", "close + 0"])
def test_a_request_inside_another_request_reads_the_periods_final_close(price):
    """With lookahead on a request gives its period's final value on every
    historical bar, whichever bars it is read on: here the week's last hour."""
    feed = _two_week_feed(24)
    cpp = transpile(_weekly_close_source(
        _close_request(expression=price, target="inner") + "\n"
        + _close_request('"D"', "inner")))
    week = 7 * 24
    assert _weekly_close_values(cpp, "60", feed) == [
        feed[hour - hour % week + week - 1][1] for hour in range(len(feed))]


def test_paths_of_different_depths_share_a_context():
    """``k(tf) => h(tf)`` beside direct ``h`` calls: a context reached on
    two paths is one request; a literal "60" is not the input "A"."""
    cpp = transpile(HEAD + (
        'g(tf) => request.security(syminfo.tickerid, tf, ta.sma(close, 3))\n'
        'h(tf) => g(tf)\n'
        'k(tf) => h(tf)\n'
        'a = h(tfA)\nb = h(tfB)\nc = k("60")\nd = k(tfB)\n') + TAIL)
    assert _registrations(cpp) == [
        '0, get_input_string("A", std::string("60")), input_tf_, false, false',
        '1, get_input_string("B", std::string("240")), input_tf_, false, false',
        '2, "60", input_tf_, false, false',
    ]
    compile_cpp(cpp, label="nested-depths")


def test_helper_local_resolves_through_its_definition():
    cpp = transpile(HEAD + (
        'g(tf) => request.security(syminfo.tickerid, tf, close)\n'
        'h(x) =>\n'
        '    t = x == "" ? timeframe.period : x\n'
        '    g(t)\n'
        'a = h(tfA)\nb = close\n') + TAIL)
    (reg,) = _registrations(cpp)
    # expectation corrected: script_tf_ -> its text in version 6, because TradingView,
    # recorded, gives a single day, week or month its number. The empty text is only
    # compared, so it is a view (codegen/helpers.py, compared_text).
    assert reg == ('0, (((get_input_string("A", std::string("60")) == std::string_view("")))'
                   ' ? (::_pf_period_text(script_tf_)) : (get_input_string("A", std::string("60")))),'
                   ' input_tf_, false, false'), reg
    compile_cpp(cpp, label="nested-local")


# expectation corrected: refused with PF-E3063 -> the hour that the block puts together,
# because a request reads its timeframe where it runs, as on TradingView. Every bar of
# the chart closes above its open.
@pytest.mark.parametrize("start, block", [
    ("6", 'if close > open\n        unit += "0"'),
    ("", 'for i = 1 to 2\n        unit += i == 1 ? "6" : "0"'),
    ("6", 'switch start\n        "6" => unit += "0"'),
], ids=("if", "for", "switch"))
def test_an_append_in_a_block_makes_the_timeframe(start, block):
    _assert_rows(HEAD + f"""readPeriod(string start) =>
    string unit = start
    {block}
    request.security(syminfo.tickerid, unit, close)
a = readPeriod("{start}")
plot(a)
""", {"a": HOUR})


def test_a_joined_timeframe_registers_only_its_final_value():
    cpp = transpile(HEAD + """daily(int count) =>
    string unit = "1"
    unit += "D"
    request.security(syminfo.tickerid, unit, close)
a = daily(1)
b = close
""" + TAIL)
    # Neither the initial minute nor a changing timeframe needs a stream.
    registration, = _registrations(cpp)
    assert "_pf_selected_tf" not in cpp
    assert '"1D"' in registration or ('"1"' in registration and '"D"' in registration)


@pytest.mark.parametrize("body, streams, per_bar", [
    ('h(x) => g(x)\na = h(close > open ? "60" : "240")\n',
     2, True),
    # Every call replaces x with "15" before g reads t. Only that stream is used.
    ('h(x) =>\n    t = x\n    t := "15"\n    g(t)\na = h(tfA)\n',
     1, False),
    ('pick() => "60"\nh(x) => g(x)\na = h(pick())\n',
     1, False),
])
def test_closed_timeframe_context_is_registered_and_compiles(body, streams, per_bar):
    # Keep the original chart-selection, local-store and pure-call witnesses.
    src = HEAD + 'g(tf) => request.security(syminfo.tickerid, tf, close)\n' + body + \
        'b = close\n' + TAIL
    cpp = transpile(src)
    regs = _registrations(cpp)
    assert len(regs) == streams
    assert not any(re.match(r"\d+, input_tf_,", reg) for reg in regs)
    assert ("_pf_selected_tf" in cpp) == per_bar
    compile_cpp(cpp, label="closed-helper-context")


def test_one_level_inputs_register_their_getters():
    """Two inputs through one helper registered their defaults, "60" and
    "240", so an override of either was ignored."""
    cpp = transpile(HEAD + (
        'f(tf) => request.security(syminfo.tickerid, tf, close)\n'
        'a = f(tfA)\nb = f(tfB)\nc = f("60")\n') + TAIL)
    assert _registrations(cpp) == [
        '0, get_input_string("A", std::string("60")), input_tf_, false, false',
        '1, get_input_string("B", std::string("240")), input_tf_, false, false',
        '2, "60", input_tf_, false, false',
    ]
    compile_cpp(cpp, label="one-level-inputs")


def test_one_level_inputs_with_one_default_are_two_contexts():
    """Two inputs sharing a default are two contexts: an override may part
    them. Base registered one context and read it for both."""
    src = HEAD.replace('"240", "B"', '"60", "B"') + (
        'f(tf) => request.security(syminfo.tickerid, tf, close)\n'
        'a = f(tfA)\nb = f(tfB)\n') + TAIL
    cpp = transpile(src)
    assert _registrations(cpp) == [
        '0, get_input_string("A", std::string("60")), input_tf_, false, false',
        '1, get_input_string("B", std::string("60")), input_tf_, false, false',
    ]


def test_lower_tf_helper_timeframe_is_resolved():
    """``request.security_lower_tf`` in a helper registered the chart
    timeframe whatever its parameter held."""
    cpp = transpile(
        '//@version=6\nstrategy("lower", overlay=true)\n'
        'f(tf) => request.security_lower_tf(syminfo.tickerid, tf, close)\n'
        'arr = f("1")\n'
        'if array.size(arr) > 0 and array.get(arr, 0) > open\n'
        '    strategy.entry("L", strategy.long)\n')
    assert _registrations(cpp) == ['0, "1", input_tf_']
    compile_cpp(cpp, label="lower-tf-helper")


def test_dead_helper_keeps_the_chart_timeframe():
    """A helper reached only from a helper nothing calls never runs: it keeps
    the registration every earlier build gave it."""
    cpp = transpile(HEAD + (
        'g(tf) => request.security(syminfo.tickerid, tf, close)\n'
        'h(tf) => g(tf)\n'
        'a = close\nb = open\n') + TAIL)
    assert _registrations(cpp) == ['0, input_tf_, input_tf_, false, false']


def test_empty_timeframe_constant_keeps_the_chart_timeframe():
    """``tf = ""`` is the chart's timeframe, as ``timeframe.period`` is,
    through a helper too."""
    # expectation corrected: input_tf_ -> script_tf_, because the empty text names the
    # chart's timeframe (test_empty_timeframe_is_the_chart.py), and input_tf_ is that of
    # the bars the chart is made from.
    for body in ('tfX = ""\na = request.security(syminfo.tickerid, tfX, close)\n',
                 'tfX = ""\nf(tf) => request.security(syminfo.tickerid, tf, close)\na = f(tfX)\n'):
        cpp = transpile(HEAD + body + 'b = close\n' + TAIL)
        assert _registrations(cpp) == ['0, script_tf_, input_tf_, false, false']


@pytest.mark.parametrize("declarations, source_sha256, getter_read", [
    pytest.param(
        'var choice = input.time(1735689600000, "Selection")\n'
        'mode = choice < 1751328000000 ? barmerge.lookahead_on : barmerge.lookahead_off\n',
        "3bfe9ec98fcb5a0b4bdb60cf426437fc004a17d1c97ba3c755c43416dc5f0611",
        'get_input_int64("Selection", 1735689600000)',
        id="persistent-time"),
    pytest.param(
        'varip choice = input.text_area("Enabled", "Selection")\n'
        'mode = choice == "Enabled" ? barmerge.lookahead_on : barmerge.lookahead_off\n',
        "506ba1e1b9cab8787a0340e529b99282200d1a2845fa37572ea6c05c7e35a6d9",
        'get_input_string("Selection", std::string("Enabled"))',
        id="persistent-text-area"),
])
def test_tv_accepted_persistent_lookahead_sources(
        declarations, source_sha256, getter_read):
    """Exact TV compile receipts; the plot-only tapes prove no values."""
    request = ('daily = request.security(syminfo.tickerid, "D", close[1], '
               'lookahead=mode)\n')
    src = (
        '//@version=6\nstrategy("lookahead refusal")\n'
        'useLookahead = input.bool(true, "Lookahead")\n'
        + declarations + request + 'plot(daily)\n')
    assert hashlib.sha256(src.encode("utf-8")).hexdigest() == source_sha256
    result = transpile_full(src, filename="persistent-selection.pine")
    (registration,) = _registrations(result["cpp"])
    assert getter_read in registration
    assert "static_cast<bool>" in registration
    assert all(name not in registration for name in ("choice", "mode", "useLookahead"))
    (warning,) = [d for d in result["diagnostics"] if d.code == "PF-W1524"]
    assert warning.location.file == "persistent-selection.pine"
    assert (warning.location.line, warning.location.col) == (
        src.splitlines().index(request.rstrip()) + 1, request.index("mode") + 1)
    assert warning.args == {}
    assert not [d for d in result["diagnostics"] if d.code in {"PF-E1085", "PF-W1085"}]
    compile_cpp(result["cpp"], label="persistent-lookahead-source")


@pytest.mark.parametrize("default", ["true", "false"])
@pytest.mark.parametrize("argument", [
    "lookahead=mode",
    "gaps=barmerge.gaps_off, lookahead=mode",
])
def test_input_derived_lookahead_transpiles_and_compiles(default, argument):
    cpp = transpile(
        '//@version=6\nstrategy("lookahead input")\n'
        f'useLookahead = input.bool({default}, "Lookahead")\n'
        'mode = useLookahead ? barmerge.lookahead_on : barmerge.lookahead_off\n'
        f'daily = request.security(syminfo.tickerid, "D", close[1], {argument})\n'
        'plot(daily)\n')
    compile_cpp(cpp, label="input-derived lookahead")


@pytest.mark.parametrize("kind, defaults, predicate, getter, cpp_defaults", [
    pytest.param("time", ("1735689600000", "1767225600000"),
                 "selection < 1751328000000", "get_input_int64",
                 ("1735689600000", "1767225600000"), id="time"),
    pytest.param("price", ("1.25", "2.75"), "selection < 2.0", "get_input_double",
                 ("1.25", "2.75"), id="price"),
    pytest.param("session", ('"0930-1600"', '"0000-2400"'),
                 'selection == "0930-1600"', "get_input_string",
                 ('std::string("0930-1600")', 'std::string("0000-2400")'), id="session"),
    pytest.param("text_area", ('"Enabled\\nMiXeD"', '"disabled\\nMiXeD"'),
                 'selection == "Enabled\\nMiXeD"', "get_input_string",
                 ('std::string("Enabled\\nMiXeD")', 'std::string("disabled\\nMiXeD")'),
                 id="text-area"),
])
@pytest.mark.parametrize("default_index", [0, 1], ids=["default-on", "default-off"])
@pytest.mark.parametrize("named", [False, True], ids=["positional", "named"])
def test_fixed_primitive_input_lookahead_registers_typed_getter(
        kind, defaults, predicate, getter, cpp_defaults, default_index, named):
    """Exercise the real pipeline, including warning provenance and C++ setup."""
    arguments = (f'defval={defaults[default_index]}, title="Selection"' if named
                 else f'{defaults[default_index]}, "Selection"')
    request = ('daily = request.security(syminfo.tickerid, "D", close[1], '
               'lookahead=second)\n')
    src = (
        '//@version=6\nstrategy("fixed primitive lookahead")\n'
        f'rawChoice = input.{kind}({arguments})\n'
        'selection = rawChoice\n'
        f'first = {predicate} ? barmerge.lookahead_on : barmerge.lookahead_off\n'
        'second = first\n' + request
        + 'if daily > close\n    strategy.entry("L", strategy.long)\n')
    result = transpile_full(src, filename="fixed-input.pine")
    (registration,) = _registrations(result["cpp"])
    assert f'{getter}("Selection", {cpp_defaults[default_index]})' in registration
    assert "static_cast<bool>" in registration
    assert all(name not in registration for name in ("rawChoice", "selection", "first", "second"))
    warnings = [d for d in result["diagnostics"] if d.code == "PF-W1524"]
    assert len(warnings) == 1
    warning = warnings[0]
    assert warning.location.file == "fixed-input.pine"
    assert (warning.location.line, warning.location.col) == (
        src.splitlines().index(request.rstrip()) + 1, request.index("second") + 1)
    assert warning.args == {}
    assert not [d for d in result["diagnostics"] if d.code in {"PF-E1085", "PF-W1085"}]
    compile_cpp(result["cpp"], label=f"fixed-{kind}-lookahead")


@pytest.mark.parametrize("declarations, call, predicate, getter_read", [
    pytest.param("", 'input.time(timestamp("2025-01-01T00:00:00+00:00"), "Selection")',
                 "selection < 1751328000000",
                 'get_input_int64("Selection", 1735689600000LL)', id="timestamp-default"),
    pytest.param("", 'input.price(1.0 + 0.25, "Selection")', "selection < 2.0",
                 'get_input_double("Selection", (1.0 + 0.25))', id="arithmetic-default"),
    pytest.param('const string seed = "0930-1600"\n',
                 'input.session(seed, "Selection")', 'selection == "0930-1600"',
                 'get_input_string("Selection", std::string("0930-1600"))', id="session-default"),
    pytest.param('const string seed = "Enabled\\nMiXeD"\n',
                 'input.text_area(seed, "Selection")', 'selection == "Enabled\\nMiXeD"',
                 'get_input_string("Selection", std::string("Enabled\\nMiXeD"))', id="text-default"),
    # Recorded on TradingView: beside a variable named like a namespace the
    # function of the namespace is still meant.
    pytest.param("input = 1\n", 'input.price(1.25, "Selection")', "selection < 2.0",
                 'get_input_double("Selection", 1.25)', id="variable-named-input"),
])
def test_fixed_primitive_lookahead_defaults_keep_prebar_expression(
        declarations, call, predicate, getter_read):
    cpp = transpile(
        '//@version=6\nstrategy("fixed input defaults")\n'
        + declarations + f'selection = {call}\n'
        f'mode = {predicate} ? barmerge.lookahead_on : barmerge.lookahead_off\n'
        'daily = request.security(syminfo.tickerid, "D", close[1], lookahead=mode)\n'
        'plot(daily)\n')
    (registration,) = _registrations(cpp)
    assert getter_read in registration
    assert "selection" not in registration and "mode" not in registration
    compile_cpp(cpp, label="fixed-input-expression-default")


@pytest.mark.parametrize("payload", ["ta.ema(base[1], 5)", "ta.sma(base[2], 3)"])
def test_requested_value_history_inside_requested_ta_compiles(payload):
    cpp = transpile(
        '//@version=6\nstrategy("requested history")\n'
        'base = request.security(syminfo.tickerid, "D", close)\n'
        f'smooth = request.security(syminfo.tickerid, "240", {payload})\n'
        'plot(smooth)\n')
    compile_cpp(cpp, label="requested history inside requested TA")


@pytest.mark.parametrize("wrapper", [
    'fetch(sym, tf, expr) => request.security(sym, tf, expr)\n',
    'fetch(sym, tf, expr) => request.security(sym, tf, expr)\n'
    'forward(sym, tf, expr) => fetch(sym, tf, expr)\n',
])
def test_uncalled_request_payload_wrapper_compiles(wrapper):
    cpp = transpile(
        '//@version=6\nstrategy("unused request wrapper")\n'
        + wrapper
        + 'daily = request.security(syminfo.tickerid, "D", close[1])\n'
        'plot(daily)\n')
    compile_cpp(cpp, label="uncalled request payload wrapper")


@pytest.mark.parametrize("selection", [
    "barmerge.lookahead_on",
    "useLookahead ? barmerge.lookahead_on : barmerge.lookahead_off",
    "useLookahead ? barmerge.lookahead_off : barmerge.lookahead_on",
])
def test_lookahead_aliases_register_their_value(selection):
    cpp = transpile(
        '//@version=6\nstrategy("lookahead aliases")\n'
        'useLookahead = input.bool(true, "Lookahead")\n'
        f'first = {selection}\nsecond = first\n'
        'daily = request.security(syminfo.tickerid, "D", close[1], '
        'barmerge.gaps_off, second)\nplot(daily)\n')
    (registration,) = _registrations(cpp)
    assert "second" not in registration
    if "useLookahead" in selection:
        assert 'get_input_bool("Lookahead", true)' in registration
    else:
        assert registration == '0, "D", input_tf_, true, false'
    compile_cpp(cpp, label="lookahead alias registration")


@pytest.mark.parametrize("selection", [
    "close > open ? barmerge.lookahead_on : barmerge.lookahead_off",
    "input(close) > 0 ? barmerge.lookahead_on : barmerge.lookahead_off",
    "input.source(close) > 0 ? barmerge.lookahead_on : barmerge.lookahead_off",
    "true",
    "barmerge.gaps_on",
])
def test_lookahead_keeps_enum_and_simple_value_validation(selection):
    with pytest.raises(CompileError, match="lookahead must be barmerge"):
        transpile(
            '//@version=6\nstrategy("invalid lookahead")\n'
            f'mode = {selection}\n'
            'daily = request.security(syminfo.tickerid, "D", close, lookahead=mode)\n'
            'plot(daily)\n')


@pytest.mark.parametrize("check_support", [True, False])
@pytest.mark.parametrize("definition", [
    "option() => close > open ? barmerge.gaps_on : barmerge.gaps_off",
    "option() => input(close) > 0 ? barmerge.gaps_on : barmerge.gaps_off",
    "option() => barmerge.lookahead_on",
    "option() => true",
])
def test_returned_merge_value_needs_the_right_group_and_qualifier(definition, check_support):
    with pytest.raises(CompileError, match="gaps must be barmerge") as err:
        transpile(HEAD + definition + '\na = request.security(syminfo.tickerid, "D", close, '
                  'gaps=option())\nplot(a)\n', check_support=check_support)
    expected = [(Level.ERROR, "PF-E1084")]
    if check_support:
        # The support checker also notes that plot(a) is visual only.
        # expectation corrected: the refusal alone -> the refusal and this note, because a
        # refusal of that check comes with everything it has found in the script.
        expected.append((Level.NOTE, "PF-W1508"))
    assert [(d.level, d.code) for d in err.value.diagnostics] == expected


def test_repeated_requested_history_reads_share_requested_clock_storage():
    cpp = transpile(
        '//@version=6\nstrategy("requested history reads")\n'
        'base = request.security(syminfo.tickerid, "D", close)\n'
        'smooth = request.security(syminfo.tickerid, "240", '
        'ta.ema(base[1], 5) + base[1])\nplot(smooth)\n')
    compile_cpp(cpp, label="repeated requested history")


@pytest.mark.parametrize("offset", [0, 1, 2])
def test_requested_history_through_global_aliases_compiles(offset):
    cpp = transpile(
        '//@version=6\nstrategy("requested history aliases")\n'
        'base = request.security(syminfo.tickerid, "D", close)\n'
        'first = base\nsecond = first\n'
        f'smooth = request.security(syminfo.tickerid, "240", ta.ema(second[{offset}], 5))\n'
        'plot(smooth)\n')
    compile_cpp(cpp, label="requested history aliases")


def test_multiple_uncalled_forwarders_do_not_bind_request_payloads():
    cpp = transpile(
        '//@version=6\nstrategy("uncalled forwarders")\n'
        'fetch(sym, tf, expr) => request.security(sym, tf, expr)\n'
        'forwardA(expr) => fetch(syminfo.tickerid, "60", expr)\n'
        'forwardB(expr) => fetch(syminfo.tickerid, "240", expr)\n'
        'daily = request.security(syminfo.tickerid, "D", close[1])\n'
        'plot(daily)\n')
    compile_cpp(cpp, label="multiple uncalled request forwarders")


@pytest.mark.parametrize("default", [True, False])
def test_input_derived_lookahead_manifest_uses_the_input_default(default):
    result = transpile_full(
        '//@version=6\nstrategy("lookahead manifest")\n'
        'other = input.symbol("BINANCE:ETHUSDT", "Other")\n'
        f'useLookahead = input.bool({str(default).lower()}, "Lookahead")\n'
        'mode = useLookahead ? barmerge.lookahead_on : barmerge.lookahead_off\n'
        'daily = request.security(other, "D", close[1], lookahead=mode)\n'
        'if daily > close\n    strategy.entry("L", strategy.long)\n')
    (request,) = result["requests"]
    assert request["lookahead"] is default
    assert request["symbol"]["kind"] == "input"
    compile_cpp(result["cpp"], label="lookahead manifest")


@pytest.mark.parametrize("selection", [
    'mode = if useLookahead\n'
    '    barmerge.lookahead_on\n'
    'else\n'
    '    barmerge.lookahead_off\n',
    'mode = switch useLookahead\n'
    '    true => barmerge.lookahead_on\n'
    '    => barmerge.lookahead_off\n',
])
def test_lookahead_selection_statements_register_input_reads(selection):
    cpp = transpile(
        '//@version=6\nstrategy("lookahead selections")\n'
        'useLookahead = input.bool(true, "Lookahead")\n'
        + selection
        + 'daily = request.security(syminfo.tickerid, "D", close[1], lookahead=mode)\n'
        'plot(daily)\n')
    (registration,) = _registrations(cpp)
    assert 'get_input_bool("Lookahead", true)' in registration
    compile_cpp(cpp, label="lookahead selection statements")


def test_uncalled_request_wrapper_needs_no_requested_ta_constructor():
    cpp = transpile(
        '//@version=6\nstrategy("uncalled requested TA")\n'
        'fetch(sym, tf, expr, length) => '
        'request.security(sym, tf, ta.sma(expr, length))\n'
        'daily = request.security(syminfo.tickerid, "D", close[1])\n'
        'plot(daily)\n')
    compile_cpp(cpp, label="uncalled requested TA constructor")


def test_uncalled_request_wrapper_needs_no_persistent_payload_lowering():
    cpp = transpile(
        '//@version=6\nstrategy("uncalled persistent request")\n'
        'accumulate(src) =>\n'
        '    var total = 0.0\n'
        '    total += src\n'
        '    total\n'
        'fetch(sym, tf, expr) => '
        'request.security(sym, tf, expr > 0 ? accumulate(expr) : 0.0)\n'
        'daily = request.security(syminfo.tickerid, "D", close[1])\n'
        'plot(daily)\n')
    compile_cpp(cpp, label="uncalled persistent request payload")


@pytest.mark.parametrize("default", ["true", "false"])
@pytest.mark.parametrize("argument", ["lookahead={}", "barmerge.gaps_off, {}"],
                         ids=["keyword", "positional"])
@pytest.mark.parametrize("declarations, selection, warns", [
    # A persistent value that is never written again keeps its initializer.
    pytest.param("var mode = barmerge.lookahead_on\n", "mode", True, id="persistent-enum"),
    pytest.param("option() => barmerge.lookahead_off\n", "option()", False, id="returned-off"),
    pytest.param("method option(bool enabled) => "
                 "enabled ? barmerge.lookahead_on : barmerge.lookahead_off\n"
                 "bool choice = useLookahead\n", "choice.option()", True, id="method-result"),
    pytest.param("", "barmerge.lookahead_on", True, id="literal-on"),
    pytest.param("", "barmerge.lookahead_off", False, id="literal-off"),
    pytest.param("", "useLookahead ? barmerge.lookahead_on : barmerge.lookahead_off",
                 True, id="input-on-off"),
    pytest.param("", "useLookahead ? barmerge.lookahead_off : barmerge.lookahead_on",
                 True, id="input-off-on"),
    pytest.param("", "useLookahead ? barmerge.lookahead_off : barmerge.lookahead_off",
                 False, id="input-off-only"),
    pytest.param("", "useLookahead ? barmerge.lookahead_on : barmerge.lookahead_on",
                 True, id="input-on-only"),
    pytest.param("first = barmerge.lookahead_on\nsecond = first\n", "second",
                 True, id="alias-on"),
    pytest.param("first = barmerge.lookahead_off\nsecond = first\n", "second",
                 False, id="alias-off"),
    pytest.param("first = useLookahead ? barmerge.lookahead_off : barmerge.lookahead_on\n"
                 "second = first\n", "second", True, id="alias-input-on"),
    pytest.param("first = useLookahead ? barmerge.lookahead_off : barmerge.lookahead_off\n"
                 "second = first\n", "second", False, id="alias-input-off-only"),
    pytest.param("mode = if useLookahead\n"
                 "    barmerge.lookahead_on\n"
                 "else\n"
                 "    barmerge.lookahead_off\n", "mode", True, id="if-input-on"),
    pytest.param("mode = if useLookahead\n"
                 "    barmerge.lookahead_off\n"
                 "else\n"
                 "    barmerge.lookahead_off\n", "mode", False, id="if-off-only"),
    pytest.param("mode = switch useLookahead\n"
                 "    true => barmerge.lookahead_off\n"
                 "    => barmerge.lookahead_on\n", "mode", True, id="switch-input-on"),
    pytest.param("mode = switch useLookahead\n"
                 "    true => barmerge.lookahead_off\n"
                 "    => barmerge.lookahead_off\n", "mode", False, id="switch-off-only"),
    pytest.param("", "true ? barmerge.lookahead_off : barmerge.lookahead_on",
                 False, id="constant-true-off"),
    pytest.param("", "false ? barmerge.lookahead_on : barmerge.lookahead_off",
                 False, id="constant-false-off"),
])
def test_lookahead_warning_follows_immutable_value(
        declarations, selection, warns, argument, default):
    result = transpile_full(
        '//@version=6\nstrategy("lookahead warnings")\n'
        f'useLookahead = input.bool({default}, "Lookahead")\n'
        + declarations
        + 'daily = request.security(syminfo.tickerid, "D", close[1], '
        + argument.format(selection) + ')\nplot(daily)\n')
    warnings = [d for d in result["diagnostics"] if d.code == "PF-W1524"]
    assert len(warnings) == int(warns), [d.message for d in result["diagnostics"]]


@pytest.mark.parametrize("declarations", [
    pytest.param('mode = barmerge.lookahead_off\nmode := barmerge.lookahead_on\n',
                 id="reassigned-enum"),
    pytest.param('choice = useLookahead\nchoice := false\n'
                 'mode = choice ? barmerge.lookahead_on : barmerge.lookahead_off\n',
                 id="reassigned-condition"),
    pytest.param('series bool choice = true\n'
                 'mode = choice ? barmerge.lookahead_on : barmerge.lookahead_off\n',
                 id="declared-series"),
    pytest.param('mode = close > open ? barmerge.lookahead_on : barmerge.lookahead_off\n',
                 id="bar-series"),
    pytest.param('mode = input(close) > 0 ? barmerge.lookahead_on : barmerge.lookahead_off\n',
                 id="source-input"),
    pytest.param('mode = input.source(close) > 0 ? barmerge.lookahead_on : barmerge.lookahead_off\n',
                 id="named-source-input"),
    pytest.param('choice = input.price(1.25, "Selection")\nchoice := 2.75\n'
                 'mode = choice < 2.0 ? barmerge.lookahead_on : barmerge.lookahead_off\n',
                 id="reassigned-price"),
    pytest.param('choice = input.session("0930-1600", "Selection")\n'
                 'alias = choice\nalias := "0000-2400"\n'
                 'mode = alias == "0930-1600" ? barmerge.lookahead_on : barmerge.lookahead_off\n',
                 id="reassigned-session-alias"),
    pytest.param('mode = input.price(close, "Selection") > 0 '
                 '? barmerge.lookahead_on : barmerge.lookahead_off\n',
                 id="series-default"),
    pytest.param('mode = input.time(timestamp(2025, 1, 1, 0, bar_index), "Selection") > 0 '
                 '? barmerge.lookahead_on : barmerge.lookahead_off\n',
                 id="series-timestamp-default"),
    pytest.param('timestamp = 1\n'
                 'mode = input.time(timestamp("2025-01-01"), "Selection") > 0 '
                 '? barmerge.lookahead_on : barmerge.lookahead_off\n',
                 id="shadowed-timestamp"),
    pytest.param('mode = input.text_area("Enabled", "Selection") == "Enabled" '
                 '? barmerge.lookahead_on : barmerge.gaps_off\n',
                 id="wrong-enum-family"),
    pytest.param('barmerge = 1\n'
                 'mode = useLookahead ? barmerge.lookahead_on : barmerge.lookahead_off\n',
                 id="shadowed-namespace"),
    pytest.param('mode = if useLookahead\n    barmerge.lookahead_on\n',
                 id="incomplete-if"),
    pytest.param('mode = switch useLookahead\n    true => barmerge.lookahead_on\n',
                 id="incomplete-switch"),
])
def test_lookahead_warning_preserves_selection_refusals(declarations):
    request = ('daily = request.security(syminfo.tickerid, "D", close[1], '
               'lookahead=mode)\n')
    src = (
        '//@version=6\nstrategy("lookahead refusal")\n'
        'useLookahead = input.bool(true, "Lookahead")\n'
        + declarations + request + 'plot(daily)\n')
    with pytest.raises(CompileError, match="lookahead must be barmerge") as err:
        transpile_full(src, filename="fixed-refusal.pine")
    (diagnostic,) = [d for d in err.value.diagnostics if d.code == "PF-E1085"]
    assert diagnostic.location.file == "fixed-refusal.pine"
    assert (diagnostic.location.line, diagnostic.location.col) == (
        src.splitlines().index(request.rstrip()) + 1, request.index("mode") + 1)
    assert diagnostic.args == {}
    assert not [d for d in err.value.diagnostics if d.code == "PF-W1524"]
