"""Requests PineForge has no data for, refused only when a trade can read them.

``request.security`` on another symbol and ``request.financial`` /
``earnings`` / ``dividends`` / ``splits`` / ``footprint`` read data the engine
does not load, and each was refused outright. ``external_requests.TradeSlice``
follows the request's value through the script: one that reaches alerts,
plots and tables only is lowered to ``na`` with a warning (a watchlist, a
market-cap cell -- michaellitton16-money-mike-macd-rsi-watchlist-mtf-strategy,
job-1361-shitholed-lema-system-v2-4); one that can reach an order, a
``runtime.error``, a collection, a drawing or a history offset keeps its
refusal. TradingView's tapes of a strategy with such a watchlist and of the
same strategy with it deleted are byte for byte one tape
(``fixtures/xsym_tv/xa_watchlist``), on BINANCE:ETHUSDT.P 15 and on
a US-listed stock, 15-minute chart.
"""

from __future__ import annotations

import csv
import datetime as dt
from pathlib import Path

import pytest

from pineforge_codegen import transpile, transpile_full
from pineforge_codegen.ast_nodes import ASTNode, FuncCall, MemberAccess
from pineforge_codegen.errors import CompileError
from pineforge_codegen.external_requests import TradeSlice, _Taint
from pineforge_codegen.lexer import Lexer
from pineforge_codegen.parser import Parser
from tests._compile import compile_cpp
from tests._e2e import (
    CORPUS_QTY_STEP, Build, closed_trades, execute_all, ok, reference_codegen,
    skip_unless_e2e_env, transpile_json,
)
from tests._legacy_cpp import without_magnifier_number
from tests._list_memory import without_list_memory
from tests._security_tapes import TAPE_TZ, source, tape_feed


XSYM_TV = Path(__file__).parent / "fixtures" / "xsym_tv"
HEAD = '//@version=6\nstrategy("requests", overlay=true)\n'
WATCH = ('other = request.security("BINANCE:BTCUSDT", timeframe.period, close)\n'
         'shares = request.financial(syminfo.tickerid, "TOTAL_SHARES_OUTSTANDING", "FQ")\n')
TRADE = ('if ta.crossover(ta.sma(close, 5), ta.sma(close, 13))\n'
         '    strategy.entry("L", strategy.long)\n')


