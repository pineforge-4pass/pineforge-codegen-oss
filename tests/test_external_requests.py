"""Requests PineForge has no data for, refused only when a trade can read them.

``request.security`` on another symbol and ``request.financial`` /
``earnings`` / ``dividends`` / ``splits`` / ``footprint`` read data the engine
does not load, and each was refused outright. ``external_requests.TradeSlice``
follows the request's value through the script, including reads of a collection
that holds it. Values used only for display or alerts become ``na`` with a
warning. Orders, runtime errors and uses as an index or length still need data.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from pineforge_codegen import transpile, transpile_full
from pineforge_codegen.ast_nodes import ASTNode, FuncCall, MemberAccess
from pineforge_codegen.errors import CompileError, Diagnostic, Level, Phase
from pineforge_codegen.external_requests import (
    LOWERING_ANNOTATION, OpenedRequests, TradeSlice, _Taint,
)
from pineforge_codegen.lexer import Lexer
from pineforge_codegen.parser import Parser
from pineforge_codegen.support_checker import SupportChecker
from tests._compile import compile_cpp
from tests._e2e import (
    Build, closed_trades, execute_all, ok, skip_unless_e2e_env, trade_count,
)
from tests._made_chart import engine_or_skip, write_chart
from tests._private_fixtures import fixture_path
from tests._security_tapes import mismatches, replay, source, tape_exits, tape_feed
from tests._tape_trades import assert_same_trades, tape_trades, trades_in_lots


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


def _first_request(src: str, namespace: str = "request"):
    program = Parser(Lexer(src).tokenize(), source=src).parse()
    request = next(n for n in _nodes(program)
                   if isinstance(n, FuncCall) and isinstance(n.callee, MemberAccess)
                   and getattr(n.callee.object, "name", None) == namespace)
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
    # The array is never read. The condition only decides whether to draw.
    'arr = array.new_float()\narray.push(arr, other)\n',
    'if other > close\n    label.new(bar_index, high, "x")\n',
    # A shortened text: a cut from the start cannot stop the run.
    'alert(str.substring(str.tostring(other), 0, 4))\n'
    'plot(str.length(str.substring(str.tostring(other), begin_pos = 0)))\n',
])
def test_display_only_values_are_inert(body):
    assert _reason(body + TRADE) is None


_PE = 'pe = request.financial(syminfo.tickerid, "PRICE_EARNINGS", "TTM")\n'
_STORED = 'values = array.new_float()\narray.push(values, pe)\n'


@pytest.mark.parametrize("body", [
    'text = str.substring(str.tostring(pe), 0, 4)\n'
    'if barstate.islast\n    label.new(bar_index, high, text)\n',
    'parts = str.split(str.tostring(pe), ".")\nplot(array.size(parts))\n',
    _STORED + 'alert(array.join(values, ", "))\n',
    'items = map.new<string, float>()\nmap.put(items, "key", pe)\n'
    'plot(map.get(items, "key"))\n',
    'grid = matrix.new<float>(1, 1)\nmatrix.set(grid, 0, 0, pe)\nplot(grid.get(0, 0))\n',
    'tag = label.new(bar_index, high)\nlabel.set_text(tag, str.tostring(pe))\n',
    'collect(float x) =>\n    values = array.new_float(2)\n'
    '    values.fill(x)\n    values\nplot(array.first(collect(pe)))\n',
    'values = array.from(pe)\nalert(str.repeat(values.join(", "), 2))\n',
    # A copy has its own elements. Only the original sets this order's size.
    'original = array.from(close)\nvalues = array.copy(original)\narray.set(values, 0, pe)\n'
    'strategy.entry("copy", strategy.long, qty = array.first(original))\n',
])
def test_missing_data_used_only_for_display(body):
    result = transpile_full(HEAD + _PE + body + TRADE)
    # The orders read chart prices. The request is on the third line.
    assert any(d.message == (
        'request.financial(syminfo.tickerid, "PRICE_EARNINGS", ...) at line 3: '
        'value reaches only display/alert sinks; lowered to na; trades are unaffected.')
        for d in result["diagnostics"])


def test_missing_collection_data_names_the_request_at_the_read():
    src = HEAD + _PE + _STORED + 'strategy.entry("L", strategy.long, qty = array.sum(values))\n'
    program, request = _first_request(src)
    # Storing the price is safe. Using the sum as an order size needs the price.
    assert TradeSlice(program).reason(request) == "it reaches strategy.entry(...)"
    cpp = transpile(src)
    assert "if (_pf_rec_missing_0) _PF_NO_DATA_STOP" in cpp
    assert (r'request.financial(syminfo.tickerid, \"PRICE_EARNINGS\", ...) at line 3: '
            + PINNED) in cpp


@pytest.mark.parametrize("store", [
    'values = array.new_float()\nif pe > 0\n    values.push(close)\n',
    'store(array<float> a, float x) => a.push(x)\nvalues = array.new_float()\n'
    'store(x = pe, a = values)\n',
    'values = array.new_float()\nmore = values\narray.push(value = pe, id = more)\n',
    'values = array.from(close)\npart = array.slice(values, 0, 1)\narray.set(part, 0, pe)\n',
    'collect() =>\n    a = array.new_float(1)\n    array.fill(a, pe)\n    a\n'
    'values = collect()\n',
])
def test_a_collection_write_reaches_the_order_that_reads_it(store):
    src = HEAD + _PE + store + 'strategy.entry("L", strategy.long, qty = array.sum(values))\n'
    program, request = _first_request(src)
    # Each write changes the array that supplies the order size.
    assert TradeSlice(program).reason(request) == "it reaches strategy.entry(...)"


@pytest.mark.parametrize("body", [
    'items = map.new<string, float>()\nitems.put("key", pe)\nif items.get("key") > close\n',
    'grid = matrix.new<float>(1, 1)\nmatrix.set(id = grid, value = pe, row = 0, column = 0)\n'
    'if matrix.get(grid, 0, 0) > close\n',
])
def test_a_stored_value_can_decide_whether_to_close(body):
    program, request = _first_request(HEAD + _PE + body + '    strategy.close_all()\n')
    # The order takes no arguments, but the condition reads the stored value.
    assert TradeSlice(program).reason(request) == "it reaches strategy.close_all(...)"


@pytest.mark.parametrize("use, call", [
    ('plot(array.get(a, n))', "array.get"),
    ('a.set(value = close, index = n)', "a.set"),
    ('alert(str.repeat("x", n))', "str.repeat"),
    ('label.new(bar_index, high, text = str.repeat("x", n))', "str.repeat"),
    ('alert(str.substring(end_pos = n, source = "abc", begin_pos = 0))', "str.substring"),
    ('plot(ta.sma(close, n))', "ta.sma"),
    ('plot(ta.highest(n))', "ta.highest"),
    ('plot(ta.highest(length = n, source = high))', "ta.highest"),
    ('plot(array.size(array.new_float(n)))', "array.new_float"),
    ('plot(matrix.rows(matrix.new<float>(columns = n, rows = 1)))', "matrix.new"),
])
def test_a_missing_position_needs_data_even_for_display(use, call):
    # Finding a character just returns a number. Using it as a place or a
    # count can stop the script, even when only a plot needs the result.
    program, request = _first_request(
        HEAD + _PE + 'n = str.pos(str.tostring(pe), ".")\na = array.from(close)\n' + use + "\n")
    assert TradeSlice(program).reason(request) == f"it reaches {call}(...)"


@pytest.mark.parametrize("receiver", ["holder.items", "make()"])
def test_writes_without_a_collection_name_need_data(receiver):
    program, request = _first_request(
        HEAD + 'type Holder\n    array<float> items\nmake() => array.new_float()\n'
        'holder = Holder.new(make())\n' + _PE + 'price = str.tonumber(str.tostring(pe))\n'
        f'array.push({receiver}, price)\n')
    # The write has no binding whose later reads the analysis could follow.
    assert TradeSlice(program).reason(request) == "it reaches array.push(...)"


@pytest.mark.parametrize("body", [
    # The script compares a price with 5, not na.
    'x = request.security("AAA:BBB", timeframe.period, close) == 5\nplot(x ? 1 : 0)\n',
    # The price gives x its type, so the other branch may be na.
    'x = if close > open\n    na\nelse\n'
    '    request.security("AAA:BBB", timeframe.period, close)\nplot(x)\n',
])
def test_a_request_without_data_is_no_na_that_the_script_wrote(body):
    assert transpile(HEAD + body)


@pytest.mark.parametrize("action, read", [
    ("table.new(position.top_left, 1, 1)", "table.all.size() > 1"),
    ("table.delete(t)", "na(t)"),
    ("t.delete()", "table.all.size() == 0"),
    ("t.set_position(position.top_left)", "na(other_table)"),
])
def test_a_request_that_changes_which_tables_stand_can_reach_an_order(action, read):
    # Each action can change the later count or displace a saved handle.
    setup = "var table t = table.new(position.top_right, 1, 1)\n"
    if "set_position" in action:
        setup += "var table other_table = table.new(position.top_left, 1, 1)\n"
    reason = _reason(setup + f"if other > close\n    {action}\n"
                     f'if {read}\n    strategy.entry("L", strategy.long)\n')
    assert reason == f"it reaches {action.split('(')[0]}(...)"


@pytest.mark.parametrize("payload", ["table.all.size()", "na(t) ? 1 : 0"])
def test_a_table_read_in_a_request_payload_reaches_the_order(payload):
    # The first request controls deletion. The second reads the result.
    reason = _reason("var table t = table.new(position.top_right, 1, 1)\n"
                     "if other > close\n    table.delete(t)\n"
                     f"n = request.security(syminfo.tickerid, timeframe.period, {payload})\n"
                     'if n > 0\n    strategy.entry("L", strategy.long)\n')
    assert reason == "it reaches table.delete(...)"


def test_a_table_method_can_observe_displacement_without_a_list():
    # The parameter of the method is the only presence test in the script.
    assert _reason("method missing(table panel) => na(panel)\n"
                   "var table t = table.new(position.top_left, 1, 1)\n"
                   "if other > close\n    table.new(position.top_left, 1, 1)\n"
                   'if t.missing()\n    strategy.entry("L", strategy.long)\n') == (
        "it reaches table.new(...)")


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


@pytest.mark.parametrize("use, lowering", [
    # Its merge flag changes from bar to bar, so this request stops the run
    # itself.
    ('other = request.security(id, "60", close, gaps = close > open ? barmerge.gaps_on : '
     'barmerge.gaps_off)\nif other > open\n', "inert"),
    ('other = request.security(id, "60", close)\nif other > open\n', "unpinned"),
    ('if str.length(id) > 9\n', "unpinned"),
])
def test_a_ticker_id_is_followed_to_a_trade_but_not_through_a_request_that_stops(use, lowering):
    program, ticker = _first_request(
        HEAD + 'id = switch\n    close > open => ticker.renko(syminfo.tickerid, "ATR", 10)\n'
        "    => syminfo.tickerid\n" + use + '    strategy.entry("L", strategy.long)\n', "ticker")
    SupportChecker(program).check()
    assert ticker.annotations[LOWERING_ANNOTATION] == lowering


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


@pytest.mark.parametrize("phase", [Phase.ANALYZER, Phase.CODEGEN], ids=lambda phase: phase.value)
def test_a_drawn_request_behind_a_name_never_refuses_the_script(phase):
    """The script translates with na in its place. So a refusal of anything in
    the request gives the request up."""
    source = HEAD + ('sym = "AAA:YYY"\nsym := syminfo.tickerid\n'
                     'plot(request.security(sym, "60", close))\n')
    program, request = _first_request(source)
    SupportChecker(program).check()
    assert request.annotations[LOWERING_ANNOTATION] == "drawn"
    opened = OpenedRequests()
    opened.read(program)
    assert opened.refused(CompileError([Diagnostic(Level.ERROR, phase, request.loc, "refused")]))
    program, request = _first_request(source)
    SupportChecker(program, given_up=opened.given_up).check()
    assert request.annotations[LOWERING_ANNOTATION] == "inert"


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
    pytest.param("f() => close > 1\n", id="direct"),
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


PINNED = "no data is pinned for this request, and its value was read"


def test_trade_relevant_request_is_a_deferred_refusal():
    """A value that can reach a trade, of a request no data can be read for
    (its merge flag changes from bar to bar here), is a deferred refusal:
    binding it is no read, and each read stops the run with the request
    named."""
    result = transpile_full(
        HEAD + 'other = request.security(close > open ? "A:X" : "B:Y", timeframe.period, close, '
        + 'gaps = close > open ? barmerge.gaps_on : barmerge.gaps_off)\n'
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
        # expectation corrected: na<double>() -> the same as a float, because a request
        # without data gives a number, whatever its place holds. The run stops before it.
        assert f'{PINNED}"); return (double)(na<double>()); }}())' in cpp


def test_watchlist_trades_like_the_strategy_without_it(tmp_path):
    """A watchlist of other symbols that only an alert and a table show changes no trade.
    TradingView books the same trades with and without it, too."""
    engine = engine_or_skip()
    runs = execute_all(engine, write_chart(tmp_path / "chart.csv"), tmp_path, {
        "watch": Build(source("xa_watchlist", XSYM_TV)),
        "plain": Build(source("xa_watchlist_plain", XSYM_TV))})
    watch, plain = (ok(runs, key).trades["default"] for key in ("watch", "plain"))
    assert trade_count(plain) > 0
    assert watch == plain


def test_watchlist_replays_the_tape(tmp_path):
    engine = skip_unless_e2e_env()
    tape = tape_trades(fixture_path(XSYM_TV / "xa_watchlist_tv_trades.csv"))
    assert len(tape) == 22
    feed = tape_feed(engine, tmp_path)
    ok(execute_all(engine, feed, tmp_path, {"watch": Build(source("xa_watchlist", XSYM_TV))}),
       "watch")
    # The recording sizes its orders on the symbol's quantity step.
    assert_same_trades(tape, trades_in_lots(engine, tmp_path / "watch", feed))


def test_request_read_only_in_an_arm_never_taken_runs(tmp_path):
    """TradingView never evaluates a switch arm its selector does not take:
    with the default "Session" its ``xa_default_arm`` tape books every close
    although the "Boom" arm stops the script. PineForge reproduces every exit
    Signal."""
    engine = skip_unless_e2e_env()
    tape = tape_exits("xa_default_arm", XSYM_TV)
    assert len(tape) == 265
    exits = replay(engine, tmp_path, {"probe": Build(source("xa_default_arm", XSYM_TV))})
    missed = mismatches(tape, exits["probe"])
    assert not missed, "\n".join(missed[:10])


def test_request_read_in_the_arm_that_is_taken_stops_the_run(tmp_path):
    """Overriding the selector to the arm reading request.earnings stops the
    run with the request named, and to "Boom" with its runtime.error. With the
    default the script runs (tests/test_e2e_made_chart.py)."""
    engine = engine_or_skip()
    chart = write_chart(tmp_path / "chart.csv")
    ok(execute_all(engine, chart, tmp_path, {
        "probe": Build(source("xa_default_arm", XSYM_TV))}), "probe")
    with pytest.raises(RuntimeError, match=(
            r"request\.earnings\(syminfo\.tickerid, earnings\.actual, \.\.\.\) at line 7: "
            "no data is pinned for this request, and its value was read")):
        closed_trades(engine, tmp_path / "probe", chart, {"Anchor": "Earnings"})
    with pytest.raises(RuntimeError, match="a non-default arm was evaluated"):
        closed_trades(engine, tmp_path / "probe", chart, {"Anchor": "Boom"})
