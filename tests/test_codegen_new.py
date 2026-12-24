"""Tests for the new CodeGen that reads from AnalyzerContext."""

import re
import re as _re

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.errors import CompileError
from pineforge_codegen.lexer import Lexer
from pineforge_codegen.parser import Parser
from pineforge_codegen.analyzer import Analyzer
from pineforge_codegen.codegen import CodeGen


def _ensure_v6_preamble(src: str) -> str:
    """PineForge requires //@version=6; tests often pass a bare body."""
    if "//@version=" in src:
        return src
    return f'//@version=6\nstrategy("T")\n{src}'


def _generate(src: str) -> str:
    src = _ensure_v6_preamble(src)
    tokens = Lexer(src).tokenize()
    ast = Parser(tokens, source=src).parse()
    ctx = Analyzer(ast).analyze()
    return CodeGen(ctx).generate()


# === Task 1: New includes and extern C entry point ===


def test_includes_new_headers():
    cpp = _generate("""
//@version=6
strategy("Test")
""")
    assert '#include <pineforge/color.hpp>' in cpp
    assert '#include <pineforge/log.hpp>' in cpp
    assert '#include <pineforge/str_utils.hpp>' in cpp


def test_extern_c_has_run_backtest_full():
    cpp = _generate("""
//@version=6
strategy("Test")
""")
    assert "run_backtest_full" in cpp
    assert "run_backtest" in cpp  # backward compat


def test_run_backtest_full_routes_to_tf_aware_run_when_only_script_tf_set():
    """Regression: a chosen script_tf must not be silently ignored.

    The cloud caller passes ``input_tf=""`` (auto-detect) with a concrete
    ``script_tf`` (e.g. "240"). The old ``run_backtest_full`` guard required
    BOTH timeframes present (``!itf.empty() && !stf.empty() && itf != stf``),
    so an empty input_tf made ``needs_full_run`` false and the strategy ran
    on raw 1m bars — the chosen script_tf was dropped and no aggregation
    happened. The fix over-approximates: route through the TF-aware overload
    whenever ANY TF/magnifier knob is set.

    This pins the emitted guard so the regression cannot silently return.
    ``run_backtest_full`` is emitted for every strategy (no security calls
    needed), so a bare strategy exercises the shim guard. Static TA here also
    pins that cache preparation obeys the engine-owned lifecycle decision.
    The runtime's test_script_run_prepare covers empty/partial/explicit TFs.
    """
    cpp = _generate('//@version=6\nstrategy("T")\nx = close - ta.sma(close, 14)\nplot(x)\n')

    # The C ABI shim guard must fire on a non-empty script_tf alone: the short
    # call is taken only when neither timeframe nor the magnifier is set.
    assert ("        if (bar_magnifier <= 0 && itf.empty() && stf.empty()) strat->run(bars, n); else\n"
            "        strat->run(bars, n, itf, stf, bar_magnifier, magnifier_samples,\n") in cpp
    # The old AND-of-both-TFs guard must be gone.
    assert "!itf.empty() && !stf.empty() && itf != stf" not in cpp

    # The generated class must not bypass the base lifecycle boundary with a
    # prepass in a hidden run overload. It uses the engine's explicit decision.
    assert "void run(const Bar*" not in cpp
    assert "if (allow_precalculation) precalculate(bars, n);" in cpp
    assert "void prepare_script_run(const Bar* bars, int n, bool allow_precalculation) override {" in cpp
    assert "!input_tf.empty() && !script_tf.empty() && input_tf != script_tf" not in cpp


# === Task 9: Basic structure and translations ===


def test_includes_present():
    cpp = _generate('//@version=6\nstrategy("T")\n')
    assert '#include <pineforge/source/pine_strategy_host.hpp>' in cpp
    assert '#include <pineforge/ta.hpp>' in cpp


def test_the_engines_release_is_checked_once_after_the_engines_includes():
    cpp = _generate('//@version=6\nstrategy("T")\n')
    guard = (
        "#ifndef PINEFORGE_HAS_EXIT_ALERT_TEXTS_V1\n"
        '#error "compile this file with the pineforge-engine of the same release as the '
        'pineforge-codegen that wrote it"\n'
        'static_assert(false, "this pineforge-engine is " PINEFORGE_VERSION_FULL);\n'
        "#endif"
    )
    assert cpp.count(guard) == 1
    assert cpp.index('#include <pineforge/source/pine_strategy_host.hpp>') < cpp.index(guard)
    assert cpp.index(guard) < cpp.index("using namespace pineforge;")


def test_the_release_check_is_the_only_question_asked_of_the_engine():
    cpp = _generate(
        '//@version=6\nstrategy("T")\n'
        'length = input.int(3, "Length")\n'
        'higher = request.security(syminfo.tickerid, "60", close)\n'
        'values = array.new_float(length)\n'
        'anchored = ta.vwap(close)\n'
        '[trend, direction] = ta.supertrend(3, 10)\n'
        'day = time("D")\n'
        'strategy.entry("L", strategy.long, alert_message = "in")\n'
        'strategy.exit("X", "L", stop = low, alert_message = "out")\n'
    )
    asked = [line for line in cpp.splitlines()
             if re.match(r"\s*#\s*(?:if|ifdef|ifndef|elif)\b", line)
             and re.search(r"PINEFORGE_HAS_|PF_\w+_HAS_|_API_VERSION|__has_include", line)]
    assert asked == ["#ifndef PINEFORGE_HAS_EXIT_ALERT_TEXTS_V1"]


def test_class_structure():
    cpp = _generate('//@version=6\nstrategy("T")\n')
    assert "class GeneratedStrategy : public pineforge::source::PineStrategyHost" in cpp
    assert "void on_source_bar(const Bar& bar) override" in cpp
    assert 'extern "C"' in cpp
    assert "strategy_create" in cpp


def test_var_decl_becomes_member():
    cpp = _generate('//@version=6\nstrategy("T")\nx = 14\n')
    # Global-scope non-var vars become class members + assignment in on_bar
    assert "int x = 0;" in cpp or "double x = 0" in cpp  # class member with default
    assert "x = 14;" in cpp  # assignment in on_bar


def test_if_else():
    src = '//@version=6\nstrategy("T")\nif close > open\n    x = 1\nelse\n    x = 2\n'
    cpp = _generate(src)
    assert "if (" in cpp
    assert "} else {" in cpp or "else" in cpp


def test_for_loop():
    src = '//@version=6\nstrategy("T")\nfor i = 0 to 10\n    x = i\n'
    cpp = _generate(src)
    assert "for (" in cpp


def test_na_translation():
    src = '//@version=6\nstrategy("T")\nfloat x = na\n'
    cpp = _generate(src)
    assert "na<double>()" in cpp


def test_nz_translation():
    src = '//@version=6\nstrategy("T")\nx = nz(close)\n'
    cpp = _generate(src)
    assert "is_na" in cpp


def test_math_function():
    src = '//@version=6\nstrategy("T")\nx = math.abs(-5)\n'
    cpp = _generate(src)
    assert "std::abs" in cpp


def test_string_as_std_string():
    src = '//@version=6\nstrategy("T")\nstrategy.entry("Long", strategy.long)\n'
    cpp = _generate(src)
    assert 'std::string("Long")' in cpp or '"Long"' in cpp


# === Task 10: TA, Strategy, Math, Series, Functions ===


def test_ta_sma():
    src = '//@version=6\nstrategy("T")\nx = ta.sma(close, 14)\n'
    cpp = _generate(src)
    assert "pineforge::source::PineFixedSma" in cpp
    assert ".compute(" in cpp


def test_ta_tr_handle_na_false_routes_through_tr_class():
    # ``ta.tr(false)`` is the TV v6 default behaviour; it now allocates a
    # ``ta::TR`` member with ``handle_na=false`` so the runtime returns ``na``
    # on the first bar (na branch lives inside ``TR::compute``).
    src = """//@version=6
strategy("T")
x = ta.tr(false)
"""
    cpp = _generate(src)
    assert "ta::TR _ta_tr_" in cpp
    # Constructor initialiser-list entry pins ``handle_na`` to false.
    import re
    assert re.search(r"_ta_tr_\d+\(false\)", cpp), cpp
    # Compute is invoked with the bar OHLC implicitly threaded in. The class
    # knows the close before it (ta::TR in pineforge/ta.hpp: "The range reads
    # the close one bar back, never that of the last call").
    assert (
        "_ta_tr_1.compute(current_bar_.high, current_bar_.low, current_bar_.close)"
        in cpp
    )


def test_ta_tr_bare_is_na_on_first_bar():
    # TradingView's bare property is ta.tr(handle_na=false).
    src = """//@version=6
strategy("T")
x = ta.tr
"""
    cpp = _generate(src)
    assert "std::isnan(_s_close[1]) ? na<double>()" in cpp


def test_ta_call_site_member():
    src = '//@version=6\nstrategy("T")\nx = ta.rsi(close, 14)\n'
    cpp = _generate(src)
    assert "_ta_rsi_" in cpp
    assert "pineforge::source::PineFixedRsi" in cpp


def test_time_with_session_uses_pine_time():
    src = (
        '//@version=6\nstrategy("T")\n'
        'x = time("60", "0800-1600", "America/New_York")\n'
    )
    cpp = _generate(src)
    assert "pine_time(" in cpp
    assert "script_tf_" in cpp


def test_time_kwargs_use_pine_time():
    src = (
        '//@version=6\nstrategy("T")\n'
        'x = time(timeframe="60", session="0800-1600", timezone="UTC")\n'
    )
    cpp = _generate(src)
    assert "pine_time(" in cpp
    assert "time(timeframe" not in cpp


def test_time_close_with_session_uses_pine_time_close():
    src = (
        '//@version=6\nstrategy("T")\n'
        'x = time_close("60", "0800-1600", "UTC")\n'
    )
    cpp = _generate(src)
    assert "pine_time_close(" in cpp


_SYMINFO_TZ_ARG = r" PF_PINE_TIME_SESSION_DAY_ARGS\(syminfo_\.timezone, syminfo_\.session\)\)"


