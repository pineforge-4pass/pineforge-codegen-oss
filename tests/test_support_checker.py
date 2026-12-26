"""Tests for compiler.transpiler.support_checker.

Each test exercises one rule bucket. Helpers parse the source with the real
lexer/parser so the tests double as parser smoke tests for the constructs.
"""

from __future__ import annotations

import pytest

from pineforge_codegen import transpile_full
from pineforge_codegen.lexer import Lexer
from pineforge_codegen.parser import Parser
from pineforge_codegen.errors import CompileError, Level
from pineforge_codegen.support_checker import (
    SupportChecker,
    DIVERGENT_VARS,
    SECURITY_ALLOWED_PARAMS,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

PRELUDE = '//@version=6\nstrategy("T")\n'


def _check(src: str):
    tokens = Lexer(src).tokenize()
    ast = Parser(tokens, source=src).parse()
    return SupportChecker(ast, filename="<test>").check()


def _errors(src: str):
    return [d for d in _check(src) if d.level == Level.ERROR]


def _warnings(src: str):
    return [d for d in _check(src) if d.level == Level.WARNING]


def _expect_error(src: str, needle: str) -> None:
    errs = _errors(src)
    assert errs, f"expected error containing {needle!r}, got nothing"
    assert any(needle in d.message or (d.hint and needle in d.hint) for d in errs), \
        f"no error matching {needle!r} in: {[d.message for d in errs]}"


# ---------------------------------------------------------------------------
# Declarations
# ---------------------------------------------------------------------------

def test_strategy_decl_passes():
    assert _errors(PRELUDE + "x = close\n") == []


def test_indicator_decl_rejected():
    src = '//@version=6\nindicator("T")\nx = close\n'
    _expect_error(src, "indicator() declarations are not supported")


# ---------------------------------------------------------------------------
# Divergent built-in variables — WARN
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("var_name", sorted(DIVERGENT_VARS))
def test_divergent_variables_warn(var_name: str):
    src = PRELUDE + f"x = {var_name}\n"
    assert _errors(src) == [], f"{var_name} should warn, not error"
    warns = _warnings(src)
    assert any("diverges" in d.message for d in warns), \
        f"expected divergence warning for {var_name}, got {[d.message for d in warns]}"


def test_last_bar_index_warns_about_fed_window_chart_history():
    src = PRELUDE + "x = last_bar_index\n"
    assert _errors(src) == []
    warns = [d for d in _warnings(src) if "last_bar_index" in d.message]
    assert len(warns) == 1
    detail = f"{warns[0].message} {warns[0].hint or ''}".lower()
    assert "final index" in detail
    assert "fed data window" in detail
    assert "chart history" in detail
    assert "current bar index" not in detail


def test_time_close_variable_accepted():
    """The bare ``time_close`` variable is faithfully supported: codegen lowers
    it to the engine ``time_close()`` accessor (true bar-close = bar open +
    chart-timeframe duration), so it is neither an error nor a divergence
    warning."""
    src = PRELUDE + "x = time_close\n"
    assert _errors(src) == [], "time_close is now faithfully emitted, not rejected"
    assert not any("diverges" in d.message for d in _warnings(src))


def test_bar_index_still_warns():
    src = PRELUDE + "x = bar_index\n"
    assert _errors(src) == [], "bar_index must remain a WARNING, not ERROR"
    assert any("diverges" in d.message for d in _warnings(src))


def test_timenow_still_warns():
    src = PRELUDE + "x = timenow\n"
    assert _errors(src) == [], "timenow must remain a WARNING, not ERROR"
    assert any("diverges" in d.message for d in _warnings(src))


def test_time_close_function_call_not_flagged_as_divergent_var():
    """The session-aware ``time_close(...)`` FUNCTION is distinct from the
    bare ``time_close`` variable and must not trip the divergent-var ERROR."""
    src = PRELUDE + 'tc = time_close("D")\n'
    assert _errors(src) == [], (
        "time_close(...) is a supported function; only the bare variable "
        "should be rejected"
    )
    assert not any("diverges" in d.message for d in _warnings(src))


def test_time_close_session_function_call_not_flagged():
    src = PRELUDE + 'int tc = time_close(timeframe.period, "0930-1600", "UTC")\n'
    assert _errors(src) == []


# ---------------------------------------------------------------------------
# Hard-reject functions / namespaces
# ---------------------------------------------------------------------------

def test_request_security_lower_tf_accepted():
    """request.security_lower_tf is supported as of the lower-TF array PR.
    Element type rejection (UDT/color/string) is enforced by the analyzer,
    not the support_checker — tested in tests/test_request_security_lower_tf.py."""
    src = PRELUDE + 'a = request.security_lower_tf(syminfo.tickerid, "1", close)\n'
    # No CompileError expected; analyzer + codegen handle parameter validation.
    from pineforge_codegen import transpile
    cpp = transpile(src)
    assert "_req_sec_lower_tf" in cpp


# A request PineForge has no data for whose value can reach a trade is a
# deferred refusal: accepted with a warning, its first read stops the run (an
# unread one is lowered to na): tests/test_external_requests.py.
TRADES_ON_A = 'if a > close\n    strategy.entry("L", strategy.long)\n'
TRADES_ON_DATA = 'if data > close\n    strategy.entry("L", strategy.long)\n'
DEFERRED = "no data is pinned for this request; the run stops with an error where its value is read."


def _expect_deferred(src: str, line: int | None = None, col: int | None = None) -> None:
    assert _errors(src) == [], [d.message for d in _errors(src)]
    deferred = [d for d in _warnings(src) if d.message.endswith(DEFERRED)]
    assert deferred, [d.message for d in _warnings(src)]
    if line is not None:
        assert (deferred[0].location.line, deferred[0].location.col) == (line, col)


def test_request_financial_reaching_a_trade_reads_its_recorded_series():
    """Its value reaches a trade: it reads the series the requests manifest
    records under its key."""
    src = PRELUDE + 'a = request.financial(syminfo.tickerid, "REVENUE", "FY")\n' + TRADES_ON_A
    assert _errors(src) == []
    assert [d.message for d in _warnings(src) if "records under" in d.message] == [
        'request.financial(syminfo.tickerid, "REVENUE", ...) at line 3: TradingView\'s values '
        "per chart bar, read from the series the requests manifest records under "
        "financial|<its symbol>|REVENUE|FY|gaps_off|lookahead_off; with none installed, the "
        "run stops with an error where its value is read."]


def test_request_financial_of_no_recorded_key_is_deferred():
    """A financial id no key names (an input) keeps the deferred refusal."""
    src = (PRELUDE + 'fid = input.string("REVENUE", "Id")\n'
           'a = request.financial(syminfo.tickerid, fid, "FY")\n' + TRADES_ON_A)
    _expect_deferred(src)


def test_unknown_request_function_rejected():
    src = PRELUDE + 'a = request.totally_unknown(syminfo.tickerid, "FY")\n'
    _expect_error(src, "Only request.security")


def test_color_from_gradient_is_a_supported_value():
    src = PRELUDE + "c = color.from_gradient(close, 0, 100, color.red, color.green)\n"
    assert not _errors(src)
    assert not any("from_gradient" in w.message for w in _warnings(src))


def test_unknown_color_function_rejected():
    src = PRELUDE + "c = color.not_real(close)\n"
    _expect_error(src, "color.not_real")


@pytest.mark.parametrize("declaration", [
    "tint(color c = color.missing_tint) => c\n",
    "method tint(bool self, color c = color.missing_tint) => self ? c : color.blue\n",
    "type Palette\n    color tint = color.missing_tint\n",
])
def test_unknown_constant_in_default_is_refused(declaration):
    diagnostic, = _check(PRELUDE + declaration)
    assert diagnostic.level is Level.ERROR
    assert diagnostic.code == "PF-E5036"
    assert diagnostic.args == {"name": "color.missing_tint"}


@pytest.mark.parametrize("declaration", [
    "tint(color c = color.red) => c\n",
    "method tint(bool self, color c = color.red) => self ? c : color.blue\n",
    "type Palette\n    color tint = color.red\n",
    "tint(color c = color.new(color.red, 50)) => c\n",
])
def test_known_constant_or_call_in_default_is_accepted(declaration):
    assert _check(PRELUDE + declaration) == []


def test_unknown_timeframe_function_rejected():
    src = PRELUDE + 'x = timeframe.not_real("60")\n'
    _expect_error(src, "timeframe.not_real")


def test_unknown_runtime_function_rejected():
    src = PRELUDE + 'x = runtime.not_real("boom")\n'
    _expect_error(src, "runtime.not_real")


def test_library_declaration_rejected():
    src = '//@version=6\nlibrary("L")\n'
    _expect_error(src, "library() declarations are not supported")


def test_varip_accepted_in_batch_backtests():
    """varip lowers as var outside the calc_on_order_fills rollback, as
    TradingView's tapes show (tests/test_support_checker_varip.py,
    tests/test_e2e_varip_coof.py): no error and no warning."""
    src = PRELUDE + "varip int ticks = 0\n"
    assert not [d for d in _check(src) if "varip" in d.message]


def test_ticker_new_requires_ticker():
    src = PRELUDE + 't = ticker.new(prefix="X")\n'
    _expect_error(src, "ticker.new: missing required argument 'ticker'")


# ---------------------------------------------------------------------------
# Not-yet-implemented bucket
# ---------------------------------------------------------------------------

def test_str_format_time_supported():
    src = PRELUDE + 'x = str.format_time(time, "yyyy-MM-dd", "UTC")\n'
    assert _errors(src) == []


def test_max_bars_back_accepted():
    """max_bars_back is WIRED now (sizes the Series<T> ring buffer via the
    engine's Series<T>(int max_len) ctor) — it is no longer rejected."""
    src = PRELUDE + "max_bars_back(close, 500)\n"
    assert _errors(src) == [], "max_bars_back is wired and must not be rejected"


def test_bare_barssince_rejected():
    src = PRELUDE + "x = barssince(close > open)\n"
    _expect_error(src, "barssince")


def test_strategy_risk_warns_partial_runtime_support():
    src = PRELUDE + "strategy.risk.max_drawdown(50, strategy.percent_of_equity)\n"
    assert _errors(src) == []
    warns = _warnings(src)
    assert any("strategy.risk" in d.message for d in warns)
    assert not any("silently dropped" in d.message for d in warns)


# ---------------------------------------------------------------------------
# ta.sum hint
# ---------------------------------------------------------------------------

def test_ta_sum_rejected_with_math_sum_hint():
    src = PRELUDE + "x = ta.sum(close, 14)\n"
    errs = _errors(src)
    assert any("math.sum" in (d.hint or "") for d in errs)


# ---------------------------------------------------------------------------
# request.security parameter rules
# ---------------------------------------------------------------------------

def test_request_security_minimal_passes():
    src = PRELUDE + 'a = request.security(syminfo.tickerid, "60", close)\n'
    assert _errors(src) == []


def test_request_security_kwarg_minimal_passes():
    src = PRELUDE + 'a = request.security(symbol=syminfo.tickerid, timeframe="60", expression=close)\n'
    assert _errors(src) == []


def test_request_security_lookahead_off_kwarg_passes():
    src = (PRELUDE +
           'a = request.security(syminfo.tickerid, "60", close, '
           'lookahead=barmerge.lookahead_off)\n')
    assert _errors(src) == []


def test_request_security_lookahead_on_kwarg_warns():
    # lookahead_on is engine-supported (base.py forwards the flag, emit_top.py
    # registers it, engine_security.cpp dispatches the partial HTF eval). It is
    # allowed but flagged as a data-sensitive parity warning, not rejected.
    src = (PRELUDE +
           'a = request.security(syminfo.tickerid, "60", close, '
           'lookahead=barmerge.lookahead_on)\n')
    assert _errors(src) == []
    assert any("lookahead_on" in d.message for d in _warnings(src))


def test_request_security_lookahead_on_positional_warns():
    src = (PRELUDE +
           'a = request.security(syminfo.tickerid, "60", close, '
           'barmerge.gaps_off, barmerge.lookahead_on)\n')
    assert _errors(src) == []
    assert any("lookahead_on" in d.message for d in _warnings(src))


def test_request_security_gaps_barmerge_kwarg_passes():
    for val in ("gaps_on", "gaps_off"):
        src = (PRELUDE +
               'a = request.security(syminfo.tickerid, "60", close, '
               f'gaps=barmerge.{val})\n')
        assert _errors(src) == [], f"{val} should pass"


def test_request_security_gaps_on_with_lookahead_off_passes():
    src = (PRELUDE +
           'a = request.security(syminfo.tickerid, "60", close, '
           'gaps=barmerge.gaps_on, lookahead=barmerge.lookahead_off)\n')
    assert _errors(src) == []


def test_request_security_lookahead_non_barmerge_rejected():
    src = (PRELUDE +
           'a = request.security(syminfo.tickerid, "60", close, '
           'lookahead=true)\n')
    _expect_error(src, "barmerge.lookahead")


def test_request_security_gaps_non_barmerge_rejected():
    src = (PRELUDE +
           'a = request.security(syminfo.tickerid, "60", close, '
           'gaps=true)\n')
    _expect_error(src, "barmerge.gaps")


def test_request_security_currency_kwarg_of_the_chart_symbol_accepted():
    # Only the run knows whether a rate is needed (docs/reference/support-contracts.md).
    src = (PRELUDE +
           'a = request.security(syminfo.tickerid, "60", close, '
           'currency=currency.USD)\n')
    assert _errors(src) == []


def test_request_security_ignore_invalid_symbol_kwarg_accepted():
    # ignore_invalid_symbol is a guaranteed no-op: codegen forces the current
    # chart symbol (always valid), so the flag can never change the result.
    # Accept it (codegen drops it) rather than reject a valid, harmless script.
    src = (PRELUDE +
           'a = request.security(syminfo.tickerid, "60", close, '
           'ignore_invalid_symbol=true)\n')
    assert _errors(src) == []


def test_request_security_positional_gaps_lookahead_passes():
    src = (PRELUDE +
           'a = request.security(syminfo.tickerid, "60", close, '
           'barmerge.gaps_off, barmerge.lookahead_off)\n')
    assert _errors(src) == []


def test_request_security_positional_currency_of_the_chart_symbol_accepted():
    # The seventh argument is the same currency (docs/reference/support-contracts.md).
    src = (PRELUDE +
           'a = request.security(syminfo.tickerid, "60", close, '
           'barmerge.gaps_off, barmerge.lookahead_off, '
           'true, currency.USD)\n')
    assert _errors(src) == []


FEED = ("another symbol's bars, read from the feed the requests manifest pins for it; "
        "with none installed, the run stops with an error where its value is read.")


def _expect_feed(src: str, line: int | None = None, col: int | None = None) -> None:
    assert _errors(src) == [], [d.message for d in _errors(src)]
    feeds = [d for d in _warnings(src) if d.message.endswith(FEED)]
    assert feeds, [d.message for d in _warnings(src)]
    if line is not None:
        assert (feeds[0].location.line, feeds[0].location.col) == (line, col)


def test_request_security_alternate_symbol_reads_its_feed():
    """Another symbol whose value reaches a trade reads the feed a probe's
    requests manifest pins for it; it used to be a deferred
    refusal whatever data the run was given."""
    src = PRELUDE + 'a = request.security("BINANCE:BTCUSDT", "60", close)\n' + TRADES_ON_A
    assert _errors(src) == []
    assert [d.message for d in _warnings(src) if d.message.endswith(FEED)] == [
        'request.security("BINANCE:BTCUSDT", "60", ...) at line 3: ' + FEED]


def test_request_security_alternate_symbol_of_a_series_reads_its_feed():
    """A symbol that only the run knows is asked for on each bar
    (tests/test_request_symbol_by_bar.py)."""
    src = (PRELUDE + 'a = request.security(close > open ? "A:X" : "B:Y", "60", close)\n'
           + TRADES_ON_A)
    _expect_feed(src)


def test_request_security_syminfo_ticker_passes():
    src = PRELUDE + 'a = request.security(syminfo.ticker, "60", close)\n'
    assert _errors(src) == []


# ---------------------------------------------------------------------------
# request.security symbol holes: a request taken for the chart's silently
# backtests the CHART feed. A divergent ``:=`` rebind makes it a request of
# another symbol, reported at the exact symbol argument.
# ---------------------------------------------------------------------------

def _expect_error_at(src: str, needle: str, line: int, col: int) -> None:
    """Assert a matching error AND pin its precise file:line:col.

    ``file`` comes from the SourceLocation the PARSER stamped on the offending
    node (``<input>`` for :func:`_check`'s sources), not from the checker's own
    ``filename`` argument.
    """
    _expect_error(src, needle)
    matching = [
        d for d in _errors(src)
        if needle in d.message or (d.hint and needle in d.hint)
    ]
    located = [
        f"{d.location.file}:{d.location.line}:{d.location.col}" for d in matching
    ]
    assert f"<input>:{line}:{col}" in located, located


def test_request_security_reassigned_symbol_identifier_reads_its_feed():
    """``var sym = syminfo.tickerid`` … ``sym := "EXCH:OTHER"`` is another
    symbol.

    ``_scalar_defs`` only ever saw the DECLARATION, so the divergent ``:=``
    rebind used to transpile clean and run on the chart feed.
    """
    src = (
        PRELUDE
        + 'var sym = syminfo.tickerid\n'
        + 'sym := "EXCH:OTHER"\n'
        + 'a = request.security(sym, "60", close)\n'
        + TRADES_ON_A
    )
    _expect_feed(src, line=5, col=22)


def test_request_security_reassigned_symbol_after_call_reads_its_feed():
    """A divergent rebind LATER in the source is another symbol too."""
    src = (
        PRELUDE
        + 'var sym = syminfo.tickerid\n'
        + 'a = request.security(sym, "60", close)\n'
        + 'sym := "EXCH:OTHER"\n'
        + TRADES_ON_A
    )
    _expect_feed(src)


def test_request_security_symbol_rebound_to_current_symbol_passes():
    src = (
        PRELUDE
        + 'var sym = syminfo.tickerid\n'
        + 'sym := syminfo.ticker\n'
        + 'a = request.security(sym, "60", close)\n'
    )
    assert _errors(src) == []


def test_request_security_symbol_compound_rebind_reads_its_feed():
    """A string-built symbol reaches the same rule through its RHS operand."""
    src = (
        PRELUDE
        + 'var sym = syminfo.tickerid\n'
        + 'sym += "X"\n'
        + 'a = request.security(sym, "60", close)\n'
        + TRADES_ON_A
    )
    _expect_feed(src)


def test_request_security_local_shadow_rebind_does_not_taint_global():
    src = (
        PRELUDE
        + 'sym = syminfo.tickerid\n'
        + 'local_fn() =>\n'
        + '    sym = "EXCH:OTHER"\n'
        + '    sym := "EXCH:OTHER2"\n'
        + '    1\n'
        + 'data = request.security(sym, "D", close)\n'
    )
    assert _errors(src) == []
    assert not [d for d in _warnings(src) if "alternate symbol" in d.message]


def test_request_security_local_shadow_resolves_its_own_declaration():
    src = (
        PRELUDE
        + 'sym = "EXCH:OTHER"\n'
        + 'local_fn() =>\n'
        + '    sym = syminfo.tickerid\n'
        + '    request.security(sym, "D", close)\n'
        + 'data = local_fn()\n'
    )
    assert _errors(src) == []


def test_request_security_uses_the_local_symbol():
    src = (
        PRELUDE
        + 'sym = syminfo.tickerid\n'
        + 'local_fn() =>\n'
        + '    sym = "EXCH:OTHER"\n'
        + '    request.security(sym, "D", close)\n'
        + 'data = local_fn()\n'
    )
    assert _errors(src) == []
    # The local symbol has its own binding, even when a chart alias shares its name.
    assert not any(d.code == "PF-W1523" for d in _warnings(src))


def test_request_security_lower_tf_alternate_symbol_warning_names_call():
    src = (
        PRELUDE
        + 'sym = close > open ? syminfo.tickerid : "AAA:YYY"\n'
        + 'data = request.security_lower_tf(sym, "1", close)\n'
    )
    assert _errors(src) == []
    warning, = [d for d in _warnings(src) if "can select another symbol" in d.message]
    assert warning.message.startswith("request.security_lower_tf(")
    assert warning.code == "PF-W1523"


def test_request_security_lower_tf_helper_choice_warning_names_call():
    src = (
        PRELUDE
        + 'useChart = input.bool(true, "Use chart")\n'
        + 'var string chartSymbol = syminfo.tickerid\n'
        + 'readBars(sym) => request.security_lower_tf(sym, "1", close)\n'
        + 'bars = readBars(useChart ? chartSymbol : "AAA:YYY")\n'
        + 'if array.size(bars) > 0\n    strategy.entry("L", strategy.long)\n'
    )
    result = transpile_full(src)
    warning, = [d for d in result["diagnostics"] if "can select another symbol" in d.message]
    assert warning.message.startswith("request.security_lower_tf(")
    assert "request.security symbol" not in warning.message
    assert warning.code == "PF-W1543"


@pytest.mark.parametrize("made, note", [
    pytest.param("asked = Ask.new(syminfo.tickerid)\n", None, id="the-chart's"),
    pytest.param("var asked = Ask.new()\nif close > open\n    asked.symbol := syminfo.tickerid\n",
                 None, id="the-chart's-later"),
    # "This request can select another symbol", and "lowered to na".
    pytest.param('asked = Ask.new(close > open ? "AAA:YYY" : syminfo.tickerid)\n', "PF-W1523",
                 id="either"),
    pytest.param('asked = Ask.new("AAA:YYY")\n', "PF-W1532", id="another"),
])
def test_a_drawn_request_notes_which_symbols_an_object_can_hold(made, note):
    src = (PRELUDE + "type Ask\n    string symbol\n" + made
           + 'plot(request.security(asked.symbol, "D", close))\n')
    assert [d.code for d in _check(src) if d.code in ("PF-W1523", "PF-W1531", "PF-W1532")] == (
        [] if note is None else [note])


@pytest.mark.parametrize("named", [
    pytest.param('sym = "AAA:YYY"\nif close > open\n    sym := syminfo.tickerid\n', id="a-variable"),
    pytest.param('pick() => close > open ? "AAA:YYY" : syminfo.tickerid\nsym = pick()\n',
                 id="a-function"),
])
def test_a_drawn_request_notes_another_symbol_behind_a_name(named):
    src = PRELUDE + named + 'plot(request.security(sym, "D", close))\n'
    assert [d.code for d in _check(src) if d.code in ("PF-W1523", "PF-W1531", "PF-W1532")] == [
        "PF-W1523"]


def test_request_security_nested_rebind_of_global_reads_its_feed():
    src = (
        PRELUDE
        + 'sym = syminfo.tickerid\n'
        + 'if close > open\n'
        + '    sym := "EXCH:OTHER"\n'
        + 'data = request.security(sym, "D", close)\n'
        + TRADES_ON_DATA
    )
    _expect_feed(src)


def test_request_security_mixed_ternary_warns_without_refusal():
    src = PRELUDE + 'data = request.security(true ? "EXCH:OTHER" : syminfo.tickerid, "D", close)\n'
    result = transpile_full(src)
    warnings = [d for d in result["diagnostics"] if d.code == "PF-W1523"]
    assert len(warnings) == 1
    assert warnings[0].location.line == 3


def test_request_security_mixed_ternary_through_alias_warns():
    src = (
        PRELUDE
        + 'sym = close > open ? syminfo.tickerid : "EXCH:OTHER"\n'
        + 'data = request.security(sym, "D", close)\n'
    )
    assert _errors(src) == []
    assert len([d for d in _warnings(src) if d.code == "PF-W1523"]) == 1


def test_request_security_all_chart_safe_ternary_does_not_warn():
    src = (
        PRELUDE
        + 'sym = close > open ? syminfo.tickerid : syminfo.ticker\n'
        + 'data = request.security(sym, "D", close)\n'
    )
    assert _errors(src) == []
    assert not [d for d in _warnings(src) if "alternate symbol" in d.message]


# ---------------------------------------------------------------------------
# Unknown built-ins (silent stub avoidance)
# ---------------------------------------------------------------------------

def test_unknown_ta_function_rejected():
    src = PRELUDE + "x = ta.totally_made_up(close, 14)\n"
    _expect_error(src, "ta.totally_made_up")


def test_unknown_math_function_rejected():
    src = PRELUDE + "x = math.bogus(close)\n"
    _expect_error(src, "math.bogus")


def test_math_random_seed_supported():
    src = PRELUDE + "x = math.random(0, 1, 42)\n"
    assert _errors(src) == []


def test_unknown_syminfo_member_rejected():
    src = PRELUDE + "x = syminfo.not_a_real_field\n"
    _expect_error(src, "syminfo.not_a_real_field")


@pytest.mark.parametrize(
    "var_name",
    ["barstate.islast", "barstate.islastconfirmedhistory"],
)
def test_barstate_final_fed_bar_approximation_warns(var_name: str):
    src = PRELUDE + f"x = {var_name}\n"
    assert _errors(src) == []
    warns = [d for d in _warnings(src) if var_name in d.message]
    assert len(warns) == 1
    detail = f"{warns[0].message} {warns[0].hint or ''}".lower()
    assert "true only on the final bar" in detail
    assert "fed chart-data window" in detail
    assert "direct" in detail
    assert "chart-scope" in detail
    assert "inside a request.security() history index" in detail
    assert "false branch" in detail
    assert "requested-context" in detail


def test_unsupported_strategy_entry_params_warn():
    src = PRELUDE + 'strategy.entry("L", strategy.long, oca_name="g")\n'
    assert _errors(src) == []
    warns = _warnings(src)
    assert not any("strategy.entry" in d.message and "oca_name" in d.message for d in warns)


@pytest.mark.parametrize(
    ("call", "param_name"),
    [
        ('strategy.close_all(alert_message="filled")', "alert_message"),
        ('strategy.close_all(alert_message="")', "alert_message"),
        ('strategy.close_all(alert_message=str.tostring(close))', "alert_message"),
        ("strategy.close_all(disable_alert=true)", "disable_alert"),
        ("strategy.close_all(disable_alert=false)", "disable_alert"),
        ("strategy.close_all(disable_alert=close > open)", "disable_alert"),
        ('strategy.close_all("flat", "filled")', "alert_message"),
        ('strategy.close_all("flat", "", false, true)', "disable_alert"),
        ('strategy.close("L", alert_message="filled")', "alert_message"),
        ('strategy.close("L", alert_message="")', "alert_message"),
        ('strategy.close("L", alert_message=str.tostring(close))', "alert_message"),
        ('strategy.close("L", disable_alert=true)', "disable_alert"),
        ('strategy.close("L", disable_alert=false)', "disable_alert"),
        ('strategy.close("L", disable_alert=close > open)', "disable_alert"),
        ('strategy.close("L", "flat", 1, 100, "filled")', "alert_message"),
        ('strategy.close("L", "flat", 1, 100, "", false, true)', "disable_alert"),
    ],
)
def test_strategy_close_alert_controls_warn_named_and_positional(call, param_name):
    src = PRELUDE + call + "\n"
    assert _errors(src) == []
    function_name = "close_all" if "strategy.close_all" in call else "close"
    warns = _warnings(src)
    assert any(
        d.message == (
            f"strategy.{function_name} parameter '{param_name}' is not "
            "supported by PineForge and is ignored."
        )
        for d in warns
    )


@pytest.mark.parametrize(
    "call",
    [
        'strategy.close_all(comment="flat", immediately=true)',
        'strategy.close_all("flat", "", true)',
        'strategy.close_all("flat", "", true, false)',
        'strategy.close("L", comment="flat", immediately=true)',
        'strategy.close("L", "flat", 1, 100, "", true)',
        'strategy.close("L", "flat", 1, 100, "", true, false)',
    ],
)
def test_strategy_close_comment_and_immediately_supported_named_and_positional(call):
    src = PRELUDE + call + "\n"
    assert _errors(src) == []
    warns = _warnings(src)
    assert not any(
        "strategy.close" in d.message
        and ("parameter 'comment'" in d.message or "parameter 'immediately'" in d.message)
        for d in warns
    )


def test_strategy_exit_qty_supported():
    """``strategy.exit(..., qty=...)`` is honoured by the runtime (Pine v6
    semantics: absolute exit qty per bracket), so the support checker
    must not flag it as unsupported. Companion runtime test in
    pineforge-engine: tests/test_strategy_oca.cpp::
    test_strategy_exit_two_brackets_independent_oca_groups."""
    src = PRELUDE + 'strategy.exit("X", "L", qty=1, stop=100)\n'
    assert _errors(src) == []
    assert not any("strategy.exit" in d.message and "qty" in d.message for d in _warnings(src))


def test_strategy_exit_positional_qty_supported():
    src = PRELUDE + 'strategy.exit("X", "L", 1, stop=100)\n'
    assert _errors(src) == []
    assert not any("strategy.exit" in d.message and "qty" in d.message for d in _warnings(src))


def test_strategy_exit_oca_name_supported():
    """``strategy.exit(..., oca_name=...)`` is now plumbed to the runtime
    so two brackets in different OCA groups fire independently."""
    src = PRELUDE + 'strategy.exit("X", "L", stop=100, oca_name="GRP_A")\n'
    assert _errors(src) == []
    assert not any("strategy.exit" in d.message and "oca_name" in d.message for d in _warnings(src))


def test_unknown_strategy_function_rejected():
    src = PRELUDE + 'strategy.not_a_real_function(1)\n'
    _expect_error(src, "strategy.not_a_real_function")


def test_unknown_closedtrades_method_rejected():
    src = PRELUDE + 'x = strategy.closedtrades.not_a_real_method(0)\n'
    _expect_error(src, "strategy.closedtrades.not_a_real_method")


def test_strategy_risk_expression_warns_side_effect():
    src = PRELUDE + 'x = strategy.risk.max_position_size(10)\n'
    assert _errors(src) == []
    assert any("strategy.risk" in d.message for d in _warnings(src))


def test_ta_stoch_tuple_assignment_rejected():
    src = PRELUDE + '[k, d] = ta.stoch(close, high, low, 14)\n'
    _expect_error(src, "ta.stoch")


# ---------------------------------------------------------------------------
# Visual-skip warnings (not errors)
# ---------------------------------------------------------------------------

def test_plot_emits_note_not_warning_or_error():
    src = PRELUDE + "plot(close)\n"
    assert _errors(src) == []
    assert _warnings(src) == []
    diagnostics = _check(src)
    assert [d.code for d in diagnostics] == ["PF-W1508"]
    assert all(d.level == Level.NOTE for d in diagnostics)
    assert "visual only" in diagnostics[0].message


def test_label_geometry_accepted_visual_setter_warns():
    # Drawing-objects-as-data: label.new is REAL geometry (a label in the
    # per-type arena) — accepted, no hard error and no "visual only" warning.
    assert _errors(PRELUDE + 'label.new(bar_index, high, "x")\n') == []
    # A pure-visual setter (label.set_color) is the part that is a no-op: it is
    # accepted but warned, never rejected.
    src2 = PRELUDE + 'lb = label.new(bar_index, high, "x")\nlabel.set_color(lb, color.red)\n'
    assert _errors(src2) == []
    assert any("visual no-op" in d.message for d in _warnings(src2))
    # An UNKNOWN drawing method rejects loudly (not silently emitted).
    assert _errors(PRELUDE + 'lb = label.new(bar_index, high, "x")\nlabel.bogus(lb)\n')


def test_table_cell_visual_wrapper_allows_style_constants():
    src = PRELUDE + """
cell(table t, int c, int r, string txt, align) =>
    t.cell(c, r, txt, text_halign = align)

var table dash = table.new(position.top_right, 1, 1)
cell(dash, 0, 0, "ok", text.align_right)
"""
    assert _errors(src) == []


def test_a_function_that_draws_nothing_takes_a_style_constant():
    src = PRELUDE + """
passthrough(x) => x
v = passthrough(text.align_right)
"""
    assert _errors(src) == []


def test_udt_drawing_field_history_rejected():
    src = PRELUDE + """
type DrawState
    line ln = na
var DrawState d = DrawState.new()
d.ln := line.new(bar_index, close, bar_index + 1, close)
prev = d.ln[1]
"""
    _expect_error(src, "UDT drawing fields")


def test_udt_array_drawing_field_history_rejected():
    src = PRELUDE + """
type DrawState
    array<line> lines = na
var DrawState d = DrawState.new(array.new<line>())
prev = d.lines[1]
"""
    _expect_error(src, "UDT drawing fields")


def test_udt_bracket_array_drawing_field_history_rejected():
    src = PRELUDE + """
type DrawState
    line[] lines = na
var DrawState d = DrawState.new(array.new<line>())
prev = d.lines[1]
"""
    _expect_error(src, "UDT drawing fields")


def test_udt_drawing_field_current_bar_zero_allowed():
    src = PRELUDE + """
type DrawState
    line ln = na
var DrawState d = DrawState.new()
d.ln := line.new(bar_index, close, bar_index + 1, close)
same = d.ln[0]
"""
    assert _errors(src) == []


def test_udt_non_drawing_field_history_allowed():
    src = PRELUDE + """
type State
    float n = 0.0
var State d = State.new()
prev = d.n[1]
"""
    assert _errors(src) == []


@pytest.mark.parametrize("first", [
    "close",
    "line.new(bar_index, close, bar_index + 1, close)",
    "close > open ? line.new(bar_index, close, bar_index + 1, close) : na",
])
def test_a_name_out_of_a_tuple_has_a_history(first: str):
    """TradingView takes the history of a drawing that a function returned in a
    tuple: a run of 191 bars read the drawing of the bar before on every one."""
    src = PRELUDE + f"""
makePair() => [{first}, line.new(bar_index, open, bar_index + 1, open)]
[a, b] = makePair()
prev = a[1]
other = b[1]
"""
    assert _errors(src) == []


# ---------------------------------------------------------------------------
# Identifier-resolution edge cases
# ---------------------------------------------------------------------------

def test_user_function_with_builtin_name_does_not_trigger_unknown_ta():
    """User functions that shadow nothing in built-ins must not be flagged."""
    src = PRELUDE + "myFunc(x) =>\n    x * 2\ny = myFunc(close)\n"
    assert _errors(src) == []


def test_user_method_accepted():
    src = (PRELUDE +
           "type bar\n    float v = 0.0\n"
           "method scale(bar self, float k) =>\n    self.v * k\n")
    assert _errors(src) == []


# ---------------------------------------------------------------------------
# Rule-table integrity guards
# ---------------------------------------------------------------------------

def test_security_allowed_params_locked():
    """Lock the policy so future edits are deliberate.

    TradingView's compiler takes these eight, in these places, and refuses the
    adjustments: 'The "request.security" function does not have an argument
    with the name "adjustment"'. They belong to ticker.new().
    """
    assert SECURITY_ALLOWED_PARAMS == frozenset(
        {"symbol", "timeframe", "expression", "gaps", "lookahead",
         "ignore_invalid_symbol", "currency", "calc_bars_count"}
    )


def test_divergent_includes_bar_index():
    assert "bar_index" in DIVERGENT_VARS


# ---------------------------------------------------------------------------
# G2 sprint: ticker per-function split tests
# ---------------------------------------------------------------------------

def test_ticker_heikinashi_chart_symbol_accepted():
    # ticker.heikinashi(syminfo.tickerid) is the chart's OWN symbol with a causal
    # Heikin-Ashi candle transform; the engine applies it inside request.security
    # (register_security_eval heikinashi flag). Supported — directly and via alias.
    src = (PRELUDE
           + 'ha = ticker.heikinashi(syminfo.tickerid)\n'
           + 'v = request.security(ha, "60", close, lookahead = barmerge.lookahead_off)\n'
           + 'plot(v)\n')
    assert _errors(src) == []
    # Inline (un-aliased) symbol form is equally accepted.
    src2 = (PRELUDE
            + 'v = request.security(ticker.heikinashi(syminfo.tickerid), "60", close)\n'
            + 'plot(v)\n')
    assert _errors(src2) == []


def test_ticker_heikinashi_cross_symbol_rejected():
    # Heikin-Ashi of a DIFFERENT symbol is genuine cross-symbol construction —
    # PineForge cannot load an alternate symbol's HA candles.
    src = PRELUDE + 't = ticker.heikinashi("BINANCE:BTCUSDT")\n'
    _expect_error(src, "ticker.heikinashi")


def test_ticker_renko_not_rejected():
    src = PRELUDE + 't = ticker.renko(syminfo.tickerid, "ATR", 10)\n'
    assert _errors(src) == []


def test_ticker_new_chart_symbol_compiles():
    from pineforge_codegen import transpile
    from tests._compile import compile_cpp

    src = PRELUDE + 't = ticker.new(syminfo.prefix, syminfo.ticker)\n'
    assert _errors(src) == []
    compile_cpp(transpile(src), label="ticker_new_chart")


def test_ticker_modify_not_rejected():
    src = PRELUDE + 't = ticker.modify(syminfo.tickerid)\n'
    assert _errors(src) == []
    # With no settings, the result is the original chart id.
    assert "t = syminfo_.tickerid;" in transpile_full(src)["cpp"]


def test_ticker_inherit_not_rejected():
    """ticker.inherit is a passthrough — should not produce a hard-reject error."""
    src = PRELUDE + 'sym = ticker.inherit(syminfo.tickerid)\n'
    assert _errors(src) == [], \
        f"ticker.inherit should not be rejected, got: {[d.message for d in _errors(src)]}"


def test_ticker_inherit_passthrough_in_request_security():
    """ticker.inherit(syminfo.tickerid) used directly as symbol arg should compile."""
    from pineforge_codegen import transpile
    src = PRELUDE + 'data = request.security(ticker.inherit(syminfo.tickerid), "D", close)\n'
    # Should not raise a CompileError — ticker.inherit is accepted as current-symbol passthrough
    cpp = transpile(src)
    assert cpp  # generated non-empty C++


def test_ticker_standard_not_rejected():
    """ticker.standard is a passthrough — should not produce a hard-reject error."""
    src = PRELUDE + 'sym = ticker.standard(syminfo.tickerid)\n'
    assert _errors(src) == [], \
        f"ticker.standard should not be rejected, got: {[d.message for d in _errors(src)]}"


def test_ticker_standard_passthrough_in_request_security():
    """ticker.standard(syminfo.tickerid) used directly as symbol arg should compile."""
    from pineforge_codegen import transpile
    src = PRELUDE + 'data = request.security(ticker.standard(syminfo.tickerid), "D", close)\n'
    cpp = transpile(src)
    assert cpp  # generated non-empty C++


# ---------------------------------------------------------------------------
# G2 sprint: syminfo na-accept + silent-gap warnings
# ---------------------------------------------------------------------------

def test_syminfo_prefix_accepted():
    """syminfo.prefix was silently emitting 0; now accepted as na<string>()."""
    assert _errors(PRELUDE + 'x = syminfo.prefix\n') == []


def test_syminfo_root_accepted():
    assert _errors(PRELUDE + 'x = syminfo.root\n') == []


def test_syminfo_pricescale_accepted():
    assert _errors(PRELUDE + 'x = syminfo.pricescale\n') == []


def test_syminfo_minmove_accepted():
    assert _errors(PRELUDE + 'x = syminfo.minmove\n') == []


def test_syminfo_sector_accepted():
    assert _errors(PRELUDE + 'x = syminfo.sector\n') == []


def test_syminfo_industry_accepted():
    assert _errors(PRELUDE + 'x = syminfo.industry\n') == []


def test_syminfo_isin_accepted():
    assert _errors(PRELUDE + 'x = syminfo.isin\n') == []


def test_syminfo_expiration_date_accepted():
    assert _errors(PRELUDE + 'x = syminfo.expiration_date\n') == []


def test_syminfo_current_contract_accepted():
    assert _errors(PRELUDE + 'x = syminfo.current_contract\n') == []


def test_syminfo_mincontract_accepted():
    assert _errors(PRELUDE + 'x = syminfo.mincontract\n') == []


def test_syminfo_main_tickerid_accepted():
    assert _errors(PRELUDE + 'x = syminfo.main_tickerid\n') == []


def test_syminfo_country_accepted():
    assert _errors(PRELUDE + 'x = syminfo.country\n') == []


def test_syminfo_sector_conditional_warns():
    """syminfo.sector in if-condition should warn that the run may lack it."""
    src = PRELUDE + 'if syminfo.sector == "Technology"\n    strategy.entry("L", strategy.long)\n'
    warns = _warnings(src)
    assert any("sector" in d.message and "is na unless" in d.message for d in warns), \
        f"Expected a warning for syminfo.sector, got: {[d.message for d in warns]}"


def test_syminfo_industry_conditional_warns():
    src = PRELUDE + 'if syminfo.industry == "Software"\n    strategy.entry("L", strategy.long)\n'
    warns = _warnings(src)
    assert any("industry" in d.message and "is na unless" in d.message for d in warns)


def test_syminfo_isin_conditional_warns():
    src = PRELUDE + 'if syminfo.isin != ""\n    strategy.entry("L", strategy.long)\n'
    warns = _warnings(src)
    assert any("isin" in d.message and "is na unless" in d.message for d in warns)


def test_syminfo_sector_non_conditional_warns():
    """A field used OUTSIDE a conditional must ALSO warn: it is na wherever the
    run has no value for it, so the read deserves the same signal as a
    conditional use."""
    src = PRELUDE + 'x = syminfo.sector\n'
    warns = _warnings(src)
    assert any("sector" in d.message and "is na unless" in d.message for d in warns), \
        f"Expected a warning for plain syminfo.sector, got: {[d.message for d in warns]}"
    # Stays a WARNING, never escalated to ERROR.
    assert _errors(src) == []


# ---------------------------------------------------------------------------
# G2 sprint: backadjustment / settlement_as_close constants
# Phase C: these were previously silently accepted then dropped by codegen,
# producing different prices from TradingView with no warning. The new
# contract REJECTS active values; only the no-op set is allowed (see
# tests/test_support_checker_security_adjustment.py for full coverage).
# ---------------------------------------------------------------------------

def test_backadjustment_on_in_request_security_rejected():
    """Phase C: backadjustment.on is a silent-wrong-result kwarg — reject."""
    src = (PRELUDE +
           'data = request.security(syminfo.tickerid, "D", close, backadjustment=backadjustment.on)\n')
    _expect_error(src, "backadjustment")


def test_settlement_as_close_on_in_request_security_rejected():
    """Phase C: settlement_as_close.on is a silent-wrong-result kwarg — reject."""
    src = (PRELUDE +
           'data = request.security(syminfo.tickerid, "D", close, settlement_as_close=settlement_as_close.on)\n')
    _expect_error(src, "settlement_as_close")


def test_adjustment_dividends_in_request_security_rejected():
    """Phase C: adjustment.dividends is a silent-wrong-result kwarg — reject."""
    src = (PRELUDE +
           'data = request.security(syminfo.tickerid, "D", close, adjustment=adjustment.dividends)\n')
    _expect_error(src, "adjustment")
