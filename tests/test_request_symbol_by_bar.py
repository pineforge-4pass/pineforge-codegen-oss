"""The symbol and the timeframe of a request can change while the script runs.

Pine takes a series for both, and the chart's own symbol is one of the symbols
that can come. Each pair of a symbol and a timeframe is a dataset of its own:
its bars, its indicators and its ``bar_index`` go on whether or not a bar asks
for it, and a bar reads the pair it names as a fixed request of that pair would
(``docs/reference/support-contracts.md``, "Requests of other symbols"). A chart
bar sees the latest requested bar that has closed by its own close, the merge
rule of ``tests/test_foreign_requests.py``. A symbol whose bars nobody handed
in stops the run where its value is read, and never reads the chart instead.

Every price is made up, and each expected value is worked out beside its test.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from pineforge_codegen import transpile, transpile_full
from pineforge_codegen.errors import CompileError, Level
from tests._e2e import skip_unless_e2e_env
from tests._own_lines import no_own_lines
from tests._requests import Feed, Run, build, run, same, write_root


HEAD = '//@version=6\nstrategy("by bar", overlay = true)\n'
TRADE = 'if c > 0\n    strategy.entry("L", strategy.long)\n'
PINNED = "no data is pinned for this request, and its value was read"
CHART = "AAA:XXX"
START = 1_800_000_000_000   # a full hour, eight in the morning
BARS = 24
NAN = float("nan")


def _chart(base: Path, still: bool, minutes: int) -> Path:
    """The chart's six hours in bars of ``minutes``. Bar i closes at 10 + i, an
    even one above its open and an odd one below it; ``still``: every price is 12."""
    lines = ["timestamp,open,high,low,close,volume"]
    for i in range(BARS * 15 // minutes):
        close = 12 if still else 10 + i
        rise = 0 if still else 1 if i % 2 == 0 else -1
        reach = 0 if still else 2
        lines.append(f"{START + i * minutes * 60_000},{close - rise},{close + reach},"
                     f"{close - reach},{close},10")
    path = base / "chart.csv"
    path.write_text("\n".join(lines) + "\n")
    return path


def _feed(symbol: str, first: float, step: float = 1.0, minutes: int = 60,
          before: int = 0) -> Feed:
    """The symbol's bars over the chart's six hours: bar k closes at
    ``first + k * step``. ``before`` more of them, bars -1, -2 and so on, lie
    before the chart."""
    span = minutes * 60_000
    return Feed(symbol, str(minutes), [
        (START + k * span, START + (k + 1) * span, first + k * step)
        for k in range(-before, BARS * 15 // minutes)])


def _seen(first: float, step: float = 1.0, minutes: int = 60):
    """What chart bar i reads of such closes: bar k of ``minutes`` has closed
    by the close of chart bar i from (k + 1) * minutes <= (i + 1) * 15 on."""
    def value(i: int) -> float:
        k = (i + 1) * 15 // minutes - 1
        return first + k * step if k >= 0 else NAN
    return value


# The chart's hour k closes with its fourth bar, 4k + 3: at 13 + 4k.
CHART_HOUR = _seen(13, 4)


def _script(base: Path, body: str, feeds=(), *, traced: str = "c", symbols=None,
            still: bool = False, minutes: int = 15):
    """Build the strategy ``body`` for the made-up chart of 15 minutes. The chart
    is handed in as bars of ``minutes``, and ``feeds`` beside it. Gives a function
    that runs it with inputs by title."""
    engine = skip_unless_e2e_env()
    work = base / "by-bar"
    build("".join(f"// @pf-trace pf_{name}={name}\n" for name in traced.split(","))
          + HEAD + body, work)
    root = write_root(base, work.name, CHART, "15", list(feeds), symbols=symbols)
    chart = _chart(base, still, minutes)
    return lambda **inputs: run(engine, work, chart, root, tickerid=CHART,
                                inputs={"input_tf": str(minutes), "script_tf": "15", **inputs})


def _check(result: Run, **wanted) -> None:
    """Every traced value on every bar is ``wanted[name](i)``."""
    assert result.ok, result.error
    assert len(result.trace) == BARS
    for name, want in wanted.items():
        for i in range(BARS):
            got = result.trace[START + i * 900_000][f"pf_{name}"]
            assert same(got, want(i)), (name, i, got, want(i))


# ---------------------------------------------------------------------------
# Each bar reads the symbol it names
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("own", [
    pytest.param('""', id="empty"),
    pytest.param("syminfo.tickerid", id="tickerid"),
    pytest.param(f'"{CHART}"', id="text"),
    pytest.param('"aaa:xxx"', id="lowercase-id"),
    pytest.param('"xxx"', id="lowercase-ticker"),
])
def test_the_chart_is_one_of_the_symbols_that_can_come(tmp_path, own):
    """The even bars close above their open and ask for PF:A, whose hour k
    closes at 100 + k. The odd ones ask for the chart's own symbol."""
    go = _script(tmp_path, (f'sym = close > open ? "PF:A" : {own}\n'
                            'c = request.security(sym, "60", close)\n' + TRADE),
                 [_feed("PF:A", 100)])
    other = _seen(100)
    _check(go(), c=lambda i: CHART_HOUR(i) if i % 2 else other(i))


