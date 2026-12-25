"""``request.security`` of another symbol reads that symbol's pinned feed.

A request of another symbol whose value can reach a trade was a deferred
refusal: its first read stopped the run whatever data the run
was given. The engine now takes another symbol's bars as an instrument feed
installed before the run (``register_security_eval`` with the
run-time symbol key, ``strategy_set_symbol_feed``), so the codegen registers
such a request by its symbol string as the run computes it before the first
bar -- a literal, an input's getter, or a helper's parameter resolved on each
call path (``security_contexts``) -- and the payload runs on that symbol's
own bars: its history, ``ta.*`` state (``ta.ema`` seeded as TradingView seeds
it there), ``bar_index``, ``time_close`` and ``syminfo.*`` are the requested
context's. A symbol string equal to the chart's reads the chart. Where no
feed is installed the request registers nothing and its reads stop the run
with it named (item 4): never the chart's bars.

TradingView's behaviour is pinned by synthetic tapes kept outside this
repository (they carry TradingView's bars of other symbols): a TVC:DXY EMA
cross on US-listed stocks, BINANCE:BTCUSDT 1D and BINANCE:ETHUSDT.P 15, a TVC:VIX
240 ``ta.ema(close, 14)[1]`` lookahead_on strategy on US-listed stocks and
OANDA:XAUUSD 15, a gaps_on variant and the alignment witnesses
match trade for trade and bar for bar on the recorded captures. These tests
replay the same rules on generated bars, against an independent reckoning of
the merge rule: with lookahead off a chart bar sees the latest requested bar
closed by its own close, with lookahead on the latest opened by its open.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from pineforge_codegen import transpile, transpile_full
from tests._checked_ta_cpp import without_ordered_na_predicate
from tests._compile import _ENGINE_INC, compile_cpp
from tests._e2e import chart_feed_head, reference_codegen, skip_unless_e2e_env, transpile_json
from tests._legacy_cpp import legacy_symbol_key_cpp, legacy_tickerid_cpp, without_max_unfilled_orders
from tests._requests import FACTS, build, hourly, run, same, write_root


HEAD = '//@version=6\nstrategy("xe foreign", overlay = true)\n'
TRADE = ('if bar_index % 2 == 0 and c > 0\n    strategy.entry("L", strategy.long)\n'
         'if bar_index % 2 == 1\n    strategy.close("L")\n')
PINNED = "no data is pinned for this request, and its value was read"
M15, H1 = 15 * 60_000, 60 * 60_000


def _chart(engine: Path, base: Path, bars: int = 240) -> tuple[Path, list[int]]:
    feed = chart_feed_head(engine, base, bars)
    opens = [int(line.split(",", 1)[0]) for line in feed.read_text().splitlines()[1:]]
    return feed, opens


def _traced(names: str, body: str) -> str:
    return "".join(f"// @pf-trace pf_{n}={n}\n" for n in names.split(",")) + HEAD + body


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------

def test_registration_keys_the_symbol_string():
    cpp = transpile(HEAD + (
        'sym = input.symbol("PF:A", "Sym")\n'
        'skip = input.bool(true, "Skip invalid")\n'
        'c = request.security(sym, "60", close, ignore_invalid_symbol = skip)\n'
        'd = request.security("PF:B", timeframe.period, close, ignore_invalid_symbol = true)\n'
        + TRADE + 'if d > 0\n    strategy.close("L")\n'))
    assert 'const std::string _pf_symbol = get_input_string("Sym", std::string("PF:A"));' in cpp
    assert ('register_security_eval(0, _pf_symbol, "60", input_tf_, false, false, '
            'static_cast<bool>(get_input_bool("Skip invalid", true)));') in cpp
    assert 'const std::string _pf_symbol = std::string("PF:B");' in cpp
    assert ("register_security_eval(1, _pf_symbol, script_tf_, input_tf_, false, false, true);"
            in cpp)
    # The chart's own ticker id reads the chart: the same-symbol registration.
    assert 'if (_pf_symbol_is_chart(_pf_symbol)) {\n                register_security_eval(0, "60", input_tf_, false, false);' in cpp


def test_other_symbol_lookups_use_the_resolved_key():
    """The engine recognizes the chart. The feed lookup uses the key the
    engine resolves for both facts and feeds."""
    resolved = (
        "        const std::string _pf_symbol_key ="
        " pineforge::source::PineStrategyHost::resolve_symbol_key(symbol);\n"
        "        const auto facts = symbol_facts_.find(_pf_symbol_key);\n")
    cpp = transpile(_price_request())
    chart = cpp.split("    bool _pf_symbol_is_chart(", 1)[1].split("\n    }\n", 1)[0]
    data = cpp.split("    bool _pf_symbol_data_installed(", 1)[1].split("\n    }\n", 1)[0]
    # expectation corrected: key lookup -> names_chart_symbol, because the engine checks the chart.
    assert "pineforge::source::PineStrategyHost::names_chart_symbol(symbol)" in chart
    assert resolved in data
    assert "            if (feed.instrument != _pf_symbol_key || feed.tf != tf) continue;" in data
    # expectation corrected: 2 -> 1, because only the feed lookup needs the resolved key here.
    assert cpp.count("resolve_symbol_key(") == 1
    assert "symbol_facts_.find(symbol)" not in cpp and "feed.instrument != symbol" not in cpp
    chart_only = transpile(_price_request(symbol="syminfo.tickerid"))
    for text in ("_pf_symbol_is_chart", "_pf_symbol_data_installed",
                 "resolve_symbol_key", "_pf_symbol_key"):
        assert text not in chart_only, text


def test_chart_test_asks_the_engine_before_a_bare_ticker_reads_the_chart():
    """The engine decides whether the written name means the chart, including
    whether the chart is the main listing of a bare ticker."""
    old_line = "        return symbol == syminfo_.tickerid || symbol == syminfo_.ticker;"
    cpp = transpile(_price_request())
    chart = cpp.split("    bool _pf_symbol_is_chart(", 1)[1].split("\n    }\n", 1)[0]
    # expectation corrected: local comparisons -> names_chart_symbol, because the engine ignores case.
    assert chart == ("const std::string& symbol) const {\n"
                     "        return pineforge::source::PineStrategyHost::names_chart_symbol(symbol);")
    # expectation corrected: chart_reads_bare_ticker -> names_chart_symbol, because it handles both names.
    assert cpp.count("names_chart_symbol(") == 1
    legacy = legacy_symbol_key_cpp(cpp)
    old_chart = legacy.split("    bool _pf_symbol_is_chart(", 1)[1].split("\n    }\n", 1)[0]
    assert old_chart.endswith(
        "            return facts->second.canonical == syminfo_.tickerid;\n" + old_line)
    chart_only = transpile(_price_request(symbol="syminfo.tickerid"))
    # expectation corrected: chart_reads_bare_ticker -> names_chart_symbol, because it replaced the old call.
    assert "names_chart_symbol" not in chart_only
    assert legacy_symbol_key_cpp(chart_only) == without_max_unfilled_orders(chart_only)


def test_ticker_new_uses_plain_feed():
    body = 'c = request.security(ticker.new("X", "ABC", adjustment=adjustment.none), "60", close)\n'
    request, = transpile_full(HEAD + body + TRADE)["requests"]
    assert request["symbol"]["value"] == "X:ABC"


def _price_request(options="", *, symbol='"SYNTH:OTHER"'):
    return (HEAD + f'price = request.security({symbol}, timeframe.period, close{options})\n'
            'if price > open\n    strategy.entry("Sample", strategy.long)\n')


_POSITIONAL = ", barmerge.gaps_off, barmerge.lookahead_off, "
_IN_CAD = '_pf_sec_currency_0 = std::string("CAD");'


@pytest.mark.parametrize("options", [
    pytest.param(", currency = currency.CAD", id="keyword"),
    pytest.param(_POSITIONAL + "false, currency.CAD", id="seventh"),
])
def test_currency_forms_compile_through_the_checked_path(options):
    assert _IN_CAD in transpile(_price_request(options))


def _currency_record(options):
    records = transpile_full(_price_request(options), check_support=False)["requests"]
    assert len(records) == 1, records
    return records[0]


@pytest.mark.parametrize("ignore", [False, True])
def test_currency_key_normalizes_named_and_seventh_positional_forms(ignore):
    flag = str(ignore).lower()
    named = _currency_record((", ignore_invalid_symbol = true" if ignore else "")
                             + ", currency = currency.CAD")
    positional = _currency_record(_POSITIONAL + flag + ", currency.CAD")
    assert named["ignore_invalid_symbol"] is positional["ignore_invalid_symbol"] is ignore
    assert named["key"] == positional["key"]
    assert json.loads(named["key"])["currency"] == named["currency"] == {
        "kind": "literal", "value": "CAD",
    }


def test_currency_key_separates_targets_on_one_request():
    source = (HEAD + 'priceIn(string unit) => '
              'request.security("SYNTH:OTHER", timeframe.period, close, currency = unit)\n'
              'if priceIn(currency.CAD) > priceIn(currency.CHF)\n'
              '    strategy.entry("Sample", strategy.long)\n')
    records = transpile_full(source, check_support=False)["requests"]
    assert len(records) == 2, records
    first, second = records
    assert first["key"] != second["key"]
    a, b = json.loads(first["key"]), json.loads(second["key"])
    assert {a.pop("currency")["value"], b.pop("currency")["value"]} == {"CAD", "CHF"}
    assert a == b


def test_currency_key_distinguishes_barmerge_fields_from_builtin_flags():
    request = ('request.security("SYNTH:OTHER", timeframe.period, close, '
               'gaps = barmerge.gaps_on, lookahead = barmerge.lookahead_on, '
               'currency = currency.CAD)')
    source = (HEAD + 'type MergeFlags\n    bool gaps_on\n    bool lookahead_on\n'
              f'fromFlags(MergeFlags barmerge) => {request}\n'
              'fromRecord = fromFlags(MergeFlags.new(false, false))\n'
              f'fromNamespace = {request}\n'
              'if fromRecord > fromNamespace\n    strategy.entry("Sample", strategy.long)\n')
    records = transpile_full(source, check_support=False)["requests"]
    assert len(records) == 2, records
    bound, builtin = (json.loads(record["key"]) for record in records)
    for flag in ("gaps", "lookahead"):
        assert builtin[flag] is True
        assert bound[flag] == [
            "MemberAccess", ["member", f"{flag}_on"],
            ["object", ["Identifier", ["name", "barmerge"]]],
        ]


def test_record_merge_fields_follow_the_bound_parameter_not_its_name():
    def bound(name):
        source = (HEAD + 'type MergeFlags\n    bool gaps_on\n    bool lookahead_on\n'
                  f'fromFlags(MergeFlags {name}) => request.security("SYNTH:OTHER", '
                  f'timeframe.period, close, gaps = {name}.gaps_on, '
                  f'lookahead = {name}.lookahead_on, currency = currency.CAD)\n'
                  'fromRecord = fromFlags(MergeFlags.new(false, false))\n'
                  'if fromRecord > 0\n    strategy.entry("Sample", strategy.long)\n')
        record, = transpile_full(source, check_support=False)["requests"]
        key = json.loads(record.pop("key"))
        # The key spells each field read; only the parameter's name differs.
        for flag in ("gaps", "lookahead"):
            assert key.pop(flag) == [
                "MemberAccess", ["member", f"{flag}_on"],
                ["object", ["Identifier", ["name", name]]],
            ]
        return record, key

    assert bound("flags") == bound("barmerge")


def test_omitted_currency_keeps_base_key_descriptor_and_cpp(tmp_path):
    sha = "00a69bf9e65733c5f8c711df000e1fca01bfebba"
    reference = reference_codegen(sha)
    if reference is None:
        pytest.skip(f"NOT COMPARED: expected reference {sha}; checkout unavailable")
    source = _price_request()
    pine = tmp_path / "price.pine"
    pine.write_text(source, encoding="utf-8")
    base = transpile_json(pine, root=reference)
    assert base["ok"], base["diagnostics"]
    result = transpile_full(source)
    record, = result["requests"]
    assert (record["symbol"], record["timeframe"]) == (
        {"kind": "literal", "value": "SYNTH:OTHER"}, {"kind": "chart"},
    )
    assert json.dumps(result["requests"]) == json.dumps(base["requests"])
    cpp = legacy_symbol_key_cpp(legacy_tickerid_cpp(result["cpp"]))
    assert without_ordered_na_predicate(cpp).encode("utf-8") == base["cpp"].encode("utf-8")


def test_currency_target_reaches_emitted_registration():
    cpp = transpile(_price_request(", currency = currency.CAD", symbol="syminfo.tickerid"))
    assert _IN_CAD in cpp


def test_sixth_argument_sets_ignore_invalid_symbol_without_currency():
    def registration(argument):
        # A non-default switch arm retains its foreign feed registration
        # when the checker warns about the sixth positional argument.
        source = (HEAD + 'price = switch\n'
                  '    close > open => request.security("SYNTH:OTHER", timeframe.period, close'
                  f'{_POSITIONAL}{argument})\n'
                  '    => close\n'
                  'if price > open\n    strategy.entry("Sample", strategy.long)\n')
        return [line.strip() for line in transpile(source).splitlines()
                if "register_security_eval(0, _pf_symbol," in line]

    named = registration("ignore_invalid_symbol = true")
    assert named == [
        "register_security_eval(0, _pf_symbol, script_tf_, input_tf_, false, false, true);"
    ]
    assert registration("true") == named


def test_helper_symbols_are_contexts_per_call_path():
    """Three symbols through three helper levels at two timeframes are six
    contexts, each registered with its own symbol string and timeframe (the
    analyzer's call-site clones told the calls apart by timeframe only, and
    every symbol read one context)."""
    result = transpile_full(HEAD + (
        'vix = input.symbol("PF:V", "VIX")\ndxy = input.symbol("PF:D", "DXY")\n'
        'usdt = input.symbol("PF:U", "USDT")\n'
        'mainTf = input.timeframe("240", "Main")\nconfTf = input.timeframe("60", "Confirm")\n'
        'pack() =>\n    m = ta.ema(close, 3)\n    [close[1], m[1]]\n'
        'htf(sym, tf) => request.security(sym, tf, pack(), lookahead = barmerge.lookahead_on)\n'
        'state(sym, tf) =>\n    [c, m] = htf(sym, tf)\n    c > m ? 1 : -1\n'
        'regime(sym) => state(sym, mainTf) + state(sym, confTf)\n'
        'c = regime(vix) + regime(dxy) + regime(usdt)\n' + TRADE))
    cpp = result["cpp"]
    keys = re.findall(r'const std::string _pf_symbol = get_input_string\("(\w+)"', cpp)
    assert sorted(keys) == ["DXY", "DXY", "USDT", "USDT", "VIX", "VIX"]
    registrations = re.findall(
        r'register_security_eval\(\d+, _pf_symbol, get_input_string\("(Main|Confirm)"', cpp)
    assert sorted(registrations) == ["Confirm"] * 3 + ["Main"] * 3


@pytest.mark.parametrize("symbol", ["syminfo.tickerid", '"PF:A"'])
def test_helper_returning_a_requested_tuple_returns_the_tuple(symbol):
    """``htf(sym, tf) => request.security(sym, tf, pack())`` returns the
    requested tuple, which its callers destructure. It was declared to
    return a double, which did not compile, for the chart's symbol too."""
    cpp = transpile(HEAD + (
        'pack() =>\n    m = ta.ema(close, 3)\n    [close[1], m[1]]\n'
        'htf(sym, tf) => request.security(sym, tf, pack(), lookahead = barmerge.lookahead_on)\n'
        'state(sym, tf) =>\n    [c, m] = htf(sym, tf)\n    c > m ? 1 : -1\n'
        f'c = state({symbol}, "60")\n' + TRADE))
    assert "std::tuple<double, double> htf_cs0(std::string sym, std::string tf) {" in cpp
    compile_cpp(cpp, label=f"helper-requested-tuple-{symbol}")


