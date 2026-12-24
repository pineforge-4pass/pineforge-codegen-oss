"""A footprint of another symbol reads its pinned feed's delta column.

``request.security(sym, tf, request.footprint(ticks, va))`` followed by
``.delta()`` (or ``footprint.delta(fp)``) is the footprint delta of the
requested bar. The requests manifest pins it as a named column of the
symbol's feed, ``fp_delta_<ticks>_<va>``, and the engine hands
a foreign site its bar's column (``security_column_value``). It
was a deferred refusal, and ``fp.delta()`` did not compile (a double has no
member). A footprint value is now its delta; every other ``footprint.*``
member stays refused by name, and a feed without the column is missing data:
the request's reads stop the run.

TradingView's footprint delta of a range depends on the range (month slices
of one year disagree), so a feed is pinned for the window it was captured
over: a synthetic BITSTAMP:BTCUSD delta filter on BINANCE:BTCUSDT 15 over
the capture's year books its 1674 trades exactly on it (kept outside this
repository with the capture).
"""

from __future__ import annotations

import re

import pytest

from pineforge_codegen import transpile, transpile_full
from pineforge_codegen.errors import CompileError
from tests._compile import compile_cpp
from tests._e2e import chart_feed_head, skip_unless_e2e_env
from tests._requests import build, hourly, run, same, write_root


HEAD = '//@version=6\nstrategy("xe footprint", overlay = true)\n'
REQUEST = 'footprint fp = request.security("PF:A", "15", request.footprint(100, 70))\n'
TRADE = ('if bar_index % 2 == 0 and d > 0\n    strategy.entry("L", strategy.long)\n'
         'if bar_index % 2 == 1\n    strategy.close("L")\n')
PINNED = "no data is pinned for this request, and its value was read"
M15 = 15 * 60_000


def test_footprint_delta_reads_the_feed_column():
    result = transpile_full(HEAD + REQUEST + 'float d = not na(fp) ? fp.delta() : na\n'
                            'float d2 = footprint.delta(fp)\n' + TRADE
                            + 'if d2 < 0\n    strategy.close("L")\n')
    cpp = result["cpp"]
    assert '_req_sec_0 = _pf_symbol_column(0, "fp_delta_100_70");' in cpp
    assert '_pf_symbol_data_installed(_pf_symbol, "15", "fp_delta_100_70")' in cpp
    assert "double fp = " in cpp and ".delta()" not in cpp
    compile_cpp(cpp, label="foreign-footprint-delta")


@pytest.mark.parametrize("member", ["poc()", "buy_volume()", "rows()"])
def test_other_footprint_members_stay_refused_by_name(member):
    with pytest.raises(CompileError, match=re.escape(f"footprint.{member.split('(')[0]}(...) "
                                                     "is not supported.")):
        transpile(HEAD + REQUEST + f'd = fp.{member}\n' + TRADE)
    with pytest.raises(CompileError, match="footprint"):
        transpile(HEAD + REQUEST + f'd = footprint.{member.split("(")[0]}(fp)\n' + TRADE)


def test_footprint_of_non_literal_rows_keeps_the_deferred_refusal():
    """The column's name spells the ticks per row: a series or input keys
    none, and the request stays a deferred refusal (it transpiles)."""
    result = transpile_full(HEAD + 'rows = input.int(100, "Rows")\n'
                            'footprint fp = request.security("PF:A", "15", '
                            'request.footprint(rows, 70))\nd = fp.delta()\n' + TRADE)
    assert any("no data is pinned" in d.message for d in result["diagnostics"])
    assert "register_security_eval" not in result["cpp"]


def test_footprint_delta_on_the_requested_bars(tmp_path_factory):
    engine = skip_unless_e2e_env()
    base = tmp_path_factory.mktemp("xe_footprint")
    feed_path = chart_feed_head(engine, base, 160)
    opens = [int(line.split(",", 1)[0]) for line in feed_path.read_text().splitlines()[1:]]
    other = hourly("PF:A", opens[0] - 2 * M15, 170, 15)
    deltas = [round(((i * 53) % 29) - 14.5 + i * 0.001, 6) for i in range(len(other.bars))]
    other.columns["fp_delta_100_70"] = deltas
    source = ("// @pf-trace pf_d=d\n" + HEAD + REQUEST
              + 'float d = not na(fp) ? fp.delta() : na\n' + TRADE)
    work = base / "xe-footprint"
    build(source, work)
    result = run(engine, work, feed_path, write_root(base, "xe-footprint", "BINANCE:ETHUSDT",
                                                    "15", [other]))
    assert result.ok, result.error
    for chart_open in opens:
        visible = [i for i, bar in enumerate(other.bars) if bar[1] <= chart_open + M15]
        want = deltas[visible[-1]] if visible else float("nan")
        assert same(result.trace[chart_open]["pf_d"], want), chart_open
    # A feed of the symbol without the column is missing data.
    del other.columns["fp_delta_100_70"]
    result = run(engine, work, feed_path, write_root(base / "bare", "xe-footprint",
                                                    "BINANCE:ETHUSDT", "15", [other]))
    assert not result.ok
    # Line 4: the trace pragma is line 1.
    assert (f'request.security("PF:A", "15", ...) at line 4: {PINNED}') in result.error