def test_time_tzless_session_defaults_to_syminfo_timezone():
    # Pine v6: the `timezone` argument of time()/time_close() "is the
    # timezone of the session argument ... The default is syminfo.timezone".
    # A 2-arg call must therefore hand the engine syminfo_.timezone as the
    # session default while leaving the explicit-tz slot empty (the tf
    # open/close path is not tz-shifted by the default).
    src = (
        '//@version=6\nstrategy("T")\n'
        'x = time(timeframe.period, "0930-1600")\n'
    )
    cpp = _generate(src)
    assert re.search(
        r'pine_time\(current_bar_\.timestamp, [^;]*?"0930-1600"[^;]*?, '
        r'std::string\(""\), script_tf_' + _SYMINFO_TZ_ARG,
        cpp,
    ), cpp


def test_time_close_tzless_session_defaults_to_syminfo_timezone():
    src = (
        '//@version=6\nstrategy("T")\n'
        'x = time_close("60", "0800-1700:23456")\n'
    )
    cpp = _generate(src)
    assert re.search(
        r'pine_time_close\(current_bar_\.timestamp, [^;]*?"0800-1700:23456"[^;]*?, '
        r'std::string\(""\), script_tf_' + _SYMINFO_TZ_ARG,
        cpp,
    ), cpp


def test_time_explicit_tz_still_forwarded_alongside_syminfo_default():
    # An explicit tz argument must stay in the tz slot (it wins in the
    # engine); the syminfo default is only a fallback.
    src = (
        '//@version=6\nstrategy("T")\n'
        'x = time("60", "0800-1600", "Asia/Tokyo")\n'
    )
    cpp = _generate(src)
    assert re.search(
        r'pine_time\([^;]*?"Asia/Tokyo"[^;]*?, script_tf_' + _SYMINFO_TZ_ARG,
        cpp,
    ), cpp
    assert 'std::string(""), script_tf_ PF_PINE_TIME_SESSION_DAY_ARGS' not in cpp


def test_time_single_arg_forwards_syminfo_default_with_empty_session():
    # time("D") has no session, so the syminfo default is inert for the
    # filter; it is still forwarded so the engine signature is uniform.
    src = '//@version=6\nstrategy("T")\nx = time("D")\n'
    cpp = _generate(src)
    assert re.search(
        r'pine_time\(current_bar_\.timestamp, [^;]*?"D"[^;]*?, std::string\(""\), '
        r'std::string\(""\), script_tf_' + _SYMINFO_TZ_ARG,
        cpp,
    ), cpp


def test_time_session_day_args_shim_emitted_after_session_time_include():
    # The shim hands on the (syminfo tz, session) pair. It follows the include
    # and adds no parentheses (the preprocessed call is byte-identical to the
    # plain 7-arg form).
    cpp = _generate('//@version=6\nstrategy("T")\nx = time("60", "0800-1600")\n')
    inc = cpp.index("#include <pineforge/session_time.hpp>")
    shim = "#define PF_PINE_TIME_SESSION_DAY_ARGS(tz, sess) , tz, sess\n"
    assert cpp.count(shim) == 1, cpp[:2000]
    assert cpp.index(shim) > inc


def test_time_session_day_args_shim_absent_without_time_calls():
    # Byte-identity guard: a script that never calls time(tf, ...) /
    # time_close(...) must not grow the shim (the bare `time` variable and
    # hour()/minute() do not count).
    cpp = _generate(
        '//@version=6\nstrategy("T")\n'
        'x = time\ny = hour(time)\nz = time_close\n'
        'w = strategy.closedtrades.entry_time(0)\n'
    )
    assert "PF_PINE_TIME" not in cpp


def test_time_session_day_args_shim_emitted_for_var_init_and_security_contexts():
    for body in (
        'var t0 = time("60", "0800-1600")\n',
        'x = request.security(syminfo.tickerid, "60", time("60", "0930-1600"), '
        'lookahead=barmerge.lookahead_off)\n',
        'f() =>\n    time_close(timeframe.period, "0900-1700")\ny = f()\n',
    ):
        cpp = _generate('//@version=6\nstrategy("T")\n' + body)
        assert "#define PF_PINE_TIME_SESSION_DAY_ARGS(tz, sess) , tz, sess" in cpp, body
        assert "PF_PINE_TIME_SESSION_DAY_ARGS(syminfo_.timezone, syminfo_.session)" in cpp, body


def test_timeframe_isdwm_uses_runtime_timeframe_helpers():
    src = '//@version=6\nstrategy("T")\nx = timeframe.isdwm\n'
    cpp = _generate(src)
    assert "tf_is_daily(script_tf_)" in cpp
    assert "tf_is_weekly(script_tf_)" in cpp
    assert "tf_is_monthly(script_tf_)" in cpp
    assert "x = 0;" not in cpp


def test_timeframe_namespace_uses_requested_tf_inside_security():
    src = (
        '//@version=6\nstrategy("T")\n'
        'w = request.security(syminfo.tickerid, "W", '
        'timeframe.isintraday ? 1 : timeframe.isweekly ? 2 : 3)\n'
        'm = request.security(syminfo.tickerid, "M", timeframe.ismonthly ? 4 : 5)\n'
        'chart = timeframe.isintraday\n'
    )
    cpp = _generate(src)
    assert 'tf_is_intraday("W")' in cpp
    assert 'tf_is_weekly("W")' in cpp
    assert 'tf_is_monthly("M")' in cpp
    assert "tf_is_intraday(script_tf_)" in cpp


def test_hour_two_arg_passes_tz():
    """``hour(time, "America/New_York")`` must propagate the tz string into
    the emitted C++ so the runtime can honor a non-UTC chart. Without this,
    codegen used to silently drop the timezone arg and call ``gmtime_r``
    unconditionally, producing UTC hours on every symbol."""
    src = (
        '//@version=6\nstrategy("T")\n'
        'h = hour(time, "America/New_York")\n'
        'plot(h)\n'
    )
    cpp = _generate(src)
    # The tz literal is preserved (auditable) as the pine_hour() call argument;
    # the tz-aware decomposition now lives in the engine helper (session_time.cpp)
    # rather than an inline setenv+tzset+localtime_r lambda — the per-call tzset
    # churn caused a macOS notifyd storm (KI-35).
    assert "America/New_York" in cpp
    assert 'int64_t _pf_calendar_ts = (current_bar_.timestamp);' in cpp
    assert ('pine_hour(is_na(_pf_calendar_ts) ? int64_t(0) : _pf_calendar_ts, '
            'std::string("America/New_York"))') in cpp


def test_hour_one_arg_uses_syminfo_timezone():
    """One-arg ``hour(time)`` (no explicit tz) must thread
    ``syminfo_.timezone`` (the EXCHANGE TZ) through the inline lambda,
    NOT ``chart_timezone_`` (the chart display TZ). Pine v6 reference:
    the function form's tz argument defaults to ``syminfo.timezone``,
    which is the symbol's exchange — UTC for the corpus' ETH-USDT data.
    See also ``BacktestEngine::set_chart_timezone`` (engine.hpp), which
    intentionally stores the chart TZ in a separate slot so the
    validator (and future harnesses) can supply chart TZ for CSV parsing
    without distorting ``hour(time)`` semantics."""
    src = (
        '//@version=6\nstrategy("T")\n'
        'h = hour(time)\n'
    )
    cpp = _generate(src)
    # The 1-arg form must thread syminfo_.timezone (exchange TZ) into the engine
    # helper pine_hour() per TV docs. The UTC fast path (tzset-free gmtime_r) now
    # lives inside pine_hour (session_time.cpp), not the generated code (KI-35).
    assert 'int64_t _pf_calendar_ts = (current_bar_.timestamp);' in cpp
    assert ("pine_hour(is_na(_pf_calendar_ts) ? int64_t(0) : _pf_calendar_ts, "
            "syminfo_.timezone)") in cpp
    # The chart-display TZ slot must NOT leak into the bar-time call;
    # if it ever does, this test catches the regression.
    assert "chart_timezone_" not in cpp


def test_dayofweek_two_arg_passes_tz():
    """All eight bar-time functions share the same lowering — sanity-check
    a non-hour example so the test catches a regression that special-cases
    only ``hour``."""
    src = (
        '//@version=6\nstrategy("T")\n'
        'd = dayofweek(time, "Asia/Tokyo")\n'
        'plot(d)\n'
    )
    cpp = _generate(src)
    assert "Asia/Tokyo" in cpp
    assert 'int64_t _pf_calendar_ts = (current_bar_.timestamp);' in cpp
    assert ('pine_dayofweek(is_na(_pf_calendar_ts) ? int64_t(0) : _pf_calendar_ts, '
            'std::string("Asia/Tokyo"))') in cpp


def test_hour_two_arg_utc_literal_short_circuits():
    """Pine ``hour(time, "UTC")`` routes through the engine helper pine_hour();
    the UTC fast path (tzset-free gmtime_r) lives inside the helper
    (session_time.cpp, KI-35). The emitted source still references the "UTC"
    literal so the tz intent is auditable."""
    src = (
        '//@version=6\nstrategy("T")\n'
        'h = hour(time, "UTC")\n'
    )
    cpp = _generate(src)
    assert '"UTC"' in cpp
    assert 'int64_t _pf_calendar_ts = (current_bar_.timestamp);' in cpp
    assert ('pine_hour(is_na(_pf_calendar_ts) ? int64_t(0) : _pf_calendar_ts, '
            'std::string("UTC"))') in cpp


def test_time_in_request_security_uses_bar_timestamp():
    src = (
        '//@version=6\nstrategy("T")\n'
        'x = request.security(syminfo.tickerid, "60", time("60", "0930-1600"), lookahead=barmerge.lookahead_off)\n'
    )
    cpp = _generate(src)
    assert "pine_time(" in cpp
    assert "bar.timestamp" in cpp


def test_strategy_entry_market():
    src = '//@version=6\nstrategy("T")\nstrategy.entry("Long", strategy.long)\n'
    cpp = _generate(src)
    assert "strategy_entry(" in cpp
    assert "true" in cpp


def test_strategy_entry_with_stop():
    src = '//@version=6\nstrategy("T")\nstrategy.entry("L", strategy.long, stop=100.0)\n'
    cpp = _generate(src)
    assert "strategy_entry(" in cpp