def test_each_symbol_keeps_its_own_bars_and_state(tmp_path):
    """PF:A's hour k closes at 100 + k and PF:B's at 500 + 10k. The hours take
    turns, so each symbol has bars that no chart bar asked for: the average of
    its last two closes holds them all the same (half a step under the last
    close, from its second bar on), and so does its count of bars."""
    go = _script(tmp_path, (
        'sym = bar_index % 8 < 4 ? "PF:A" : "PF:B"\n'
        '[c, mean, index] = request.security(sym, "60", [close, ta.sma(close, 2), bar_index])\n'
        + TRADE), [_feed("PF:A", 100), _feed("PF:B", 500, 10)], traced="c,mean,index")

    def turns(a, b):
        return lambda i: (a if i % 8 < 4 else b)(i)

    mean = turns(_seen(99.5), _seen(495, 10))
    _check(go(), c=turns(_seen(100), _seen(500, 10)), index=_seen(0),
           mean=lambda i: mean(i) if i >= 7 else NAN)


def test_the_timeframe_of_another_symbol_can_change(tmp_path):
    """PF:A's hour k closes at 100 + k, its bar k of two hours at 200 + k."""
    go = _script(tmp_path, ('tf = close > open ? "60" : "120"\n'
                            'c = request.security("PF:A", tf, close)\n' + TRADE),
                 [_feed("PF:A", 100), _feed("PF:A", 200, minutes=120)])
    hours, pairs = _seen(100), _seen(200, minutes=120)
    _check(go(), c=lambda i: pairs(i) if i % 2 else hours(i))


@pytest.mark.parametrize("body", [
    pytest.param('f(s) => request.security(s, "60", close)\n'
                 'c = f(close > open ? "PF:A" : "PF:B")\n', id="function"),
    pytest.param('method price(string s) => request.security(s, "60", close)\n'
                 'sym = close > open ? "PF:A" : "PF:B"\n'
                 'c = sym.price()\n', id="method"),
    pytest.param('float c = na\n'
                 'if volume > 0\n'
                 '    s = close > open ? "PF:A" : "PF:B"\n'
                 '    c := request.security(s, "60", close)\n', id="block"),
    pytest.param('var string s = "PF:B"\n'
                 's := close > open ? "PF:A" : "PF:B"\n'
                 'c = request.security(s, "60", close)\n', id="reassigned"),
    pytest.param('c = request.security(str.format("PF:{0}", close > open ? "A" : "B"), "60", '
                 'close)\n', id="made"),
    pytest.param('c = request.security(ticker.new("PF", close > open ? "A" : "B"), "60", close)\n',
                 id="ticker-new"),
])
def test_the_text_of_the_symbol_can_come_from_anywhere(tmp_path, body):
    """The even bars ask for PF:A (hour k: 100 + k), the odd ones for PF:B
    (500 + 10k), whichever way the script makes the text."""
    go = _script(tmp_path, body + TRADE, [_feed("PF:A", 100), _feed("PF:B", 500, 10)])
    a, b = _seen(100), _seen(500, 10)
    _check(go(), c=lambda i: b(i) if i % 2 else a(i))


def test_a_bar_can_ask_for_the_charts_heikin_ashi_candles_instead(tmp_path):
    """The even bars read PF:A's hours. The odd ones read the chart's own
    hours as Heikin-Ashi candles: hour k opens at 9 + 4k, goes up to 15 + 4k
    and down to 8 + 4k and closes at 13 + 4k, a mean of 11.25 + 4k."""
    go = _script(tmp_path, (
        'id = close > open ? "PF:A" : ticker.heikinashi(syminfo.tickerid)\n'
        'c = request.security(id, "60", close)\n' + TRADE), [_feed("PF:A", 100)])
    hours, candles = _seen(100), _seen(11.25, 4)
    _check(go(), c=lambda i: candles(i) if i % 2 else hours(i))


