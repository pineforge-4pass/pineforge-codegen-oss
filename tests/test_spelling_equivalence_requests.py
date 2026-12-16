"""Equivalent request arguments must select the same lowering."""

import re

import pytest

from pineforge_codegen import transpile, transpile_full, transpile_with_request_inventory
from pineforge_codegen.errors import CompileError
from tests.test_security_series_timeframe import member_body, requested_body


HEAD = '//@version=6\nstrategy("Request values")\n'
ON = "barmerge.lookahead_on"


def _request(arguments, prefix=""):
    return transpile(HEAD + prefix + f"result = request.security({arguments})\nplot(result)\n")


def _registration(cpp):
    return member_body(cpp, "void configure_security_evaluators() override")


def _close(period='"D"', price="close", *, merge=f"lookahead={ON}", prefix=""):
    return _registration(_request(f"syminfo.tickerid, {period}, {price}, {merge}", prefix))


def _selection(selection):
    return _registration(_request(
        "syminfo.tickerid, tf, close",
        f'pick = input.bool(true, "Pick")\ntf = {selection}\n'))


@pytest.mark.parametrize("selection", [
    'if pick\n    ""\nelse\n    "240"',
    'switch pick\n    true => ""\n    => "240"',
])
def test_empty_selection_arms_use_the_chart_like_a_ternary(selection):
    def choices(setup):
        assert 'get_input_bool("Pick", true)' in setup
        return re.findall(r'std::string\("([0-9]*)"\)', setup)

    scalar = _selection('pick ? "" : "240"')
    block = _selection(selection)
    assert choices(scalar) == choices(block) == ["", "240"]


def test_named_string_cast_in_a_timeframe_arm():
    arm = 'if pick\n    string({})\nelse\n    "240"'
    positional = _selection(arm.format('""'))
    named = _selection(arm.format('x=""'))
    assert positional == named
    assert 'std::string("")' in named


@pytest.mark.parametrize("merge", [
    f"gaps=barmerge.gaps_off, lookahead={ON}",
    f"barmerge.gaps_off, {ON}",
    f"noGaps, {ON}",
    f"gaps=(1 > 2 ? barmerge.gaps_on : barmerge.gaps_off), lookahead={ON}",
])
def test_default_gaps_and_explicit_off_publish_the_same_close(merge):
    default = _close()
    explicit = _close(merge=merge, prefix="noGaps = barmerge.gaps_off\n")
    assert default == explicit
    assert "register_security_chart_eval(" in explicit


def test_close_alias_uses_the_same_publisher():
    direct = _close()
    alias = _close(price="sourcePrice", prefix="price = close\nsourcePrice = price\n")
    assert direct == alias
    assert "register_security_chart_eval(" in alias


def test_chart_publication_follows_reads_of_the_request_result():
    source = (HEAD + f'price = request.security(syminfo.tickerid, "240", close, lookahead={ON})\n'
              'identity(float price) => price\n')
    unused = _registration(transpile(source + "plot(identity(close))\n"))
    plotted = _registration(transpile(source + "plot(identity(price))\n"))
    traced = _registration(transpile(source + "// @pf-trace observed=price\n"))
    assert 'register_security_eval(0, "240", input_tf_, true, false);' in unused
    assert "register_security_chart_eval(" not in unused
    assert plotted == traced
    assert 'register_security_chart_eval(0, "240", input_tf_, true, false, false);' in plotted


def test_trace_of_a_global_shadowed_in_a_function_keeps_its_publication():
    source = (HEAD + f'price = request.security(syminfo.tickerid, "240", close, lookahead={ON})\n'
              "twice() =>\n    price = close * 2\n    price\nplot(twice())\n")
    traced = _registration(transpile(source + "// @pf-trace observed=price\n"))
    assert 'register_security_chart_eval(0, "240", input_tf_, true, false, false);' in traced


def test_global_written_later_keeps_its_publication_with_or_without_a_trace():
    source = (HEAD + f'price = request.security(syminfo.tickerid, "240", close, lookahead={ON})\n'
              "if close > open\n    price := close\nplot(close)\n")
    untraced = _registration(transpile(source))
    traced = _registration(transpile(source + "// @pf-trace observed=price\n"))
    # A later write keeps the request's result in use, whatever a trace names.
    assert untraced == traced
    assert 'register_security_chart_eval(0, "240", input_tf_, true, false, false);' in traced


@pytest.mark.parametrize("call", ['readClose("W")', 'readClose(tf="W")'])
def test_weekly_period_forwarded_by_a_helper(call):
    direct = _close('"W"')
    forwarded = _registration(transpile(
        HEAD + f'readClose(tf) => request.security(syminfo.tickerid, tf, close, lookahead={ON})\n'
        f'result = {call}\nplot(result)\n'))
    assert direct == forwarded
    assert "register_security_chart_eval(" in forwarded


@pytest.mark.parametrize("symbol, period, mode", [
    ("sym", '"D"', ON),
    ("syminfo.tickerid", "period", ON),
    ("syminfo.tickerid", '"D"', "mode"),
])
def test_named_chart_request_resolves_immutable_arguments(symbol, period, mode):
    direct = _close()
    named = _registration(_request(
        f"expression=close, lookahead={mode}, symbol={symbol}, timeframe={period}",
        f'sym = syminfo.tickerid\nperiod = "D"\nmode = {ON}\n'))
    assert direct == named
    assert "register_security_chart_eval(" in named