def test_strategy_entry_forwards_oca_params():
    src = '//@version=6\nstrategy("T")\nstrategy.entry("L", strategy.long, stop=100.0, oca_name="g", oca_type=strategy.oca.cancel)\n'
    cpp = _generate(src)
    assert 'std::string("g")' in cpp
    assert 'strategy_entry(std::string("L"), true' in cpp


def test_strategy_direction_long_maps_to_long_only_risk():
    src = '//@version=6\nstrategy("T")\nstrategy.risk.allow_entry_in(strategy.direction.long)\n'
    cpp = _generate(src)
    assert "set_pine_risk_direction(1);" in cpp
    assert "set_pine_risk_direction(-1);" not in cpp


def test_strategy_close():
    src = '//@version=6\nstrategy("T")\nstrategy.close("Long")\n'
    cpp = _generate(src)
    assert "strategy_close(" in cpp


def test_strategy_close_forwards_comment():
    src = '//@version=6\nstrategy("T")\nstrategy.close("Long", comment="manual exit")\n'
    cpp = _generate(src)
    # derived from the rule; the old value had no TradingView reading
    assert re.search(
        r'strategy_close\(std::string\("Long"\), std::string\("manual exit"\), '
        r'na<double>\(\), na<double>\(\), false, 1ULL\)',
        cpp,
    )


def test_strategy_close_forwards_qty_percent_and_immediately():
    src = '//@version=6\nstrategy("T")\nstrategy.close("Long", qty_percent=50, immediately=true)\n'
    cpp = _generate(src)
    # derived from the rule; the old value had no TradingView reading
    assert re.search(
        r'strategy_close\(std::string\("Long"\), "", na<double>\(\), 50, true, 1ULL\)',
        cpp,
    )


def test_strategy_close_positional_immediately_uses_official_order():
    src = ('//@version=6\nstrategy("T")\n'
           'strategy.close("Long", "manual", 2, 50, "", true)\n')
    cpp = transpile(src)
    # derived from the rule; the old value had no TradingView reading
    assert re.search(
        r'strategy_close\(std::string\("Long"\), std::string\("manual"\), '
        r'2, 50, true, 1ULL\)',
        cpp,
    )


def test_strategy_close_all_forwards_named_comment_and_immediately():
    src = ('//@version=6\nstrategy("T")\n'
           'strategy.close_all(comment="global flat", immediately=true)\n')
    cpp = transpile(src)
    # pine_strategy_host.hpp: strategy_close_all(comment, immediately)
    assert 'strategy_close_all(std::string("global flat"), true);' in cpp


def test_strategy_close_all_positional_immediately_uses_official_order():
    src = ('//@version=6\nstrategy("T")\n'
           'strategy.close_all("global flat", "", true)\n')
    cpp = transpile(src)
    # pine_strategy_host.hpp: strategy_close_all(comment, immediately)
    assert 'strategy_close_all(std::string("global flat"), true);' in cpp


def test_strategy_exit_forwards_comment_to_runtime():
    src = '//@version=6\nstrategy("T")\nstrategy.exit("X", "Long", stop=100.0, comment="stop exit")\n'
    cpp = _generate(src)
    assert 'std::string("stop exit")' in cpp
    assert 'strategy_exit(std::string("X"), std::string("Long")' in cpp
    assert "strategy_exit_cancel_bracket(" not in cpp


def test_priceless_strategy_exit_refused_with_from_entry_and_comment():
    with pytest.raises(CompileError, match="CE10042"):
        _generate('strategy.exit(id="cancel", from_entry="Long", comment="remove bracket")')


def test_priceless_strategy_exit_refused_with_default_from_entry_and_comment():
    with pytest.raises(CompileError, match="CE10042"):
        _generate('strategy.exit("cancel")')


_CONVERT_DIR = "pineforge::source::PineStrategyHost::CurrencyConversionDirection::"
_CHART_CURRENCY = "pineforge::source::PineStrategyHost::chart_currency()"


def test_strategy_convert_lowers_to_identity_or_warn_with_direction_and_site():
    cpp = _generate(
        "to_account = strategy.convert_to_account(close)\n"
        "to_symbol = strategy.convert_to_symbol(open)"
    )
    assert (
        "to_account = strategy_convert_identity_or_warn((current_bar_.close), "
        f"{_CONVERT_DIR}to_account, /*call_site=*/0, {_CHART_CURRENCY}, "
        "current_bar_.timestamp);"
    ) in cpp
    assert (
        "to_symbol = strategy_convert_identity_or_warn((current_bar_.open), "
        f"{_CONVERT_DIR}to_symbol, /*call_site=*/1, {_CHART_CURRENCY}, "
        "current_bar_.timestamp);"
    ) in cpp
    # The host has one answer to every conversion, so nothing asks for a rate first.
    assert "has_account_currency_fx_at(" not in cpp
    assert "strategy_convert_to_account(" not in cpp
    assert "strategy_convert_to_symbol(" not in cpp


def test_strategy_convert_passes_declared_account_currency():
    src = (
        '//@version=6\nstrategy("T", currency=currency.EUR)\n'
        "a = strategy.convert_to_symbol(high)\n"
    )
    cpp = _generate(src)
    # expectation corrected: a call of the host in place of a function around two of
    # them, because the host's one conversion converts and warns by itself.
    assert (f"a = strategy_convert_identity_or_warn((current_bar_.high), {_CONVERT_DIR}to_symbol, "
            '/*call_site=*/0, std::string("EUR"), current_bar_.timestamp);') in cpp
    assert "has_account_currency_fx_at(" not in cpp
    assert "strategy_convert_to_symbol(" not in cpp


def test_strategy_convert_sites_follow_source_order_and_value_appears_once():
    cpp = _generate(
        "a = strategy.convert_to_symbol(close * 2)\n"
        "b = strategy.convert_to_account(ta.sma(close, 3))\n"
        "c = strategy.convert_to_account(low)"
    )
    lines = [l for l in cpp.splitlines() if "strategy_convert_identity_or_warn(" in l]
    assert len(lines) == 3
    assert f"{_CONVERT_DIR}to_symbol, /*call_site=*/0," in lines[0]
    assert f"{_CONVERT_DIR}to_account, /*call_site=*/1," in lines[1]
    assert f"{_CONVERT_DIR}to_account, /*call_site=*/2," in lines[2]
    # The value expression is the helper's single by-value argument.
    assert lines[2].count("current_bar_.low") == 1
    assert lines[0].count("current_bar_.close") == 1


def test_scripts_without_conversion_do_not_name_the_helper():
    cpp = _generate("y = close\nz = strategy.account_currency")
    assert "strategy_convert_identity_or_warn" not in cpp


def test_strategy_position_size():
    src = '//@version=6\nstrategy("T")\nx = strategy.position_size\n'
    cpp = _generate(src)
    assert "signed_position_size()" in cpp


def test_strategy_equity_includes_open_profit():
    src = '//@version=6\nstrategy("T")\nx = strategy.equity\n'
    cpp = _generate(src)
    assert "(current_equity() + open_profit(current_bar_.close))" in cpp


def test_user_defined_function():
    src = '//@version=6\nstrategy("T")\nf(a, b) =>\n    a + b\nx = f(1, 2)\n'
    cpp = _generate(src)
    assert "f(" in cpp


def test_series_var_push_update():
    src = '//@version=6\nstrategy("T")\nbprice = 0.0\nbprice := nz(bprice[1])\n'
    cpp = _generate(src)
    assert "Series<double>" in cpp
    assert ".push(" in cpp or ".update(" in cpp


def test_var_member():
    src = '//@version=6\nstrategy("T")\nvar float x = 0.0\n'
    cpp = _generate(src)
    assert "_var_initialized" in cpp


def test_tuple_assign_macd():
    src = '//@version=6\nstrategy("T")\n[macdLine, signal, hist] = ta.macd(close, 12, 26, 9)\n'
    cpp = _generate(src)
    assert "pineforge::source::PineMacd" in cpp


def test_switch_stmt():
    src = '//@version=6\nstrategy("T")\nx = 1\nswitch x\n    1 =>\n        y = 10\n    2 =>\n        y = 20\n'
    cpp = _generate(src)
    assert "switch" in cpp or "if" in cpp


def test_plot_skipped():
    src = '//@version=6\nstrategy("T")\nplot(close)\n'
    cpp = _generate(src)
    assert "plot" not in cpp.split("extern")[0]


def test_fixnan_translation():
    src = '//@version=6\nstrategy("T")\nx = fixnan(close)\n'
    cpp = _generate(src)
    assert "_prev_fixnan_" in cpp
    assert "is_na" in cpp