def test_an_array_request_follows_the_symbol(tmp_path):
    """Each bar of 15 minutes holds three of 5. PF:A's bar k closes at
    100 + k, so chart bar i holds 100 + 3i to 102 + 3i. The chart itself
    stands still at 12, and nobody handed in finer bars of it: the odd bars,
    which ask for it, have an empty array."""
    go = _script(tmp_path, (
        'arr = request.security_lower_tf(bar_index % 2 == 0 ? "PF:A" : "", "5", close)\n'
        'count = array.size(arr)\n'
        'float first = count > 0 ? array.get(arr, 0) : na\n'
        'float c = count > 0 ? array.get(arr, count - 1) : na\n' + TRADE),
        [_feed("PF:A", 100, minutes=5)], traced="count,first,c", still=True)
    # expectation corrected: three elements of 12 on the odd bars -> none, because the
    # engine no longer makes finer bars up out of a chart bar.
    _check(go(), count=lambda i: 0.0 if i % 2 else 3.0,
           first=lambda i: NAN if i % 2 else 100.0 + 3 * i,
           c=lambda i: NAN if i % 2 else 102.0 + 3 * i)


def test_the_script_can_change_the_array_it_asked_for(tmp_path):
    """The arrays of the test above, 303 + 9i together on the even bars and empty
    on the odd ones, get a 1 and a 900. In falling order and then turned round,
    the 1 comes first and the 900 last. A function and a method of the script
    read all that is there."""
    go = _script(tmp_path, (
        'total(array<float> values) =>\n'
        '    float result = 0.0\n'
        '    for value in values\n'
        '        result += value\n'
        '    result\n'
        'method rise(array<float> values) => values.last() - values.first()\n'
        'arr = request.security_lower_tf(bar_index % 2 == 0 ? "PF:A" : "", "5", close)\n'
        'array.push(arr, 1.0)\n'
        'arr.unshift(900.0)\n'
        'array.sort(arr, order.descending)\n'
        'arr.reverse()\n'
        'count = array.size(arr)\n'
        'span = arr.rise()\n'
        'c = total(arr)\n' + TRADE),
        [_feed("PF:A", 100, minutes=5)], traced="count,span,c", still=True)
    # expectation corrected: five elements, 937 together, on the odd bars -> the two that
    # the script adds, because the engine no longer makes finer bars up out of a chart bar.
    _check(go(), count=lambda i: 2.0 if i % 2 else 5.0, span=lambda i: 899.0,
           c=lambda i: 901.0 if i % 2 else 1204.0 + 9 * i)


def test_the_bars_before_the_chart_are_the_past_of_an_array(tmp_path):
    """Both symbols have an hour of bars before the chart begins. Those give no
    element, three of 5 minutes to each chart bar all the same, but they are
    the past: the first element of chart bar i is bar 3i's ``close[1]``, the
    close of bar 3i - 1 (PF:A: 99 + 3i, PF:B: 499 + 3i), on bar 0 too."""
    go = _script(tmp_path, (
        'arr = request.security_lower_tf(bar_index % 2 == 0 ? "PF:A" : "PF:B", "5", close[1])\n'
        'count = array.size(arr)\n'
        'float c = count > 0 ? array.get(arr, 0) : na\n' + TRADE),
        [_feed("PF:A", 100, minutes=5, before=12), _feed("PF:B", 500, minutes=5, before=12)],
        traced="count,c")
    _check(go(), count=lambda i: 3.0, c=lambda i: (499.0 if i % 2 else 99.0) + 3 * i)


def test_an_array_request_reads_the_charts_own_finer_bars(tmp_path):
    """The chart of 15 minutes is handed in as bars of 5, and bar k of those
    closes at 10 + k. The odd chart bars ask for the chart and hold its bars 3i
    to 3i + 2, as the even ones hold PF:A's."""
    go = _script(tmp_path, (
        'arr = request.security_lower_tf(bar_index % 2 == 0 ? "PF:A" : "", "5", close)\n'
        'count = array.size(arr)\n'
        'float first = count > 0 ? array.get(arr, 0) : na\n'
        'float c = count > 0 ? array.get(arr, count - 1) : na\n' + TRADE),
        [_feed("PF:A", 100, minutes=5)], traced="count,first,c", minutes=5)
    _check(go(), count=lambda i: 3.0,
           first=lambda i: (10.0 if i % 2 else 100.0) + 3 * i,
           c=lambda i: (12.0 if i % 2 else 102.0) + 3 * i)