def test_symbol_only_the_run_knows_is_asked_for_where_the_line_is_reached():
    """A symbol no registration computes before the first bar (a series on
    one call path) registers nothing: the request is opened with the text the
    call hands over (``tests/test_request_symbol_by_bar.py`` reads the
    values), and its missing bars stop the run where the value is read."""
    result = transpile_full(HEAD + (
        'f(sym) => request.security(sym, "60", close)\n'
        'c = f(close > open ? "PF:A" : "PF:B")\n' + TRADE))
    assert not any("no data is pinned" in d.message for d in result["diagnostics"])
    assert "register_security_eval(" not in result["cpp"]
    assert "_runtime_request_0(sym, " in result["cpp"]
    # An unresolved symbol has no literal; the catalog supplies its line suffix.
    call = 'request.security(sym, \\"60\\", ...)'
    assert f'_PF_OTHER_SYMBOL_STOP("request.security", nullptr, "{call}", 3, "{call} at line 3: {PINNED}")' in result["cpp"]


@pytest.mark.parametrize("body", [
    'var string tf = "60"\nif bar_index > 10\n    tf := "240"\n'
    'c = request.security("PF:A", tf, close)\n',
    'tf = close > open ? "60" : "240"\nc = request.security("PF:A", tf, close)\n',
    'f(s, t) => request.security(s, t, close)\nvar string tf = "60"\n'
    'if bar_index > 10\n    tf := "240"\nc = f("PF:A", tf)\n',
])
def test_timeframe_only_the_run_knows_is_asked_for_where_the_line_is_reached(body):
    """Registration reads the timeframe before the first bar, where a
    ``var`` or reassigned name holds its default: a request registered then
    would keep the chart's timeframe. It is opened with the timeframe its
    line finds (``tests/test_request_symbol_by_bar.py`` reads the values)."""
    result = transpile_full(HEAD + body + TRADE)
    assert not any("no data is pinned" in d.message for d in result["diagnostics"])
    assert "register_security_eval(" not in result["cpp"]
    assert "_runtime_request_0(" in result["cpp"]