def test_fixnan_top_level_and_function_owned_do_not_alias():
    """Regression: a top-level ``fixnan`` must reference its OWN declared
    member, not the member owned by a function fixnan analyzed earlier.

    Bug history: ``_visit_fixnan`` fell back to a monotonic counter for any
    mapped site that was NOT function-owned. Since the analyzer assigns
    member names (``_prev_fixnan_<n>``) in source order, a function-owned
    fixnan analyzed first claims ``_prev_fixnan_1``; the subsequent
    top-level fixnan's declaration is ``_prev_fixnan_2`` but the codegen
    reference restarted the counter at 1, silently aliasing the function's
    state. The fix uses ``site.member_name`` directly for top-level sites
    and reserves the counter fallback only for genuinely unmapped sites.
    """
    src = """//@version=6
strategy("fixnan-no-alias")
f(x) =>
    fixnan(x)
a = fixnan(close)
b = f(high)
plot(a)
plot(b)
"""
    cpp = transpile(src)

    # Exactly two fixnan members, declared by the analyzer in source order:
    #   _prev_fixnan_1 -> f's body (analyzed first, function-owned)
    #   _prev_fixnan_2 -> top-level a = fixnan(close)
    import re
    declared = re.findall(r"double\s+(_prev_fixnan_\d+)\s*=", cpp)
    assert declared == ["_prev_fixnan_1", "_prev_fixnan_2"], (
        f"expected two fixnan members in source order; got {declared}"
    )

    # The top-level ``a = fixnan(close)`` reference MUST be _prev_fixnan_2,
    # NOT _prev_fixnan_1 (which belongs to f). The pre-fix bug aliased them.
    # fixnan binds its argument once, then stores the binding.
    def stores(arg):
        return re.findall(
            r"auto _fixnan_v = \(" + arg + r"\); return is_na\(_fixnan_v\) \? "
            r"_prev_fixnan_(\d+) : \(_prev_fixnan_\1 = _fixnan_v\)", cpp
        )
    top_level_refs = stores(r"current_bar_\.close")
    assert top_level_refs, "top-level fixnan(close) reference not found"
    assert top_level_refs == ["2"], (
        f"top-level fixnan(close) must reference _prev_fixnan_2 (its own "
        f"declared member); got references to {top_level_refs}. This is "
        f"the aliasing regression -- the top-level site is silently "
        f"sharing the function f's fixnan state."
    )

    # Sanity: the function-owned fixnan (inside f's body) references
    # _prev_fixnan_1, distinct from the top-level _prev_fixnan_2.
    func_refs = stores("x")
    assert func_refs == ["1"], (
        f"f's body fixnan must reference _prev_fixnan_1; got {func_refs}"
    )

    # Stronger: every referenced _prev_fixnan_N must have a declaration.
    referenced = set(re.findall(r"(_prev_fixnan_\d+)", cpp))
    declared_set = set(declared)
    assert referenced <= declared_set, (
        f"referenced fixnan members without declarations: "
        f"{referenced - declared_set}"
    )


def test_cpp_name_safety():
    src = '//@version=6\nstrategy("T")\nexp = true\n'
    cpp = _generate(src)
    assert "_exp_" in cpp


# === UDT tests ===


def test_udt_codegen():
    """UDT.new() should emit C++ designated initializer."""
    src = _ensure_v6_preamble('''type PriceLevel
    float price = 0.0
    int strength = 1

obj = PriceLevel.new(price=10.5)
x = obj.price
''')
    tokens = Lexer(src).tokenize()
    ast = Parser(tokens, source=src).parse()
    ctx = Analyzer(ast).analyze()
    cpp = CodeGen(ctx).generate()
    assert "struct pf_safe_PriceLevel" in cpp
    assert ".price = " in cpp


# === Map support tests ===


def test_ta_obv_codegen():
    src = "x = ta.obv\n"
    cpp = _generate(src)
    assert "OBV" in cpp


def test_ta_vwap_codegen():
    src = "x = ta.vwap(close)\n"
    cpp = _generate(src)
    assert "VWAP" in cpp


def test_ta_accdist_codegen():
    src = "x = ta.accdist\n"
    cpp = _generate(src)
    assert "AccDist" in cpp


def test_ta_mode_codegen():
    src = "x = ta.mode(close, 14)\n"
    cpp = _generate(src)
    assert "Mode" in cpp


def test_ta_range_codegen():
    src = "x = ta.range(close, 14)\n"
    cpp = _generate(src)
    assert "Range" in cpp


def test_ta_dev_codegen():
    src = "x = ta.dev(close, 14)\n"
    cpp = _generate(src)
    assert "Dev" in cpp


# === Map support tests ===


def test_map_codegen():
    src = _ensure_v6_preamble('''m = map.new<string, float>()
m.put("key1", 42.0)
x = m.get("key1")
''')
    tokens = Lexer(src).tokenize()
    ast = Parser(tokens, source=src).parse()
    ctx = Analyzer(ast).analyze()
    cpp = CodeGen(ctx).generate()
    assert "unordered_map" in cpp
    assert '"key1"' in cpp


# === str.* function tests ===


def test_str_contains():
    src = 'x = str.contains("hello world", "world")\n'
    cpp = _generate(src)
    assert "find" in cpp
    assert "npos" in cpp


def test_str_lower():
    src = 'x = str.lower("HELLO")\n'
    cpp = _generate(src)
    assert "_pf_case_lower" in cpp


def test_str_upper():
    src = 'x = str.upper("hello")\n'
    cpp = _generate(src)
    assert "_pf_case_upper" in cpp


def test_str_length():
    src = 'x = str.length("hello")\n'
    cpp = _generate(src)
    # The length is counted in UTF-16 units, through the unit helper.
    assert "_pf_u16_length(std::string(\"hello\"))" in cpp


def test_str_startswith():
    src = 'x = str.startswith("hello", "he")\n'
    cpp = _generate(src)
    assert "substr" in cpp


def test_str_endswith():
    src = 'x = str.endswith("hello", "lo")\n'
    cpp = _generate(src)
    assert "compare" in cpp


def test_str_pos():
    src = 'x = str.pos("hello", "ll")\n'
    cpp = _generate(src)
    assert "find" in cpp
    assert "npos" in cpp


def test_str_substring():
    src = 'x = str.substring("hello", 1, 3)\n'
    cpp = _generate(src)
    assert "substr" in cpp


def test_str_replace_all():
    src = 'x = str.replace_all("aaa", "a", "b")\n'
    cpp = _generate(src)
    assert "find" in cpp
    assert "replace" in cpp


def test_str_replace():
    src = 'x = str.replace("hello", "ll", "r")\n'
    cpp = _generate(src)
    assert "find" in cpp
    assert "replace" in cpp


def test_str_trim():
    src = 'x = str.trim("  hello  ")\n'
    cpp = _generate(src)
    assert '::_pf_u8_trim(std::string("  hello  "))' in cpp


def test_str_repeat():
    src = 'x = str.repeat("ab", 3)\n'
    cpp = _generate(src)
    assert "+=" in cpp


def test_str_tonumber():
    src = 'x = str.tonumber("42")\n'
    cpp = _generate(src)
    assert "stod" in cpp


def test_str_tostring():
    src = '//@version=6\nstrategy("T")\nx = str.tostring(42)\n'
    cpp = _generate(src)
    assert "pine_str_tostring_tv" in cpp


# === Extended array method tests ===


def _generate_raw(src: str) -> str:
    """Generate from raw PineScript (no strategy wrapper needed)."""
    src = _ensure_v6_preamble(src)
    tokens = Lexer(src).tokenize()
    ast = Parser(tokens, source=src).parse()
    ctx = Analyzer(ast).analyze()
    return CodeGen(ctx).generate()


def test_array_median():
    src = "a = array.from(3.0, 1.0, 2.0)\nx = array.median(a)\n"
    cpp = _generate_raw(src)
    assert "sort" in cpp


def test_array_stdev():
    src = "a = array.from(1.0, 2.0, 3.0)\nx = array.stdev(a)\n"
    cpp = _generate_raw(src)
    assert "std::sqrt" in cpp
    assert "_pf_sum+=_pf_value" in cpp


def test_array_variance():
    src = "a = array.from(1.0, 2.0, 3.0)\nx = array.variance(a)\n"
    cpp = _generate_raw(src)
    assert "_pf_sum+=_pf_value" in cpp


def test_array_mode():
    src = "a = array.from(1.0, 2.0, 2.0)\nx = array.mode(a)\n"
    cpp = _generate_raw(src)
    assert "unordered_map" in cpp


def test_array_binary_search():
    src = "a = array.from(1.0, 2.0, 3.0)\nx = array.binary_search(a, 2.0)\n"
    cpp = _generate_raw(src)
    # Recorded on TradingView: a match at the middle ends the search.
    assert "(_pf_low+_pf_high)/2" in cpp
    assert "return (double)_pf_pos;" in cpp


def test_array_sort_indices():
    src = "a = array.from(3.0, 1.0, 2.0)\nx = array.sort_indices(a)\n"
    cpp = _generate_raw(src)
    assert "iota" in cpp


def test_array_standardize():
    src = "a = array.from(1.0, 2.0, 3.0)\nx = array.standardize(a)\n"
    cpp = _generate_raw(src)
    assert "_pf_sum+=_pf_value" in cpp
    assert "std::sqrt" in cpp


def test_array_abs():
    src = "a = array.from(-1.0, 2.0, -3.0)\nx = array.abs(a)\n"
    cpp = _generate_raw(src)
    assert "std::abs" in cpp


def test_array_percentile_nearest_rank():
    src = "a = array.from(1.0, 2.0, 3.0)\nx = array.percentile_nearest_rank(a, 50)\n"
    cpp = _generate_raw(src)
    assert "ceil" in cpp


def test_array_percentrank():
    src = "a = array.from(1.0, 2.0, 3.0)\nx = array.percentrank(a, 1)\n"
    cpp = _generate_raw(src)
    assert "<=v" in cpp or "<= v" in cpp
    assert "(le-1)" in cpp


# === math.random + variadic math tests ===
# A draw is written as ``math::RandomStream`` of the engine's ``math.hpp`` asks
# for a seed that is fixed before the first bar: min, max, the seed (64 bits),
# 0 if there is none, and the number of the place.


def test_math_random():
    src = "x = math.random(0.0, 1.0)\n"
    cpp = _generate_raw(src)
    assert "this->_pf_random_streams[0].draw(0.0, 1.0, 0, 0u)" in cpp
    assert "rand()" not in cpp


def test_math_random_no_args():
    src = "x = math.random()\n"
    cpp = _generate_raw(src)
    assert "this->_pf_random_streams[0].draw(0.0, 1.0, 0, 0u)" in cpp
    assert "rand()" not in cpp


def test_math_avg_variadic():
    src = "x = math.avg(1.0, 2.0, 3.0, 4.0, 5.0)\n"
    cpp = _generate_raw(src)
    assert "5.0" in cpp  # dividing by 5


def test_math_avg_two_args():
    src = "x = math.avg(1.0, 2.0)\n"
    cpp = _generate_raw(src)
    assert "2.0" in cpp  # uses standard 2-arg avg formula


def test_math_max_variadic():
    src = "x = math.max(1.0, 2.0, 3.0)\n"
    cpp = _generate_raw(src)
    assert cpp.count("std::max") >= 2  # nested std::max calls


def test_math_min_variadic():
    src = "x = math.min(1.0, 2.0, 3.0)\n"
    cpp = _generate_raw(src)
    assert cpp.count("std::min") >= 2  # nested std::min calls