@pytest.mark.parametrize("flag", ["islast", "islastconfirmedhistory"])
def test_final_bar_history_offset_uses_runtime_state(flag):
    def reads(condition):
        cpp = _request(f'syminfo.tickerid, "60", close[{condition} ? 1 : 0]')
        return "barstate_islast_" in cpp, "_sec0_hist_close" in cpp

    assert reads(f"barstate.{flag} == true") == reads(f"barstate.{flag}") == (True, True)


def test_record_field_in_a_history_offset_survives_a_rename():
    def reads(name):
        # A tuple can bind a record under a namespace name; a direct
        # constructor declaration with that name is a Pine error.
        cpp = _request(
            f'syminfo.tickerid, "60", close[{name}.isrealtime ? 1 : 0]',
            "type Flags\n    bool isrealtime\n"
            "pair() =>\n    [Flags.new(close > open), open]\n"
            f"[{name}, _] = pair()\n")
        evaluator = requested_body(cpp, 0)
        return "_sec0_hist_close" in evaluator, ".isrealtime" in evaluator

    assert reads("flags") == reads("barstate") == (True, True)


def test_weekly_request_registers_once_like_its_computed_period():
    def evaluators(period):
        return re.findall(r"(register_security\w*_eval)\(", _close(period))

    assert evaluators('"W"') == evaluators("timeframe.from_seconds(604800)") == [
        "register_security_chart_eval"]


def test_chart_period_comparison_is_independent_of_day_spelling():
    def dispatch(period):
        setup = _close(period)
        return "register_security_chart_eval(" in setup, "input_tf_ ==" in setup

    assert dispatch('"1W"') == dispatch('"1" + "W"') == (True, False)


@pytest.mark.parametrize("tf", ["H", "1H", "4H"])
def test_hour_period_keeps_main_request_spelling(tf):
    # 6bdbf0ab: support_checker.py:95,2951-2964 lets the string through.
    # request_discovery.py:258,276,288 and codegen/security.py:1284 keep it;
    # codegen/emit_top.py:2133-2136,2177 uses that exact feed key.
    def foreign(period):
        result = transpile_with_request_inventory(
            HEAD + f'c = request.security("SYNTH:OTHER", {period}, close)\n'
            'if c > 0\n    strategy.entry("L", strategy.long)\n')
        request, = result["requests"]
        entry, = result["request_feed_inventory"]["entries"]
        return request["timeframe"], entry, _registration(result["cpp"])

    literal, feed, setup = foreign(f'"{tf}"')
    assert literal == {"kind": "literal", "value": tf}
    assert feed == {"kind": "unknown"}
    assert f'register_security_eval(0, _pf_symbol, "{tf}", input_tf_' in setup

    supplied, feed, setup = foreign(f'input.timeframe("{tf}", "Interval")')
    assert supplied == {"kind": "input", "title": "Interval", "default": tf}
    assert feed == {"kind": "input", "key": "Interval", "default": tf}
    getter = f'get_input_string("Interval", std::string("{tf}"))'
    assert f'register_security_eval(0, _pf_symbol, {getter}, input_tf_' in setup

    # 6bdbf0ab codegen/security.py:2627 uses the plain evaluator for these periods.
    assert f'register_security_eval(0, "{tf}", input_tf_, true, false);' in _close(f'"{tf}"')
    chart = _close("period", prefix=f'period = input.timeframe("{tf}", "Interval")\n')
    assert f'register_security_eval(0, {getter}, input_tf_, true, false);' in chart


@pytest.mark.parametrize("option, member", [
    ("adjustment", "none"), ("backadjustment", "off"), ("settlement_as_close", "inherit"),
])
def test_noop_adjustment_alias(option, member):
    args = f'syminfo.tickerid, "60", close, {option}='
    direct = _request(args + f"{option}.{member}")
    alias = _request(args + "mode", f"initial = {option}.{member}\nmode = initial\n")
    assert _registration(direct) == _registration(alias)


def test_record_ticker_does_not_become_the_chart_after_a_rename():
    def lowering(name):
        result = transpile_full(
            HEAD + 'type Instrument\n    string ticker\n'
            'pair() =>\n    [Instrument.new("SYNTH:OTHER"), open]\n'
            f'[{name}, _] = pair()\n'
            f'value = request.security({name}.ticker, "60", close)\nplot(value)\n')
        return [d.code for d in result["diagnostics"] if "display/alert sinks" in d.message]

    other = lowering("instrument")
    assert other and other == lowering("syminfo")


@pytest.mark.parametrize("disabled", ["not true", "1 > 2", "staticMode"])
def test_constant_false_disables_dynamic_requests(disabled):
    def diagnostic(setting):
        source = (
            '//@version=6\nconst bool staticMode = not true\n'
            f'strategy("Static", dynamic_requests={setting})\n'
            'pick = input.bool(true)\n'
            'tf = if pick\n    candidate = str.tostring(bar_index)\n    candidate\n'
            'else\n    "1D"\n'
            'value = request.security(syminfo.tickerid, tf, close)\nplot(value)\n')
        with pytest.raises(CompileError) as caught:
            transpile_full(source)
        error, = caught.value.diagnostics
        assert "bar_index" in error.message
        return error.code, error.message, error.location

    assert diagnostic("false") == diagnostic(disabled)