def test_a_request_through_a_helper_in_another_one_reads_a_feed_too():
    """A request in a helper another request's expression calls runs inside
    that request's evaluator, like one written in the expression: each reads
    its own symbol's feed."""
    result = transpile_full(HEAD + 'g() => request.security("PF:B", "60", close)\n'
                            'c = request.security("PF:A", "240", g())\n' + TRADE)
    # expectation corrected: neither read a feed -> both do, because a request inside
    # another one runs on the bars of that one now, whichever symbol they have.
    assert not [d.message for d in result["diagnostics"] if "no data is pinned" in d.message]
    assert [(entry["symbol"]["value"], entry["timeframe"]["value"])
            for entry in result["requests"]] == [("PF:B", "60"), ("PF:A", "240")]
    compile_cpp(result["cpp"], label="a request through a helper in another symbol's request")


def test_ticker_inherit_names_its_symbol_second():
    """``ticker.inherit(from_tickerid, symbol)`` is ``symbol``'s ticker: it
    was read as the chart's, its first argument."""
    cpp = transpile(HEAD + 'c = request.security(ticker.inherit(syminfo.tickerid, "PF:A"), '
                    '"60", close)\n' + TRADE)
    assert 'const std::string _pf_symbol = std::string("PF:A");' in cpp
    cpp = transpile(HEAD + 'c = request.security(ticker.inherit(syminfo.tickerid), "60", close)\n'
                    + TRADE)
    assert "_pf_symbol" not in cpp