def test_math_min_max_propagate_na_in_clamp():
    src = "x = math.max(-1.0, math.min(1.0, na))\n"
    cpp = _generate_raw(src)
    assert "return na<double>();" in cpp
    assert "if (is_na(_v0) || is_na(_v1)) return na<double>();" in cpp
    assert "std::max((double)((-1.0)), (double)(std::min" not in cpp


# === Task 9: strategy.closedtrades API + max_drawdown/max_runup ===


def test_strategy_max_drawdown():
    src = 'strategy("test", initial_capital=10000)\nx = strategy.max_drawdown\n'
    cpp = _generate_raw(src)
    assert "max_drawdown_" in cpp


def test_strategy_max_runup():
    src = 'strategy("test", initial_capital=10000)\nx = strategy.max_runup\n'
    cpp = _generate_raw(src)
    assert "max_runup_" in cpp


def test_the_two_extremes_are_read_as_numbers():
    """nz(), math.max() and a history take a double, however the engine keeps the two."""
    cpp = _generate_raw(
        'strategy("test")\n'
        "a = nz(strategy.max_drawdown)\n"
        "b = math.max(strategy.max_runup, 1)\n"
        "c = strategy.max_drawdown[1]\n"
        "d = strategy.max_runup - strategy.max_drawdown\n")
    reads = re.findall(r'(\w*\(?)(?<!")(max_drawdown_|max_runup_)\b', cpp)  # not the names in the receipt
    assert {name for _, name in reads} == {"max_drawdown_", "max_runup_"}
    assert {before for before, _ in reads} == {"double("}, reads


@pytest.mark.parametrize("extreme", ["max_drawdown", "max_runup"])
def test_an_extreme_on_a_line_of_its_own_is_only_read(extreme):
    """C++ takes ``double(max_drawdown_);`` as a new variable of that name."""
    cpp = _generate_raw(f'strategy("test")\nstrategy.{extreme}\nx = strategy.{extreme}\n')
    alone = [line.strip() for line in cpp.splitlines()
             if f"double({extreme}_)" in line and " = " not in line]
    assert alone == [f"static_cast<void>(double({extreme}_));"]


def test_strategy_closedtrades_entry_price():
    src = 'strategy("test")\nx = strategy.closedtrades.entry_price(0)\n'
    cpp = _generate_raw(src)
    assert "closed_trade_entry_price(0)" in cpp


def test_strategy_closedtrades_exit_price():
    src = 'strategy("test")\nx = strategy.closedtrades.exit_price(0)\n'
    cpp = _generate_raw(src)
    assert "closed_trade_exit_price(0)" in cpp


def test_strategy_closedtrades_entry_time():
    src = 'strategy("test")\nx = strategy.closedtrades.entry_time(0)\n'
    cpp = _generate_raw(src)
    assert "closed_trade_entry_time(0)" in cpp


def test_strategy_closedtrades_exit_time():
    src = 'strategy("test")\nx = strategy.closedtrades.exit_time(0)\n'
    cpp = _generate_raw(src)
    assert "closed_trade_exit_time(0)" in cpp


def test_strategy_closedtrades_size():
    src = 'strategy("test")\nx = strategy.closedtrades.size(0)\n'
    cpp = _generate_raw(src)
    assert "closed_trade_size(0)" in cpp


def test_strategy_closedtrades_profit():
    src = 'strategy("test")\nx = strategy.closedtrades.profit(0)\n'
    cpp = _generate_raw(src)
    assert "closed_trade_profit(0)" in cpp


# === Task 10: Color functions, matrix stub ===


def test_color_rgb():
    src = "c = color.rgb(255, 0, 0)\n"
    cpp = _generate_raw(src)
    # color.* calls are skipped (visual only) — emit 0
    assert "0" in cpp


def test_color_new_visual_noop():
    src = "c = color.new(color.red, 50)\n"
    cpp = _generate_raw(src)
    # color.new returns 0 (color as int)
    assert "0" in cpp


def test_matrix_new_stub():
    src = "m = matrix.new<float>(2, 3, 0.0)\n"
    cpp = _generate_raw(src)
    assert "vector" in cpp


# === Task 11: Integration Verification ===


def test_new_features_integration():
    """End-to-end: parse, analyze, codegen for script using new features."""
    src = '''
//@version=6
strategy("Integration Test", initial_capital=10000)

type PriceLevel
    float price = 0.0
    int touches = 0

enum Signal
    Buy
    Sell
    None

level = PriceLevel.new(price=close)
level.touches := level.touches + 1

sig = Signal.Buy

obv_val = ta.obv
dev_val = ta.dev(close, 14)

msg = str.contains("buy signal", "buy")
x = str.upper("hello")

if sig == Signal.Buy
    strategy.entry("long", strategy.long)

dd = strategy.max_drawdown
'''
    from pineforge_codegen.lexer import Lexer
    from pineforge_codegen.parser import Parser
    from pineforge_codegen.analyzer import Analyzer
    from pineforge_codegen.codegen import CodeGen
    tokens = Lexer(src).tokenize()
    ast = Parser(tokens, source=src).parse()
    ctx = Analyzer(ast).analyze()
    cpp = CodeGen(ctx).generate()

    # Verify key features are present
    assert "struct pf_safe_PriceLevel" in cpp
    assert "Signal_Buy" in cpp or "Signal" in cpp
    assert "OBV" in cpp
    assert "Dev" in cpp
    assert "_pf_case_lower" in cpp or "_pf_case_upper" in cpp
    assert "max_drawdown_" in cpp
    assert "strategy_entry" in cpp or "entry" in cpp.lower()


def test_input_enum_emits_int_and_named_enum_constant():
    """input.enum defval uses declared enum members; C++ uses same const int names."""
    src = """
enum Dir
    Up
    Down
choice = input.enum(Dir.Up, "Direction")
"""
    cpp = _generate(src)
    assert "const int Dir_Up" in cpp
    assert "int " in cpp and "Dir_Up" in cpp


def test_enum_field_strings_and_str_tostring():
    """Official manual pattern: enum tz ... = \"IANA\"; str.tostring(selectedTimezone)."""
    src = """
enum tz
    utc = "UTC"
    exch = ""
    ny = "America/New_York"
selectedTimezone = input.enum(tz.utc, "Session Timezone")
s = str.tostring(selectedTimezone)
"""
    cpp = _generate(src)
    assert "tz_str_values" in cpp
    assert "America/New_York" in cpp
    assert "pine_enum_str_at" in cpp


# === Task 2: Input Runtime Injection ===


def test_input_int_uses_runtime():
    cpp = _generate("""
//@version=6
strategy("Test")
length = input.int(14, "Length")
""")
    assert 'get_input_int("Length", 14)' in cpp


def test_input_float_uses_runtime():
    cpp = _generate("""
//@version=6
strategy("Test")
mult = input.float(2.0, "Multiplier")
""")
    assert 'get_input_double("Multiplier", 2.0)' in cpp


def test_input_bool_uses_runtime():
    cpp = _generate("""
//@version=6
strategy("Test")
use_filter = input.bool(true, "Use Filter")
""")
    assert 'get_input_bool("Use Filter", true)' in cpp


def test_input_string_uses_runtime():
    cpp = _generate("""
//@version=6
strategy("Test")
mode = input.string("fast", "Mode")
""")
    assert 'get_input_string("Mode"' in cpp


def test_input_source_uses_runtime():
    cpp = _generate("""
//@version=6
strategy("Test")
src = input.source(close, "Source")
""")
    # input.source resolves to the engine's runtime-overridable native
    # source series, bound to the close defval; value read is [0].
    assert 'get_input_source("Source", _src_close_)' in cpp


def test_input_color_uses_runtime():
    cpp = _generate("""
//@version=6
strategy("Test")
c = input.color(0, "Color")
""")
    # Color routes through get_input_int64 (packed ARGB overflows int32);
    # the numeric-literal defval 0 lowers verbatim.
    assert 'get_input_int64("Color", 0)' in cpp


def test_input_bare_uses_runtime():
    cpp = _generate("""
//@version=6
strategy("Test")
val = input(14, "Value")
""")
    # An int default makes an int input (tests/test_codegen_input_getters.py).
    assert 'get_input_int("Value", 14)' in cpp


def test_input_title_kwarg():
    cpp = _generate("""
//@version=6
strategy("Test")
length = input.int(defval=14, title="Length")
""")
    assert 'get_input_int("Length", 14)' in cpp


def test_input_no_title_falls_back_to_var_name():
    cpp = _generate("""
//@version=6
strategy("Test")
length = input.int(14)
""")
    assert 'get_input_int("length", 14)' in cpp


def test_input_enum_uses_runtime():
    src = """
enum Dir
    Up
    Down
choice = input.enum(Dir.Up, "Direction")
"""
    cpp = _generate(src)
    assert 'get_input_int("Direction"' in cpp
    assert "const int Dir_Up" in cpp


def test_syminfo_mintick():
    cpp = _generate("""
//@version=6
strategy("Test")
x = syminfo.mintick
""")
    assert "syminfo_.mintick" in cpp


def test_syminfo_ticker():
    cpp = _generate("""
//@version=6
strategy("Test")
x = syminfo.ticker
""")
    assert "syminfo_.ticker" in cpp


def test_syminfo_pointvalue():
    cpp = _generate("""
//@version=6
strategy("Test")
x = syminfo.pointvalue
""")
    assert "syminfo_.pointvalue" in cpp


def test_str_format_uses_runtime():
    cpp = _generate("""
//@version=6
strategy("T")
x = str.format("{0} is {1}", "hello", "world")
""")
    assert "pine_str_format" in cpp


def test_str_match_uses_runtime():
    cpp = _generate("""
//@version=6
strategy("T")
x = str.match("hello123", "\\\\d+")
""")
    assert "pine_str_match" in cpp


def test_str_split_uses_runtime():
    cpp = _generate("""
//@version=6
strategy("T")
x = str.split("a,b,c", ",")
""")
    assert "pine_str_split" in cpp


def test_str_format_time_uses_runtime():
    cpp = _generate("""
//@version=6
strategy("T")
x = str.format_time(time, "yyyy-MM-dd")
""")
    assert "pine_str_format_time" in cpp