# ---------------------------------------------------------------------------
# A symbol whose bars nobody handed in
# ---------------------------------------------------------------------------

def test_a_symbol_without_bars_stops_the_run_where_its_value_is_read(tmp_path):
    """PF:B comes from bar 8 on, without bars. A script that reads the value
    before that bar only runs to its end; one that goes on reading it stops,
    with the request named as the script writes it."""
    go = _script(tmp_path, (
        'always = input.bool(false, "Always")\n'
        'sym = bar_index < 8 ? "PF:A" : "PF:B"\n'
        'c = request.security(sym, "60", close)\n'
        'if (always or bar_index < 8) and c > 0\n    strategy.entry("L", strategy.long)\n'),
        [_feed("PF:A", 100)])
    seen = _seen(100)
    _check(go(), c=lambda i: seen(i) if i < 8 else NAN)
    stopped = go(Always="true")
    assert not stopped.ok
    assert f'request.security(sym, "60", ...) at line 6: {PINNED}' in stopped.error


def test_the_past_of_a_value_asks_for_the_symbol_that_came_then(tmp_path):
    """PF:B, without bars, comes on bar 5 alone. The value of bar 6 is PF:A's;
    the one before it is PF:B's, and a read of that one stops the run."""
    go = _script(tmp_path, (
        'past = input.bool(false, "Past")\n'
        'sym = bar_index == 5 ? "PF:B" : "PF:A"\n'
        'c = request.security(sym, "60", close)\n'
        'if bar_index == 6 and (past ? c[1] : c) > 0\n'
        '    strategy.entry("L", strategy.long)\n'), [_feed("PF:A", 100)])
    seen = _seen(100)
    _check(go(), c=lambda i: seen(i) if i != 5 else NAN)
    stopped = go(Past="true")
    assert not stopped.ok and PINNED in stopped.error


@pytest.mark.parametrize("own", [
    pytest.param('""', id="an-empty-one"), pytest.param("na", id="a-missing-one")])
def test_a_drawn_value_of_a_symbol_without_bars_is_na(tmp_path, own):
    """Only a plot reads the value, so nothing stops: the odd bars draw the
    chart's own hours, for an empty symbol as for a missing one, and the even ones,
    which ask for PF:A, draw nothing."""
    go = _script(tmp_path, (f'c = request.security(close > open ? "PF:A" : {own}, "60", close)\n'
                            'plot(c)\n'
                            'if close > open\n    strategy.entry("L", strategy.long)\n'))
    _check(go(), c=lambda i: CHART_HOUR(i) if i % 2 else NAN)


LATER = "var string sym = na\nif bar_index == 8\n    sym := syminfo.tickerid\n"
EMPTY_LATER = 'var string sym = na\nif bar_index == 8\n    sym := ""\n'


@pytest.mark.parametrize("symbol, read", [
    pytest.param(LATER, "plot(c)\n", id="a-variable-that-is-drawn"),
    pytest.param("string sym = na\n", "plot(c)\n", id="one-that-never-comes"),
    pytest.param("sym = if bar_index >= 8\n    syminfo.tickerid\n", "plot(c)\n",
                 id="an-arm-that-is-not-written"),
    pytest.param("own() =>\n    syminfo.tickerid\nsym = own()\n", "plot(c)\n",
                 id="a-function-that-gives-it"),
    pytest.param(EMPTY_LATER, "plot(c)\n", id="an-empty-text"),
    pytest.param('own(ready) =>\n    ready ? "" : na\nsym = own(bar_index >= 8)\n', "plot(c)\n",
                 id="an-empty-text-that-a-function-gives"),
    pytest.param(LATER, TRADE, id="a-variable-that-an-order-reads"),
    pytest.param("sym = bar_index >= 8 ? syminfo.tickerid : na\n", "plot(c)\n",
                 id="a-choice-that-is-drawn"),
])
def test_the_charts_symbol_can_come_later(tmp_path, symbol, read):
    """A missing symbol is the chart's, as an empty one is: the value is the
    chart's hours on every bar. Recorded on TradingView on 24 December 2026 for a
    variable that takes the chart's symbol late, for one that stays na and for an
    empty text; the other rows go by the same rule."""
    # expectation corrected: na before bar 8 -> the chart's hours, because of these recordings.
    go = _script(tmp_path, symbol + 'c = request.security(sym, "60", close)\n' + read)
    _check(go(), c=CHART_HOUR)


