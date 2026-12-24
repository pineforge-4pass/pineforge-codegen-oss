"""``request.earnings`` / ``dividends`` / ``splits`` / ``financial`` read the
series TradingView returned per chart bar, recorded under the request's key.

Their values come from TradingView's own report-time and fiscal-period logic,
which PineForge does not model: the requests manifest records, per probe
chart, every bar TradingView answered non-na (``chart_open_ms,value``) under
``<fn>|<symbol>|<field-or-id>|<period-or->|gaps_<on|off>|lookahead_<on|off>``
(``formatRecordedKey``), and the engine replays it on
the chart bar that opens at that time (``recorded_series_value``).
A request whose value can reach a trade was a deferred refusal;
it now reads its series. The key's symbol is the string the run
passes (``syminfo.tickerid`` is the lane symbol); field constants, financial
id and period, ``gaps`` and ``lookahead`` are constants of the call. A
spelling no key names (a series or input field, a ``currency``) keeps the
deferred refusal, and a key the run was given no series for reads na where
it is bound and stops the run where it is read.

A PEAD-like synthetic strategy (``request.earnings`` actual and estimate,
gaps on, lookahead off) books TradingView's trades exactly on
external US-stock tapes (not shipped).
"""

from __future__ import annotations

import pytest

from pineforge_codegen import transpile, transpile_full
from pineforge_codegen.errors import CompileError
from tests._compile import compile_cpp
from tests._e2e import chart_feed_head, skip_unless_e2e_env
from tests._requests import build, run, same, write_root
from tests.test_request_chosen_candles import MIDNIGHT, _runs


HEAD = '//@version=6\nstrategy("xe recorded", overlay = true)\n'
TRADE = ('if bar_index % 2 == 0 and v > 0\n    strategy.entry("L", strategy.long)\n'
         'if bar_index % 2 == 1\n    strategy.close("L")\n')
PINNED = "no data is pinned for this request, and its value was read"


@pytest.mark.parametrize("call, key", [
    ('request.earnings(syminfo.tickerid)', '"earnings|") + syminfo_.tickerid + '
     'std::string("|actual|-|gaps_off|lookahead_off"'),
    ('request.earnings(syminfo.tickerid, earnings.estimate, barmerge.gaps_on, '
     'barmerge.lookahead_on)', '"earnings|") + syminfo_.tickerid + '
     'std::string("|estimate|-|gaps_on|lookahead_on"'),
    ('request.dividends("NYSE:F", dividends.net, gaps = barmerge.gaps_on)',
     '"dividends|") + std::string("NYSE:F") + std::string("|net|-|gaps_on|lookahead_off"'),
    ('request.splits(syminfo.tickerid, splits.numerator, ignore_invalid_symbol = true)',
     '"splits|") + syminfo_.tickerid + std::string("|numerator|-|gaps_off|lookahead_off"'),
    ('request.financial(syminfo.tickerid, "TOTAL_SHARES_OUTSTANDING", "FQ", barmerge.gaps_on)',
     '"financial|") + syminfo_.tickerid + '
     'std::string("|TOTAL_SHARES_OUTSTANDING|FQ|gaps_on|lookahead_off"'),
])
def test_recorded_key_spellings(call, key):
    cpp = transpile(HEAD + f'v = {call}\n' + TRADE)
    # The key is computed where the request is evaluated, which sets the
    # request's flag; its reads test the flag.
    assert f"v = _pf_recorded((std::string({key})), _pf_rec_missing_0);" in cpp
    # Recorded missing reads retain provenance instead of classifying English.
    assert "if (_pf_rec_missing_0) _PF_NO_DATA_STOP" in cpp
    compile_cpp(cpp, label="recorded-key")


@pytest.mark.parametrize("call", [
    'request.earnings(syminfo.tickerid, earnings.actual, currency = currency.EUR)',
    'request.financial(syminfo.tickerid, input.string("REVENUE", "Id"), "FY")',
    'request.financial(syminfo.tickerid, "REVENUE", "YEARLY")',
    'request.security(syminfo.tickerid, "D", request.earnings(syminfo.tickerid))',
])
def test_spelling_no_key_names_keeps_the_deferred_refusal(call):
    result = transpile_full(HEAD + f'v = {call}\n' + TRADE)
    assert any(d.message.endswith("no data is pinned for this request; the run stops with an "
                                  "error where its value is read.")
               for d in result["diagnostics"]), [d.message for d in result["diagnostics"]]
    assert "_pf_recorded(" not in result["cpp"]