@pytest.mark.parametrize("body", [
    'getfp() => request.security("PF:A", "15", request.footprint(100, 70))\n'
    'fp = getfp()\nd = fp.delta()\n',
    REQUEST + 'f(footprint x) => x.delta()\nd = f(fp)\n',
    REQUEST + 'g(x) => footprint.delta(x)\nd = g(fp)\n',
    pytest.param(REQUEST + 'type Box\n    float total = 0.0\n'
                 'method add(Box this, footprint x) => this.total + x.delta()\n'
                 'box1 = Box.new()\nd = box1.add(fp)\n', id="method-typed"),
    pytest.param(REQUEST + 'type Box\n    float total = 0.0\n'
                 'method add(Box this, x) => this.total + footprint.delta(x)\n'
                 'wrap(y) =>\n    box2 = Box.new()\n    box2.add(y)\nd = wrap(fp)\n',
                 id="method-untyped"),
    pytest.param(REQUEST + 'method total(footprint this) => this.delta()\nd = fp.total()\n',
                 id="method-of-a-footprint"),
])
def test_footprint_through_a_helper_or_a_parameter(body):
    """A helper returning a footprint, and a parameter of a helper or a method
    that a footprint is passed to (typed ``footprint`` or not), are footprint
    values: ``.delta()`` on them emitted a member call on a double, which did
    not compile. A method's was refused."""
    cpp = transpile(HEAD + body + TRADE)
    assert ".delta()" not in cpp and '_pf_symbol_column(0, "fp_delta_100_70")' in cpp
    compile_cpp(cpp, label="footprint-helper")


SHARED = '''type Quote
    float price
method delta(Quote q) => q.price
deltaOf(x) => x.delta()
through(x) => deltaOf(x)
moved(x) =>
    float v = x.delta()
    v - v[1]
quote = Quote.new(7.0 + bar_index)
float d = deltaOf(fp)
bool equal = deltaOf(fp) == footprint.delta(fp)
float own = deltaOf(quote)
float passed = through(fp)
float passed_own = through(quote)
float step = moved(fp)
float step_own = moved(quote)
'''


def test_a_function_takes_a_footprint_and_an_object_with_its_own_delta(tmp_path_factory):
    """A parameter without a type has the type each call passes: ``delta()``
    on it reads the footprint in one call and runs the object's own method in
    another. The object counted as a footprint, too, so the function gave the
    object back, and comparing its result was refused. An object that holds 7
    gives 7 (recorded on TradingView); the later bars follow from the script."""
    names = ("d", "equal", "own", "passed", "passed_own", "step", "step_own")
    source = "".join(f"// @pf-trace {name}={name}\n" for name in names) + (
        HEAD + REQUEST + SHARED + TRADE)
    transpile(source)
    engine = skip_unless_e2e_env()
    base = tmp_path_factory.mktemp("xe_footprint_shared")
    feed_path = chart_feed_head(engine, base, 160)
    opens = [int(line.split(",", 1)[0]) for line in feed_path.read_text().splitlines()[1:]]
    other = hourly("PF:A", opens[0] - 2 * M15, 170, 15)
    deltas = [round(((i * 53) % 29) - 14.5 + i * 0.001, 6) for i in range(len(other.bars))]
    other.columns["fp_delta_100_70"] = deltas
    work = base / "xe-footprint-shared"
    build(source, work)
    result = run(engine, work, feed_path, write_root(base, "xe-footprint-shared",
                                                    "BINANCE:ETHUSDT", "15", [other]))
    assert result.ok, result.error
    before = float("nan")
    for i, chart_open in enumerate(opens):
        book = deltas[max(k for k, bar in enumerate(other.bars) if bar[1] <= chart_open + M15)]
        price = 7.0 + i
        want = {"d": book, "equal": 1.0, "own": price, "passed": book, "passed_own": price,
                "step": book - before, "step_own": 1.0 if i else float("nan")}
        got = result.trace[chart_open]
        assert all(same(got[name], want[name]) for name in names), (chart_open, got, want)
        before = book


def test_footprint_of_the_charts_own_symbol_reads_its_feed(tmp_path_factory):
    """The chart's bars carry no footprint: a footprint request of the
    chart's own symbol reads that symbol's feed column too. It registered on
    the chart, where the column reads na, and silently took no trades."""
    source = (HEAD + 'footprint fp = request.security("BINANCE:ETHUSDT", "15", '
              'request.footprint(100, 70))\nfloat d = not na(fp) ? fp.delta() : na\n' + TRADE)
    assert "_pf_symbol_is_chart(_pf_symbol)" not in transpile(source)
    engine = skip_unless_e2e_env()
    base = tmp_path_factory.mktemp("xe_footprint_chart")
    feed_path = chart_feed_head(engine, base, 160)
    opens = [int(line.split(",", 1)[0]) for line in feed_path.read_text().splitlines()[1:]]
    own = hourly("BINANCE:ETHUSDT", opens[0] - 2 * M15, 170, 15)
    deltas = [round(((i * 41) % 31) - 15.5 + i * 0.001, 6) for i in range(len(own.bars))]
    own.columns["fp_delta_100_70"] = deltas
    work = base / "xe-footprint-chart"
    build("// @pf-trace pf_d=d\n" + source, work)
    result = run(engine, work, feed_path, write_root(base, "xe-footprint-chart",
                                                    "BINANCE:ETHUSDT", "15", [own]))
    assert result.ok, result.error
    for chart_open in opens:
        visible = [i for i, bar in enumerate(own.bars) if bar[1] <= chart_open + M15]
        assert same(result.trace[chart_open]["pf_d"], deltas[visible[-1]]), chart_open
    result = run(engine, work, feed_path, None, tag="none")
    assert not result.ok and PINNED in result.error