def test_str_tostring_with_format():
    cpp = _generate("""
//@version=6
strategy("T")
x = str.tostring(close, format.mintick)
""")
    assert "pine_str_tostring" in cpp


def test_math_random_seed_emits_runtime_prng_helper():
    cpp = _generate('//@version=6\nstrategy("T")\nx = math.random(0.0, 1.0, 42)')
    # The arguments of ``math::RandomStream::draw`` in the engine's ``math.hpp``.
    assert "this->_pf_random_streams[0].draw(0.0, 1.0, (int64_t)(42), 0u)" in cpp


# === Task 6: color.* Constants + log.* + runtime.error() ===


def test_color_red_constant():
    cpp = _generate('//@version=6\nstrategy("T")\nx = color.red')
    assert "pine_color::red" in cpp


def test_color_new():
    cpp = _generate('//@version=6\nstrategy("T")\nx = color.new(color.red, 50)')
    assert "pine_color::new_color" in cpp


def test_log_info():
    cpp = _generate('//@version=6\nstrategy("T")\nlog.info("hello")')
    assert "pine_log_info" in cpp


def test_runtime_error():
    cpp = _generate('//@version=6\nstrategy("T")\nruntime.error("fail")')
    assert "pine_runtime_error" in cpp


# === Task 7: strategy.risk.* + Trade Comments + Direction ===


def test_strategy_risk_max_drawdown():
    # TradingView needs the type: 'No value assigned to the "type" parameter in
    # strategy.risk.max_drawdown()'.
    cpp = _generate('//@version=6\nstrategy("T")\nstrategy.risk.max_drawdown(1000, strategy.cash)')
    assert "set_pine_risk_max_drawdown((double)(1000), false);" in cpp


# === Task 8: request.security codegen ===


def test_request_security_simple_field():
    cpp = _generate("""
//@version=6
strategy("T")
daily_close = request.security(syminfo.tickerid, "D", close)
""")
    assert 'register_security' in cpp
    assert '_req_sec_0' in cpp
    assert 'evaluate_security' in cpp or '_eval_security_0' in cpp


def test_request_security_ta_history_offset_uses_htf_gating():
    """``request.security(..., ta.ema(close,55)[1], lookahead=barmerge.lookahead_on)``

    The inner TA call runs in the HTF (security) context and commits one value
    per COMPLETED HTF bar. The history offset must read a per-site Series that
    advances on ``is_complete`` (HTF-bar boundary), reusing the already-emitted
    security TA result (``_secval_*`` from the ``_sec0__ta_ema_*`` member). The
    pre-fix bug fell through to the generic chart-context path, emitting a
    ``_hist_call`` buffer gated on ``is_first_tick_`` against the CHART member
    ``_ta_ema_*`` (with ``_precalc``), so without a magnifier it advanced every
    chart bar and produced the chart-tf EMA instead of the confirmed HTF EMA."""
    cpp = _generate("""
//@version=6
strategy("T")
htfBasis = request.security(syminfo.tickerid, "240", ta.ema(close, 55)[1], lookahead=barmerge.lookahead_on)
plot(htfBasis)
""")
    # Isolate the security evaluator body.
    start = cpp.index("void _eval_security_0(")
    end = cpp.index("void evaluate_security(", start)
    eval_body = cpp[start:end]

    # HTF gating: history Series declared, read at offset 0 ([1] -> hist[0]),
    # pushed gated on is_complete using the security-context committed value.
    assert "Series<double> _sec0__ta_ema_1_hist" in cpp
    assert "_secval_0 = security_series_slot_is_new(0) ? _sec0__ta_ema_1.compute(" in eval_body
    assert "_req_sec_0 = _sec0__ta_ema_1_hist[0];" in eval_body
    assert "if (is_complete) {" in eval_body
    assert "_sec0__ta_ema_1_hist.push(_secval_0);" in eval_body

    # The buggy chart-context history path must NOT appear in the evaluator:
    # no _hist_call buffer, no is_first_tick_ gating, no _precalc chart-context
    # lowering of the chart member _ta_ema_1 (only _sec0__ta_ema_1 is used here).
    assert "_hist_call" not in eval_body
    assert "is_first_tick_" not in eval_body
    assert "_precalc__ta_ema_1" not in eval_body
    assert "is_first_tick_ ? _ta_ema_1" not in eval_body


def test_request_security_helper_history_offset_uses_htf_context():
    cpp = _generate("""
//@version=6
strategy("T")
clamp(float x) =>
    math.max(-1.0, math.min(1.0, x))
score() =>
    raw = timeframe.isweekly ? clamp(close - open) : na
    raw
htfScore = request.security(syminfo.tickerid, "W", score()[1], lookahead=barmerge.lookahead_off)
plot(htfScore)
""")
    start = cpp.index("void _eval_security_0(")
    end = cpp.index("void evaluate_security(", start)
    eval_body = cpp[start:end]

    assert "Series<double> _sec0_expr_hist_0" in cpp
    assert "tf_is_weekly(\"W\")" in eval_body
    assert "bar.close - bar.open" in eval_body
    assert "_req_sec_0 = ([&]() -> double" in eval_body
    assert "_sec0_expr_hist_0[_hidx - 1]" in eval_body
    # The slot is committed once per completed requested bar, where the
    # evaluator closes, whatever number of times the read ran on the bar
    # (the value rows: tests/test_e2e_requested_loop_history.py).
    assert "if (_sec0_expr_hist_0_set) _sec0_expr_hist_0.push(_sec0_expr_hist_0_next);" in eval_body
    assert "_hist_call" not in eval_body
    assert "is_first_tick_" not in eval_body
    assert "current_bar_" not in eval_body


def test_request_security_math_min_max_propagate_na():
    cpp = _generate("""
//@version=6
strategy("T")
clamp(float x) =>
    math.max(-1.0, math.min(1.0, x))
score() =>
    v = timeframe.isweekly ? na : close
    clamp(v)
w = request.security(syminfo.tickerid, "W", score(), lookahead=barmerge.lookahead_off)
plot(w)
""")
    start = cpp.index("void _eval_security_0(")
    end = cpp.index("void evaluate_security(", start)
    eval_body = cpp[start:end]

    assert 'tf_is_weekly("W")' in eval_body
    assert "return na<double>();" in eval_body
    assert "if (is_na(_v0) || is_na(_v1)) return na<double>();" in eval_body
    assert "std::max((double)((-1.0)), (double)(std::min" not in eval_body


def test_request_financial_still_na():
    cpp = _generate("""
//@version=6
strategy("T")
x = request.financial("AAPL", "TOTAL_REVENUE", "FQ")
""")
    assert "na<double>()" in cpp


# === Task 9: matrix<T> codegen ===


def test_matrix_new_codegen():
    cpp = _generate("""
//@version=6
strategy("T")
m = matrix.new<float>(3, 3, 0.0)
""")
    assert "PineMatrix::new_" in cpp
    # Global non-var matrix must be a PineMatrix member, not double/scalar.
    assert "    PineMatrix m" in cpp or "    PineMatrix m;" in cpp


def test_matrix_includes():
    cpp = _generate("""
//@version=6
strategy("T")
var m = matrix.new<float>(2, 2, 0.0)
""")
    assert 'pineforge/matrix.hpp' in cpp


def test_matrix_header_absent_when_no_matrix_api():
    cpp = _generate('//@version=6\nstrategy("T")\n')
    assert 'pineforge/matrix.hpp' not in cpp


def test_matrix_include_not_gated_by_eigen_has_include():
    """Generated TUs must see PineMatrix whenever matrix types are emitted; __has_include
    around matrix.hpp can evaluate false and break compilation with undeclared PineMatrix."""
    cpp = _generate("""
//@version=6
strategy("T")
var m = matrix.new<float>(2, 2, 0.0)
""")
    assert '#include <pineforge/matrix.hpp>' in cpp
    assert "#if __has_include(<Eigen/Dense>)" not in cpp


def test_matrix_functional_remove_col_returns_the_column():
    cpp = _generate("""
//@version=6
strategy("T")
var m = matrix.new<float>(2, 2, 0.0)
x = matrix.remove_col(m, 0)
""")
    # Pine v6 reference: matrix.remove_col(), like matrix.remove_row(),
    # returns an array of the elements it removes.
    assert "std::vector<double> x;" in cpp
    assert cpp.index(".col(") < cpp.index(".remove_col(")


def test_matrix_functional_add_row_supports_kwargs():
    cpp = _generate("""
//@version=6
strategy("T")
var m = matrix.new<float>(2, 2, 0.0)
var a = array.from(1.0, 2.0)
matrix.add_row(m, array_id=a)
""")
    assert "m.add_row((int)(m.rows()), a)" in cpp


# === Task 10: map.keys, magnifier, UDT drawing omission ===


def test_map_keys_returns_actual_keys():
    cpp = _generate("""
//@version=6
strategy("T")
var m = map.new<string, float>()
map.put(m, "a", 1.0)
k = map.keys(m)
""")
    assert ".keys()" in cpp


def test_magnifier_series_guard():
    cpp = _generate("""
//@version=6
strategy("T")
x = ta.sma(close, 14)
""")
    assert "history_advances_new_bar()" in cpp
    assert ".recompute(" in cpp


def test_udt_omits_drawing_fields():
    cpp = _generate("""
//@version=6
strategy("T")
type MyType
    float value = 0.0
    label lbl = na
    int count = 0
""")
    assert "value" in cpp
    assert "count" in cpp


@pytest.mark.parametrize("name", ["isInSession", "inWindow"])
def test_isInSession_default_resolves_to_script_tf(name):
    cpp = _generate(
        f'{name}(sess, res = timeframe.period) => not na(time(res, sess))\n'
        f'active = {name}("0900-1700")\n'
        f'hourly = {name}("0900-1700", res = "60")\n'
    )
    assert f"{name}(std::string sess, std::string res)" in cpp
    # expectation corrected: script_tf_ -> its text in version 6, because TradingView,
    # recorded, gives a single day, week or month its number.
    assert f'{name}(std::string("0900-1700"), ::_pf_period_text(script_tf_))' in cpp
    assert f'{name}(std::string("0900-1700"), std::string("60"))' in cpp