def test_an_empty_symbol_stays_empty_where_the_script_reads_it(tmp_path):
    """A request takes the chart's symbol for an empty text, and the script still
    reads the empty one."""
    go = _script(tmp_path, EMPTY_LATER + 'plot(request.security(sym, "60", close))\n'
                 'empty = bar_index >= 8 and sym == "" ? 1.0 : 0.0\n', traced="empty")
    _check(go(), empty=lambda i: 1.0 if i >= 8 else 0.0)


@pytest.mark.parametrize("made, is_the_charts", [
    pytest.param("asked = Ask.new(syminfo.tickerid)\n", lambda i: True, id="given-to-new"),
    pytest.param("var asked = Ask.new()\nif bar_index == 8\n    asked.symbol := syminfo.tickerid\n",
                 lambda i: True, id="written-later"),
    pytest.param("method ask(Ask this, string symbol) =>\n    this.symbol := symbol\n"
                 "var asked = Ask.new()\nif bar_index == 8\n    asked.ask(syminfo.tickerid)\n",
                 lambda i: True, id="written-by-a-method"),
    pytest.param('var asked = Ask.new()\nif bar_index == 8\n    asked.symbol := ""\n',
                 lambda i: True, id="an-empty-text-later"),
    pytest.param('asked = Ask.new(input.symbol("", "Symbol"))\n', lambda i: True,
                 id="an-input-that-starts-empty"),
    pytest.param('asked = Ask.new(close > open ? "PF:A" : syminfo.tickerid)\n',
                 lambda i: i % 2 == 1, id="among-others"),
])
def test_a_drawn_request_takes_its_symbol_out_of_an_object(tmp_path, made, is_the_charts):
    """The value is the chart's hours on every bar on which the object holds the
    chart's symbol or none yet, and na on the others."""
    # expectation corrected: na before bar 8 -> the chart's hours, because a missing symbol
    # is the chart's on TradingView (the test above).
    go = _script(tmp_path, "type Ask\n    string symbol\n" + made
                 + 'c = request.security(asked.symbol, "60", close)\nplot(c)\n')
    _check(go(), c=lambda i: CHART_HOUR(i) if is_the_charts(i) else NAN)


@pytest.mark.parametrize("named, is_the_charts", [
    pytest.param('var string sym = "PF:A"\nif bar_index == 8\n    sym := syminfo.tickerid\n',
                 lambda i: i >= 8, id="a-variable"),
    pytest.param('pick() =>\n    close > open ? "PF:A" : syminfo.tickerid\nsym = pick()\n',
                 lambda i: i % 2 == 1, id="a-function"),
])
def test_a_drawn_request_finds_the_charts_symbol_behind_a_name(tmp_path, named, is_the_charts):
    """The value is na on the bars on which the name holds PF:A."""
    go = _script(tmp_path, named + 'c = request.security(sym, "60", close)\nplot(c)\n')
    _check(go(), c=lambda i: CHART_HOUR(i) if is_the_charts(i) else NAN)


def test_one_function_draws_the_chart_and_another_symbol(tmp_path):
    """Each call asks for a symbol of its own, and PF:A has no bars."""
    go = _script(tmp_path, 'asked(sym) =>\n    request.security(sym, "60", close)\n'
                 'c = asked(syminfo.tickerid)\nother = asked("PF:A")\nplot(c)\nplot(other)\n',
                 traced="c,other")
    _check(go(), c=CHART_HOUR, other=lambda i: NAN)


def test_an_invalid_symbol_is_na_where_the_request_ignores_it(tmp_path):
    """The even bars read PF:A's hours. The odd ones name a symbol that does
    not exist: ``ignore_invalid_symbol`` gives na for it, and without it the
    run stops at the read."""
    go = _script(tmp_path, (
        'skip = input.bool(true, "Skip")\n'
        'sym = close > open ? "PF:A" : "PF:GONE"\n'
        'c = request.security(sym, "60", close, ignore_invalid_symbol = skip)\n' + TRADE),
        [_feed("PF:A", 100)], symbols={"PF:GONE": None})
    seen = _seen(100)
    _check(go(), c=lambda i: NAN if i % 2 else seen(i))
    stopped = go(Skip="false")
    assert not stopped.ok and PINNED in stopped.error