# Twelve bars of 15 minutes: the k-th one closes at k, and the hour ends with the
# fourth, the eighth and the twelfth. The request gave 10 * k on the k-th bar.
QUARTERS = [(k, k, k, k) for k in range(1, 13)]
PAID = 'paid = request.dividends("PF:A")\n'
PAID_ON_EACH = (
    "static const std::int64_t opens[] = {%s};\n"
    "static const double amounts[] = {%s};\n"
    'strategy.set_recorded_series("dividends|PF:A|gross|-|gaps_off|lookahead_off", '
    "opens, amounts, 12);\n") % (
        ", ".join(f"{MIDNIGHT + k * 900_000}LL" for k in range(12)),
        ", ".join(f"{10 * k}.0" for k in range(1, 13)))


def test_a_value_in_another_request_is_the_last_one_of_the_requested_bar():
    # With gaps a value stands on one bar of the chart only, here on the second.
    on_the_second = (
        "static const std::int64_t when[] = {%dLL};\n"
        "static const double amount[] = {5.0};\n"
        'strategy.set_recorded_series("dividends|PF:A|gross|-|gaps_on|lookahead_off", '
        "when, amount, 1);\n") % (MIDNIGHT + 900_000)
    (read, stop), = _runs(PAID + '''once = request.dividends("PF:A", gaps = barmerge.gaps_on)
hourly = request.security(syminfo.tickerid, "60", paid)
hourlyOnce = request.security(syminfo.tickerid, "60", once)
''', "hourly hourlyOnce", PAID_ON_EACH + on_the_second, bars=QUARTERS)
    assert stop == ""
    assert read == {
        "hourly": "na na na 40 40 40 40 80 80 80 80 120",
        "hourlyOnce": "na na na 5 5 5 5 na na na na na"}


@pytest.mark.parametrize("symbol, owner", [
    pytest.param('input.symbol("PF:A", "Symbol")', "PF:A", id="an input"),
    pytest.param('input.string("PF", "Exchange") + ":A"', "PF:A", id="made of an input"),
    pytest.param("syminfo.tickerid", "PF:CHART", id="the symbol of the chart"),
    pytest.param('ticker.new("PF", "A")', "PF:A", id="a ticker id"),
])
def test_the_first_bar_of_a_request_knows_the_symbol_in_a_variable(symbol, owner):
    # The first bar of each request is worked out before the script's own lines run.
    (read, stop), = _runs(f'''symbol = {symbol}
paid = request.dividends(symbol)
same = request.security(syminfo.tickerid, "15", paid)
ahead = request.security(syminfo.tickerid, "60", paid, lookahead = barmerge.lookahead_on)
within = array.sum(request.security_lower_tf(syminfo.tickerid, "5", paid))
''', "same ahead within", PAID_ON_EACH.replace("PF:A", owner), bars=[(1, 1, 1, 1)] * 36, minutes=5)
    assert stop == ""
    # Three bars of five minutes make one of the chart.
    assert read == {
        "same": "10 20 30 40 50 60 70 80 90 100 110 120",
        "ahead": "40 40 40 40 80 80 80 80 120 120 120 120",
        "within": "30 60 90 120 150 180 210 240 270 300 330 360"}


@pytest.mark.parametrize("asked", [
    pytest.param("inBlock", id="made in a block"),
    pytest.param("byFunction", id="made by a function"),
    pytest.param("pick()", id="a function called in the request"),
])
def test_a_request_has_no_value_before_the_script_knows_the_symbol(asked):
    # Before the first bar ``wanted`` is empty, and a function would name the other share.
    other_share = (
        "static const double others[] = {%s};\n"
        'strategy.set_recorded_series("dividends|PF:B|gross|-|gaps_off|lookahead_off", '
        "opens, others, 12);\n") % ", ".join(["7.0"] * 12)
    (read, stop), = _runs(f'''wanted = input.string("A", "Share")
pick() => wanted == "A" ? "PF:A" : "PF:B"
inBlock = switch wanted
    "A" => "PF:A"
    => "PF:B"
byFunction = pick()
paid = request.dividends({asked})
same = request.security(syminfo.tickerid, "15", paid)
ahead = request.security(syminfo.tickerid, "60", paid, lookahead = barmerge.lookahead_on)
''', "same ahead", PAID_ON_EACH + other_share, bars=QUARTERS)
    assert stop == ""
    assert read == {
        "same": "na 20 30 40 50 60 70 80 90 100 110 120",
        "ahead": "na na na na 80 80 80 80 120 120 120 120"}