# ---------------------------------------------------------------------------
# The payload runs in the requested context
# ---------------------------------------------------------------------------

def _visible(feed, chart_open: int, lookahead: bool) -> int | None:
    """TradingView's merge rule: the latest requested bar closed by the chart
    bar's close (lookahead off), or opened by its open (lookahead on)."""
    seen = None
    for i, (open_ms, close_ms, _) in enumerate(feed.bars):
        if (open_ms <= chart_open) if lookahead else (close_ms <= chart_open + M15):
            seen = i
    return seen


def _sma_seeded_ema(closes: list[float], length: int) -> list[float]:
    out, value, alpha = [], None, 2 / (length + 1)
    for i, x in enumerate(closes):
        if i < length - 1:
            out.append(float("nan"))
            continue
        value = sum(closes[i - length + 1:i + 1]) / length if value is None else (
            alpha * x + (1 - alpha) * value)
        out.append(value)
    return out


@pytest.mark.parametrize("lookahead", [False, True])
def test_payload_runs_on_the_symbols_own_bars(tmp_path_factory, lookahead):
    engine = skip_unless_e2e_env()
    base = tmp_path_factory.mktemp("xe_context")
    feed_path, opens = _chart(engine, base)
    # Two requested bars before the chart's first: the context's history.
    other = hourly("PF:A", opens[0] - 2 * H1, 70, skip=frozenset({20, 21}))
    flag = "barmerge.lookahead_on" if lookahead else "barmerge.lookahead_off"
    source = _traced("c,s,e,bi,tc,mt,c1", (
        f'[c, s, e, bi, tc, mt, c1] = request.security("PF:A", "60", [close, ta.sma(close, 3), '
        f'ta.ema(close, 3), bar_index, time_close, syminfo.mintick, close[1]], lookahead = {flag})\n'
        + TRADE))
    work = base / "xe-context"
    build(source, work)
    # The stated start keeps the two earlier bars as the context's history.
    result = run(engine, work, feed_path, write_root(base, "xe-context", "BINANCE:ETHUSDT", "15",
                                                    [other]), start_ms=other.bars[0][0])
    assert result.ok, result.error
    closes = [bar[2] for bar in other.bars]
    ema = _sma_seeded_ema(closes, 3)
    nan = float("nan")
    checked = 0
    for chart_open in opens:
        got = result.trace[chart_open]
        i = _visible(other, chart_open, lookahead)
        want = ({"c": nan, "s": nan, "e": nan, "bi": nan, "tc": nan, "mt": nan, "c1": nan}
                if i is None else
                {"c": closes[i], "s": sum(closes[i - 2:i + 1]) / 3 if i >= 2 else nan,
                 "e": ema[i], "bi": float(i), "tc": float(other.bars[i][1]),
                 "mt": FACTS["mintick"], "c1": closes[i - 1] if i >= 1 else nan})
        for name, value in want.items():
            assert same(got[f"pf_{name}"], value), (chart_open, name, got[f"pf_{name}"], value)
        checked += 1
    assert checked == len(opens)