def test_another_symbols_bars_never_stand_in_for_its_candles(tmp_path):
    """PF:A comes from bar 8 on. Its hours are handed in, but the id asks for
    their Heikin-Ashi candles, which PineForge builds for the chart's symbol
    alone. A script that reads the value before that bar only runs to its end;
    one that goes on reading it stops."""
    go = _script(tmp_path, (
        'always = input.bool(false, "Always")\n'
        'sym = bar_index < 8 ? syminfo.tickerid : "PF:A"\n'
        'c = request.security(ticker.heikinashi(sym), "60", close)\n'
        'if (always or bar_index < 8) and c > 0\n    strategy.entry("L", strategy.long)\n'),
        [_feed("PF:A", 100)])
    candles = _seen(11.25, 4)
    _check(go(), c=lambda i: candles(i) if i < 8 else NAN)
    stopped = go(Always="true")
    assert not stopped.ok and PINNED in stopped.error


def test_a_request_no_other_symbol_can_serve_reads_the_chart_for_the_chart_only(tmp_path):
    """One arm of the expression asks for earnings, and PineForge runs such an
    expression on bars of the chart's symbol alone. No bar takes that arm. With
    that symbol the choice reads what the chart's own request reads, and with
    the other one it stops the run: it read the chart's bars for both."""
    body = ('useOther = input.bool(false, "Other")\n'
            'c = request.security({symbol}, "60", close > 0 ? close : '
            'request.earnings(syminfo.tickerid))\n' + TRADE)
    choice, chart = tmp_path / "choice", tmp_path / "chart"
    choice.mkdir()
    chart.mkdir()
    go = _script(choice, body.format(symbol='useOther ? "PF:A" : syminfo.tickerid'),
                 [_feed("PF:A", 100)])
    same_chart = go()
    assert same_chart.ok, same_chart.error
    assert same_chart.trace == _script(chart, body.format(symbol="syminfo.tickerid"))().trace
    stopped = go(Other="true")
    assert not stopped.ok and PINNED in stopped.error


# ---------------------------------------------------------------------------
# The program
# ---------------------------------------------------------------------------

def test_a_pair_of_symbol_and_timeframe_has_an_instance_of_its_own():
    cpp = transpile(HEAD + ('sym = close > open ? "PF:A" : ""\n'
                            'c = request.security(sym, "60", close)\n' + TRADE))
    assert ("make_runtime_security_cursor(_pf_symbol, tf, lookahead, gaps, lower, heikinashi)"
            in cpp)
    assert ('const std::string arguments = std::to_string(_pf_symbol.size()) + ":" + _pf_symbol'
            ' + ":" + std::to_string(tf.size()) + ":" + tf\n') in cpp
    assert "register_security_eval(" not in cpp


def test_a_symbol_that_is_no_text_is_refused():
    """TradingView refuses a number for a string parameter (CE10123). The
    program for it did not compile."""
    with pytest.raises(CompileError) as caught:
        transpile(HEAD + 'c = request.security(5, "60", close)\n' + TRADE)
    assert [d.code for d in caught.value.diagnostics if d.level == Level.ERROR] == ["PF-E2095"]


def test_the_symbol_a_call_hands_over_has_the_type_it_has_there():
    """The call hands over the script's ``s``, a text. The ``s`` of the
    function is a number and has nothing to do with it."""
    cpp = transpile(HEAD + ('s = input.symbol("PF:A", "Symbol")\n'
                            'f(string sym, int s) => request.security(sym, "60", close) + s\n'
                            'c = f(s, 1)\n' + TRADE))
    assert 'const std::string _pf_symbol = get_input_string("Symbol", ' in cpp


def test_an_expression_that_needs_the_chart_is_no_reason_to_refuse_the_script():
    """Only the chart knows whether its bar is new. So the counter beside that
    cannot run on bars that are chosen while the script runs, where the request
    can't have lines of its own. The request then has no data: the script
    compiles, and a read of the value stops the run."""
    with no_own_lines():
        result = transpile_full(HEAD + (
            'count() =>\n    var int n = 0\n    n += 1\n    n\n'
            'sym = close > open ? "PF:A" : "PF:B"\n'
            'c = request.security(sym, "60", nz(count() + (barstate.isnew ? 0 : 1)))\n' + TRADE))
    warning, = [d for d in result["diagnostics"] if "no data is pinned" in d.message]
    assert "only when its expression can run on bars chosen during the run" in warning.hint
    assert '_PF_OTHER_SYMBOL_STOP("request.security",' in result["cpp"]
    assert "_runtime_request_" not in result["cpp"]