def _nodes(value):
    if isinstance(value, ASTNode):
        yield value
        for key, item in vars(value).items():
            if key not in ("loc", "annotations"):
                yield from _nodes(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _nodes(item)
    elif isinstance(value, dict):
        for item in value.values():
            yield from _nodes(item)


def _first_request(src: str):
    program = Parser(Lexer(src).tokenize(), source=src).parse()
    request = next(n for n in _nodes(program)
                   if isinstance(n, FuncCall) and isinstance(n.callee, MemberAccess)
                   and getattr(n.callee.object, "name", None) == "request")
    return program, request


def _reason(body: str) -> str | None:
    program, request = _first_request(HEAD + WATCH + body)
    return TradeSlice(program).reason(request)


@pytest.mark.parametrize("body", [
    # An alert message, a plot, a table cell -- through a helper's parameter.
    'if other > close\n    alert("above " + str.tostring(other), alert.freq_once_per_bar)\n'
    'plot(other)\nvar table t = table.new(position.top_right, 1, 1)\n'
    'cell(v) => table.cell(t, 0, 0, na(v) ? "n/a" : str.tostring(v, "#.##"))\n'
    'if barstate.islast\n    cell(other / 2)\n',
    # State that feeds a label-free display only: a var counter in a table.
    'var int ups = 0\nif other > other[1]\n    ups += 1\n'
    'var table t = table.new(position.top_right, 1, 1)\n'
    'if barstate.islast\n    table.cell(t, 0, 0, str.tostring(ups))\n',
])
def test_display_only_values_are_inert(body):
    assert _reason(body + TRADE) is None


def test_methods_on_distinct_receivers_keep_their_bodies():
    first = ('method inspect(float x) =>\n'
             '    if other > x\n        runtime.error("missing")\n    x\n')
    second = 'method inspect(int x) => x\n'
    use = 'plot(close.inspect())\n'
    assert _reason(first + second + use) == _reason(second + first + use) == (
        "it reaches runtime.error(...)")


def test_switch_guards_start_at_the_dependent_case():
    earlier = '    close > open => strategy.entry("L", strategy.long)\n'
    dependent = '    other > high => alert("high")\n'
    assert _reason("switch\n" + earlier + dependent) is None
    assert _reason("switch\n" + dependent + earlier) == "it reaches strategy.entry(...)"


def test_loop_dependency_belongs_to_its_own_counter():
    program, request = _first_request(
        HEAD + WATCH + 'for i = 0 to int(other)\n'
        '    for i = 0 to 1\n        alert(str.tostring(i))\n')
    analysis = _Taint(TradeSlice(program), request)
    assert analysis.run() is None
    outer = program.body[-1]
    assert ("bound", id(outer), "i") in analysis.tainted


@pytest.mark.parametrize("body, reason", [
    ('if other > close\n    strategy.entry("L", strategy.long)\n', "strategy.entry"),
    ('strategy.entry("L", strategy.long, qty = other > 0 ? 2 : 1)\n', "strategy.entry"),
    ('var float acc = 0.0\nacc += other\nif acc > close\n    strategy.entry("L", strategy.long)\n',
     "strategy.entry"),
    ('go(x) =>\n    if x > 0\n        strategy.entry("L", strategy.long)\ngo(other)\n',
     "strategy.entry"),
    ('if na(other)\n    runtime.error("no data")\n', "runtime.error"),
    ('arr = array.new_float()\narray.push(arr, other)\n', "array.push"),
    ('if other > close\n    label.new(bar_index, high, "x")\n', "label.new"),
    ('x = close[int(nz(other))]\nplot(x)\n', "history offset"),
    ('for i = 0 to 3\n    if other > close\n        break\n', "break"),
])
def test_values_that_can_reach_a_trade_are_not(body, reason):
    found = _reason(body + TRADE)
    assert found is not None and reason in found, found


def test_payload_with_side_effects_is_not_inert():
    program, request = _first_request(
        HEAD + 'boom() =>\n    runtime.error("x")\n    close\n'
        'v = request.security("BINANCE:BTCUSDT", "60", boom())\nplot(v)\n' + TRADE)
    assert "runtime.error" in TradeSlice(program).reason(request)


def test_inert_requests_are_lowered_with_a_note():
    result = transpile_full(
        HEAD + WATCH + 'plot(other)\nplot(shares)\n' + TRADE)
    warnings = [d.message for d in result["diagnostics"]]
    for spelled in ('request.security("BINANCE:BTCUSDT", timeframe.period, ...) at line 3',
                    'request.financial(syminfo.tickerid, "TOTAL_SHARES_OUTSTANDING", ...) '
                    'at line 4'):
        assert (f"{spelled}: value reaches only display/alert sinks; lowered to na; "
                "trades are unaffected.") in warnings, warnings
    assert "register_security_eval" not in result["cpp"]


def test_lowered_helper_tuple_keeps_its_element_types():
    """A watchlist helper returning a bool pair from another symbol lowers to
    ``[false, false]``: its callers still destructure bools."""
    cpp = transpile(HEAD + (
        'sig() => [close > open, ta.crossover(close, open)]\n'
        'scan(sym) => request.security(sym, timeframe.period, sig())\n'
        '[b1, r1] = scan("BINANCE:BTCUSDT")\n'
        'if b1 or r1\n    alert("x", alert.freq_once_per_bar)\n') + TRADE)
    assert "std::tuple<bool, bool> scan(" in cpp
    compile_cpp(cpp, label="lowered-helper-tuple")


_REQUEST = 'request.security("SYNTH:OTHER", "60", f())'
_FOUND = f'bool found = {_REQUEST}\nplot(found ? 1 : 0)\n'


@pytest.mark.parametrize("helper", [
    pytest.param("f() =>\n    b = close > 1\n    b\n", id="local"),
    pytest.param("f() =>\n    b = close > 1\n    copy = b\n    copy\n", id="alias"),
    pytest.param("f() =>\n    if close > open\n        b = high > 1\n        b\n"
                 "    else\n        false\n", id="if"),
    pytest.param("f() =>\n    switch\n        close > open => high > 1\n"
                 "        => false\n", id="switch"),
    pytest.param("type Signal\n    bool active\nsignal = Signal.new(close > 1)\n"
                 "f() => signal.active\n", id="field"),
    pytest.param("inner(x) => x\nf() =>\n    b = inner(close > 1)\n    b\n", id="call"),
])
def test_inert_helper_returns_a_boolean(helper):
    source = HEAD + helper + _FOUND
    result = transpile_full(source)
    assert any("value reaches only display/alert sinks" in d.message for d in result["diagnostics"])
    assert result["cpp"] == transpile(source.replace(_REQUEST, "false"))


@pytest.mark.parametrize("value, use, missing", [
    pytest.param('"yes"', "plot(str.length(found))", '""', id="string"),
    pytest.param("color.red", "plot(close, color=found)", "color(na)", id="color"),
    pytest.param("42", "plot(found)", "int(na)", id="int"),
    pytest.param('str.split("a,b", ",")', "plot(na(found) ? 1 : 0)",
                 "array.new<string>()", id="array"),
])
def test_inert_helper_preserves_the_inferred_type(value, use, missing):
    source = HEAD + f"f() =>\n    item = {value}\n    item\nfound = {_REQUEST}\n{use}\n"
    assert transpile(source) == transpile(source.replace(_REQUEST, missing))


def test_inert_tuple_types_a_call_in_the_same_scope_as_its_arguments():
    source = HEAD + (
        "inner(x) => x\nf() =>\n    b = close > 1\n    [inner(b), b]\n"
        f"scan() => {_REQUEST}\n[leftFlag, rightFlag] = scan()\nplot(leftFlag or rightFlag ? 1 : 0)\n")
    assert "std::tuple<bool, bool> scan(" in transpile(source)


def _with_idle_settings_guard(cpp):
    """Write today's settings guard into the reference translation.

    Settings are frozen only while a run is open, so a host can change them
    after a completed run. The guard stands in both setters and asks the host:
    settings_in_use() in the engine's pine_strategy_host.hpp. It reads neither
    the number of processed bars nor the stream phase. Nothing else may differ.
    """
    require = "        ::pineforge::checked_settings::require("
    setter = "    void _pf_set_input_checked("
    for count, old, new in (
        (2, require + 'script_bars_processed() == 0 && stream_phase_ == StreamPhase::IDLE, '
            '"settings are frozen after execution begins", PF_SETTINGS_UNSUPPORTED);\n',
         require + '!pineforge::source::PineStrategyHost::settings_in_use(), '
            '"settings are frozen during execution", PF_SETTINGS_UNSUPPORTED);\n'),
        (1, setter, "    // script_bars_processed describes the last run, "
                    "not whether settings are frozen.\n" + setter),
        (1, '\\"script_bars_processed\\",', ""),
        (1, '\\"StreamPhase\\",', ""),
        (1, ',\\"stream_phase_\\"', ""),
    ):
        assert cpp.count(old) == count, f"expected {count} of {old!r}, got {cpp.count(old)}"
        cpp = cpp.replace(old, new)
    return cpp


def test_inert_direct_return_keeps_the_same_cpp_bytes(tmp_path):
    base = "28ee81b611076cdc380f31b5e894ff107f551f93"
    reference = reference_codegen(base)
    if reference is None:
        pytest.skip(f"NOT COMPARED: expected reference {base}, got no checkout")
    pine = tmp_path / "direct.pine"
    pine.write_text(HEAD + "f() => close > 1\n" + _FOUND, encoding="utf-8")
    before = transpile_json(pine, root=reference)
    after = transpile_json(pine)
    expected = _with_idle_settings_guard(before.get("cpp") or "").encode("utf-8")
    actual = without_list_memory(
        without_magnifier_number(after.get("cpp") or "")).encode("utf-8")
    assert before["ok"] and after["ok"] and expected and actual, (
        "NOT COMPARED: expected two translations with C++; "
        f"base ok={before['ok']} bytes={len(expected)} {before['diagnostics']}, "
        f"head ok={after['ok']} bytes={len(actual)} {after['diagnostics']}")
    assert actual == expected


PINNED = "no data is pinned for this request, and its value was read"


def test_trade_relevant_request_is_a_deferred_refusal():
    """A value that can reach a trade, of a request no data can be read for
    (its symbol a series here), is a deferred refusal: binding it is no read,
    and each read stops the run with the request named."""
    result = transpile_full(
        HEAD + 'other = request.security(close > open ? "A:X" : "B:Y", timeframe.period, close)\n'
        + 'if other > close\n    strategy.entry("L", strategy.long)\n'
        + 'if other[1] > open\n    strategy.close("L")\n')
    (warning,) = [d for d in result["diagnostics"] if "no data is pinned" in d.message]
    assert warning.message == (
        'request.security(..., timeframe.period, ...) at line 3: no data is '
        "pinned for this request; the run stops with an error where its value is read.")
    assert "it reaches strategy.entry(...)" in warning.hint
    cpp = result["cpp"]
    message = 'request.security(..., timeframe.period, ...) at line 3: ' + PINNED
    # Two reads -- ``other`` and ``other[1]`` -- and no registration.
    # The optional stop helper retains the English and adds literal provenance.
    # The catalog owns the top-level line suffix; the English remains unchanged.
    call = 'request.security(..., timeframe.period, ...)'
    assert cpp.count(f'_PF_OTHER_SYMBOL_STOP("request.security", nullptr, "{call}", 3, "{message}")') == 2
    assert "return other[0]; }())" in cpp and "return other[1]; }())" in cpp
    assert "register_security_eval" not in cpp


def test_trade_relevant_request_of_another_symbol_reads_its_feed():
    """Another symbol reached by a trade reads the feed pinned for it:
    it registers by its symbol string, and binding it is still no
    read -- each read stops the run only when no feed was installed."""
    cpp = transpile(HEAD + WATCH + 'if other > close\n    strategy.entry("L", strategy.long)\n'
                    + 'if other[1] > open\n    strategy.close("L")\n')
    message = 'request.security(\\"BINANCE:BTCUSDT\\", timeframe.period, ...) at line 3: ' + PINNED
    # A literal symbol belongs to metadata, not the computed registration value.
    # Request provenance excludes only its own top-level line suffix.
    call = 'request.security(\\"BINANCE:BTCUSDT\\", timeframe.period, ...)'
    stop = f'if (_pf_sec_missing_0) _PF_OTHER_SYMBOL_STOP("request.security", "BINANCE:BTCUSDT", "{call}", 3, "{message}");'
    assert cpp.count(stop) == 2
    assert "auto _pf_read = other[0]; " in cpp and "auto _pf_read = other[1]; " in cpp
    assert 'const std::string _pf_symbol = std::string("BINANCE:BTCUSDT");' in cpp
    assert ("register_security_eval(0, _pf_symbol, script_tf_, input_tf_, false, false, false);"
            in cpp)


def test_request_reassigned_or_inside_an_expression_stops_where_it_is_evaluated():
    """No declaration holds its value alone: evaluating the request is its
    read. (A financial id no recorded key names -- a series here -- keeps
    the deferred refusal; a literal one reads its recorded series,
    tests/test_recorded_requests.py.)"""
    fid = 'close > open ? "FQ_X" : "FQ_Y"'
    for body in (f'x = request.financial(syminfo.tickerid, {fid}, "FQ")\nx := nz(x, 1)\n',
                 f'x = nz(request.financial(syminfo.tickerid, {fid}, "FQ"), 1)\n'):
        cpp = transpile(HEAD + body + 'strategy.entry("L", strategy.long, qty = x)\n')
        assert cpp.count(PINNED) == 1
        # The stop shim retains the read position without a string wrapper.
        assert f'{PINNED}"); return na<double>(); }}())' in cpp


def _tape_trades(name: str) -> list[tuple[int, int, float, float]]:
    """(entry, exit, entry price, exit price) of every trade on a tape."""
    with (XSYM_TV / f"{name}_tv_trades.csv").open(encoding="utf-8-sig") as fh:
        rows = list(csv.DictReader(fh))
    trades: dict[str, dict] = {}
    for row in rows:
        stamp = int(dt.datetime.strptime(row["Date and time"], "%Y-%m-%d %H:%M")
                    .replace(tzinfo=TAPE_TZ).timestamp() * 1000)
        price = float(row["Price USDT"])
        trade = trades.setdefault(row["Trade number"], {})
        key = "entry" if row["Type"].startswith("Entry") else "exit"
        trade[key], trade[key + "_price"] = stamp, price
    return sorted((t["entry"], t["exit"], t["entry_price"], t["exit_price"])
                  for t in trades.values())


def test_watchlist_trades_like_the_strategy_without_it(tmp_path_factory):
    """TradingView books the same 22 trades with and without the watchlist;
    PineForge builds both, books one set of trades for the two, and holds
    every one of TradingView's."""
    engine = skip_unless_e2e_env()
    base = tmp_path_factory.mktemp("watchlist_replay")
    feed = tape_feed(engine, base)
    runs = execute_all(engine, feed, base, {
        "watch": Build(source("xa_watchlist", XSYM_TV)),
        "plain": Build(source("xa_watchlist_plain", XSYM_TV))})
    for key in runs:
        ok(runs, key)
    assert runs["watch"].trades["default"] == runs["plain"].trades["default"]
    # The recording sizes its orders on the symbol's quantity step.
    engine_trades = {(t["entry_time"], t["exit_time"]): (t["entry_price"], t["exit_price"])
                     for t in closed_trades(engine, base / "watch", feed,
                                            syminfo_metadata={"qty_step": CORPUS_QTY_STEP})}
    tape = _tape_trades("xa_watchlist")
    assert len(tape) == 22
    missed = [t for t in tape if engine_trades.get(t[:2]) != pytest.approx(t[2:])]
    assert not missed, missed[:5]


def test_request_read_only_in_an_arm_never_taken_runs(tmp_path_factory):
    """TradingView never evaluates a switch arm its selector does not take:
    with the default "Session" its ``xa_default_arm`` tape books 265 closes
    although the "Boom" arm stops the script. PineForge reproduces every exit
    Signal; overriding the selector to the arm reading request.earnings stops
    the run with the request named, and to "Boom" with its runtime.error."""
    engine = skip_unless_e2e_env()
    base = tmp_path_factory.mktemp("default_arm_replay")
    from tests._security_tapes import mismatches, replay, tape_exits
    exits = replay(engine, base, {"probe": Build(source("xa_default_arm", XSYM_TV))})
    tape = tape_exits("xa_default_arm", XSYM_TV)
    assert len(tape) == 265
    missed = mismatches(tape, exits["probe"])
    assert not missed, "\n".join(missed[:10])
    feed = base / "tape_chart.csv"
    with pytest.raises(RuntimeError, match=(
            r"request\.earnings\(syminfo\.tickerid, earnings\.actual, \.\.\.\) at line 7: "
            "no data is pinned for this request, and its value was read")):
        closed_trades(engine, base / "probe", feed, {"Anchor": "Earnings"})
    with pytest.raises(RuntimeError, match="a non-default arm was evaluated"):
        closed_trades(engine, base / "probe", feed, {"Anchor": "Boom"})