@pytest.mark.parametrize("name", ["isInSession", "inWindow"])
def test_incomplete_call_is_refused_and_gets_no_timeframe(name):
    # expectation corrected: a call with the written argument alone, which no C++ compiler
    # takes -> refused, because a call of a script's own function is held to its parameters
    # now (tests/test_own_call_arguments.py). Without a declared default, neither spelling
    # supplies a timeframe.
    with pytest.raises(CompileError) as refused:
        _generate(f'{name}(sess, res) => true\nx = {name}("0900-1700")\n')
    diagnostic, = refused.value.diagnostics
    assert (diagnostic.code, diagnostic.message) == (
        "PF-E2025", f"{name}: missing required argument 'res'")


def test_isInSession_uses_declared_numeric_parameters_and_conversions():
    cpp = _generate(
        "scale(int units, float rate) => units * rate\n"
        "isInSession(int units, float rate) => units * rate\n"
        "ordinary = scale(math.floor(close), 1.5)\n"
        "renamed = isInSession(math.floor(close), 1.5)\n"
    )
    assert "isInSession(int64_t units, double rate)" in cpp
    ordinary, = (line for line in cpp.splitlines() if "ordinary = scale(" in line)
    assert "na<int64_t>()" in ordinary
    assert ordinary.replace("ordinary = scale(", "renamed = isInSession(") in cpp


def test_requested_pivot_levels_and_number_follow_their_declarations():
    cpp = _generate(
        'levels = ta.pivot_point_levels("Classic", true)\n'
        'localPivots = close + 1.0\n'
        '[remoteLevels, remotePrice] = request.security('
        'syminfo.tickerid, "60", [levels, localPivots])\n'
        'plot(array.size(remoteLevels) + remotePrice)\n'
    )
    assert "std::vector<double> levels;" in cpp
    assert "double localPivots =" in cpp
    assert "std::vector<double> _req_sec_0_0{};" in cpp
    assert "double _req_sec_0_1 = na<double>();" in cpp
    assert "std::vector<double> remoteLevels;" in cpp
    assert "double remotePrice =" in cpp


def test_barstate_tick_members_use_runtime_state():
    cpp = _generate("""
if barstate.isnew and barstate.isconfirmed
    strategy.entry("L", strategy.long)
""")
    assert "is_first_tick()" in cpp
    assert "is_last_tick_" in cpp


@pytest.mark.parametrize(
    "var_name",
    ["barstate.islast", "barstate.islastconfirmedhistory"],
)
def test_chart_scope_final_bar_members_use_runtime_state(var_name: str):
    cpp = _generate(f"""
if {var_name}
    strategy.close("L")
""")
    assert "barstate_islast_" in cpp
    assert "if (false)" not in cpp


@pytest.mark.parametrize(
    "var_name",
    ["barstate.islast", "barstate.islastconfirmedhistory"],
)
def test_security_history_index_final_bar_members_use_runtime_state(
    var_name: str,
):
    cpp = _generate(f"""
secured = request.security(
    syminfo.tickerid,
    "60",
    close[{var_name} ? 1 : 0])
plot(secured)
""")
    assert "barstate_islast_" in cpp
    assert "_sec0_hist_close" in cpp
    assert "_req_sec_0 = bar.close;" not in cpp


def test_last_bar_index_uses_runtime_final_index_accessor():
    cpp = _generate("""
is_last = bar_index == last_bar_index
if is_last
    strategy.close_all()
""")
    assert "pine_last_bar_index()" in cpp



# === Regression: nested stateful helper reached through multiple call paths ===
# A single inner helper (`leg`, carrying ta.highest/lowest + a `var` member) is
# reached through clones of more than one outer helper with DIFFERENT length
# args. The flat `{G}_cs{idx}` clone namespace used to conflate the callee's own
# call sites with the enclosing functions' call sites, collapsing every clone
# onto ONE shared (last-written) TA member and leaving the rest DECLARED-but-
# never-COMPUTED ("dead"). This pins the context-sensitive (call-path) cloning
# that gives each path its own member. (Was: all clones shared one member.)

def _ta_decls_and_computed(cpp: str):
    # ta.highest and ta.lowest are declared with their checked fixed-length
    # types.
    decls = _re.findall(
        r'(?:ta::(?:Change|Sma|Ema)|pineforge::source::PineFixed(?:Highest|Lowest))'
        r' (_ta_\w+);', cpp)
    computed = set(_re.findall(r'(_ta_\w+)\.(?:compute|recompute)\(', cpp))
    return decls, computed


def test_nested_ta_only_helper_clones_full_call_path_state():
    """A TA-only callee inherits every stateful outer call path.

    ``inner`` deliberately owns no ``var``/series state: its only state is the
    rolling ``math.sum`` member.  The two outer calls consume different source
    streams, so sharing one sum would advance the same window twice per bar and
    make the runtime results order-dependent.
    """
    cpp = _generate(
        """
//@version=6
strategy("nested TA-only call paths")
inner(float src) =>
    math.sum(src, 2)
outer(float src) =>
    inner(src)
close_sum = outer(close)
open_sum = outer(open)
plot(close_sum)
plot(open_sum)
"""
    )

    sums = _re.findall(r"PineFixedMathSum\s+(_ta_sum_\w+);", cpp)
    assert len(sums) == 2, f"expected two independent Sum members, got {sums}"

    outer_bodies = dict(_re.findall(
        r"double\s+(outer_cs[01])\(double src\)\s*\{(.*?)\n    \}", cpp, _re.S
    ))
    assert "inner_cs0(src)" in outer_bodies.get("outer_cs0", ""), outer_bodies
    assert "inner_cs1(src)" in outer_bodies.get("outer_cs1", ""), outer_bodies

    inner_bodies = dict(_re.findall(
        r"double\s+(inner_cs[01])\(double src\)\s*\{(.*?)\n    \}", cpp, _re.S
    ))
    used_by_inner = {}
    for name in ("inner_cs0", "inner_cs1"):
        hits = _re.findall(r"(_ta_sum_\w+)\.(?:compute|recompute)\(src\)",
                           inner_bodies.get(name, ""))
        assert hits, f"{name} does not compute its own Sum member: {inner_bodies}"
        used_by_inner[name] = set(hits)
    assert used_by_inner["inner_cs0"].isdisjoint(used_by_inner["inner_cs1"]), (
        f"nested call paths share rolling state: {used_by_inner}"
    )

    computed = set(_re.findall(r"(_ta_sum_\w+)\.(?:compute|recompute)\(", cpp))
    assert set(sums) == computed, (
        f"declared/computed Sum mismatch (unused clone or dangling use): "
        f"declared={set(sums)}, computed={computed}"
    )

    # Distinct top-level sources must dispatch through distinct outer variants;
    # together with the disjoint members above, this pins runtime independence.
    assert "close_sum = outer_cs0(current_bar_.close);" in cpp
    assert "open_sum = outer_cs1(current_bar_.open);" in cpp


def test_nested_fixnan_only_helper_clones_full_call_path_state():
    """The same inherited isolation applies when fixnan is the only state."""
    cpp = _generate(
        """
//@version=6
strategy("nested fixnan-only call paths")
inner(float src) =>
    fixnan(src)
outer(float src) =>
    inner(src)
close_held = outer(close)
open_held = outer(open)
plot(close_held)
plot(open_held)
"""
    )

    members = _re.findall(r"double\s+(_prev_fixnan_\w+)\s*=\s*na<double>", cpp)
    assert len(members) == 2, f"expected two fixnan members, got {members}"

    outer_bodies = dict(_re.findall(
        r"double\s+(outer_cs[01])\(double src\)\s*\{(.*?)\n    \}", cpp, _re.S
    ))
    assert "inner_cs0(src)" in outer_bodies.get("outer_cs0", ""), outer_bodies
    assert "inner_cs1(src)" in outer_bodies.get("outer_cs1", ""), outer_bodies

    inner_bodies = dict(_re.findall(
        r"double\s+(inner_cs[01])\(double src\)\s*\{(.*?)\n    \}", cpp, _re.S
    ))
    used = {}
    for name in ("inner_cs0", "inner_cs1"):
        hits = set(_re.findall(
            r"auto _fixnan_v = \(src\); return is_na\(_fixnan_v\) \? "
            r"(_prev_fixnan_\w+) : \(\1 = _fixnan_v\)",
            inner_bodies.get(name, "")))
        assert hits, f"{name} does not update its own fixnan member: {inner_bodies}"
        used[name] = hits
    assert used["inner_cs0"].isdisjoint(used["inner_cs1"]), (
        f"nested call paths share fixnan state: {used}"
    )
    assert set(members) == used["inner_cs0"] | used["inner_cs1"], (
        f"declared-but-unused fixnan clone: declared={members}, used={used}"
    )
    assert "close_held = outer_cs0(current_bar_.close);" in cpp
    assert "open_held = outer_cs1(current_bar_.open);" in cpp


def test_nested_helper_multi_path_distinct_ta_members():
    # `leg` reached via f_get (called twice: 10, 20) AND g_get (called once: 30).
    cpp = _generate(
        """
//@version=6
strategy("nested multipath")
leg(int size) =>
    var int l = 0
    h = ta.highest(size)
    lo = ta.lowest(size)
    l := h > lo ? 1 : -1
    l
f_get(int len) =>
    leg(len)
g_get(int len) =>
    leg(len)
a = f_get(10)
b = f_get(20)
c = g_get(30)
plot(a + b + c)
"""
    )
    decls, computed = _ta_decls_and_computed(cpp)
    highest = [d for d in decls if d.startswith("_ta_highest_")]
    lowest = [d for d in decls if d.startswith("_ta_lowest_")]
    # Three distinct rolling windows are needed (lengths 10/20/30).
    assert len(highest) >= 3, f"expected >=3 highest members, got {highest}"
    assert len(lowest) >= 3, f"expected >=3 lowest members, got {lowest}"
    # No DEAD members: every declared TA member must be computed at least once.
    dead = [d for d in decls if d not in computed]
    assert not dead, f"declared-but-never-computed TA members: {dead}"
    # Each emitted `leg` clone must reference a DISTINCT highest member (no two
    # clones share one rolling window).
    bodies = _re.findall(r'int (leg(?:_cs\d+|__ni\d+))\(int size\) \{(.*?)\n    \}', cpp, _re.S)
    used = []
    for _fn, body in bodies:
        hits = _re.findall(r'(_ta_highest_\w+)\.(?:compute|recompute)\(', body)
        used.extend(set(hits))
    assert len(used) == len(set(used)), (
        f"two leg clones share a highest member (state collision): {used}"
    )
    # And at least 3 leg clones bound to the 3 distinct windows.
    assert len(set(used)) >= 3, f"expected >=3 distinct leg windows, got {set(used)}"