def test_a_variable_of_the_symbols_facts_has_the_requested_ones(tmp_path_factory):
    """``tick`` is worked out for the requested symbol, too, and inside a
    built-in call as well as by itself."""
    engine = skip_unless_e2e_env()
    base = tmp_path_factory.mktemp("xe_facts")
    feed_path, opens = _chart(engine, base)
    other = hourly("PF:A", opens[0] - 2 * H1, 70)
    source = _traced("own,c,filled,twice,text", (
        'tick = syminfo.mintick\ntwo = tick * 2\nown = nz(tick)\n'
        '[c, filled, twice, text] = request.security("PF:A", "60", [tick, nz(tick), '
        'math.max(two, 0), str.tostring(tick) == "0.25" ? 1 : 0])\n' + TRADE))
    work = base / "xe-facts"
    build(source, work)
    result = run(engine, work, feed_path, write_root(base, "xe-facts", "BINANCE:ETHUSDT", "15",
                                                    [other]), start_ms=other.bars[0][0])
    assert result.ok, result.error
    last = result.trace[opens[-1]]
    assert FACTS["mintick"] == 0.25 != last["pf_own"]
    assert [last[f"pf_{name}"] for name in ("c", "filled", "twice", "text")] == [0.25, 0.25, 0.5, 1]


def test_gaps_on_reads_na_between_bars_and_keeps_the_payload_history(tmp_path_factory):
    """gaps_on: a chart bar the feed hands nothing reads na, and the
    requested context's own history carries on across it (``close[1]`` is
    the previous requested bar, never na for being on a gap)."""
    engine = skip_unless_e2e_env()
    base = tmp_path_factory.mktemp("xe_gaps")
    feed_path, opens = _chart(engine, base)
    other = hourly("PF:A", opens[0], 60)
    source = _traced("c,d", (
        '[c, d] = request.security("PF:A", "60", [close, close - close[1]], '
        'gaps = barmerge.gaps_on)\n' + 'if not na(d) and d > 0\n'
        '    strategy.entry("L", strategy.long)\n' + 'if not na(d) and d < 0\n'
        '    strategy.close("L")\n'))
    work = base / "xe-gaps"
    build(source, work)
    result = run(engine, work, feed_path, write_root(base, "xe-gaps", "BINANCE:ETHUSDT", "15",
                                                    [other]))
    assert result.ok, result.error
    closes = [bar[2] for bar in other.bars]
    last = None
    for chart_open in opens:
        i = _visible(other, chart_open, False)
        got = result.trace[chart_open]
        if i is None or i == last:
            assert same(got["pf_c"], float("nan")) and same(got["pf_d"], float("nan"))
        else:
            assert same(got["pf_c"], closes[i])
            assert same(got["pf_d"], closes[i] - closes[i - 1] if i >= 1 else float("nan"))
        last = i


def test_helper_contexts_read_like_direct_requests(tmp_path_factory):
    """Two symbols through two helper levels at two timeframes read exactly
    what the four direct requests read, and an input override of a symbol
    registers the overriding string."""
    engine = skip_unless_e2e_env()
    base = tmp_path_factory.mktemp("xe_paths")
    feed_path, opens = _chart(engine, base)
    feeds = [hourly(sym, opens[0], count, minutes)
             for sym in ("PF:A", "PF:B") for minutes, count in ((60, 70), (240, 20))]
    prelude = ('symA = input.symbol("PF:A", "A")\nsymB = input.symbol("PF:B", "B")\n'
               'mainTf = input.timeframe("240", "Main")\nconfTf = input.timeframe("60", "Confirm")\n')
    helpers = _traced("a1,a2,b1,b2", prelude + (
        'htf(sym, tf) => request.security(sym, tf, close - ta.sma(close, 2))\n'
        'state(sym, tf) => htf(sym, tf)\n'
        'regime(sym) => [state(sym, mainTf), state(sym, confTf)]\n'
        '[a1, a2] = regime(symA)\n[b1, b2] = regime(symB)\nc = a1 + a2 + b1 + b2\n' + TRADE))
    direct = _traced("a1,a2,b1,b2", prelude + ''.join(
        f'{name} = request.security({sym}, {tf}, close - ta.sma(close, 2))\n'
        for name, sym, tf in (("a1", "symA", "mainTf"), ("a2", "symA", "confTf"),
                              ("b1", "symB", "mainTf"), ("b2", "symB", "confTf")))
        + 'c = a1 + a2 + b1 + b2\n' + TRADE)
    runs = {}
    for key, source in (("xe-helpers", helpers), ("xe-direct", direct)):
        build(source, base / key)
        root = write_root(base, key, "BINANCE:ETHUSDT", "15", feeds)
        runs[key] = run(engine, base / key, feed_path, root)
        runs[key + "-b"] = run(engine, base / key, feed_path, root,
                               inputs={"A": "PF:B"}, tag="b")
    for key in runs:
        assert runs[key].ok, runs[key].error
    finite = 0
    for chart_open in opens:
        for name in ("a1", "a2", "b1", "b2"):
            h = runs["xe-helpers"].trace[chart_open][f"pf_{name}"]
            assert same(h, runs["xe-direct"].trace[chart_open][f"pf_{name}"]), (chart_open, name)
            finite += h == h
            # With A overridden to PF:B, A's contexts read B's bars.
            if name.startswith("a"):
                b = runs["xe-helpers"].trace[chart_open][f"pf_b{name[1]}"]
                assert same(runs["xe-helpers-b"].trace[chart_open][f"pf_{name}"], b)
    assert finite > len(opens)
    assert runs["xe-helpers"].trades == runs["xe-direct"].trades


