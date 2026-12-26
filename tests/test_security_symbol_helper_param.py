"""A ``request.security`` symbol that is a helper parameter.

The support checker gave a helper parameter no binding, so
``noRepaintSecurity(_symbol, _tf, _expr) => request.security(_symbol, ...)``
was refused as an alternate symbol although its only call passes
``syminfo.tickerid`` (talaeaelhussein-prop-scalper-v2-final, retired once as
a cross-symbol refusal). A parameter is the chart's symbol when the argument
every call of its helper binds to it is, read in the caller's scope --
through further helpers' parameters too. Each call path's symbol is part of
its request's context (``security_contexts``): a Heikin-Ashi and a plain
chart symbol through one helper are two contexts. TradingView's tape of
``xa_nested_tf`` (``fixtures/xsym_tv``) passes both the symbol and the
timeframe through two helper levels, one call with
``ticker.heikinashi(syminfo.tickerid)``.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from pineforge_codegen import transpile, transpile_full
from pineforge_codegen.errors import Level
from pineforge_codegen.lexer import Lexer
from pineforge_codegen.parser import Parser
from pineforge_codegen.support_checker import SupportChecker
from tests._e2e import Build, skip_unless_e2e_env
from tests._security_tapes import mismatches, replay, source, tape_exits


XSYM_TV = Path(__file__).parent / "fixtures" / "xsym_tv"
PRELUDE = '//@version=6\nstrategy("T")\n'
DEFERRED = "no data is pinned for this request; the run stops with an error where its value is read."
ALTERNATE = ": this request can select another symbol"


def _diagnostics(src: str):
    ast = Parser(Lexer(src).tokenize(), source=src).parse()
    return SupportChecker(ast, filename="<test>").check()


def _messages(src: str, level: Level) -> list[str]:
    return [d.message for d in _diagnostics(src) if d.level == level]


@pytest.mark.parametrize("argument", ["gaps", "lookahead"])
@pytest.mark.parametrize("use, note", [
    ("plot(value)", "lowered to na"),
    ('if value > close\n    strategy.entry("L", strategy.long)', DEFERRED),
])
def test_unused_merge_arguments_do_not_prevent_translation(argument, use, note):
    src = PRELUDE + f'value = request.security("PF:A", "60", close, {argument} = 1)\n{use}\n'
    result = transpile_full(src)
    assert any(note in d.message for d in result["diagnostics"])
    assert "register_security_eval(" not in result["cpp"]


@pytest.mark.parametrize("body", [
    'sym = syminfo.tickerid\nf(sym) => request.security(sym, "60", close)\n'
    'plot(f("PF:A"))\n',
    'g() =>\n    sym = syminfo.tickerid\n    sym\n'
    'sym = "PF:A"\nplot(request.security(sym, "60", close))\n',
])
def test_an_unrelated_chart_alias_cannot_supply_a_foreign_symbol(body):
    diagnostics = _diagnostics(PRELUDE + body)
    notes = [d.message for d in diagnostics if d.level == Level.NOTE]
    assert any("lowered to na" in message for message in notes), notes
    assert not any(ALTERNATE in d.message for d in diagnostics if d.level == Level.WARNING)


@pytest.mark.parametrize("body", [
    # The talaeaelhussein shape: the symbol reaches the request through two
    # helpers, the outer one passing syminfo.tickerid.
    'nr(_symbol, _tf, _expr) => request.security(_symbol, _tf, _expr[1], '
    'lookahead = barmerge.lookahead_on)\n'
    'reso(_exp, _res) => nr(syminfo.tickerid, _res, _exp)\n'
    'x = reso(close, "D")\n',
    # Every call passes a chart symbol, a Heikin-Ashi one among them.
    'f(s) => request.security(s, "60", close)\n'
    'a = f(syminfo.tickerid)\nb = f(ticker.heikinashi(syminfo.tickerid))\n',
    # A keyword argument, and an alias of the chart symbol.
    'sym = syminfo.ticker\nf(tf, s) => request.security(s, tf, close)\n'
    'a = f("60", s = sym)\n',
    # A helper nothing calls never runs.
    'f(s) => request.security(s, "60", close)\n',
])
def test_chart_symbol_through_helpers_is_accepted(body):
    src = PRELUDE + body
    assert _messages(src, Level.ERROR) == []
    assert not any(ALTERNATE in m for m in _messages(src, Level.WARNING))


FEED = ("another symbol's bars, read from the feed the requests manifest pins for it; "
        "with none installed, the run stops with an error where its value is read.")


@pytest.mark.parametrize("body", [
    'f(s) => request.security(s, "60", close)\n'
    'a = f(syminfo.tickerid)\nb = f("BINANCE:BTCUSDT")\n',
    'g(s) => request.security(s, "60", close)\nh(s) => g(s)\n'
    'b = h(input.symbol("BINANCE:BTCUSDT", "Sym"))\n',
])
def test_alternate_symbol_through_helpers_is_another_symbol(body):
    # Another symbol whose value reaches a trade reads the feed pinned for
    # it, its symbol resolved per call path (tests/test_foreign_requests.py).
    src = PRELUDE + body + 'if b > close\n    strategy.entry("L", strategy.long)\n'
    assert _messages(src, Level.ERROR) == []
    warnings = [d.message for d in transpile_full(src)["diagnostics"]
                if d.level == Level.WARNING]
    assert sum(m.endswith(FEED) for m in warnings) == 1, warnings


def test_symbol_through_a_method_reads_the_feed_of_what_a_call_hands_over():
    # The receiver selects the method. Its only call passes the chart's
    # symbol, so the hourly close can be registered before the first bar.
    src = PRELUDE + (
        'type P\n    float v\n'
        'method pull(P self, string s) => self, request.security(s, "60", close)\n'
        'p = P.new(1.0)\nb = p.pull(syminfo.tickerid)\n'
        'if b > close\n    strategy.entry("L", strategy.long)\n')
    assert _messages(src, Level.ERROR) == []
    assert any(m.endswith(FEED) for m in _messages(src, Level.WARNING))
    cpp = transpile(src)
    assert 'register_security_eval(0, "60", input_tf_, false, false);' in cpp
    assert "_runtime_request_0(" not in cpp


def test_alternate_branch_through_a_helper_warns():
    src = PRELUDE + (
        'useOther = input.bool(false, "Other")\n'
        'f(s) => request.security(s, "60", close)\n'
        'a = f(useOther ? "BINANCE:BTCUSDT" : syminfo.tickerid)\n')
    assert _messages(src, Level.ERROR) == []
    assert any(ALTERNATE in m for m in _messages(src, Level.WARNING))


def test_heikin_ashi_and_plain_symbols_are_two_contexts():
    cpp = transpile(PRELUDE + (
        'f(s) => request.security(s, "60", close)\n'
        'a = f(syminfo.tickerid)\nb = f(ticker.heikinashi(syminfo.tickerid))\n'
        'if a > b\n    strategy.entry("L", strategy.long)\n'))
    assert re.findall(r"register_security_eval\((.*)\);", cpp) == [
        '0, "60", input_tf_, false, false',
        '1, "60", input_tf_, false, false, true',
    ]


def test_nested_helper_symbols_replay_tradingview_tape(tmp_path_factory):
    """The symbol and the timeframe through ``h(sym, tf) => g(sym, tf)``,
    one call with the chart's Heikin-Ashi symbol: all 265 exit Signals."""
    engine = skip_unless_e2e_env()
    base = tmp_path_factory.mktemp("nested_symbol_replay")
    exits = replay(engine, base, {"probe": Build(source("xa_nested_tf", XSYM_TV))})
    tape = tape_exits("xa_nested_tf", XSYM_TV)
    assert len(tape) == 265
    # The Heikin-Ashi 60-minute SMA (the fifth value) differs from the plain
    # one (the first).
    texts = [text.split("|") for text in tape.values()]
    assert any(text[4] != text[0] for text in texts)
    missed = mismatches(tape, exits["probe"])
    assert not missed, "\n".join(missed[:10])