def test_an_earlier_value_in_another_request_is_that_of_the_requested_bar_before():
    # The hours have 40, 80 and 120, and each shows from its last bar on.
    (read, stop), = _runs(PAID + '''before = request.security(syminfo.tickerid, "60", paid[1])
filled = request.security(syminfo.tickerid, "60", nz(paid[1], 7))
change = request.security(syminfo.tickerid, "60", paid - paid[1])
later = request.security(syminfo.tickerid, "60", close > 5 ? paid[1] : 3.0)
''', "before filled change later", PAID_ON_EACH, bars=QUARTERS)
    assert stop == ""
    assert read == {
        "before": "na na na na na na na 40 40 40 40 80",
        "filled": "na na na 7 7 7 7 40 40 40 40 80",
        "change": "na na na na na na na 40 40 40 40 40",
        "later": "na na na 3 3 3 3 40 40 40 40 80"}


def test_an_earlier_value_without_a_recording_stops_the_run_only_where_it_is_read():
    (unread, on), (read, stop) = _runs(
        'limit = input.float(100, "Limit")\n' + PAID
        + 'later = request.security(syminfo.tickerid, "60", close > limit ? paid[1] : 3.0)\n',
        "later", "", 'strategy.set_input("Limit", "5");', bars=QUARTERS)
    assert (unread, on) == ({"later": "na na na 3 3 3 3 3 3 3 3 3"}, "")
    # The second hour closes at 8.
    assert read == {"later": "na na na 3 3 3 3"}
    assert "request.dividends" in stop and PINNED in stop


@pytest.mark.parametrize("paid, asked", [
    pytest.param(PAID, 'request.security(syminfo.tickerid, "60", paid[1], '
                       "lookahead = barmerge.lookahead_on)", id="lookahead"),
    pytest.param(PAID.replace(")", ", gaps = barmerge.gaps_on)"),
                 'request.security(syminfo.tickerid, "60", paid[1])', id="gaps"),
    pytest.param(PAID, 'array.sum(request.security_lower_tf(syminfo.tickerid, "5", paid[1]))',
                 id="bars within one of the chart"),
])
def test_an_earlier_value_that_no_chart_bar_tells_is_refused(paid, asked):
    # A value stands for each bar of the chart. The requested bar is worked out
    # before its last one, the value stands on an earlier one, or none has it.
    with pytest.raises(CompileError) as refused:
        transpile(HEAD + paid + f"v = {asked}\n" + TRADE)
    assert [(d.code, d.location.line) for d in refused.value.diagnostics] == [("PF-E3125", 4)]


def test_display_only_request_stays_na():
    cpp = transpile(HEAD + 'v = request.earnings(syminfo.tickerid)\nplot(v)\n'
                    'if bar_index % 2 == 0\n    strategy.entry("L", strategy.long)\n')
    assert "_pf_recorded" not in cpp


def _chart(engine, base, bars=120):
    feed = chart_feed_head(engine, base, bars)
    return feed, [int(line.split(",", 1)[0]) for line in feed.read_text().splitlines()[1:]]


def test_recorded_values_land_on_their_chart_bars(tmp_path_factory):
    engine = skip_unless_e2e_env()
    base = tmp_path_factory.mktemp("xe_recorded")
    feed, opens = _chart(engine, base)
    rows = [(opens[7], 1.65), (opens[40], -0.25), (opens[41], 2.5)]
    key = "earnings|BINANCE:ETHUSDT|actual|-|gaps_on|lookahead_off"
    work = base / "xe-recorded"
    build("// @pf-trace pf_v=v\n" + HEAD
          + 'v = request.earnings(syminfo.tickerid, earnings.actual, barmerge.gaps_on)\n'
          + TRADE, work)
    result = run(engine, work, feed, write_root(base, "xe-recorded", "BINANCE:ETHUSDT", "15",
                                               recorded={key: rows}))
    assert result.ok, result.error
    by_open = dict(rows)
    for chart_open in opens:
        assert same(result.trace[chart_open]["pf_v"], by_open.get(chart_open, float("nan")))
    # The key's symbol is the chart's: another chart reads another key.
    result = run(engine, work, feed, write_root(base / "f", "xe-recorded", "NYSE:F", "15",
                                               recorded={key: rows}), tickerid="NYSE:F")
    assert not result.ok and PINNED in result.error