def test_helper_copies_keep_their_locals_history_apart(tmp_path_factory):
    """A helper copied per symbol copies its locals too (``v`` is
    ``v__pfctx1`` in the copy): the analyzer keeps one history buffer per
    callable local name, and refused the copy's ``v[1]``."""
    engine = skip_unless_e2e_env()
    base = tmp_path_factory.mktemp("xe_copies")
    feed_path, opens = _chart(engine, base)
    feeds = [hourly(sym, opens[0] + i * 7 * M15, 70) for i, sym in enumerate(("PF:A", "PF:B"))]
    helper = _traced("c", 'f(sym) =>\n    v = request.security(sym, "60", close)\n'
                          '    w = close * 2\n    v - v[1] + w[1]\n'
                          'c = f("PF:A") - f("PF:B")\n' + TRADE)
    direct = _traced("c", 'a = request.security("PF:A", "60", close)\n'
                          'b = request.security("PF:B", "60", close)\nw = close * 2\n'
                          'c = (a - a[1] + w[1]) - (b - b[1] + w[1])\n' + TRADE)
    runs = {}
    for key, source in (("xe-copies", helper), ("xe-copies-direct", direct)):
        build(source, base / key)
        runs[key] = run(engine, base / key, feed_path,
                        write_root(base, key, "BINANCE:ETHUSDT", "15", feeds))
        assert runs[key].ok, runs[key].error
    for chart_open in opens:
        assert same(runs["xe-copies"].trace[chart_open]["pf_c"],
                    runs["xe-copies-direct"].trace[chart_open]["pf_c"]), chart_open
    assert sum(v["pf_c"] == v["pf_c"] for v in runs["xe-copies"].trace.values()) > 100
    assert runs["xe-copies"].trades == runs["xe-copies-direct"].trades


@pytest.mark.parametrize("symbol", ["aaa:xxx", "xxx"], ids=["lowercase-id", "lowercase-ticker"])
def test_lowercase_chart_symbol_reads_the_chart(tmp_path, symbol):
    """AAA:XXX is the main listing of XXX. Neither spelling needs another feed."""
    engine = skip_unless_e2e_env()
    chart = hourly("AAA:XXX", 1_800_000_000_000, 6, minutes=15)
    path = tmp_path / "chart.csv"
    path.write_text("timestamp,open,high,low,close,volume\n" + "".join(
        f"{at},{price},{price},{price},{price},10\n" for at, _, price in chart.bars))
    work = tmp_path / "chart-symbol"
    build(_traced("c", f'c = request.security("{symbol}", timeframe.period, close)\n' + TRADE),
          work)
    result = run(engine, work, path, None, tickerid=chart.symbol,
                 inputs={"input_tf": chart.timeframe, "script_tf": chart.timeframe})
    assert result.ok, f"NOT COMPARED: expected success; got {result.error}"
    # At the chart's own timeframe each bar sees its own close.
    opens = {at for at, _, _ in chart.bars}
    assert result.trace.keys() == opens, (
        f"NOT COMPARED: expected chart opens {opens}; got {set(result.trace)}")
    for at, _, price in chart.bars:
        assert same(result.trace[at]["pf_c"], price), (at, result.trace[at], price)


def test_chart_symbol_string_reads_the_chart(tmp_path_factory):
    """A literal equal to the chart's ticker id reads the chart, as
    ``syminfo.tickerid`` does: no feed is needed."""
    engine = skip_unless_e2e_env()
    base = tmp_path_factory.mktemp("xe_chart")
    feed_path, opens = _chart(engine, base)
    runs = {}
    for key, symbol in (("xe-literal", '"BINANCE:ETHUSDT"'), ("xe-tickerid", "syminfo.tickerid")):
        build(_traced("c", f'c = request.security({symbol}, "60", ta.sma(close, 2))\n' + TRADE),
              base / key)
        runs[key] = run(engine, base / key, feed_path, None)
        assert runs[key].ok, runs[key].error
    assert runs["xe-literal"].trace == runs["xe-tickerid"].trace
    assert any(v["pf_c"] == v["pf_c"] for v in runs["xe-literal"].trace.values())


def test_invalid_symbol_reads_na_under_ignore_invalid_symbol(tmp_path_factory):
    engine = skip_unless_e2e_env()
    base = tmp_path_factory.mktemp("xe_invalid")
    feed_path, _ = _chart(engine, base)
    for key, flag in (("xe-ignore", "true"), ("xe-strict", "false")):
        build(_traced("c", f'c = request.security("PF:GONE", "60", close, '
                           f'ignore_invalid_symbol = {flag})\n' + TRADE), base / key)
        result = run(engine, base / key, feed_path,
                     write_root(base, key, "BINANCE:ETHUSDT", "15", symbols={"PF:GONE": None}))
        if flag == "true":
            assert result.ok, result.error
            assert all(v["pf_c"] != v["pf_c"] for v in result.trace.values())
        else:
            assert not result.ok and "symbol 'PF:GONE' is invalid" in result.error


@pytest.mark.parametrize("argument, goes_on", [
    pytest.param(", ignore_invalid_symbol = true", True, id="true"),
    pytest.param(", ignore_invalid_symbol = false", False, id="false"),
    pytest.param("", False, id="omitted"),
])
def test_invalid_symbol_gives_empty_arrays_under_ignore_invalid_symbol(
        tmp_path_factory, argument, goes_on):
    """The engine's header, on the registration of an array: "Ignoring an
    invalid symbol gives the same empty array as an interval without bars.\""""
    engine = skip_unless_e2e_env()
    base = tmp_path_factory.mktemp("xe_invalid_array")
    feed_path, opens = _chart(engine, base)
    work = base / "xe-invalid-array"
    build(_traced("count", f'arr = request.security_lower_tf("PF:GONE", "5", close{argument})\n'
                           'count = array.size(arr)\n'
                           'c = count > 0 ? array.get(arr, 0) : 1.0\n' + TRADE), work)
    result = run(engine, work, feed_path,
                 write_root(base, work.name, "BINANCE:ETHUSDT", "15", symbols={"PF:GONE": None}),
                 inputs={"input_tf": "15", "script_tf": "15"})
    if goes_on:
        assert result.ok, result.error
        # A symbol without bars puts none into any chart bar: 0 elements on each.
        assert result.trace == {at: {"pf_count": 0.0} for at in opens}
    else:
        assert not result.ok and "symbol 'PF:GONE' is invalid" in result.error