def test_nested_helper_multi_path_distinct_var_state():
    # Same shape; assert the `var int l` is NOT shared across the distinct paths
    # (each leg clone gets its own scalar state member).
    cpp = _generate(
        """
//@version=6
strategy("nested multipath var")
leg(int size) =>
    var int l = 0
    h = ta.highest(size)
    lo = ta.lowest(size)
    l := h > lo ? 1 : -1
    l
f_get(int len) =>
    leg(len)
g_get(int len) =>
    leg(len)
a = f_get(10)
b = f_get(20)
c = g_get(30)
plot(a + b + c)
"""
    )
    bodies = _re.findall(r'int (leg(?:_cs\d+|__ni\d+))\(int size\) \{(.*?)\n    \}', cpp, _re.S)
    var_used = []
    for _fn, body in bodies:
        # the returned var member: `return l...;`
        m = _re.search(r'return (l(?:_cs\d+|__ni\d+)?);', body)
        if m:
            var_used.append(m.group(1))
    assert len(var_used) >= 3, f"expected >=3 leg clones, got {var_used}"
    assert len(var_used) == len(set(var_used)), (
        f"two leg clones share the `var int l` state member: {var_used}"
    )


# === Regression: block-scoped var name collision (BUG 1) ===
# egoigor1976-1-trendline-strategy declared `var bool valid` inside two sibling
# top-level `if` blocks; both deduped to ONE C++ member and cross-contaminated.
# Block-scoped vars colliding by raw name across sibling scopes must now mint a
# distinct member each. (44%->100% price-exact once disambiguated.)


def test_block_scoped_var_collision_emits_distinct_members():
    cpp = _generate("""
//@version=6
strategy("T")
if close > open
    var int counter = 0
    counter := counter + 1
if close < open
    var int counter = 0
    counter := counter + 1
""")
    # Two sibling-block `var int counter`s -> two distinct C++ members.
    assert "int counter;" in cpp
    assert "int counter__blk1;" in cpp, (
        "second sibling-block `var int counter` must get a scope-unique member; "
        "without disambiguation both blocks share one member and cross-contaminate"
    )
    # Both members get their own ctor init.
    assert "counter(0)" in cpp and "counter__blk1(0)" in cpp
    # The first (upper) block keeps the raw name; the second (lower) is remapped.
    # ea9ad9d proves presence from each declaration and its self-updates.
    for member in ("counter", "counter__blk1"):
        assert f"{member} = ({member} + 1);" in cpp


def test_block_scoped_var_no_collision_keeps_raw_name():
    # A single block-scoped var (no sibling collision) must NOT be renamed.
    cpp = _generate("""
//@version=6
strategy("T")
if close > open
    var int counter = 0
    counter := counter + 1
""")
    assert "int counter;" in cpp
    assert "__blk" not in cpp, "no-op expected when there is no sibling-scope collision"


# === Regression: collection lvalue aliasing value-copied (BUG 2) ===
# jevondijefferson-big-breakout-strategy bound a local to an existing member
# array via a ternary then mutated it (`orderBlocks.unshift(...)`); the
# value-copy meant the member array never grew. A mutated local aliasing an
# existing collection lvalue must emit a non-rebinding C++ reference.
# (36%->77% once aliased.)


def test_collection_lvalue_alias_emits_reference_when_mutated():
    cpp = _generate("""
//@version=6
strategy("T")
var array<float> a = array.new<float>()
var array<float> b = array.new<float>()
pick(bool which) =>
    array<float> sel = which ? a : b
    sel.push(close)
    array.size(sel)
n = pick(close > open)
""")
    # The mutated local aliases the selected member -> reference, not a copy.
    assert "std::vector<double>& sel = " in cpp, (
        "a local collection aliasing a member array and then mutated must emit "
        "a `&` reference; a value-copy never mutates the member"
    )
    # Sanity: the (buggy) value-copy form must be gone.
    assert "std::vector<double> sel = " not in cpp


def test_collection_lvalue_alias_readonly_stays_value_copy():
    # A read-only local bound to a member array is NOT aliased (no mutation),
    # so the conservative value-copy is preserved (no-op guarantee).
    cpp = _generate("""
//@version=6
strategy("T")
var array<float> a = array.new<float>()
var array<float> b = array.new<float>()
peek(bool which) =>
    array<float> sel = which ? a : b
    array.size(sel)
n = peek(close > open)
""")
    assert "std::vector<double>& sel = " not in cpp
    assert "std::vector<double> sel = " in cpp


# ===========================================================================
# Recovered-strategy regression tests (transpile-error -> supported).
#
# Each pins a distinct codegen fix that recovered a previously-rejected
# scraped strategy. They run the FULL pipeline (support_checker + analyzer +
# codegen) via ``transpile`` and assert the load-bearing emitted construct.
# ===========================================================================


def test_drawing_handle_return_via_bare_local_identifier():
    """lukeborgerding setTradeLine: a UDF that returns a bare ``line`` local
    must emit a ``Line`` (handle) return type, not the ``double`` default —
    otherwise clang rejects ``no viable conversion from Line to double``."""
    cpp = transpile('''//@version=6
strategy("T")
setTradeLine(lineId, price) =>
    line result = lineId
    if na(result)
        result := line.new(time, price, time_close, price)
    else
        line.set_xy2(result, time_close, price)
    result
var line ln = na
ln := setTradeLine(ln, close)
''')
    assert "Line setTradeLine(" in cpp
    assert "double setTradeLine(" not in cpp


def test_drawing_handle_return_via_if_terminal_branch():
    """parallax makeEventLabel: a UDF whose terminal statement is an ``if``
    whose branch yields ``label.new(...)`` must emit a ``Label`` return type
    (resolved through the if-terminal), and the default-init must brace-init the
    handle (``Label _func_ret = Label{};``), never ``0.0``."""
    cpp = transpile('''//@version=6
strategy("T")
showLbl = input.bool(true)
makeEventLabel(bool trig, float lvl, string txt) =>
    if trig and showLbl
        label.new(bar_index, lvl, txt, style = label.style_label_up)
makeEventLabel(close > open, low, "Up")
''')
    assert "Label makeEventLabel(" in cpp
    assert "Label _func_ret = 0.0" not in cpp


def test_time_close_variable_emits_faithful_accessor():
    """lukeborgerding: the bare ``time_close`` variable is no longer rejected as
    a divergent mis-alias; it lowers to the engine ``time_close()`` accessor
    (true bar-close timestamp)."""
    cpp = transpile('''//@version=6
strategy("T")
x = time_close
plot(x > time ? 1 : 0)
''')
    assert "time_close()" in cpp


def test_security_ta_ctor_ignores_cosmetic_input_group_kwarg():
    """parallax: a constant ``var string`` used ONLY as an ``input.*`` cosmetic
    ``group=`` kwarg must not be classified as a rebound mutable global, so the
    ``ta.ema(close, len)[1]`` request.security TA-constructor reject does not
    fire. The strategy must transpile and emit a request.security read."""
    cpp = transpile('''//@version=6
strategy("T")
var string GRP = "Mapping"
htfLen = input.int(34, "HTF EMA Length", minval = 2, group = GRP)
htf = input.timeframe("240", "HTF", group = GRP)
useBias = input.bool(true, group = GRP)
htfEma = useBias ? request.security(syminfo.tickerid, htf, ta.ema(close, htfLen)[1], lookahead = barmerge.lookahead_on) : ta.ema(close, htfLen)
if close > htfEma
    strategy.entry("L", strategy.long)
''')
    assert "_req_sec" in cpp


def test_generic_collection_param_in_multiline_func_parses():
    """concordance percentileFromSorted: a multi-line UDF whose FIRST parameter
    uses the generic ``array<float>`` syntax must parse (and its body locals
    resolve) — previously the generic ``<...>`` type was mis-consumed as the
    param name and the whole function silently leaked to top-level scope,
    surfacing as ``Undefined variable: 'result'``."""
    cpp = transpile('''//@version=6
strategy("T")
percentileFromSorted(array<float> sortedValues, float pct) =>
    float result = na
    int n = array.size(sortedValues)
    if n > 0
        if pct > 50.0
            result := array.get(sortedValues, 0)
        else
            result := array.get(sortedValues, 1)
    result
var array<float> xs = array.from(1.0, 2.0)
plot(percentileFromSorted(xs, 50.0))
''')
    # Parsed as a real function (not leaked to top-level): the param emits and
    # the body's reassigned local is in scope (no Undefined-variable abort).
    assert "percentileFromSorted(" in cpp
    assert "Undefined" not in cpp


def test_table_param_visual_method_accepts_align_const_and_drops_call():
    """concordance dashCell/dashDivider: ``text.align_*`` passed to a method on
    a ``table``-typed PARAMETER (``panel.cell(...)``) must be accepted (visual
    constant), and codegen must DROP the table method call (table has no C++
    representation) instead of emitting a broken ``double``-receiver member
    access."""
    cpp = transpile('''//@version=6
strategy("T")
dashCell(table panel, int row, string txt) =>
    panel.cell(0, row, txt, text_halign = text.align_left)
    panel.merge_cells(0, row, 1, row)
var table dash = table.new(position.top_right, 2, 2)
if barstate.islast
    dashCell(dash, 0, "x")
''')
    # text.align_left accepted (no reject) AND the table method calls dropped.
    assert "dashCell(" in cpp
    assert ".cell(" not in cpp
    assert "merge_cells" not in cpp