def test_header_only_tape_reads_na_throughout(tmp_path_factory):
    """TradingView answers na on every bar (a crypto chart's earnings): the
    capture records a tape with no row, and the run reads na and books its
    trades without the value."""
    engine = skip_unless_e2e_env()
    base = tmp_path_factory.mktemp("xe_recorded_empty")
    feed, opens = _chart(engine, base)
    key = "earnings|BINANCE:ETHUSDT|actual|-|gaps_off|lookahead_off"
    work = base / "xe-recorded-empty"
    build("// @pf-trace pf_v=v\n" + HEAD + 'v = request.earnings(syminfo.tickerid)\n'
          + 'if bar_index % 2 == 0 and (na(v) or v > 0)\n    strategy.entry("L", strategy.long)\n'
          + 'if bar_index % 2 == 1\n    strategy.close("L")\n', work)
    result = run(engine, work, feed, write_root(base, "xe-recorded-empty", "BINANCE:ETHUSDT",
                                               "15", recorded={key: []}))
    assert result.ok, result.error
    assert all(values["pf_v"] != values["pf_v"] for values in result.trace.values())
    assert result.trades.count(b"Entry long") > 0


def test_missing_tape_stops_the_run_only_where_read(tmp_path_factory):
    """No series installed: binding the request is no read, so a script
    reading it only under an input left off runs; turned on, the run stops
    with the request named."""
    engine = skip_unless_e2e_env()
    base = tmp_path_factory.mktemp("xe_recorded_missing")
    feed, _ = _chart(engine, base)
    work = base / "xe-recorded-missing"
    build(HEAD + 'useEps = input.bool(false, "EPS")\n'
          'v = request.earnings(syminfo.tickerid)\n'
          'if bar_index % 2 == 0 and (not useEps or v > 0)\n    strategy.entry("L", strategy.long)\n'
          'if bar_index % 2 == 1\n    strategy.close("L")\n', work)
    assert run(engine, work, feed, None).ok
    result = run(engine, work, feed, None, inputs={"EPS": "true"}, tag="eps")
    assert not result.ok
    assert ("request.earnings(syminfo.tickerid) at line 4: " + PINNED) in result.error


@pytest.mark.parametrize("body", [
    # A helper's parameter, then a local, shadowing the global the key reads.
    'g(sym) => e > sym\nif g(1.0)\n    strategy.entry("L", strategy.long)\n',
    'f() =>\n    sym = 5.0\n    e > sym\nif f()\n    strategy.entry("L", strategy.long)\n',
])
def test_key_is_computed_where_the_request_is_evaluated(body):
    """A read of ``e`` tests the flag the request set where it was evaluated:
    it re-rendered the key in the read's scope, where ``sym`` named a float
    (the C++ did not compile)."""
    cpp = transpile(HEAD + 'sym = "NASDAQ:AAPL"\ne = request.earnings(sym)\n' + body)
    assert cpp.count('std::string("earnings|")') == 1
    compile_cpp(cpp, label="recorded-key-scope")


def test_read_in_a_helper_reads_the_key_the_request_was_evaluated_with(tmp_path_factory):
    """``f(sym) => e > 0 and sym != ""`` called with another symbol: the read
    of ``e`` checked that symbol's key, a false stop without its series."""
    engine = skip_unless_e2e_env()
    base = tmp_path_factory.mktemp("xe_recorded_scope")
    feed, opens = _chart(engine, base)
    key = "earnings|PF:A|actual|-|gaps_off|lookahead_off"
    work = base / "xe-recorded-scope"
    build(HEAD + 'sym = "PF:A"\ne = request.earnings(sym)\nf(sym) => e > 0 and sym != ""\n'
          'if bar_index % 2 == 0 and f("PF:B")\n    strategy.entry("L", strategy.long)\n'
          'if bar_index % 2 == 1\n    strategy.close("L")\n', work)
    rows = [(t, 1.0) for t in opens[::2]]
    result = run(engine, work, feed, write_root(base, "xe-recorded-scope", "BINANCE:ETHUSDT",
                                               "15", recorded={key: rows}))
    assert result.ok, result.error
    assert result.trades.count(b"Entry long") > 0
    result = run(engine, work, feed, None, tag="none")
    assert not result.ok and PINNED in result.error


def test_request_in_a_helper_a_request_expression_calls_keeps_the_deferred_refusal():
    """The payload evaluator runs the helper on the requested bars, where no
    chart bar's recorded value is: as when written in the expression."""
    result = transpile_full(HEAD + 'g() => request.earnings(syminfo.tickerid)\n'
                            'v = request.security(syminfo.tickerid, "D", g())\n' + TRADE)
    assert any(d.message.endswith("no data is pinned for this request; the run stops with an "
                                  "error where its value is read.")
               for d in result["diagnostics"]), [d.message for d in result["diagnostics"]]
    assert "_pf_recorded(" not in result["cpp"]
