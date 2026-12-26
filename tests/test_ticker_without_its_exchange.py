"""A request that names the ticker without its exchange is told to name the whole id.

``syminfo.ticker`` is a name that several exchanges can have. TradingView takes its own first choice
among them, PineForge the chart's own market. The mark ``^`` stands in front of the symbol that the
warning points at.
"""

import pytest

from pineforge_codegen import transpile_full
from pineforge_codegen.lexer import Lexer
from pineforge_codegen.parser import Parser
from pineforge_codegen.support_checker import check_support


HEAD = '//@version=6\nstrategy("A ticker without its exchange")\n'
MESSAGE = ("This request names the ticker without its exchange. TradingView may take another "
           "exchange's market for it; PineForge reads the chart's own bars.")
HINT = "Use syminfo.tickerid."


def _warned(diagnostics) -> list[tuple]:
    """The text and the place of each of these warnings."""
    return [(found.level.value, found.message, found.hint, found.location.line, found.location.col)
            for found in diagnostics if found.code == "PF-W2020"]


def _expected(marked: str) -> tuple[str, list[tuple]]:
    """The script without its marks, and a warning for each of them."""
    *marks, rest = marked.split("^")
    before, warnings = "", []
    for part in marks:
        before += part
        lines = before.split("\n")
        warnings.append(("warning", MESSAGE, HINT, len(lines), len(lines[-1]) + 1))
    return before + rest, warnings


@pytest.mark.parametrize("lines", [
    pytest.param('there = request.security(^syminfo.ticker, "D", close)\n', id="written"),
    pytest.param('there = request.security(timeframe="D", expression=close, symbol=^syminfo.ticker)\n',
                 id="by-keyword"),
    pytest.param('there = request.security_lower_tf(^syminfo.ticker, "1", close)\n', id="an-array"),
    pytest.param('symbol = syminfo.ticker\nthere = request.security(^symbol, "D", close)\n',
                 id="a-name"),
    pytest.param('first = syminfo.ticker\nsecond = first\n'
                 'there = request.security(^second, "D", close)\n', id="a-second-name"),
    pytest.param('var symbol = syminfo.tickerid\nthere = request.security(^symbol, "D", close)\n'
                 'symbol := syminfo.ticker\n', id="a-name-that-changes"),
    pytest.param('there = request.security(^close > open ? syminfo.tickerid : syminfo.ticker, "D", '
                 'close)\n', id="a-choice"),
    pytest.param('there = request.security(^close > open ? "TEST:OTHER" : syminfo.ticker, "D", close)\n',
                 id="beside-another-symbol"),
    pytest.param('symbol = switch\n    close > open => syminfo.tickerid\n    => syminfo.ticker\n'
                 'there = request.security(^symbol, "D", close)\n', id="a-switch"),
    pytest.param('daily(symbol) => request.security(^symbol, "D", close)\n'
                 'there = daily(syminfo.ticker)\n', id="a-parameter"),
    pytest.param('own() => syminfo.ticker\nthere = request.security(^own(), "D", close)\n',
                 id="a-function"),
    pytest.param('type Market\n    string name\nmarket = Market.new(syminfo.ticker)\n'
                 'there = request.security(^market.name, "D", close)\n', id="a-field"),
    pytest.param('symbol = input.symbol(syminfo.ticker, "Symbol")\n'
                 'there = request.security(^symbol, "D", close)\n', id="an-input"),
    pytest.param('there = request.security(^ticker.heikinashi(syminfo.ticker), "D", close)\n',
                 id="its-heikin-ashi-candles"),
    pytest.param('there = request.security(syminfo.tickerid, "D", '
                 'request.security(^syminfo.ticker, "W", close))\n', id="inside-a-request"),
    pytest.param('day = request.security(^syminfo.ticker, "D", close)\n'
                 'week = request.security(^syminfo.ticker, "W", close)\n', id="two-requests"),
])
def test_a_request_of_the_ticker_alone_is_warned_of(lines):
    source, warnings = _expected(HEAD + lines)
    assert _warned(check_support(Parser(Lexer(source).tokenize(), source=source).parse())) == warnings


@pytest.mark.parametrize("lines", [
    pytest.param('there = request.security(syminfo.tickerid, "D", close)\n', id="the-id"),
    pytest.param('there = request.security("", "D", close)\n', id="an-empty-text"),
    pytest.param('there = request.security(ticker.new(syminfo.prefix, syminfo.ticker), "D", close)\n',
                 id="with-its-prefix"),
    pytest.param('there = request.security(syminfo.prefix + ":" + syminfo.ticker, "D", close)\n',
                 id="with-its-prefix-as-a-text"),
    pytest.param('there = request.security(ticker.inherit(ticker.heikinashi(syminfo.ticker), '
                 'syminfo.tickerid), "D", close)\n', id="only-its-settings"),
    pytest.param('there = request.security(syminfo.tickerid, "D", str.length(syminfo.ticker))\n',
                 id="as-a-value"),
    pytest.param('type Info\n    string ticker\nsyminfo = Info.new("TEST:OTHER")\n'
                 'there = request.security(syminfo.ticker, "D", close)\n', id="a-field-of-the-script"),
])
def test_a_request_of_a_whole_id_is_not(lines):
    source = HEAD + lines
    assert _warned(check_support(Parser(Lexer(source).tokenize(), source=source).parse())) == []


def test_such_a_script_is_converted_all_the_same():
    source, warnings = _expected(
        HEAD + 'symbol = syminfo.ticker\nthere = request.security(^symbol, "D", close)\n'
        'if bar_index == 50 and there > 0\n    strategy.entry("long", strategy.long)\n')
    result = transpile_full(source, filename="alone.pine")
    assert _warned(result["diagnostics"]) == warnings
    # The request still reads the bars of the chart.
    assert 'register_security_eval(0, "D", input_tf_, false, false);' in result["cpp"]