# ---------------------------------------------------------------------------
# No feed installed (item 4): never the chart's bars
# ---------------------------------------------------------------------------

def test_missing_feed_stops_the_run_where_its_value_is_read(tmp_path_factory):
    engine = skip_unless_e2e_env()
    base = tmp_path_factory.mktemp("xe_missing")
    feed_path, _ = _chart(engine, base)
    work = base / "xe-missing"
    build(HEAD + 'c = request.security("PF:A", "60", close)\n' + TRADE, work)
    for root in (None, write_root(base, "xe-missing", "BINANCE:ETHUSDT", "15",
                                  [hourly("PF:A", 0, 3, 240, timeframe="240")])):
        # Unset, or a feed of the symbol at another timeframe only.
        result = run(engine, work, feed_path, root)
        assert not result.ok
        assert (f'request.security("PF:A", "60", ...) at line 3: {PINNED}') in result.error


def test_missing_feed_read_only_in_a_branch_never_taken_runs(tmp_path_factory):
    """Binding the request is no read: a script reading it only under an
    input left off runs, with no feed and no chart bars in its place."""
    engine = skip_unless_e2e_env()
    base = tmp_path_factory.mktemp("xe_untaken")
    feed_path, _ = _chart(engine, base)
    work = base / "xe-untaken"
    build(HEAD + ('useMacro = input.bool(false, "Macro")\n'
                  'm = request.security("PF:A", "60", close)\n'
                  'if bar_index % 2 == 0 and (not useMacro or m > 0)\n'
                  '    strategy.entry("L", strategy.long)\n'
                  'if bar_index % 2 == 1\n    strategy.close("L")\n'), work)
    assert run(engine, work, feed_path, None).ok
    result = run(engine, work, feed_path, None, inputs={"Macro": "true"},
                 tag="macro")
    assert not result.ok and PINNED in result.error


def test_symbol_that_can_select_another_never_reads_the_chart_for_it(tmp_path_factory):
    """``useOther ? "PF:A" : syminfo.tickerid`` read the chart's bars for
    both arms. Its value reaching a trade, it now registers by the string
    the run computes: the chart's arm reads the chart, PF:A's its feed, and
    with no feed PF:A's reads stop the run."""
    engine = skip_unless_e2e_env()
    base = tmp_path_factory.mktemp("xe_alternate")
    feed_path, opens = _chart(engine, base)
    body = ('useOther = input.bool(false, "Other")\n'
            'c = request.security(useOther ? "PF:A" : syminfo.tickerid, "60", close)\n' + TRADE)
    result = transpile_full(HEAD + body)
    assert any("its symbol can select another symbol" in d.message
               for d in result["diagnostics"])
    other = hourly("PF:A", opens[0], 70)
    runs = {}
    for key, source in (("xe-alternate", _traced("c", body)),
                        ("xe-chart", _traced("c", body.replace(
                            'useOther ? "PF:A" : syminfo.tickerid', "syminfo.tickerid")))):
        build(source, base / key)
        runs[key] = run(engine, base / key, feed_path, None)
        assert runs[key].ok, runs[key].error
    assert runs["xe-alternate"].trace == runs["xe-chart"].trace
    work = base / "xe-alternate"
    missing = run(engine, work, feed_path, None, inputs={"Other": "true"}, tag="other")
    assert not missing.ok and PINNED in missing.error
    fed = run(engine, work, feed_path, write_root(base, "xe-alternate", "BINANCE:ETHUSDT", "15",
                                                 [other]), inputs={"Other": "true"}, tag="fed")
    assert fed.ok, fed.error
    closes = [bar[2] for bar in other.bars]
    for chart_open in opens:
        i = _visible(other, chart_open, False)
        assert same(fed.trace[chart_open]["pf_c"], float("nan") if i is None else closes[i])


def test_ticker_arm_of_a_symbol_that_can_select_another_reads_the_chart(tmp_path_factory):
    """Registration computes ``syminfo.ticker`` as the chart's ticker
    ("ETHUSDT"), which reads the chart as ``syminfo.tickerid`` does: it was
    compared with the ticker id only, and stopped the run."""
    engine = skip_unless_e2e_env()
    base = tmp_path_factory.mktemp("xe_alternate_ticker")
    feed_path, _ = _chart(engine, base)
    runs = {}
    for key, symbol in (("xe-alt-ticker", 'useOther ? "PF:A" : syminfo.ticker'),
                        ("xe-alt-chart", "syminfo.tickerid")):
        build(_traced("c", 'useOther = input.bool(false, "Other")\n'
                           f'c = request.security({symbol}, "60", close)\n' + TRADE), base / key)
        runs[key] = run(engine, base / key, feed_path, None)
        assert runs[key].ok, runs[key].error
    assert runs["xe-alt-ticker"].trace == runs["xe-alt-chart"].trace


def test_symbol_that_can_select_the_chart_through_a_helper_reads_what_the_run_names():
    """``f(useOther ? "PF:A" : mysym)``, ``mysym`` a ``var`` (no value before
    the first bar): registration cannot key it. The request read the chart's
    bars for both arms; it is opened with the text that comes, the chart's
    reading the chart (``tests/test_request_symbol_by_bar.py``)."""
    result = transpile_full(HEAD + 'useOther = input.bool(false, "Other")\n'
                            'var string mysym = syminfo.tickerid\n'
                            'f(s) => request.security(s, "60", close)\n'
                            'c = f(useOther ? "PF:A" : mysym)\n' + TRADE)
    assert any("its symbol can select another symbol" in d.message for d in result["diagnostics"])
    assert not any("alternate symbol" in d.message or "no data is pinned" in d.message
                   for d in result["diagnostics"])
    assert "_runtime_request_0(s, " in result["cpp"]
    assert '_PF_OTHER_SYMBOL_STOP("request.security",' in result["cpp"]


def test_reassigned_tuple_request_stops_where_it_is_evaluated(tmp_path_factory):
    """``[a, b] = request.security(...)`` with ``a := a * 2``: evaluating the
    request is its read. The tuple emitter never visited the request, so a
    missing feed read na silently."""
    engine = skip_unless_e2e_env()
    base = tmp_path_factory.mktemp("xe_tuple_reassigned")
    feed_path, opens = _chart(engine, base)
    work = base / "xe-tuple"
    build(HEAD + '[a, b] = request.security("PF:A", "60", [close, open])\na := a * 2\n'
          'c = a - b\n' + TRADE, work)
    result = run(engine, work, feed_path, None)
    assert not result.ok
    assert f'request.security("PF:A", "60", ...) at line 3: {PINNED}' in result.error
    fed = run(engine, work, feed_path, write_root(base, "xe-tuple", "BINANCE:ETHUSDT", "15",
                                                 [hourly("PF:A", opens[0], 70)]), tag="fed")
    assert fed.ok, fed.error


def _lower_tf_registration_lacks_symbol() -> bool:
    if _ENGINE_INC is None:
        return False
    header = _ENGINE_INC / "pineforge/source/pine_strategy_host.hpp"
    if not header.is_file():
        return False
    source = re.sub(r"//[^\n]*|/\*.*?\*/", " ", header.read_text(encoding="utf-8"), flags=re.S)
    declarations = re.findall(r"\bvoid\s+register_security_lower_tf_eval\s*\(([^()]*)\)", source)
    return {params.count(",") + 1 for params in declarations} == {3}


def test_lower_tf_request_of_another_symbol_never_reads_the_chart(tmp_path_factory):
    """The selected symbol supplies the array; a missing feed stops its first read.
    Nobody handed in finer bars of the chart, so its own symbol gives an empty array."""
    body = ('arr = request.security_lower_tf("AAA:YYY", "5", close)\n'
            'c = array.size(arr) > 0 ? array.get(arr, 0) : 0.0\n' + TRADE)
    result = transpile_full(HEAD + body)
    assert any(d.message == 'request.security_lower_tf("AAA:YYY", "5", ...) at line 3: '
                            "another symbol's bars, read from the feed the requests manifest "
                            "pins for it; with none installed, the run stops with an error "
                            "where its value is read." for d in result["diagnostics"])
    choice = ('useOther = input.bool(false, "Other")\n'
              + body.replace('"AAA:YYY"', 'useOther ? "AAA:YYY" : syminfo.tickerid'))
    either = transpile_full(HEAD + choice)
    assert any("registered by the string the run computes" in d.message
               for d in either["diagnostics"])
    assert "if (_pf_sec_missing_0)" in either["cpp"]
    engine = skip_unless_e2e_env()
    base = tmp_path_factory.mktemp("xe_lower_tf")
    chart = hourly("AAA:XXX", 1_800_000_000_000, 6, minutes=15)
    feed_path = base / "chart.csv"
    feed_path.write_text("timestamp,open,high,low,close,volume\n" + "".join(
        f"{at},12,12,12,12,10\n" for at, _, _ in chart.bars))
    other = hourly("AAA:YYY", chart.bars[0][0], 9, minutes=5, skip=frozenset({3, 4, 5}))
    work = base / "xe-lower-tf"
    source = _traced("c,count", choice + "count = array.size(arr)\n")
    if _lower_tf_registration_lacks_symbol():
        with pytest.raises(RuntimeError) as failure:
            build(source, work)
        text = str(failure.value)
        assert "no matching function for call to" in text and "register_security_lower_tf_eval" in text, text
        pytest.xfail("the paired engine's lower-timeframe registration takes no symbol yet")
    build(source, work)
    timeframes = {"input_tf": chart.timeframe, "script_tf": chart.timeframe}
    missing = run(engine, work, feed_path, None, tickerid=chart.symbol,
                  inputs={**timeframes, "Other": "true"})
    assert not missing.ok and PINNED in missing.error and "request.security_lower_tf" in missing.error
    root = write_root(base, work.name, chart.symbol, chart.timeframe, [other])
    for use_other in (True, False):
        result = run(engine, work, feed_path, root, tickerid=chart.symbol,
                     inputs={**timeframes, "Other": str(use_other).lower()}, tag=str(use_other))
        assert result.ok, f"NOT COMPARED: expected success; got {result.error}"
        opens = {at for at, _, _ in chart.bars}
        assert result.trace.keys() == opens, (
            f"NOT COMPARED: expected chart opens {opens}; got {set(result.trace)}")
        for at, end, _ in chart.bars:
            # expectation corrected: three bars of 12 for the chart's own symbol -> none,
            # because the engine no longer makes finer bars up out of a chart bar.
            prices = [v for t, _, v in other.bars if at <= t < end] if use_other else []
            assert result.trace[at] == {"pf_count": len(prices), "pf_c": prices[0] if prices else 0}
